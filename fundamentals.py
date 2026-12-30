"""Point-in-time company summaries. Published dates and first observation are distinct."""

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor
from sources import market, stamp, now, yahoo, poll
from market_data import number

SOURCE = "AKShare / 东方财富财务指标"


def period_date(x):
    return dt.date.fromisoformat(str(x)[:10])


def valid_code(s):
    return bool(
        isinstance(s, str)
        and re.fullmatch(r"(?:\d{6}|\d{4,5}\.HK|[A-Z][A-Z0-9.-]{0,10})", s)
        and yahoo(s)
    )


HK_SOURCE = "Yahoo Finance / 港股年报原币"
US_SOURCE = "Yahoo Finance / 美股年报原币"
CN_SOURCE = "Yahoo Finance / A股年报原币"
CCY = {"CNY": "人民币", "USD": "美元", "HKD": "港元", "EUR": "欧元", "GBP": "英镑"}


def reconcile_reporting_currency(row):
    """A ticker's current currency can differ from a historical filing's unit."""
    if row.get("src") != HK_SOURCE:
        return row
    from sources import ROOT
    from llm import strict_json
    path = ROOT / "filing_checks.json"
    checks = strict_json(path.read_text(encoding="utf-8"))
    ref = checks.get(row["code"],{}).get(row.get("period_end"))
    if not ref or row.get("observed","")[:10] <= ref["published"]:
        return row
    if (row.get("revenue") != ref["revenue"]
            or (row.get("profit") is not None and row["profit"] != ref["profit"])):
        raise ValueError("ambiguous_currency")
    return dict(row,currency_code=ref["currency"],currency=CCY[ref["currency"]],
                currency_evidence=ref["link"])


def hk_statement(symbol, statements, currency, observed):
    # Never attach the reporting currency to the converted F10 indicator table.
    if currency not in CCY or market(symbol) != "HK" or not valid_code(symbol):
        raise ValueError("ambiguous_currency")
    periods = sorted((period_date(d), fields) for d, fields in statements.items()
                     if period_date(d) < stamp(observed).date())
    if not periods:
        raise ValueError("no_eligible_statement")
    end, current = periods[-1]
    sales = number(current.get("TotalRevenue"))
    profit = number(current.get("NetIncome"))
    if not sales or sales <= 0:
        # In particular, an interest income field is not total bank revenue.
        raise ValueError("missing_total_revenue")
    result = dict(code=symbol, period=end.isoformat()+" 年报", period_end=end.isoformat(),
                  date=None, observed=observed, currency=CCY[currency], currency_code=currency,
                  revenue=round(sales/1e8, 6), src=HK_SOURCE,
                  link="https://finance.yahoo.com/quote/"+yahoo(symbol)+"/financials/")
    if profit is not None:
        result.update(profit=round(profit/1e8, 6), margin_pct=round(profit/sales*100, 2))
    if len(periods)>1 and 350 <= (end-periods[-2][0]).days <= 380:
        prev = number(periods[-2][1].get("TotalRevenue"))
        if prev and prev > 0:
            result["yoy"] = round((sales/prev-1)*100, 2)
    return reconcile_reporting_currency(result)


def us_statement(symbol, observed):
    """Banks and REITs often leave OPERATE_INCOME empty in the F10 table; use the filed statement."""
    return yf_statement(symbol, observed, "US")


def yf_statement(symbol, observed, venue):
    import yfinance as yf

    if market(symbol) != venue or venue not in ("US", "CN") or not valid_code(symbol):
        raise ValueError("invalid_symbol")
    if not yahoo(symbol):
        raise ValueError("invalid_symbol")
    ticker = yf.Ticker(yahoo(symbol))
    statements = ticker.get_income_stmt(as_dict=True)
    currency = ticker.get_info().get("financialCurrency")
    if currency not in CCY:
        raise ValueError("ambiguous_currency")
    # A-share reports are in CNY; anything else means the ticker is not the local listing.
    if venue == "CN" and currency != "CNY":
        raise ValueError("ambiguous_currency")
    periods = sorted(
        (period_date(d), f)
        for d, f in statements.items()
        if period_date(d) < stamp(observed).date()
    )
    if not periods:
        raise ValueError("no_eligible_statement")
    end, current = periods[-1]
    sales = number(current.get("TotalRevenue")) or number(current.get("Revenues"))
    if not sales or sales <= 0:
        raise ValueError("missing_total_revenue")
    profit = number(current.get("NetIncome"))
    result = dict(
        code=symbol,
        period=end.isoformat() + " 年报",
        period_end=end.isoformat(),
        date=None,
        observed=observed,
        currency=CCY[currency],
        currency_code=currency,
        revenue=round(sales / 1e8, 6),
        src=US_SOURCE if venue == "US" else CN_SOURCE,
        link="https://finance.yahoo.com/quote/" + yahoo(symbol) + "/financials/",
    )
    if profit is not None:
        result.update(profit=round(profit / 1e8, 6), margin_pct=round(profit / sales * 100, 2))
    if len(periods) > 1 and 350 <= (end - periods[-2][0]).days <= 380:
        prev = number(periods[-2][1].get("TotalRevenue")) or number(periods[-2][1].get("Revenues"))
        if prev and prev > 0:
            result["yoy"] = round((sales / prev - 1) * 100, 2)
    return result


