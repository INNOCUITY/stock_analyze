"""Offline HTML and Markdown from the same structured evidence."""

import html, re
from urllib.parse import quote
from sources import valid_link
from tracking import tracking_rows


def plain(x):
    return re.sub(r"[\r\n<>\[\]*`|]", " ", str(x)).strip()


def link(name, url):
    return (
        "[" + plain(name) + "](" + quote(url, safe=":/&?=;#%+_-.") + ")"
        if valid_link(url)
        else plain(name)
    )


def pct(x):
    return ("%+.2f%%" % x) if x is not None else "无读数"


def study_lines(c):
    from contracts import STAGES
    rows = [x for x in tracking_rows(c) if x.get("study")]
    if not rows:
        return
    yield ("p", "公司证据覆盖",
           f'{len(rows)} 家跟踪 · 有点名 {sum(bool(x["study"]["named"]) for x in rows)}'
           f' · 有合同 {sum(bool(x["study"]["order_count"]) for x in rows)}'
           f' · 有财报 {sum(bool(x.get("finance")) for x in rows)}'
           f' · 有估值 {sum(bool(x["study"]["valuation"]) for x in rows)}')
    for m, b in c.get("breadth", {}).items():
        if b["covered"]:
            yield ("short", m+" 样本广度",
                   f'同日可比 {b["covered"]}/{b["total"]} 家，收涨 {b["advancing"]} 家，中位涨跌 {pct(b["median_pct"])}')
    def order(x):
        s=x["study"]
        return (not bool(s["named"]), not bool(s["order_count"]), not bool(x.get("finance")),
                not bool(x.get("quant")),x["symbol"])
    for x in sorted(rows,key=order)[:6]:
        s=x["study"]
        info=[s["state"], "消息点名" if s["named"] else "仅题材关联"]
        if s["latest_order"]:
            o=s["latest_order"]
            info.append(link(o["date"]+" "+STAGES[o["stage"]]+" · "+o["contract"],o["link"]))
            if o.get("relation"):
                info.append(plain(o["relation"]))
            if o.get("amount"):
                info.append(f'{o["amount"]/1e8:.4g} 亿 {o["currency"]}')
            if o.get("scale_pct") is not None:
                info.append(f'合同额占上年收入 {o["scale_pct"]}%（未折算履约期或归属份额）')
        info.extend(f'{k.upper()} 分位 {v}%' for k,v in s["valuation"].items())
        if s["reaction"] and s["reaction"]["closes"]:
            r=s["reaction"]
            info.append(f'首见前收至 {r["end"]}，{r["closes"]} 个收盘超额 {r["excess_pp"]:+.2f} 个百分点')
        info.extend(s["positives"]+s["risks"])
        if s["gaps"]:
            info.append("待核 · "+"、".join(s["gaps"]))
        yield ("long",x["name"]+" "+x["symbol"], "。".join(info))


def technical_text(x):
    q=x["quant"]
    parts=[]
    if q.get("r2") is not None:
        parts.append(f'R² {q["r2"]:.2f}')
    if "residual5_pct" in q:
        parts.append(f'过去 5 日累计残差 {pct(q["residual5_pct"])}')
    if all("gap"+str(h)+"_pct" in q for h in (5,20,60)):
        parts.append("相对 5/20/60 日均线 "+" / ".join(pct(q["gap"+str(h)+"_pct"]) for h in (5,20,60)))
    if "rsi14" in q:
        parts.append(f'RSI14 {q["rsi14"]:.1f}')
    if "vol20_pct" in q:
        parts.append(f'20 日年化波动 {q["vol20_pct"]}%、最大回撤 {pct(q["drawdown20_pct"])}')
    if q.get("breakout20"):
        parts.append("收盘突破前 20 日高点")
    if x.get("peers"):
        p=x["peers"]
        parts.append(f'同市场题材内 5 日超额排名 {p["rank"]}/{p["n"]+1}，相对其他样本 {p["relative5_pp"]:+.2f} 个百分点')
    return "，".join(parts)


