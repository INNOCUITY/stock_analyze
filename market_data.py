"""AKShare adapters. Keep missing fields unknown and report partial coverage."""

import datetime as dt
import math
import re

AK_SOURCE = "AKShare / 东方财富"


def api(ak, legacy):
    # AKShare 1.21 renamed several public functions, keeping their arguments.
    mapping = {
        "index_zh_a_hist": "index_zh_hist_em",
        "stock_zh_index_daily": "index_zh_daily_sina",
        "stock_info_global_cls": "stock_news_global_cls",
        "stock_info_global_em": "stock_news_global_em",
        "stock_info_global_ths": "stock_news_global_ths",
    }
    old = getattr(ak, legacy, None)
    if callable(old):
        return old
    new = getattr(ak, mapping.get(legacy, legacy), None)
    if not callable(new):
        raise AttributeError("AKShare 缺少接口 " + legacy)
    return new


def number(x):
    try:
        if isinstance(x, bool):
            return None
        v = float(str(x).replace(",", "").strip().rstrip("%"))
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def code(row):
    s = str(row["代码"]).removesuffix(".0").zfill(6)
    if not re.fullmatch("[0-9]{6}", s):
        raise ValueError("无效证券代码")
    return s


def frame(df):
    rows = df.to_dict("records")
    if not isinstance(rows, list) or not rows:
        raise ValueError("空表")
    return rows


def attempt(warnings, label, fn):
    try:
        return fn()
    except Exception as exc:
        warnings.append(f"{label} 缺数 ({type(exc).__name__})")
        return None


def overview(ak):
    boards = []
    warnings = []
    skipped = 0
    for r in frame(ak.stock_board_concept_name_em()):
        pct = number(r.get("涨跌幅"))
        if pct is None or not r.get("板块名称") or not r.get("板块代码"):
            skipped += 1
            continue
        b = dict(
            name=str(r["板块名称"]),
            board_id=str(r["板块代码"]),
            market="CN",
            pct=pct,
            members={},
            src=AK_SOURCE,
            link="https://quote.eastmoney.com/center/boardlist.html#boards-BKConcept",
        )
        for src, dst in [("上涨家数", "up"), ("下跌家数", "down")]:
            x = number(r.get(src))
            if x is not None and x >= 0:
                b[dst] = int(x)
        boards.append(b)
    if not boards:
        raise ValueError("空板块列表")
    if skipped:
        warnings.append(f"剔除 {skipped} 条无效板块行情")
    return dict(boards=sorted(boards, key=lambda b: -abs(b["pct"])), warnings=warnings)


def members(ak, b):
    data = frame(ak.stock_board_concept_cons_em(symbol=b["board_id"]))
    names = {}
    rank = {}
    changes = {}
    for row in data:
        sym = code(row)
        names[sym] = str(row["名称"])
        changes[sym] = number(row.get("涨跌幅"))
        rank[sym] = [number(row.get("成交额")), number(row.get("总市值", row.get("流通市值")))]
    b.update(members=names, member_stats=rank)
    if b.get("watch_only") and changes and all(v is not None for v in changes.values()):
        b.update(
            up=sum(x > 0 for x in changes.values()),
            down=sum(x < 0 for x in changes.values()),
            breadth_source="成分涨跌幅",
        )


def pools(ak, day, warnings):
    args = {"date": day.replace("-", "")}

    def locked():
        rows = frame(ak.stock_zt_pool_em(**args))
        return {code(x): number(x.get("连板数")) for x in rows}

    def broken():
        api = getattr(ak, "stock_zt_pool_zbgc_em", None) or getattr(ak, "stock_zt_pool_zha_em")
        return {code(x) for x in frame(api(**args))}

    return attempt(warnings, "涨停池", locked), attempt(warnings, "炸板池", broken)


def limits(b, locked, broken):
    symbols = set(b["members"])
    if not symbols:
        return
    if locked is not None:
        hits = symbols.intersection(locked)
        b["limit_count"] = len(hits)
        heights = [int(locked[k]) for k in hits if locked[k] is not None and locked[k] > 0]
        if heights:
            b["streak"] = max(heights)
        b["limit_symbols"] = sorted(hits)
    if broken is not None:
        failed = symbols.intersection(broken)
        if locked is not None:
            failed.difference_update(locked)
        b["broken_count"] = len(failed)
        if locked is not None and hits | failed:
            b["broken_pct"] = round(100 * len(failed) / len(hits | failed), 2)


