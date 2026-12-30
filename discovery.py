"""First published theme alerts versus subsequent price starts, by frozen market basket."""

import argparse
import datetime as dt
import math
import re
import os
from collections import Counter, defaultdict
from pathlib import Path
import statistics as stat

import desk
from price_sources import closing, zone
from sources import stamp, now, market, dump, ROOT, BENCHMARKS
from research import key
from tracking import tracking_rows

HORIZON = 5
THRESHOLD = 2.0


PRICE_NEWS = re.compile(
    r"涨停|跌停|涨幅|跌幅|大涨|大跌|板块.{0,6}(走强|拉升|领涨|跳水)|"
    r"股价|涨超|跌超|创.{0,4}新高|\b(?:shares|stocks) (?:rise|surge|jump|fall|drop)",
    re.I,
)


def trigger(card, m):
    return any(
        b["market"] == m
        and (
            (b.get("pct") or 0) >= THRESHOLD or b.get("reported_move") or (b.get("streak") or 0) >= 3
        )
        for b in card["boards"]
    )


def control(cards, m, symbols):
    # Highest-ranked non-displayed news candidate at publication. No ex-post substitution.
    for card in cards:
        names = sorted({x["symbol"] for x in tracking_rows(card) if x["market"] == m})
        if (
            names
            and not set(names).intersection(symbols)
            and not trigger(card, m)
            and any(not PRICE_NEWS.search(e["title"]) for e in card["evidence"])
        ):
            return dict(topic=card["topic"], symbols=names)
    return None


def candidates(root):
    """The first visible card wins even when its basket is empty or unpriced."""
    baseline = desk.load(root / "baseline.json") if (root / "baseline.json").exists() else {}
    first = {}
    for folder in sorted(root.glob("20*-*")):
        if folder.name in baseline or not folder.is_dir():
            continue
        digest = key(desk.verify(folder))
        r = desk.load(folder / "research.json")
        if r.get("kind") != "live" or r.get("pipeline_version") != 6:
            continue
        version = key([r["code"], r["settings"], r["graph"], r["signal_mode"]])
        for card in r["cards"][: r["max_cards"]]:
            grouped = defaultdict(list)
            for x in tracking_rows(card):
                grouped[market(x["symbol"])].append(x["symbol"])
            if not grouped:
                grouped["unknown"] = []
            ev = [e for e in card["evidence"] if not PRICE_NEWS.search(e["title"])]
            for m, symbols in grouped.items():
                identity = version, card["topic"], card["group"], m
                old = first.get(identity)
                if old and stamp(old["finished"]) <= stamp(r["finished"]):
                    continue
                first[identity] = dict(
                    version=version,
                    run=digest,
                    finished=r["finished"],
                    topic=card["topic"],
                    market=m,
                    group=card["group"],
                    symbols=sorted(set(symbols)),
                    benchmark=BENCHMARKS.get(m),
                    signal_mode=r["signal_mode"],
                    first_news=min((e["signal_at"] for e in ev), default=None),
                    news=bool(ev),
                    stories=sorted({e["story"] for e in ev}),
                    price_alert=trigger(card, m),
                    control=control(r["cards"][r["max_cards"] :], m, symbols),
                    factors={
                        x["symbol"]: x.get("quant") for x in tracking_rows(card) if x["market"] == m
                    },
                )
    return sorted(first.values(), key=lambda x: x["finished"])


def stream_candidates(path, cut):
    """Use the real-time queue's first live consensus per topic, market and next eligible session."""
    import sqlite3
    import json
    from contextlib import closing as close_db
    from market_watch import next_day

    first = {}
    with close_db(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """SELECT s.*,a.item FROM signals s JOIN stories a ON a.id=s.article
                           WHERE s.origin='live' ORDER BY s.ready,s.id"""
        )
        for row in rows:
            ready = stamp(row["ready"])
            if ready > cut or PRICE_NEWS.search(json.loads(row["item"])["title"]):
                continue
            book = json.loads(row["book"])
            for m, b in BENCHMARKS.items():
                names = sorted(s for s in book if market(s) == m)
                if not names:
                    continue
                day = next_day(m, ready)
                identity = (row["topic"], m, day or str(ready.date()))
                if identity in first:
                    continue
                first[identity] = dict(
                    version=key(["stream-consensus-v1", row["topic"], names]),
                    topic=row["topic"],
                    run=row["id"],
                    group=key(identity)[:20],
                    market=m,
                    benchmark=b,
                    symbols=names,
                    first_news=row["seen"],
                    finished=row["ready"],
                    news=True,
                    price_alert=False,
                    signal_mode="stream",
                    stories=[row["cluster"]],
                )
    return list(first.values())


