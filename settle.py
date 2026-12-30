"""Generate forward-only, delayed reference returns, never assert a fill."""

from pathlib import Path
import datetime as dt
from price_sources import zone
import argparse, os, math, statistics as stat
from sources import market, stamp, now, dump, yahoo
from research import evaluate, key
from desk import verify, lines, save, write, load


def fetch_routed(records, cfg, cut, loader=None):
    from price_sources import route

    symbols = sorted({r[k] for r in records for k in ("symbol", "benchmark")})
    start = min((stamp(r["finished"]).date() for r in records), default=cut.date()) - dt.timedelta(
        days=12
    )
    return route(symbols, cfg, cut, start=start.isoformat(), for_labels=True, loader=loader)


def targets(records, prices, at, issues=None, expected=None):
    result = []

    def skip(reason):
        if issues is not None:
            issues[r["id"]] = reason

    for r in records:
        if r["kind"] != "live":
            raise ValueError("回放数据不能冒充前瞻预测")
        sym = r["symbol"]
        bench = r["benchmark"]
        h = r["horizon"]
        tz = zone(market(sym))
        local = at.astimezone(tz)
        first = stamp(r["finished"]).astimezone(tz)
        first_possible = first.date() + dt.timedelta(days=int(first.time() >= dt.time(9, 30)))
        # Skip if the benchmark download does not span the decision.
        idx = prices.get(bench, {})
        if not idx or min(idx) > first.date().isoformat():
            skip("benchmark_missing")
            continue
        if not prices.get(sym):
            skip("unsupported" if yahoo(sym) is None else "symbol_missing")
            continue
        schedule = {}
        if expected is not None:
            from price_sources import sessions_between

            try:
                target = expected[market(sym)]
                if target["calendar"] == "weekday_estimate":
                    raise ValueError()
                schedule = sessions_between(market(sym), first_possible.isoformat(), target["date"])
            except (KeyError, ValueError):
                skip("calendar_missing")
                continue
            sessions = [day for day, end in schedule.items() if end <= at]
        else:
            sessions = [
                day
                for day in sorted(idx)
                if day >= first_possible.isoformat()
                and (
                    day < local.date().isoformat()
                    or (day == local.date().isoformat() and local.hour >= 18)
                )
            ]
        if len(sessions) < h:
            skip("not_mature")
            continue
        path = sessions[:h]
        if any(day not in idx for day in path):
            skip("benchmark_session_missing")
            continue
        days = prices.get(sym, {})
        if not all(day in days for day in path):
            skip("session_missing")
            continue
        if not all(
            math.isfinite(v) and v > 0 for table in (idx, days) for day in path for v in table[day]
        ):
            skip("invalid_price")
            continue
        ss, ee = path[0], path[-1]

        def ret(table):
            return (table[ee][1] / table[ss][0] - 1) * 100

        peak = days[ss][0]
        dd = 0
        for day in path:
            v = days[day][1]
            peak = max(peak, v)
            dd = min(dd, 100 * (v / peak - 1))
        subset = {k: r[k] for k in ("id", "horizon", "symbol", "benchmark", "group")}
        excess = ret(days) - ret(idx)
        direction = r.get("direction") if r.get("direction") in ("up", "down") else None
        threshold = r.get("threshold", 2.0)
        hit = None if not direction else (excess >= threshold if direction == "up" else excess <= -threshold)
        entry = dt.datetime.fromisoformat(ss + "T09:30:00").replace(tzinfo=tz)
        end = dt.datetime.fromisoformat(
            ee + ("T15:00:00" if market(sym) == "CN" else "T16:00:00")
        ).replace(tzinfo=tz)
        end = schedule.get(ee, end)
        result.append(
            dict(
                subset,
                entry=entry.isoformat(),
                exit=end.isoformat(),
                available=at.isoformat(),
                filled="unknown",
                verified_sessions=h,
                drawdown_pct=round(dd, 8),
                return_pct=round(ret(days), 8),
                benchmark_pct=round(ret(idx), 8),
                excess_pct=round(excess, 8),
                direction=direction,
                threshold=threshold,
                hit=hit,
            )
        )
    return result