def series(df, end):
    out = {}
    for r in frame(df):
        day = dt.date.fromisoformat(str(r.get("日期", r.get("date")))[:10]).isoformat()
        price = number(r.get("收盘", r.get("close")))
        if day <= end and price is not None and price > 0:
            out[day] = (price, number(r.get("成交额")))
    if not out:
        raise ValueError("无可用收盘数据")
    return out


def relative(b, quotes, index, end):
    # Require matched trading days. Do not silently compress a missing session.
    last = max(index)
    if not max(quotes) == last or (dt.date.fromisoformat(end) - dt.date.fromisoformat(last)).days > 7:
        raise ValueError("指数与板块末日错位或过期")
    b.update(history_asof=last, history_base="沪深300指数 000300")
    for n in (5, 20):
        days = sorted(index)[-n - 1 :]
        if len(days) == n + 1 and all(d in quotes for d in days):
            b["ex" + str(n)] = round(
                100 * (quotes[last][0] / quotes[days[0]][0] - index[last][0] / index[days[0]][0]), 3
            )
    prior = [quotes[d][1] for d in sorted(quotes)[:-1][-60:] if quotes[d][1] is not None]
    amount = quotes[last][1]
    if amount is not None and len(prior) >= 20:
        b["amount_percentile"] = round(100 * sum(a <= amount for a in prior) / len(prior), 1)
        b["amount_days"] = len(prior)
    if "ex5" not in b:
        raise ValueError("可比日不足")


def enrich(ak, boards, at, warnings):
    if not boards:
        return
    current = at.date().isoformat()
    # Before the close use the last completed session for both series.
    end = (at.date() - dt.timedelta(days=int(at.hour < 16))).isoformat()
    period = {
        "start_date": (at.date() - dt.timedelta(days=135)).strftime("%Y%m%d"),
        "end_date": end.replace("-", ""),
        "period": "daily",
    }

    def base():
        try:
            return series(api(ak, "index_zh_a_hist")(symbol="000300", **period), end)
        except Exception:
            return series(api(ak, "stock_zh_index_daily")(symbol="sh000300"), end)

    index = attempt(warnings, "沪深300日线", base)
    # Prior to opening, the spot snapshot refers to the last completed local session.
    preopen = at.weekday() >= 5 or (at.hour, at.minute) < (9, 30)
    day = max(index) if preopen and index else current
    if preopen and (not index or (at.date() - dt.date.fromisoformat(day)).days > 7):
        locked = broken = None
        warnings.append("盘前缺少最近交易日，跳过涨停和炸板统计")
        day = None
    else:
        locked, broken = pools(ak, day, warnings)
    for b in boards:
        attempt(warnings, b["name"] + "成分", lambda: members(ak, b))
        limits(b, locked, broken)
        if day and ("limit_count" in b or "broken_count" in b):
            b["pool_asof"] = day
        if index:

            def calc():
                df = ak.stock_board_concept_hist_em(symbol=b["board_id"], adjust="", **period)
                relative(b, series(df, end), index, end)

            attempt(warnings, b["name"] + "相对收益", calc)


def select(boards, threshold, maximum=4):
    return [b for b in boards if abs(b["pct"]) >= threshold][:maximum]


def market_caps(ak, symbols):
    wanted = set(symbols)
    caps = {}
    for row in frame(ak.stock_zh_a_spot_em()):
        try:
            sym = code(row)
        except (ValueError, KeyError):
            continue
        cap = number(row.get("总市值"))
        if sym in wanted and cap and cap > 0:
            caps[sym] = cap
    if not caps:
        raise ValueError("市值字段缺失")
    return caps


def watch(ak, rows):
    """Read named boards individually. Never claim full-market coverage here."""
    warnings = []
    boards = []
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 8:
        raise ValueError("重点板块限 1 至 8 个")
    for code, name in rows.items():
        if not re.fullmatch(r"BK[0-9]{4,6}", code) or not isinstance(name, str) or not name.strip():
            raise ValueError("板块代码或名称不合法")

        def read():
            rows = frame(ak.stock_board_concept_spot_em(symbol=code))
            val = next((number(r["value"]) for r in rows if r.get("item") == "涨跌幅"), None)
            if val is None:
                raise ValueError("缺少板块涨跌幅")
            return dict(
                name=name,
                board_id=code,
                market="CN",
                pct=val,
                members={},
                watch_only=True,
                src=AK_SOURCE,
                link="https://quote.eastmoney.com/bk/90." + code + ".html",
            )

        b = attempt(warnings, name + "单板块", read)
        if b:
            boards.append(b)
    return dict(boards=sorted(boards, key=lambda b: -abs(b["pct"])), warnings=warnings)