def lines(d):
    at = d["at"][:16].replace("T", " ")
    cards = d["cards"][: d["max_cards"]]
    out = []
    top = "资料回放" if d["kind"] == "replay" else "采集快照"
    out.append(("head", "三地投研简报", at + " 北京时间  ·  " + top))
    if d.get("note"):
        out.append(("p", "口径", d["note"]))
    out.append(
        (
            "stats",
            str(d["n_events"]) + " 条去重线索",
            str(len(d["cards"]))
            + " 个主题  ·  "
            + str(len(d["unmapped"]))
            + " 条待分类  ·  展示 "
            + str(len(cards))
            + " 张卡",
        )
    )
    audit=d.get("story_audit")
    if audit:
        out.append(("p","事件演变", f'72 小时内 {audit["stories"]} 个事件，'
                    f'合并 {audit["reprints"]} 条转载，保留 {audit.get("update",0)} 条跟进，'
                    f'{audit.get("increment",0)} 条有新数字或状态。以上为文本规则初判。'))
        relevant = {x["symbol"]:x for card in d["cards"] for x in tracking_rows(card)}
        out.append(("p","研究覆盖",f'{len(relevant)} 家去重公司 · 有日线 {sum(bool(x.get("quant")) for x in relevant.values())}'
                    f' · 有财报 {sum(bool(x.get("finance")) for x in relevant.values())}'
                    f' · 有合同 {sum(bool(x.get("study",{}).get("order_count")) for x in relevant.values())}'))
    if d.get("orders_status"):
        out.append(("p","合同来源",{"off":"本批未采集","failed":"请求失败，订单覆盖未知",
                   "empty":"接口返回空表，不能据此认定无订单","ok":"已获取重大合同列表，仍需核验公告",
                   "import":"采用本地授权导入"}[d["orders_status"]]))
    if d.get("collection"):
        cur=d["collection"]
        out.append(("p",cur["phase"]+"采集"," · ".join(f"{k} {v[5:16]}" for k,v in cur["asof"].items())))
    if d.get("errors"):
        out.append(
            (
                "alert",
                "采集不完整或处理异常",
                " / ".join(d["errors"]) + "。缺数期间无法判断市场是否平静。",
            )
        )
    for market_id, panel in d.get("panels", {}).items():
        label = {"CN": "A 股", "HK": "港股", "US": "美股"}[market_id]
        quote = panel.get("quote")
        status = []
        if quote:
            status.append(
                f"{panel['benchmark']} {pct(quote['pct'])} · 截至 {quote['asof']} · {quote.get('provider','')}"
            )
        elif panel.get("target"):
            status.append("基准未通过时效检查，应到 " + panel["target"]["date"])
        if panel["requested"]:
            status.append(f"个股读数 {panel['covered']}/{panel['requested']}")
        if panel["news_count"]:
            status.append(f"地区来源 {panel['news_count']} 条")
        out.append(("section", label + "观察", "  ·  ".join(status) or "暂无有效样本"))
        for item in panel["baskets"]:
            out.append(
                (
                    "p",
                    item["name"] + "等权",
                    f"{item['count']}/{item['total']} 家，日涨跌 "
                    + pct(item["pct"])
                    + "，5 日超额 "
                    + pct(item["ex5"])
                    + (f"（{item['provisional']} 家复权未确认）" if item.get("provisional") else ""),
                )
            )
        for e in panel["news"]:
            out.append(
                (
                    "p",
                    e["source"],
                    link(e["title"], e["link"]) + " · " + (e["published"] or e["seen"])[:16],
                )
            )
    if "portfolio" in d:
        import portfolio

        out.extend(portfolio.lines(d["portfolio"]))
    for b in d.get("watch_boards", []):
        status = b["stage"] + (
            "，追高评分 " + str(b["score"]) if b.get("score") is not None else "，无完整评分"
        )
        if b.get("requested"):
            status += (
                f"，当前成分样本 {b['covered']}/{b['requested']} 家，复权未确认 {b['provisional']} 家"
            )
        if b.get("ex5") is not None:
            status += f"，5 日超额 {b['ex5']} 个百分点，截至 {b['date']}"
        if b.get("near") is not None:
            status += f"，估计接近涨停 {b['near']} 家"
        out.append(
            ("section", "跟踪 · " + b["name"], b["src"] + " " + pct(b.get("pct")) + "，" + status)
        )
    if "company_panel" in d and d["company_panel"]:
        from fundamentals import analysis

        out.append(("section", "公司财务核对", f"可用 {len(d['company_panel'])} 家，金额按报表币种"))
        for f in d["company_panel"]:
            detail = f["period"] + f"，营收 {f['revenue']:.2f} 亿" + f["currency"]
            if "profit" in f:
                detail += f"，净利润 {f['profit']:.2f} 亿"
            out.append(
                ("long", f["code"], detail + "。" + analysis(f) + "。" + link(f["src"], f["link"]))
            )
    if d.get("requested"):
        out.append(("section","指定公司","补充研究，不参与自动选题命中率。"))
        for x in d["requested"]:
            out.extend(study_lines(dict(universe=[x],tracked=[x["symbol"]])))
            q=x.get("quant")
            if q:
                text=q["asof"]+" 对 "+q["benchmark"]+" · 5 日超额 "+pct(q.get("ex5"))
                if "beta" in q:
                    text+=f' · β {q["beta"]} · 日 α {q["alpha_bp"]} bp'
                if q.get("provisional"):
                    text+=" · 复权未确认"
                out.append(("short",x["symbol"],text+" · "+technical_text(x)))
    if not cards:
        out.append(("p", "本轮没有匹配", "检查来源状态及候选池。没有匹配不能解释为市场无机会。"))
    if "triage" in d:
        r = d["triage"]
        out.append(
            (
                "p",
                "DeepSeek 与 Kimi 独立分诊" if r.get("dual") else "DeepSeek 分诊",
                f"可送审 {r['eligible']} 条，已返回 {r['resolved']} 条，其中缓存 {r['cached']} 条，权限拦截 {r['blocked']} 条，无效或缺失 {r.get('rejected',0)} 条，主动弃权 {r.get('abstained',0)} 条。",
            )
        )
        if r.get("dual"):
            totals=r["outcomes"]
            out.append(("p","双模型共同题材",f"原目录 {totals.get('original',0)} 条，扩展行业独有 {totals.get('expanded',0)} 条，单方命中或归类不同 {sum(totals.get(k,0) for k in ('deepseek_only','kimi_only','conflict'))} 条。原规则独立保留。"))
    for i, c in enumerate(cards, 1):
        topic = c["topic"]
        names = c["universe"]
        out.append(
            (
                "card",
                str(i).zfill(2) + "   " + topic,
                c["basis"]
                + "  /  "
                + ((c.get("score_market") or "") + " " + c["stage"]).strip()
                + (
                    "  ·  追高风险 " + str(c["score"]) + "/100"
                    if c["score"] is not None
                    else "  ·  追高风险未量化"
                ),
            )
        )
        if c.get("reserved"):
            out.append(("p","事件先行","为近期有消息、尚未触发板块异动的题材预留。缺行情时不能认定尚未上涨。"))
        if c["score"] is None:
            b = c["boards"][0] if c["boards"] else {}
            missing = [
                label
                for field, label in (
                    ("pct", "当日涨跌"),
                    ("up", "上涨家数"),
                    ("down", "下跌家数"),
                    ("ex5", "5 日超额"),
                )
                if b.get(field) is None
            ]
            reason = "缺少" + "、".join(missing) if missing else "下行或有效广度不足"
            if c.get("heat") is not None:
                reason += f"。盘中热度 {c['heat']}/100，仅参考涨幅与广度"
            out.append(("p", "评分条件", reason))
        market_risks = c.get("risk_by_market", {})
        if len(market_risks) > 1:
            rows = []
            for m, metric in market_risks.items():
                value = metric["score"]
                rows.append(
                    m
                    + " "
                    + metric["stage"]
                    + (" " + str(value) + "/100" if value is not None else "（未量化）")
                )
            out.append(("p", "各市场观察", " · ".join(rows)))
        cross = c.get("cross_market") or {}
        if cross:
            detail = " · ".join(
                f"{m} {pct(v.get('pct'))}" + (f"（{str(v.get('asof'))[:10]}）" if v.get("asof") else "")
                for m, v in cross.items()
            )
            if c.get("lead") == "US":
                detail += " · 盘前传导观察，美股前收强于 A 股参考值，尚待开盘验证"
            out.append(("p", "跨市场", detail))
        if c.get("score_parts", {}):
            sp = c["score_parts"]
            out.append(
                (
                    "p",
                    "评分构成",
                    f"涨幅 {sp['move']} + 超额 {sp['excess']} + 广度 {sp['breadth']}（启发式，未校准"
                    + ("，已达单项上限" if sp.get("capped") else "")
                    + "）",
                )
            )
        for item in c["evidence"] + c["boards"]:
            route = item.get("_route")
            if route:
                out.append(
                    (
                        "p",
                        "模型题材假设",
                        plain(item.get("title") or item.get("name"))
                        + " · "
                        + route["impact"]
                        + " · "
                        + route["novelty"]
                        + " · "
                        + plain(route["path"]),
                    )
                )
                break
        for b in c["boards"][:3]:
            desc = b.get("annotation") or (
                b["name"]
                + " "
                + pct(b.get("pct"))
                + "，上涨 "
                + str(b.get("up", "?"))
                + " 家，下跌 "
                + str(b.get("down", "?"))
                + " 家"
            )
            for k, label, unit in [
                ("limit_count", "涨停", "家"),
                ("streak", "最高连板", "板"),
                ("broken_count", "炸板", "家"),
                ("broken_pct", "炸板率", "%"),
                ("ex5", "5 日超额", " 个百分点"),
                ("ex20", "20 日超额", " 个百分点"),
                ("amount_percentile", "成交额分位", "%"),
            ]:
                if b.get(k) is not None:
                    desc += "，" + label + " " + str(b[k]) + unit
            if b.get("sample_count"):
                desc += f"（{b['sample_count']} 只自选股，日线截至 {b['sample_asof']}，不代表全板块）"
            if b.get("limit_universe"):
                desc += f"，接近涨停估计 {b['near_limit_count']}/{b['limit_universe']} 家"
            if b.get("history_requested"):
                desc += f"，代理样本 {b['history_covered']}/{b['history_requested']}，其中复权未确认 {b['history_provisional']} 家"
            if b.get("pool_asof"):
                desc += "（涨停池 " + b["pool_asof"] + "）"
            if b.get("history_asof"):
                desc += "（日线截至 " + b["history_asof"] + "，对 " + b["history_base"] + "）"
            out.append(("p", b["market"] + " 盘面", plain(desc) + "  " + link(b["src"], b["link"])))
        for e in c["evidence"][:3]:
            if e.get("story"):
                title={"new":"首条", "increment":"增量待核", "update":"后续报道"}[e["novelty"]]
                parts=["事件首见 "+e["first_seen"][:16]]
                if e["changes"]:
                    parts.append("新增 "+plain("、".join(e["changes"][:6])))
                if e["reprints"]:
                    parts.append(f'已合并 {e["reprints"]} 条转载')
                if e.get("revised"):
                    parts.append("摘要更新 "+e["revised"][:16])
                out.append(("p",title," · ".join(parts)))
            out.append(
                (
                    "p",
                    "本地摘录" if e.get("local_excerpt") else "线索",
                    link(e["title"], e["link"])
                    + "  ·  "
                    + plain(e["source"])
                    + "  ·  "
                    + (
                        e["published"][:10] + "（仅日期）"
                        if e.get("date_only")
                        else e["published"] or "发布时间未知"
                    )
                    + ("（时区按配置）" if e.get("assumed_zone") else "")
                    + "  ·  "
                    + ("回放录入 " if d["kind"] == "replay" else "系统首见 ")
                    + e["seen"][:16],
                )
            )
            route = e.get("_route", {})
            if route.get("path") and (
                c["topic"] in route.get("topics", [])
                or c["topic"] == "待核 · " + route.get("proposal", "")
            ):
                out.append(("p", "分诊假设", plain(route["path"]) + "（" + route["impact"] + "）"))
        if not c["evidence"]:
            out.append(
                (
                    "alert",
                    "原因待查",
                    "只观察到价格变化，尚未找到对应消息。先查公告与行业广度，保留无关解释。",
                )
            )
        out.append(("p", "受益假设", c["up"]))
        out.append(("p", "承压假设", c["down"]))
        for m, lbl in [("CN", "A 股"), ("HK", "港股"), ("US", "美股")]:
            ss = [x for x in names if x["market"] == m]
            row = (
                "  ·  ".join(plain(x["name"]) + " " + plain(x["symbol"]) for x in ss[:6])
                or "没有可靠候选"
            )
            if len(ss) > 6:
                row += "  等 " + str(len(ss)) + " 家"
            out.append(("stock", lbl, row))
        tracked = tracking_rows(c)
        out.append(
            (
                "p",
                "评测范围",
                f"完整候选 {len(names)} 家，本轮跟踪 {len(tracked)} 家。" + c.get("extension_basis", ""),
            )
        )
        if c.get("unsupported"):
            out.append(("alert", "行情源不支持", "、".join(c["unsupported"])))
        if c.get("calendar"):
            out.append(
                ("p", "同题材行情段", c["episode_open"][:16] + " 起，按" + c["calendar"] + "分组。")
            )
        for a in c.get("analogs", []):
            out.append(
                (
                    "p",
                    a["market"] + " 既往行情段",
                    a["finished"][:10]
                    + "，5 日超额 "
                    + pct(a.get("ex5"))
                    + "，20 日超额 "
                    + pct(a.get("ex20")),
                )
            )
        action = (
            "先观察，跳过封板或缺乏流动性的入场情景。若回落时广度收缩，撤销追涨假设。"
            if c["stage"] in ("连续涨停预警", "高热")
            else "先核对消息时点和板块相对强弱，等成交与广度确认。原因不清时暂不新增风险。"
        )
        out.append(("short", "1–5 日", action + "下个本地交易日复核。"))
        out.append(
            (
                "long",
                "半年至一年",
                c["watch"] + "。在下一次定期报告复核，分别记录 126、252 个交易日表现。",
            )
        )
        out.extend(study_lines(c))
        for x in names:
            f = x.get("finance")
            if f:
                text = f["period"] + "，营收 %.2f 亿%s" % (f["revenue"], f["currency"])
                if "yoy" in f:
                    text += "，同比 " + pct(f["yoy"])
                if "profit" in f:
                    text += "，净利润 %.2f 亿" % f["profit"]
                if "ocf" in f:
                    text += "，经营现金流 %.2f 亿" % f["ocf"]
                if "ocf_ratio" in f:
                    text += "，经营现金流 / 营收 " + pct(f["ocf_ratio"])
                out.append(("long", x["name"], text + "。" + link("核查财务来源", f["link"])))
        if not any(x.get("finance") for x in names):
            out.append(("long", "财务缺口", "本批没有已核实的财报记录，暂不推断利润或估值。"))
        for x in [v for v in names if v["quant"]][:6]:
            q = x["quant"]
            stats = "5 日超额 " + pct(q.get("ex5")) + "，20 日超额 " + pct(q.get("ex20"))
            if "beta" in q:
                stats += "，市场 β %.2f，日截距 %.1f bp（%s 个观测）" % (
                    q["beta"],
                    q["alpha_bp"],
                    q["n"],
                )
            more = technical_text(x)
            if more:
                stats += "，" + more
            out.append(
                (
                    "short",
                    x["name"],
                    q["asof"]
                    + " "
                    + q.get("provider", "")
                    + ("（同日快照 " + q["recovered_at"][:16] + "）" if q.get("recovered_at") else "")
                    + (
                        "（复权未确认）"
                        if q.get("provisional") or q.get("basis") == "day_unconfirmed"
                        else ""
                    )
                    + "  对 "
                    + q["benchmark"]
                    + "  "
                    + stats,
                )
            )
        model = c.get("council", {})
        out.append(("model", "模型状态", model.get("status", "仅规则筛查，未调用外部模型")))
        for role, v in model.get("answers", {}).items():
            out.append(
                (
                    "p",
                    {"deepseek": "DeepSeek", "kimi": "Kimi", "gpt": "GPT 盲评", "final": "GPT 终审"}[
                        role
                    ],
                    str(v["symbol"] or "弃权")
                    + " / "
                    + v["impact"]
                    + "  "
                    + plain(v["reason"])
                    + "。证伪条件 · "
                    + plain(v["falsify"])
                    + "  ["
                    + v["ref"]
                    + "]",
                )
            )
    if d["kind"] == "replay" and d.get("case_notes"):
        out.append(("section", "回放说明", ""))
        out.extend(d["case_notes"])
    if d["unmapped"]:
        out.append(("section", "待分类线索", "新主题可能藏在这里，完整列表保留在快照内。"))
        for e in d["unmapped"][:5]:
            out.append(("p", e["source"], link(e["title"], e["link"])))
    if len(d["cards"])>len(cards):
        out.append(("section", "其他题材", "不计入首发卡评测。只列研究覆盖，未核实受益关系。"))
        for c in d["cards"][len(cards):]:
            rows=tracking_rows(c)
            out.append(("p",c["topic"],c["basis"]+f' · {len(c["evidence"])} 条线索 · '
                        f'日线 {sum(bool(x.get("quant")) for x in rows)}/{len(rows)} · '+
                        "、".join(plain(x["name"]) for x in rows[:4])))
    out.append(("section", "数据边界", ""))
    out.append(("p","因子与订单","α 为历史日收益回归截距，β 为对市场基准的敏感度。五日残差的回归窗口截至这五日前。技术读数仅描述历史。销售合同、中标、采购和框架协议分别核查，合同额不等于确认收入。"))
    out.append(
        (
            "p",
            "本批输入",
            "  ·  ".join(str(x) + " " + str(y) for x, y in d["stats"].items()) or "无成功记录",
        )
    )
    out.append(
        (
            "p",
            "阅读说明",
            "候选来自研究映射表或行情成分，可能方向相反。事件和异动同时出现不证明因果。风险分是启发式量表，缺数据不打分。价格收益未计费用、汇率或排队，不能视作成交。",
        )
    )
    out.append(
        (
            "p",
            "执行边界",
            "三地按只做多观察。无账户风险参数，不生成个人下单数量。未确认的空头信号只作持仓风险提示。",
        )
    )
    return out