def fetch(records, problems=None):
    import yfinance as yf
    import sys

    def warn(message):
        if problems is not None:
            problems.append(message)
        print(message, file=sys.stderr)

    symbols = sorted({r[k] for r in records for k in ("symbol", "benchmark")})
    if not symbols:
        return {}
    start = min(stamp(r["finished"]).date() for r in records) - dt.timedelta(days=12)
    supported = [s for s in symbols if yahoo(s)]
    data = {}
    for i in range(0, len(supported), 50):
        batch = supported[i : i + 50]
        try:
            df = yf.download(
                [yahoo(s) for s in batch],
                start=start.isoformat(),
                auto_adjust=True,
                threads=3,
                ignore_tz=True,
                interval="1d",
                timeout=15,
                group_by="ticker",
                progress=False,
            )
        except Exception as exc:
            warn("第 %d 批行情下载失败 %s" % (i // 50 + 1, type(exc).__name__))
            continue
        for sym in batch:
            try:
                frame = df[yahoo(sym)][["Open", "Close"]].dropna()
                series = {
                    str(i.date()): [float(row.Open), float(row.Close)]
                    for i, row in frame.iterrows()
                    if all(math.isfinite(v) and v > 0 for v in (row.Open, row.Close))
                }
                if series:
                    data[sym] = series
            except (KeyError, ValueError, TypeError, AttributeError):
                continue
    missing = sorted(set(symbols) - set(data))
    if missing:
        warn("缺失或未支持 %d 个行情代码，含 " % len(missing) + ", ".join(missing[:8]))
    return data


def summary(scored):
    parts = {}
    for row in scored["baskets"]:
        k = row["topic"], row["market"], row["horizon"]
        parts.setdefault(k, []).append(row)
    result = []
    for (t, m, h), xs in parts.items():
        n = len(xs)
        avg = stat.mean(x["excess"] for x in xs)
        p = sum(x["excess"] > 1 for x in xs) / n
        radius = 1.96 * math.sqrt(p * (1 - p) / n + 1.96**2 / (4 * n * n)) / (1 + 1.96**2 / n)
        center = (p + 1.96**2 / (2 * n)) / (1 + 1.96**2 / n)
        result.append(
            dict(
                topic=t,
                market=m,
                horizon=h,
                groups=n,
                mean_excess_pct=round(avg, 3),
                gt1_rate=round(p, 3),
                wilson95=[round(max(0, center - radius), 3), round(min(1, center + radius), 3)],
                warning="样本稀少" if n < 20 else "需检查母事件间相关性",
            )
        )
    return result


def score_batch(records, labels, at, issues, problems):
    result = evaluate(records, labels, at)
    expected = {(r["topic"], market(r["symbol"]), r["horizon"], r["group"]) for r in records}
    result["expected"] = [dict(topic=t, market=m, horizon=h, group=g) for t, m, h, g in sorted(expected)]
    result.update(issues=issues, problems=problems)
    incomplete = {
        (r["topic"], market(r["symbol"]), r["horizon"], r["group"]) for r in records if r["id"] in issues
    }
    result["baskets"] = [
        b
        for b in result["baskets"]
        if (b["topic"], b["market"], b["horizon"], b["group"]) not in incomplete
    ]
    return result


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser()
    cli.add_argument("folder", type=Path)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--allow-download", action="store_true", required=True)
    cli.add_argument("--config", type=Path, default=Path(__file__).with_name("config.json"))
    a = cli.parse_args()
    dig = key(verify(a.folder))
    res = load(a.folder / "research.json")
    version = key([res["settings"], res["graph"], res["code"]])
    rr = lines(a.folder / "predictions.jsonl")
    if not rr or any(x["kind"] != "live" for x in rr):
        raise ValueError("只接受前瞻批次")
    if a.out.exists():
        raise FileExistsError(a.out)
    issues = {}
    data, audit = fetch_routed(rr, load(a.config), stamp(now()))
    problems = audit["warnings"]
    at = stamp(now())
    labels = targets(rr, data, at, issues, audit["expected"])
    result = score_batch(rr, labels, at, issues, problems)
    a.out.mkdir(parents=True)
    save(a.out / "labels.jsonl", "".join(dump(x) + "\n" for x in labels))
    write(a.out / "prices.json", data)
    write(a.out / "sources.json", audit)
    write(
        a.out / "score.json",
        dict(
            result,
            run=dig,
            finished=res["finished"],
            version=version,
            at=at.isoformat(),
            digest=key(data),
            history=summary(result),
        ),
    )
    print("到期参考标签", len(labels), "未到期或缺失", result["pending"])
    if problems or set(issues.values()) - {"not_mature"}:
        raise SystemExit("存在行情缺口，已保存可用部分与未评分原因")
