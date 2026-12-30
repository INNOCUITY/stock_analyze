"""Session-aware routing. A price history and its matched benchmark come from one provider."""

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import math
import os
import re
from zoneinfo import ZoneInfo

from sources import BENCHMARKS, ROOT, market, stamp, now, yahoo

VENUES = {"CN": "XSHG", "HK": "XHKG", "US": "XNYS"}
HOME = {
    "tencent": "https://stock.qq.com/",
    "yfinance": "https://finance.yahoo.com/",
    "eodhd": "https://eodhd.com/",
}
US_SUFFIXES = {
    **dict.fromkeys(
        "AMD ASML AVGO COIN CRWD GOOGL MSFT NVDA PANW TSLA META AMZN FTNT ZS INTC QCOM AAPL".split(),
        "OQ",
    ),
    **dict.fromkeys("AEM ALB ANET BAC CRCL DAL ETN GEV JPM LLY MRK NEM ROK XOM TSM WFC C".split(), "N"),
    "SPY": "AM",
}
# Tencent needs the listing venue. Unknown symbols are probed once, then remembered.
US_VENUES = ("N", "OQ", "AM")
VENUE_CACHE = {}
# Probes run in short-lived subprocesses, so successful venues are persisted.
VENUE_FILE = ROOT / "runs" / "logs" / "us_venues.json"
_LOADED = set()