def normalize(symbol, items, observed):
    venue = market(symbol)
    if not valid_code(symbol):
        raise ValueError("invalid_symbol")
    fields = {
        "CN": ("TOTALOPERATEREVE", "PARENTNETPROFIT", "TOTALOPERATEREVETZ"),
        "HK": ("OPERATE_INCOME", "HOLDER_PROFIT", "OPERATE_INCOME_YOY"),
        "US": ("OPERATE_INCOME", "PARENT_HOLDER_NETPROFIT", "OPERATE_INCOME_YOY"),
    }[venue]
    seen = stamp(observed).date()
    code = symbol[:-3].zfill(5) if venue == "HK" else symbol
    prefix = "SH" if yahoo(symbol).endswith(".SS") else "SZ"
    url = {
        "CN": "https://emweb.securities.eastmoney.com/pc_hsf10/pages/index.html?type=web&code="
        + prefix
        + code
        + "#/cwfx",
        "HK": "https://quote.eastmoney.com/hk/" + code + ".html",
        "US": "https://so.eastmoney.com/web/s?keyword=" + code,
    }[venue]
    for x in sorted(items, key=lambda x: str(x.get("REPORT_DATE")), reverse=True):
        if str(x.get("SECURITY_CODE")) != code:
            continue
        end = period_date(x["REPORT_DATE"])
        if end >= seen:
            continue
        notice = None
        if str(x.get("NOTICE_DATE")) not in ("None", "nan", "NaT", ""):
            notice = period_date(x["NOTICE_DATE"])
            if notice >= seen or notice < end:
                continue
        currency = "人民币" if venue == "CN" else x.get("CURRENCY")
        if venue == "HK":
            # Legacy rows only qualify if the amount currency is independently supplied.
            currency = CCY.get(x.get("AMOUNT_CURRENCY"))
            if not currency:
                continue
        if not isinstance(currency, str) or not currency:
            continue
        revenue, profit, yoy = [number(x.get(k)) for k in fields]
        if revenue is None or revenue <= 0:
            continue
        period = x.get("REPORT_DATE_NAME") if venue == "CN" else end.isoformat() + " 年报"
        row = dict(
            code=symbol,
            period=str(period or end.isoformat()),
            period_end=end.isoformat(),
            date=notice.isoformat() if notice else None,
            observed=observed,
            currency=currency,
            revenue=round(revenue / 1e8, 6),
            src=SOURCE,
            link=url,
        )
        if venue == "HK":
            row["currency_code"] = x["AMOUNT_CURRENCY"]
        if profit is not None:
            row.update(profit=round(profit / 1e8, 6), margin_pct=round(profit / revenue * 100, 2))
        if yoy is not None:
            row["yoy"] = round(yoy, 2)
        if number(x.get("OCF_SALES")) is not None:
            row["ocf_ratio"] = round(number(x["OCF_SALES"]), 2)
        return row
    raise ValueError("no_eligible_statement")


def statement(ak, symbol):
    if not valid_code(symbol):
        raise ValueError("invalid_symbol")
    venue = market(symbol)
    if venue == "CN":
        try:
            frame = ak.stock_financial_analysis_indicator_em(
                symbol=yahoo(symbol).replace(".SS", ".SH"), indicator="按报告期"
            )
        except Exception:
            return yf_statement(symbol, now(), "CN")
        try:
            return normalize(symbol, frame.to_dict("records"), now())
        except ValueError as exc:
            # Only the "no eligible statement" case falls back; a bad row must not be replaced.
            if str(exc) != "no_eligible_statement":
                raise
            return yf_statement(symbol, now(), "CN")
    elif venue == "HK":
        import yfinance as yf

        ticker = yf.Ticker(yahoo(symbol))
        statements = ticker.get_income_stmt(as_dict=True)
        info = ticker.get_info()
        if info.get("symbol", "").upper() != yahoo(symbol):
            raise ValueError("symbol_mismatch")
        return hk_statement(symbol, statements, info.get("financialCurrency"), now())
    else:
        try:
            frame = ak.stock_financial_us_analysis_indicator_em(symbol=symbol, indicator="年报")
        except (KeyError, TypeError, ValueError):
            return us_statement(symbol, now())
        try:
            return normalize(symbol, frame.to_dict("records"), now())
        except ValueError as exc:
            # Only a missing revenue line falls back; a stale or mismatched row must not be replaced.
            if str(exc) != "no_eligible_statement":
                raise
            return us_statement(symbol, now())