def windows(m, finished, cut, target):
    """No daily-level claims for alerts inside an open session."""
    local = finished.astimezone(zone(m))
    day = local.date()
    end, source = closing(m, day)
    if source == "weekday_estimate":
        raise ValueError("calendar_missing")
    if end and dt.time(9, 30) <= local.time() < end.time():
        return "intraday", [], {}
    last = day if end and local >= end else day - dt.timedelta(days=1)
    # Only require a calendar for the six reference closes and five outcome sessions.
    past = []
    for offset in range(31):
        d = last - dt.timedelta(days=offset)
        close, calendar = closing(m, d)
        if calendar == "weekday_estimate":
            raise ValueError("calendar_missing")
        if close:
            past.insert(0, str(d))
        if len(past) == 6:
            break
    future = {}
    for offset in range(1, 32):
        d = last + dt.timedelta(days=offset)
        if str(d) > target:
            break
        close, calendar = closing(m, d)
        if calendar == "weekday_estimate":
            raise ValueError("calendar_missing")
        if close:
            future[str(d)] = close
        if len(future) == HORIZON:
            break
    future = {d: t for d, t in future.items() if t <= cut and t > finished}
    return "closed", list(past)[-6:], dict(list(future.items())[:HORIZON])


def label(row, prices, audit, cut):
    """A daily close proxy, not a trade or a claim about intraday causation."""
    m = row["market"]
    if not row["symbols"]:
        return dict(status="no_basket")
    if not row["news"]:
        return dict(status="price_only")
    if row["price_alert"]:
        return dict(status="already_active")
    finished = stamp(row["finished"])
    if finished > cut or stamp(row["first_news"]) > finished:
        return dict(status="invalid_time")
    try:
        target = audit["expected"][m]
        if target["calendar"] == "weekday_estimate":
            raise ValueError()
        phase, past, future = windows(m, finished, cut, target["date"])
    except (KeyError, ValueError):
        return dict(status="calendar_missing")
    if phase == "intraday":
        return dict(status="intraday_unknown")
    if len(past) < 6:
        return dict(status="calendar_missing")
    syms = row["symbols"]
    bench = row["benchmark"]
    if bench in syms or bench != BENCHMARKS[m] or any(market(s) != m for s in syms):
        return dict(status="invalid_basket")
    names = [bench] + syms
    chosen = audit["chosen"]
    if any(
        s not in chosen
        or chosen[s]["basis"] not in ("qfq", "auto_adjust", "adjusted_close", "cross_checked")
        or chosen[s].get("recovered_at")
        for s in names
    ):
        return dict(status="unverified_prices")
    if len({chosen[s]["provider"] for s in names}) > 1:
        return dict(status="inconsistent_provider")

    def complete(days):
        for name in names:
            for day in days:
                pair = prices.get(name, {}).get(day, [])
                if len(pair) != 2 or not all(
                    type(v) in (int, float) and math.isfinite(v) and v > 0 for v in pair
                ):
                    return False
        return True

    def measure(a, b, field=1, start_field=1):
        def ret(s):
            return 100 * (prices[s][b][field] / prices[s][a][start_field] - 1)

        avg = stat.mean(ret(s) for s in syms)
        return avg, avg - ret(bench)

    def started(pair):
        return pair[0] > 0 and pair[1] >= THRESHOLD - 1e-9

    if not complete(past):
        return dict(status="history_missing")
    prior = [measure(a, b) for a, b in zip(past, past[1:])]
    trailing = measure(past[0], past[-1])
    if any(map(started, prior + [trailing])):
        return dict(status="already_active", prior5_pp=round(trailing[1], 3))
    if len(future) < HORIZON:
        return dict(status="pending")
    if not complete(future):
        return dict(status="path_missing")
    days = list(future)
    start = past[-1]
    path = [measure(start, d) for d in days]
    hit = next((i for i, p in enumerate(path) if started(p)), None)
    gap = measure(start, days[0], 0)
    rr = measure(days[0], days[-1], 1, 0)
    return dict(
        status="early" if hit is not None else "no_start",
        prior5_pp=round(trailing[1], 3),
        anchor=start,
        sessions=days,
        excess_path_pp=[round(p[1], 3) for p in path],
        first_hit=days[hit] if hit is not None else None,
        sessions_to_hit=hit + 1 if hit is not None else None,
        hours_to_close=(
            round((future[days[hit]] - finished).total_seconds() / 3600, 2)
            if hit is not None
            else None
        ),
        gap_pp=round(gap[1], 3),
        gap_already_met=started(gap),
        open_to_close5_pp=round(rr[1], 3),
        available=cut.isoformat(),
        filled="unknown",
    )