def load_venues():
    path = str(VENUE_FILE)
    if path in _LOADED:
        return VENUE_CACHE
    _LOADED.add(path)
    try:
        data = json.loads(VENUE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return VENUE_CACHE
    if isinstance(data, dict):
        for sym, suffix in data.items():
            if isinstance(sym, str) and suffix in US_VENUES and sym not in US_SUFFIXES:
                VENUE_CACHE.setdefault(sym, suffix)
    return VENUE_CACHE


def save_venues():
    try:
        VENUE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = VENUE_FILE.with_name(f".{VENUE_FILE.name}.{os.getpid()}.tmp")
        keep = {s: v for s, v in VENUE_CACHE.items() if v in US_VENUES and s not in US_SUFFIXES}
        tmp.write_text(json.dumps(keep, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, VENUE_FILE)
    except Exception:
        pass


@lru_cache(maxsize=3)
def calendar(m):
    import exchange_calendars as xc

    return xc.get_calendar(VENUES[m])


# SSE 2026-12-23, no. 4229. Installed XSHG calendars may end in 2026.
# https://www.sse.com.cn/disclosure/dealinstruc/closed/c/c_20261224_10842072.shtml
SSE_2027 = {
    (month, d)
    for month, a, b in ((1, 1, 3), (2, 5, 13), (4, 3, 5), (5, 1, 5), (6, 9, 9), (9, 15, 15), (10, 1, 7))
    for d in range(a, b + 1)
}


def zone(m):
    return ZoneInfo({"US": "America/New_York", "HK": "Asia/Hong_Kong", "CN": "Asia/Shanghai"}[m])


@lru_cache(maxsize=4096)
def closing(m, day):
    """Return the scheduled local close, or None on a holiday, plus the source."""
    if m == "CN" and day.year == 2027:
        if day.weekday() >= 5 or (day.month, day.day) in SSE_2027:
            return None, "SSE_2027"
        return dt.datetime.combine(day, dt.time(15), zone(m)), "SSE_2027"
    try:
        cal = calendar(m)
        if not cal.first_session.date() <= day <= cal.last_session.date():
            raise ValueError("outside calendar")
        if not cal.is_session(day.isoformat()):
            return None, VENUES[m]
        return cal.session_close(day.isoformat()).to_pydatetime().astimezone(zone(m)), VENUES[m]
    except (ImportError, ValueError, IndexError, OverflowError):
        value = dt.datetime.combine(day, dt.time(15 if m == "CN" else 16), zone(m))
        return (value if day.weekday() < 5 else None), "weekday_estimate"


def expected(m, at, grace=15):
    if at.tzinfo is None or type(grace) != int or not 0 <= grace <= 360:
        raise ValueError("日线时点或缓冲时间无效")
    cut = at - dt.timedelta(minutes=grace)
    day = cut.astimezone(zone(m)).date()
    estimated = False
    for _ in range(40):
        end, how = closing(m, day)
        estimated |= how == "weekday_estimate"
        if end and end <= cut:
            return day.isoformat(), ("weekday_estimate" if estimated else how)
        day -= dt.timedelta(days=1)
    raise ValueError("交易日历缺失")


def sessions_between(m, first, last):
    """Inclusive range. An unknown calendar must never create a settlement label."""
    day = dt.date.fromisoformat(first)
    stop = dt.date.fromisoformat(last)
    out = {}
    while day <= stop:
        end, how = closing(m, day)
        if how == "weekday_estimate":
            raise ValueError("日历缺失")
        if end:
            out[day.isoformat()] = end
        day += dt.timedelta(days=1)
    return out


def tencent_symbol(sym, suffix=None):
    if not yahoo(sym):
        raise ValueError("unsupported_symbol")
    m = market(sym)
    if m == "CN":
        return ("sh" if yahoo(sym).endswith(".SS") else "sz") + sym
    if m == "HK" and sym[:-3].isdigit():
        return "hk" + sym[:-3].zfill(5)
    suffix = suffix or US_SUFFIXES.get(sym) or load_venues().get(sym)
    if not suffix:
        raise ValueError("unknown_us_venue")
    return "us" + sym + "." + suffix


def tencent_candidates(sym):
    """Known venues are authoritative; new listings are probed once and then cached."""
    if market(sym) != "US" or sym in US_SUFFIXES or sym in load_venues():
        return [tencent_symbol(sym)]
    return [tencent_symbol(sym, s) for s in US_VENUES]


def eod_symbol(sym):
    if not yahoo(sym):
        raise ValueError("unsupported_symbol")
    if market(sym) == "CN":
        return sym + (".SHG" if yahoo(sym).endswith(".SS") else ".SHE")
    if market(sym) == "HK" and sym[:-3].isdigit():
        return yahoo(sym)
    if not re.fullmatch("[A-Z][A-Z0-9.-]{0,13}", sym):
        raise ValueError("unsupported_symbol")
    return sym + ".US"


def positive(x):
    if isinstance(x, bool):
        raise ValueError("bad_price")
    v = float(x)
    if not math.isfinite(v) or v <= 0:
        raise ValueError("bad_price")
    return v


def get_json(url, params):
    import requests

    # No redirects for token-bearing requests. Do not put request URLs in logs.
    with requests.get(
        url,
        params=params,
        timeout=(6, 25 if "api_token" in params else 13),
        allow_redirects=False,
        stream=True,
    ) as resp:
        if resp.status_code != 200:
            raise RuntimeError("http_" + str(resp.status_code))
        raw = resp.raw.read(4000001, decode_content=True)
        if len(raw) > 4000000:
            raise ValueError("size")
        from llm import strict_json

        return strict_json(raw)


def tencent(sym, count=140, name=None):
    name = name or tencent_symbol(sym)
    path = {"CN": "", "HK": "hk", "US": "us"}[market(sym)]
    obj = get_json(
        "https://web.ifzq.gtimg.cn/appstock/app/" + path + "fqkline/get",
        {"param": f"{name},day,,,{count},qfq"},
    )
    block = obj["data"][name]
    ident = block.get("qt", {}).get(name)
    if ident and str(ident[2]) != name[2:]:
        raise ValueError("wrong_symbol")
    field = "qfqday" if block.get("qfqday") else "day"
    rows = {}
    for row in block[field]:
        day = row[0]
        if day in rows:
            raise ValueError("duplicate_session")
        rows[day] = [row[1], row[2]]  # validate prices after discarding the unfinished session
    return rows, ("qfq" if field == "qfqday" else "day_unconfirmed")


def eodhd(sym, start):
    token = os.environ.get("EODHD_API_TOKEN")
    if not token:
        raise ValueError("missing_token")
    data = get_json(
        "https://eodhd.com/api/eod/" + eod_symbol(sym),
        {"fmt": "json", "api_token": token, "from": start, "period": "d", "order": "a"},
    )
    rows = {}
    if not isinstance(data, list):
        raise ValueError("format")
    for r in data:
        day = r["date"]
        if day in rows:
            raise ValueError("duplicate_session")
        adj = positive(r["adjusted_close"])
        rows[day] = [positive(r["open"]) * adj / positive(r["close"]), adj]
    return rows, "adjusted_close"


def yahoo_ohlc(symbols, start):
    import yfinance as yf

    ids = [s for s in symbols if yahoo(s)]
    if not ids:
        return {}
    df = yf.download(
        [yahoo(s) for s in ids],
        start=start,
        auto_adjust=True,
        threads=3,
        ignore_tz=True,
        interval="1d",
        timeout=12,
        group_by="ticker",
        progress=False,
    )
    out = {}
    for sym in ids:
        try:
            sub = df[yahoo(sym)] if len(ids) > 1 or yahoo(sym) in df else df
            rows = {}
            for d, r in sub[["Open", "Close"]].dropna().iterrows():
                day = d.date().isoformat()
                if day in rows:
                    raise ValueError("duplicate_session")
                rows[day] = [positive(r.Open), positive(r.Close)]
            if rows:
                out[sym] = (rows, "auto_adjust")
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            continue
    return out


def batch(provider, symbols, start, count=140):
    if provider == "yfinance":
        return yahoo_ohlc(symbols, start)
    if provider not in ("tencent", "eodhd"):
        raise ValueError("不支持的行情源")
    from threading import Event

    throttled = Event()

    def tencent_any(sym, count):
        names = tencent_candidates(sym)
        for name in names:
            try:
                result = tencent(sym, count, name)
            except KeyError:
                continue
            if len(names) > 1:
                VENUE_CACHE[sym] = name.rsplit(".", 1)[-1]
                save_venues()
            return result
        raise ValueError("unknown_us_venue")

    def single(sym):
        if throttled.is_set():
            return {"error": "provider_paused"}
        try:
            if provider == "eodhd":
                return eodhd(sym, start)
            # A single retry on transient public transport failures only.
            try:
                from requests.exceptions import Timeout, ConnectionError, SSLError

                fatal, retry = (SSLError,), (Timeout, ConnectionError)
            except ImportError:  # stdlib-only environments (CI)
                fatal, retry = (), (OSError,)

            try:
                return tencent_any(sym, count)
            except fatal:
                raise
            except retry:
                if throttled.wait(0.5):
                    return {"error": "provider_paused"}
                return tencent_any(sym, count)

        except Exception as exc:
            # Only the category may leave the HTTP adapter.
            code = (
                str(exc)
                if isinstance(exc, RuntimeError) and re.fullmatch(r"http_\d{3}", str(exc))
                else type(exc).__name__
            )
            if code in ("http_401", "http_403", "http_429"):
                throttled.set()
            return {"error": code}

    with ThreadPoolExecutor(max_workers=3) as pool:
        return dict(zip(symbols, pool.map(single, symbols)))


def clean(rows, cut):
    result = {}
    for day, pair in rows.items():
        if dt.date.fromisoformat(day).isoformat() != day:
            raise ValueError("session")
        if day <= cut:
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("price_layout")
            result[day] = [positive(pair[0]), positive(pair[1])]
    return result


def load_batch(provider, symbols, start, count, logdir):
    from sources import poll

    return poll(
        "prices",
        timeout=210 if provider == "eodhd" else 120,
        payload={"provider": provider, "symbols": symbols, "start": start, "count": count},
        logdir=logdir,
    )


def verify_pair(raw, adjusted, m, start, target):
    """Absolute OHLC agreement, no fitted scaling. Return only a fully verified prefix."""
    if not raw or not adjusted:
        return {}, {"status": "no_reference"}
    last = min(target, max(raw), max(adjusted))
    try:
        days = sessions_between(m, start, last)
    except ValueError:
        return {}, {"status": "calendar_missing"}
    meta = dict(through=last, sessions=len(days))
    if len(days) < 2 or any(day not in raw or day not in adjusted for day in days):
        return {}, dict(meta, status="incomplete")
    errors = [max(abs(raw[d][i] / adjusted[d][i] - 1) for d in days) for i in (0, 1)]
    meta.update(open_bp=round(errors[0] * 10000, 5), close_bp=round(errors[1] * 10000, 5))
    if max(errors) >= 0.001 - 1e-12:
        return {}, dict(meta, status="disagrees")
    return {d: raw[d] for d in days}, dict(meta, status="verified")


def route(symbols, cfg, at, logdir=None, loader=None, *, start=None, for_labels=False):
    """Freeze expected closes before the first request, and backfill failed symbols only."""
    loader = loader or load_batch
    opts = cfg.get("price_routing", {})
    order = opts.get(
        "settlement" if for_labels else "daily",
        ["yfinance", "tencent"] if for_labels else ["tencent", "yfinance"],
    )
    if (
        not isinstance(order, list)
        or not order
        or any(not isinstance(p, str) or p not in HOME for p in order)
        or len(order) != len(set(order))
    ):
        raise ValueError("行情数据源配置无效")
    markets = sorted({market(s) for s in symbols})
    session = {m: expected(m, at, opts.get("grace_minutes", 15)) for m in markets}
    wanted = list(dict.fromkeys([*(BENCHMARKS[m] for m in markets), *symbols]))
    start = start or (at.date() - dt.timedelta(days=196)).isoformat()
    count = min(640, max(140, (at.date() - dt.date.fromisoformat(start)).days + 10))
    audit = {s: [] for s in wanted}
    chosen = {}
    quotes = {}
    paired = {}
    warnings = []
    attempts = []
    references = {}
    verification = for_labels and opts.get("verify_unadjusted") is True and "yfinance" in order
    for m, (d, how) in session.items():
        if how == "weekday_estimate":
            warnings.append(m + " 交易日历未覆盖，按工作日估计 " + d)
    for provider in order:
        pending = [s for s in wanted if s not in quotes]
        if not pending:
            break
        if provider == "eodhd" and not os.getenv("EODHD_API_TOKEN"):
            warnings.append("EODHD 未配置密钥，已跳过")
            continue
        if for_labels:
            retry_markets = {market(s) for s in pending}
            pending = [s for s in wanted if market(s) in retry_markets]
        needed = list(dict.fromkeys([*(BENCHMARKS[market(s)] for s in pending), *pending]))
        result = {}
        requested = 0
        for i in range(0, len(needed), 16):
            group = needed[i : i + 16]
            requested += len(group)
            try:
                block = loader(provider, group, start, count, logdir)
                if not isinstance(block, dict):
                    raise TypeError()
                result.update({s: block[s] for s in group if s in block})
                if any(
                    isinstance(v, dict) and v.get("error") in ("http_401", "http_403", "http_429")
                    for v in block.values()
                ):
                    break
            except Exception as exc:
                result.update({s: {"error": type(exc).__name__} for s in group})
        if verification and provider == "tencent" and "yfinance" not in order[: order.index(provider)]:
            verify_names = [
                sym
                for sym, v in result.items()
                if isinstance(v, (tuple, list)) and len(v) == 2 and v[1] == "day_unconfirmed"
            ]
            for i in range(0, len(verify_names), 16):
                group = verify_names[i : i + 16]
                try:
                    extra = loader("yfinance", group, start, count, logdir)
                    for sym in group:
                        item = extra.get(sym)
                        if (
                            isinstance(item, (tuple, list))
                            and len(item) == 2
                            and item[1] == "auto_adjust"
                        ):
                            references[sym] = clean(item[0], session[market(sym)][0])
                except Exception:
                    continue
        viable = {}
        for symbol in needed:
            m = market(symbol)
            target, how = session[m]
            event = {"provider": provider, "target": target}
            audit[symbol].append(event)
            item = result.get(symbol)
            if not item or isinstance(item, dict):
                event["status"] = item.get("error", "missing") if isinstance(item, dict) else "missing"
                continue
            try:
                raw, basis = item
                if basis not in (
                    "qfq",
                    "auto_adjust",
                    "adjusted_close",
                    "day_unconfirmed",
                ) or not isinstance(raw, dict):
                    raise ValueError()
                series = clean(raw, target)
                if verification and provider == "yfinance" and basis == "auto_adjust":
                    references[symbol] = series
                event.update(last=max(series, default=None), n=len(series), basis=basis)
                if not series or max(series) != target:
                    event["status"] = "stale"
                elif for_labels and how == "weekday_estimate":
                    event["status"] = "calendar_missing"
                elif for_labels and basis == "day_unconfirmed":
                    event["status"] = "adjustment_unconfirmed"
                    if verification and provider == "tencent" and symbol != BENCHMARKS[m]:
                        checked, proof = verify_pair(series, references.get(symbol), m, start, target)
                        event["adjustment_check"] = dict(proof, reference="yfinance")
                        if checked:
                            event.update(
                                status="ok", basis="cross_checked", last=max(checked), n=len(checked)
                            )
                            viable[symbol] = checked
                elif (
                    for_labels
                    and (dt.date.fromisoformat(min(series)) - dt.date.fromisoformat(start)).days > 10
                ):
                    event["status"] = "short_range"
                elif not for_labels and len(series) < 21:
                    event["status"] = "short_history"
                else:
                    event["status"] = "ok"
                    viable[symbol] = series
            except (TypeError, ValueError, KeyError, IndexError, OverflowError):
                event["status"] = "invalid"
        usable = 0
        for m in sorted({market(s) for s in pending}):
            group = [s for s in pending if market(s) == m]
            base = BENCHMARKS[m]
            if base in viable and session[m][1] != "weekday_estimate":
                tail = sorted(viable[base]) if for_labels else sorted(viable[base])[-61:]
                try:
                    if list(sessions_between(m, tail[0], tail[-1])) != tail:
                        audit[base][-1]["status"] = "benchmark_gap"
                        viable.pop(base)
                except ValueError:
                    warnings.append(m + " 历史日历覆盖不完整，未核验基准连续性")
            eligible = []
            for sym in group:
                if sym not in viable:
                    continue
                info = audit[sym][-1]
                if base not in viable:
                    info["status"] = "benchmark_unavailable"
                    continue
                tail = sorted(viable[base])[-21:]
                if not for_labels and not all(d in viable[sym] for d in tail):
                    info["status"] = "unaligned"
                    continue
                eligible.append(sym)
            usable += len(eligible) + int(base in viable and base not in group)
            if not eligible:
                continue
            if for_labels:
                # For settlement retry the whole market, not just the missing names.
                # Change both the basket and benchmark together, never splice returns.
                old = [s for s in group if s in quotes]
                if len(eligible) <= len(old):
                    continue
                for s in old:
                    quotes.pop(s, None)
                    chosen.pop(s, None)
            for sym in eligible:
                info = audit[sym][-1]
                quotes[sym] = viable[sym]
                chosen[sym] = {"provider": provider, "basis": info["basis"], "last": info["last"]}
            if not for_labels:
                paired.setdefault(provider, {})[base] = {d: x[1] for d, x in viable[base].items()}
        attempts.append({"provider": provider, "requested": requested, "usable": usable})
    gaps = missing_warnings(wanted, quotes)
    warnings.extend(gaps)
    return quotes, dict(
        expected={m: {"date": d, "calendar": cal} for m, (d, cal) in session.items()},
        chosen=chosen,
        attempts=attempts,
        history=audit,
        warnings=warnings,
        coverage_warnings=gaps,
        paired=paired,
    )


def missing_warnings(wanted, quotes):
    warnings = []
    for m in sorted({market(s) for s in wanted}):
        missing = [s for s in wanted if market(s) == m and s not in quotes]
        if missing:
            warnings.append(
                f"{m} 未取得 {len(missing)} 只同日可比行情，未评分，含 " + ", ".join(missing[:6])
            )
    return warnings


def prior_snapshots(logdir, at):
    """Use only intact prior forward snapshots in the same output tree."""
    from desk import verify, load
    from pathlib import Path

    root = Path(logdir).parent / "forward"
    if not root.is_dir():
        return
    for folder in sorted(root.glob("20*-*"), reverse=True)[:8]:
        if folder.is_symlink() or not folder.is_dir():
            continue
        try:
            verify(folder)
            old = load(folder / "snapshot.json")
            if old["kind"] == "live" and 0 < (at - stamp(old["at"])).total_seconds() <= 36 * 3600:
                yield old
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue


def recover_daily(bars, report, paired, previous):
    """Close-only last resort for screening, never used by settlement or for a missing benchmark."""
    missing = set(report["history"]) - set(bars) - set(BENCHMARKS.values())
    for old in previous:
        if not missing:
            break
        audit = old.get("quote_audit", {})
        for sym in sorted(missing):
            ref = BENCHMARKS[market(sym)]
            target = report["expected"][market(sym)]
            if (
                target["calendar"] == "weekday_estimate"
                or audit.get("expected", {}).get(market(sym)) != target
            ):
                continue
            prior = audit.get("chosen", {}).get(sym, {})
            source = prior.get("provider")
            current = paired.get(source, {}).get(ref, {})
            if not current or prior.get("recovered_at") or prior.get("last") != target["date"]:
                continue
            if prior.get("basis") not in ("qfq", "auto_adjust", "adjusted_close", "day_unconfirmed"):
                continue
            if not any(
                h.get("provider") == source
                and h.get("status")
                in (
                    "ReadTimeout",
                    "ConnectTimeout",
                    "TimeoutExpired",
                    "ConnectionError",
                    "ProxyError",
                    "missing",
                    "http_429",
                    "http_500", "http_501", "http_502", "http_503", "http_504",
                    "provider_paused",
                )
                for h in report["history"][sym]
            ):
                continue
            before = old.get("provider_benchmarks", {}).get(source, {}).get(ref, {})
            recent = sorted(current)[-61:]
            if len(recent) < 21 or any(before.get(d) != current[d] for d in recent):
                continue
            cached = old.get("bars", {}).get(sym, {})
            if not cached or max(cached) != target["date"] or not all(d in cached for d in recent[-21:]):
                continue
            try:
                bars[sym] = {d: positive(v) for d, v in cached.items()}
            except (TypeError, ValueError, OverflowError):
                continue
            missing.remove(sym)
            report["chosen"][sym] = dict(prior, recovered_at=old["at"])
            report["history"][sym].append(
                dict(provider=source, status="verified_snapshot", last=prior["last"], observed=old["at"])
            )
    report["warnings"] = [w for w in report["warnings"] if w not in report["coverage_warnings"]]
    report["coverage_warnings"] = missing_warnings(report["history"], bars)
    report["warnings"].extend(report["coverage_warnings"])


def daily(books, cfg, trial, logdir, at=None):
    symbols = list(dict.fromkeys(s for book in books.values() for s in book))
    if trial:
        symbols = [
            next(s for s in symbols if market(s) == m) for m in sorted({market(s) for s in symbols})
        ]
    cut = at or stamp(now())
    quotes, report = route(symbols, cfg, cut, logdir)
    paired = report.pop("paired")
    bars = {s: {d: p[1] for d, p in rows.items()} for s, rows in quotes.items()}
    if (
        not trial
        and logdir
        and report.get("coverage_warnings")
        and cfg.get("price_routing", {}).get("same_session_recovery", True)
    ):
        recover_daily(bars, report, paired, prior_snapshots(logdir, cut))
    return dict(
        provider_benchmarks=paired,
        bars=bars,
        benchmarks=BENCHMARKS.copy(),
        source="多源日线",
        quote_audit=report,
        warnings=report["warnings"],
    )