def render(d):
    md = []
    h = []
    active = False

    def fmt(s):
        x = html.escape(s)
        return re.sub(
            r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
            r'<a rel="noreferrer" target="_blank" href="\2">\1 ↗</a>',
            x,
        )

    for kind, label, s in lines(d):
        label = plain(label)
        if kind not in ("p", "long", "short"):
            s = plain(s)
        if kind in ("head", "card", "section"):
            if active:
                h.append("</section>")
            active = True
            md.append(("# " if kind == "head" else "## ") + label + ("\n\n" + s if s else ""))
            tag = "h1" if kind == "head" else "h2"
            h.append(
                '<section class="'
                + kind
                + '"><'
                + tag
                + ">"
                + html.escape(label)
                + "</"
                + tag
                + '><div class="status">'
                + html.escape(s)
                + "</div>"
            )
        else:
            if kind == "p" and not s:
                continue
            md.append("**" + label + "**　" + s)
            h.append(
                '<div class="row '
                + kind
                + '"><b>'
                + html.escape(label)
                + "</b><div>"
                + fmt(s)
                + "</div></div>"
            )
    return "\n\n".join(md) + "\n", TEMPLATE.replace("<!--CARDS-->", "".join(h) + "</section>")


TEMPLATE = """<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>三地投研简报</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f0f3f5;color:#162e3e;font:15px/1.7 system-ui,-apple-system,'PingFang SC',sans-serif}main{width:min(94%,1020px);margin:26px auto 60px}nav{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:16px}nav strong{margin-right:auto;letter-spacing:2px;font-size:12px;color:#25685b}
button{font:inherit;font-size:13px;background:transparent;border:1px solid #b6c4cb;border-radius:8px;padding:6px 13px;cursor:pointer;color:#244050}
button[aria-pressed=true]{background:#183b49;color:white}section{padding:22px 30px;margin:16px 0;background:white;border:1px solid #dae2e7;border-radius:14px;break-inside:avoid}section.head{background:#153746;color:#f6fafc;border:none}h1,h2{font-size:23px;letter-spacing:.3px;margin:0}h1{font-size:31px}h2{font-weight:650}
.status{font-weight:550;color:#217366;font-size:14px;margin:4px 0 12px}.head .status,.head b{color:#97e1d4}.row{display:grid;grid-template-columns:128px 1fr;gap:12px;padding:9px 0;border-top:1px solid #95acb632;overflow-wrap:anywhere}
b{color:#486072;font-size:14px}.stock{font-variant-numeric:tabular-nums}.short,.long{padding-inline:10px;background:#f4f8fb}.long{background:#f0f8f5}.alert{color:#a54e12}.head .alert{color:#ffcf91}.model{font-size:13px;color:#526c77}a{color:#116f68;text-underline-offset:3px}body[data-view=short] .long,body[data-view=long] .short{display:none}
@media(max-width:640px){section{padding:15px}.row{grid-template-columns:1fr;gap:2px}nav strong{width:100%}h1{font-size:25px}h2{font-size:20px}}@media print{nav{display:none}body{font-size:11px}section.head,.head b,.head .status{color:#162e3e;background:white}section{padding:12px}}
</style><main><nav><strong>市场观察　 A / HK / US</strong><button data-tab="all" aria-pressed="true">全部</button><button data-tab="short">1–5 日</button><button data-tab="long">半年至一年</button></nav>
<!--CARDS--></main>
<script>const bs=document.querySelectorAll('button');bs.forEach(b=>b.onclick=()=>{document.body.dataset.view=b.dataset.tab;bs.forEach(k=>k.setAttribute('aria-pressed',k===b))})</script></html>"""