def report(rows, prices, audit, cut):
    details = [dict(row, **label(row, prices, audit, cut)) for row in rows]
    for result in details:
        base = result.get("control")
        if base and result["status"] in ("early", "no_start"):
            bench_row = dict(result, symbols=base["symbols"], topic=base["topic"])
            comparison = label(bench_row, prices, audit, cut)
            result["comparison"] = comparison
            if comparison["status"] in ("early", "no_start"):
                result["paired_lift"] = int(result["status"] == "early") - int(
                    comparison["status"] == "early"
                )
    by_version = defaultdict(list)
    for r in details:
        by_version[(r["version"], r["market"])].append(r)
    summary = []
    for (version, m), group in sorted(by_version.items()):
        counts = Counter(r["status"] for r in group)
        mature = [r for r in group if r["status"] in ("early", "no_start")]
        leads = [r["hours_to_close"] for r in mature if r["status"] == "early"]
        paired = [r["paired_lift"] for r in mature if "paired_lift" in r]
        summary.append(
            dict(
                version=version,
                market=m,
                groups=len(group),
                outcomes=dict(counts),
                topic=group[0]["topic"] if group[0].get("signal_mode") == "stream" else "",
                eligible=len(mature),
                hit_rate=round(len(leads) / len(mature), 4) if mature else None,
                median_hours_to_close=stat.median(leads) if leads else None,
                mean_open_excess5_pp=(
                    round(stat.mean(r["open_to_close5_pp"] for r in mature), 3) if mature else None
                ),
                gap_hits=sum(r["gap_already_met"] for r in mature),
                paired=len(paired),
                paired_hit_delta_pp=round(100 * stat.mean(paired), 2) if paired else None,
                small_sample=len(mature) < 20,
            )
        )
    return dict(
        asof=cut.isoformat(),
        threshold_pp=THRESHOLD,
        horizon=HORIZON,
        summary=summary,
        details=details,
        prices_digest=key(prices),
    )


def markdown(result):
    stream = result.get("cohort") == "stream"
    lines = [
        "# 题材启动前瞻评测",
        "",
        "观察截止 " + result["asof"],
        "",
        (
            "取各市场交易日的首次实时题材共识，剔除首次补采、历史回填与纯行情标题。"
            if stream
            else "按题材行情段、市场和版本，只保留首张展示卡。"
        )
        + "只以日线收盘确认，未假设实际成交。",
        "",
        "| 市场与版本 | 首发 | 可判定 | 命中 | 未启动 | 已启动 | 盘中未知 | 未到期 | 命中率 | 开盘后五日平均超额 | 配对数 | 相对候补命中率差 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    def fmt(n, suffix="", scale=1):
        return "—" if n is None else f"{n*scale:.2f}" + suffix

    for r in result["summary"]:
        stats = r["outcomes"]
        cells = [
            r.get("topic", "") + " " + r["market"] + " " + r["version"][:10],
            r["groups"],
            r["eligible"],
            *(
                stats.get(k, 0)
                for k in ("early", "no_start", "already_active", "intraday_unknown", "pending")
            ),
            fmt(r["hit_rate"], "%", 100),
            fmt(r["mean_open_excess5_pp"], " pp"),
            r["paired"],
            fmt(r["paired_hit_delta_pp"], " pp"),
        ]
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    lines.extend(
        [
            "",
            (
                "实时共识样本不配候补。"
                if stream
                else "候补取同批未展示、同市场且不重叠的首个合格题材，缺数据不换样本。配对差仅作描述，不能推出因果。"
            ),
            "",
            "命中率分母仅含可判定样本。纯行情触发、缺行情、日历缺失等逐条见 discovery.json。少于 20 组时尤其需谨慎。",
        ]
    )
    return "\n".join(lines) + "\n"


def run(root, cfg, out, stream=None):
    import price_sources

    if out.exists():
        raise FileExistsError(out)
    rows = stream_candidates(stream, stamp(now())) if stream else candidates(root)
    if not rows:
        raise ValueError("没有已验证的 v6 实时首发卡片")
    names = sorted(
        {s for r in rows for s in r["symbols"] + (r.get("control") or {}).get("symbols", [])}
    )
    start = min(stamp(r["finished"]).date() for r in rows) - dt.timedelta(days=32)
    cut = stamp(now())
    prices, audit = price_sources.route(names, cfg, cut, start=str(start), for_labels=True)
    result = report(rows, prices, audit, stamp(now()))
    result["cohort"] = "stream" if stream else "cards"
    out.mkdir(parents=True)
    for name, obj in (("prices", prices), ("sources", audit), ("discovery", result)):
        desk.write(out / (name + ".json"), obj)
    desk.save(out / "discovery.md", markdown(result))
    print(dump(result["summary"]))
    return result


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--stream", type=Path, help="只读实时库中已冻结的双模型共识，排除历史补采")
    cli.add_argument("--root", type=Path, default=ROOT / "runs/forward")
    cli.add_argument("--config", type=Path, default=ROOT / "config.json")
    cli.add_argument("--out", required=True, type=Path)
    cli.add_argument("--allow-download", action="store_true", required=True)
    args = cli.parse_args()
    run(args.root, desk.load(args.config), args.out, args.stream)
