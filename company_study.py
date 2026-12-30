"""Connect an issuer to the evidence and distinguish missing data from a bear case."""

import datetime as dt
import re
import statistics as stat

import contracts
from factors import peer_context
from price_sources import closing
from sources import stamp


def reaction(data, x, signal, at):
    """Close-to-close observation around first visibility. Never substitute a later opening."""
    q = x.get("quant") or {}
    if not signal or not q or q.get("provisional"):
        return None
    base = q["benchmark"]
    idx = data.get("provider_benchmarks", {}).get(q.get("provider"), {}).get(base) or (
        data["bars"].get(base) if not q.get("provider") else None
    )
    px = data["bars"].get(x["symbol"], {})
    if not idx or q["asof"] not in idx:
        return None
    path = []
    for day in sorted((d for d in idx if d <= q["asof"]), reverse=True):
        if day not in px or min(px[day], idx[day]) <= 0:
            return None
        end, source = closing(x["market"], dt.date.fromisoformat(day))
        if not end or source == "weekday_estimate" or end > at:
            return None
        path.append(day)
        if end < stamp(signal):
            last = path[0]
            return dict(
                start=day,
                end=last,
                closes=len(path) - 1,
                excess_pp=(
                    round(100 * (px[last] / px[day] - idx[last] / idx[day]), 2)
                    if len(path) > 1
                    else None
                ),
            )
    return None


def examine(x, direct, orders, response, at):
    q, f = x.get("quant") or {}, x.get("finance") or {}
    risks, gaps, positives = [], [], []
    if not direct:
        gaps.append("缺少公司点名证据")
    order = None
    if orders:
        order = dict(max(orders, key=lambda r: (r["date"], stamp(r["observed"]))))
        if order["stage"] in ("sale", "award") and order.get("amount") and order.get("prior_sales"):
            order["scale_pct"] = round(100 * order["amount"] / order["prior_sales"], 2)
        if order["stage"] == "sale":
            positives.append("有销售合同记录，待核履约及归属")
        elif order["stage"] == "cancelled":
            risks.append("存在取消或终止记录")
        elif order["stage"] == "purchase":
            risks.append("采购属于支出端")
        else:
            gaps.append("核验合同效力与履约")
    else:
        gaps.append("缺少结构化合同证据")
    if not f:
        gaps.append("缺财报")
    else:
        if f.get("profit") is not None and f["profit"] < 0:
            risks.append("报告期亏损")
        if f.get("yoy") is not None and f["yoy"] < 0:
            risks.append("营收同比下降")
        if (f.get("ocf_ratio") or 0) < 0:
            risks.append("经营现金流为负")
        elif f.get("ocf_ratio") is None:
            gaps.append("经营现金流待核")
        if (f.get("yoy") or 0) > 0 and (f.get("profit") or 0) > 0 and (f.get("ocf_ratio") or 0) > 0:
            positives.append("收入增长、净利润与经营现金流为正")
        if f.get("period_end") and (at.date() - dt.date.fromisoformat(f["period_end"])).days > 450:
            gaps.append("报表较旧")
    vals = f.get("valuation") or {}
    pct = {
        k: v["percentile"]
        for k, v in vals.items()
        if k in ("pe", "pb")
        and v.get("date") == q.get("asof")
        and v.get("date")
        and v.get("n", 0) >= 60
        and 0 <= v.get("percentile", -1) <= 100
        and v.get("value", 0) > 0
    }
    if not pct:
        gaps.append("缺同日估值分位")
    if any(v >= 80 for v in pct.values()):
        risks.append("估值处于近一年高分位")
    if not q or q.get("provisional") or "ex5" not in q:
        gaps.append("缺可靠五日行情")
    elif q["ex5"] >= 5:
        risks.append("近五日已明显跑赢基准")
    if not response or not response["closes"]:
        gaps.append("首见后尚无可比收盘")
    if any(re.search("终止|撤销|取消|否认|未中标|未签署", e["title"]) for e in direct):
        risks.append("标题含否定或撤销表述，核查主体")
    state = "先核风险" if risks else "待补证据"
    if not risks and order and order["stage"] == "sale" and direct:
        state = "优先核查履约"
        if not gaps and len(positives) >= 2 and response["excess_pp"] < 2:
            state = "多项支持，复核定价"
    return dict(
        state=state,
        named=[e["id"] for e in direct],
        positives=positives,
        risks=risks,
        gaps=gaps,
        order_count=len(orders),
        latest_order=order,
        valuation=pct,
        reaction=response,
    )


def annotate(card, data, at, book, requested=False):
    from research import entities
    from tracking import tracking_rows

    rows = tracking_rows(card)
    orders = {}
    for row in contracts.current(data.get("orders", []), at):
        orders.setdefault(row["code"], []).append(row)
    if not requested:
        peer_context(rows)
    for x in rows:
        sym = x["symbol"]
        aliases = book.get(sym, [x["name"]])
        direct = [
            e
            for e in card["evidence"]
            if e.get("contract_code") == sym
            or entities(e["title"] + " " + e.get("summary", ""), {sym: aliases})
        ]
        signal = min(
            (e["signal_at"] for e in direct or ([] if requested else card["evidence"])), default=None
        )
        response = reaction(data, x, signal, at)
        x["study"] = examine(x, direct, orders.get(sym, []), response, at)
        x["study"]["signal_at"] = signal
        if orders.get(sym) and direct:
            latest = x["study"]["latest_order"]
            matching = [
                e["id"]
                for e in direct
                if e.get("contract_code") == sym and e.get("contract_ref") == latest["contract"]
            ]
            x["study"]["order_refs"] = matching
            if not matching:
                x["study"]["gaps"].append("合同与当前事件关联待核")
                if not x["study"]["risks"]:
                    x["study"]["state"] = "待补证据"
    panel = {}
    for m in ("CN", "HK", "US"):
        group = [x for x in rows if x["market"] == m]
        if not group:
            continue
        qs = [x["quant"] for x in group if x.get("quant") and not x["quant"].get("provisional")]
        panel[m] = dict(
            total=len(group),
            covered=len(qs),
            advancing=sum(q["pct"] > 0 for q in qs),
            median_pct=round(stat.median(q["pct"] for q in qs), 2) if qs else None,
        )
    card["breadth"] = panel