def percentile(items, cutoff):
    points = {}
    for row in items:
        d = period_date(row["date"])
        if cutoff - dt.timedelta(days=365) <= d <= cutoff:
            points[d] = number(row.get("value"))
    if not points or max(points) != cutoff:
        raise ValueError("stale_valuation")
    latest = points[cutoff]
    if latest is None or latest <= 0:
        raise ValueError("non_positive")
    values = [v for v in points.values() if v is not None and v > 0]
    if len(values) < 60:
        raise ValueError("short_history")
    rank = (sum(x < latest for x in values) + 0.5 * sum(x == latest for x in values)) / len(values)
    return dict(
        value=round(latest, 3), percentile=round(100 * rank, 1), n=len(values), date=cutoff.isoformat()
    )


def batch(kind, symbols):
    import akshare as ak
    from price_sources import expected

    def read(s):
        try:
            if not valid_code(s):
                raise ValueError()
            if kind == "financials":
                return statement(ak, s)
            if kind not in ("pe", "pb"):
                raise ValueError()
            base = market(s)
            fn = getattr(ak, "stock_" + dict(CN="zh", US="us", HK="hk")[base] + "_valuation_baidu")
            cutoff, calendar = expected(base, stamp(now()))
            if calendar == "weekday_estimate":
                raise ValueError("calendar")
            frame = fn(
                symbol=s[:-3].zfill(5) if base == "HK" else s,
                indicator="市盈率(TTM)" if kind == "pe" else "市净率",
                period="近一年",
            )
            from price_sources import sessions_between

            days = sessions_between(
                base, (period_date(cutoff) - dt.timedelta(days=365)).isoformat(), cutoff
            )
            return percentile(
                [r for r in frame.to_dict("records") if str(r["date"])[:10] in days], period_date(cutoff)
            )
        except Exception as exc:
            code = (
                str(exc)
                if type(exc) == ValueError
                and str(exc)
                in (
                    "non_positive",
                    "short_history",
                    "stale_valuation",
                    "no_eligible_statement", "missing_total_revenue", "symbol_mismatch", "ambiguous_currency",
                    "invalid_symbol",
                )
                else type(exc).__name__
            )
            return {"error": code}

    with ThreadPoolExecutor(max_workers=3) as pool:
        return dict(zip(symbols, pool.map(read, symbols)))


def choose(cards, books, limit):
    if type(limit) != int or not 3 <= limit <= 60:
        raise ValueError("财务样本上限应为 3 至 60")
    from itertools import zip_longest
    # Round robin by displayed card and market. Exhaust core before extensions.
    selected = []
    def add(seqs):
        for row in zip_longest(*seqs):
            for code in row:
                if valid_code(code) and code not in selected and len(selected) < limit:
                    selected.append(code)
    def markets(seq):
        groups = [[x for x in seq if market(x) == m] for m in ("CN", "HK", "US")]
        return [x for row in zip_longest(*groups) for x in row if x]
    add([markets([x["symbol"] for x in c.get("universe", []) if x.get("reason") in ("资料点名","线索点名")])
         for c in cards])
    add([markets([x["symbol"] for x in c.get("universe", []) if x.get("layer") == "core"])
         for c in cards])
    add([markets(c["tracked"]) for c in cards])
    add([markets([s for book in books.values() for s in book])])
    return selected


def collect(data, cfg, syms, logdir, valuation=False):
    rows = {}
    errors = data["errors"]
    for kind in ["financials", "pe", "pb"] if valuation else ["financials"]:
        for i in range(0, len(syms), 6):
            group = syms[i : i + 6]
            try:
                out = poll("company", payload=dict(kind=kind, symbols=group), timeout=65, logdir=logdir)
            except Exception as exc:
                errors.append(kind + " 批次未返回 " + type(exc).__name__)
                continue
            for name in group:
                r = out.get(name, {"error": "missing"})
                if "error" in r:
                    errors.append(f"{name} {kind} {r['error']}")
                    continue
                if kind == "financials":
                    r["allow_remote"] = r.get("src") in cfg.get("remote_metrics", [])
                    rows[name] = r
                elif name in rows:
                    rows[name].setdefault("valuation", {})[kind] = r
    data["finance"].extend(rows.values())
    data["stats"]["三地财务"] = len(rows)
    data["fundamental_symbols"] = syms
    data["at"] = now()


def analysis(f):
    pieces = []
    if f.get("yoy") is not None:
        pieces.append(
            "营收同比"
            + ("增长" if f["yoy"] > 0 else "下降" if f["yoy"] < 0 else "持平")
            + f" {abs(f['yoy']):.2f}%"
        )
    if f.get("profit") is not None:
        pieces.append(
            "本期亏损，核查现金消耗与融资需求" if f["profit"] < 0 else "检查利润向经营现金流的转化"
        )
    if f.get("margin_pct") is not None:
        pieces.append(f"归母净利润占营收 {f['margin_pct']:.2f}%")
    if f.get("date") is None:
        pieces.append("缺公告日期，仅记本次采集可见")
    for k, label in (("pe", "PE(TTM)"), ("pb", "PB")):
        v = f.get("valuation", {}).get(k)
        if v:
            pieces.append(
                f"{label} {v['value']}，近一年正值分位 {v['percentile']}%（{v['n']} 日，百度股市通，截至 {v['date']}）"
            )
    return "。".join(pieces)
