"""Local long-only scenario. A holding with several themes counts once toward each cap."""

import math
from sources import stamp, market, catalogue
from fundamentals import valid_code


def positive(x):
    if type(x) not in (int, float) or not math.isfinite(x) or x <= 0:
        raise ValueError("持仓金额或比例无效")
    return x


def analyze(book, research, themes, cfg):
    cutoff = stamp(research["at"])
    snapshot = stamp(book["asof"])
    if snapshot > cutoff:
        raise ValueError("持仓快照晚于分析时点")
    stale = (cutoff - snapshot).total_seconds() > 86400
    nav = positive(book["nav_cny"])
    cap = positive(book["max_stock_pct"])
    theme_cap = positive(book["max_theme_pct"])
    if max(cap, theme_cap) > 100:
        raise ValueError("百分数上限不得大于 100")
    mapping = {}
    for t, ids in catalogue(themes).items():
        for code in ids:
            mapping.setdefault(code, set()).add(t)
    for b in cfg.get("international_baskets", []):
        for s in b["members"]:
            mapping.setdefault(s, set()).add(b["topic"])
    for c in research["cards"]:
        for x in c["universe"]:
            mapping.setdefault(x["symbol"], set()).add(c["topic"])
    by_theme = {}
    by_market = {}
    rows = {}
    gross = 0
    for x in book["positions"]:
        s = x["symbol"]
        if not valid_code(s) or s in rows:
            raise ValueError("持仓代码无效或重复")
        m = market(s)
        qty = x["shares"]
        if type(qty) != int or qty <= 0:
            raise ValueError("只支持正整数持股")
        fx = 1 if m == "CN" else positive(book["fx_to_cny"]["HKD" if m == "HK" else "USD"])
        value = positive(qty * positive(x["price"]) * fx)
        gross += value
        weight = value / nav * 100
        by_market[m] = by_market.get(m, 0) + weight
        lot = x.get("lot")
        if lot is not None and (type(lot) != int or lot < 1):
            raise ValueError("每手股数应为正整数")
        extra = x.get("themes", [])
        if not isinstance(extra, list) or any(t not in themes for t in extra):
            raise ValueError("持仓题材不在目录")
        tags = sorted(mapping.get(s, set()).union(extra))
        for t in tags:
            by_theme[t] = by_theme.get(t, 0) + weight
        rows[s] = dict(symbol=s, market=m, weight=weight, shares=qty, topics=tags, lot=lot or 1)
    if gross > nav + 0.01:
        raise ValueError("持仓市值超过净值，请复核人民币汇率与净值")
    for s, row in rows.items():
        weight = row["weight"]
        relevant = [c for c in research["cards"] if c["topic"] in row["topics"]]
        active = [c["topic"] for c in relevant]
        alerts = [
            c["topic"]
            for c in relevant
            if c.get("risk_by_market", {}).get(row["market"], {}).get("stage")
            in ("连续涨停预警", "高热", "下行异动")
        ]
        factor = min([1, cap / weight] + [theme_cap / by_theme[t] for t in row["topics"]])
        shares = math.floor(row["shares"] * factor + 1e-9)
        shares = shares // row["lot"] * row["lot"]
        msg = (
            "超限，按等比例缩减情景复核"
            if factor < 1
            else (
                "有异动，暂停增加风险并核查"
                if alerts
                else "未超限，继续观察" if row["topics"] else "题材未映射，先核查敞口"
            )
        )
        if stale:
            msg = "超过 24 小时，请更新持仓与汇率"
        row.update(
            weight=round(weight, 4),
            active=active,
            alerts=alerts,
            scenario_shares=None if stale else shares,
            action=msg,
        )
    return dict(
        asof=book["asof"],
        stale=stale,
        positions=list(rows.values()),
        markets={k: round(v, 4) for k, v in by_market.items()},
        topics={k: round(v, 4) for k, v in sorted(by_theme.items(), key=lambda x: -x[1])},
        stock_cap=cap,
        theme_cap=theme_cap,
    )


def lines(summary):
    yield "section", "持仓与风险情景", "截至 " + summary["asof"] + " · 仅本地计算，重叠题材分别计入"
    yield "p", "市值占净值", "，".join(
        f"{m} {v:.2f}%" for m, v in summary["markets"].items()
    ) or "无持仓"
    yield "p", "题材敞口", "，".join(
        f"{t} {v:.2f}%" + ("（超限）" if v > summary["theme_cap"] else "")
        for t, v in summary["topics"].items()
    ) or "无已映射题材"
    for row in summary["positions"]:
        scenario = row["scenario_shares"]
        detail = f"{row['weight']:.2f}%，" + row["action"]
        if scenario is not None:
            detail += f"。影子持股 {scenario} 股（现有 {row['shares']} 股，每手 {row['lot']} 股）"
        if row["active"]:
            detail += "。关联线索 " + "、".join(row["active"])
        if row["alerts"]:
            detail += "。重点风险 " + "、".join(row["alerts"])
        yield "short", row["symbol"], detail
    yield "p", "情景假设", "按用户上限等比例缩减，只处理已有持仓。不模拟成交、费用、交易单位或新增买入。"
