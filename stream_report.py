"""Private, atomic HTML publication from immutable local observations."""

from collections import Counter
from html import escape
from contextlib import closing
import json, statistics, os, datetime as dt
import event_stream as es, pipeline_queue as pq, market_watch as mw
from sources import now, stamp, valid_link


def h(s):
    return escape(str(s if s is not None else "—"))


def link(url, title):
    return (
        f'<a href="{h(url)}" rel="noreferrer noopener" target="_blank">{h(title)}</a>'
        if valid_link(url)
        else h(title)
    )


def table(header, rows):
    return (
        '<div class="scroll"><table><tr>'
        + "".join("<th>" + h(x) + "</th>" for x in header)
        + "</tr>"
        + "".join("<tr>" + "".join("<td>" + h(x) + "</td>" for x in row) + "</tr>" for row in rows)
        + "</table></div>"
    )


def num(n, unit=""):
    return "—" if n is None else f"{n:,.2f}" + unit


def costs(cfg):
    out = {}
    path = pq.council.ledger_file(cfg, es.HOME.parent / "forward")
    if not path.exists():
        return out
    with closing(pq.sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='pipeline_spend'").fetchone():
            for role, state, n, cost in conn.execute(
                "SELECT role,state,count(*),sum(cny) FROM pipeline_spend JOIN spend USING(id) WHERE day=? GROUP BY 1,2",
                (now()[:10],),
            ):
                out[(role, state)] = n, cost
    return out


def describe(x):
    s = x["symbol"]
    f = x["financials"]
    v = x["valuation"]
    q = x["price"]
    live = x.get("intraday")
    role = "新闻点名" if x["named"] else "同行对照"
    val = " · ".join(
        f'{k.upper()} {a["value"]}（近一年正值分位 {a["percentile"]}% · {a["date"]}）'
        for k, a in v.items()
    )
    lines = [f'<h4>{h(x["name"])}　{h(s)}　<small>{role}</small></h4>']
    claim = x.get("claim")
    if claim:
        lines.append(
            f'<p>标题提及 {h(claim["label"])} · {h("、".join(claim["amounts"]) or "金额待核")} · {h(claim["signatory"])}。未计作已确认收入。</p>'
        )
    if x["orders"]:
        for order in x["orders"][:2]:
            import contracts

            scale = f'，占上年收入 {order["scale"]}%' if "scale" in order else ""
            lines.append(
                "<p>"
                + link(order["link"], order["date"] + " " + contracts.STAGES[order["stage"]])
                + " · "
                + h(order["contract"])
                + " · "
                + h(order.get("signatory") or "签署主体待核")
                + " · "
                + h(num(order.get("amount"), order["currency"]) + scale)
                + "</p>"
            )
    else:
        lines.append("<p>近期待核合同库未匹配该代码。公司订单情况未知。</p>")
    if f:
        lines.append(
            "<p>"
            + link(
                f["link"],
                str(f.get("period_end", "财报"))
                + " · 亿元或亿原币（"
                + str(f.get("currency", "待查"))
                + "）",
            )
            + "　营收 "
            + h(num(f.get("revenue")))
            + "　同比 "
            + h(num(f.get("yoy"), "%"))
            + "　净利润 "
            + h(num(f.get("profit")))
            + "　经营现金流 / 收入 "
            + h(num(f.get("ocf_ratio"), "%"))
            + "</p>"
        )
    lines.append("<p>" + h(val or "估值缺失") + "</p>")
    if q:
        lines.append(
            "<p>"
            + h(
                f'{q["asof"]} · {q["provider"]} · 当日 {num(q.get("pct"),"%")} · 相对 {q["benchmark"]} 五日 {num(q.get("ex5")," pp")} · 二十日 {num(q.get("ex20")," pp")} · β {num(q.get("beta"))} · 五日残差 {num(q.get("residual5_pct"),"%")}'
            )
            + "。"
            + h(x["price_note"])
            + "</p>"
        )
    if live:
        lines.append(
            "<p>实时报价相对昨收 "
            + h(num(live["pct"], "%"))
            + "，相对基准 "
            + h(num(live["excess"], " pp"))
            + "</p>"
        )
    risks = list(dict.fromkeys(x["risks"] + x.get("check", {}).get("risks", [])))
    if risks:
        lines.append('<p class="warn">' + h(" · ".join(risks)) + "</p>")
    lines.append(
        "<p><b>" + h(x["stage"]) + "</b>　短线 " + h(x["short"]) + "。长期 " + h(x["long"]) + "</p>"
    )
    return "".join(lines)


def timeline(rows):
    groups = {}
    labels = {
        "new": "首条",
        "repost": "转载",
        "older": "旧版本",
        "update": "版本更新",
        "increment": "新增线索",
    }
    states = {"copy": "已合并", "pending": "排队中", "local": "仅本地", "done": "分诊完成"}
    for row in rows:
        groups.setdefault(row["cluster"], []).append(row)
    parts = [
        '<h2 id="events">事件时间线</h2><p>按采集时间排列。新增线索标记首次出现的数字或阶段词，仍需核对原文。首次补采和回填仅作背景。</p>'
    ]
    live = [group for group in groups.values() if any(r["origin"] == "live" for r in group)]
    changed = [
        group
        for group in groups.values()
        if len(group) > 1 and not any(r["origin"] == "live" for r in group)
    ]
    for group in (live + changed)[:80]:
        main = next((r for r in group if r["state"] != "copy"), group[0])
        item = json.loads(main["item"])
        topic = "、".join(json.loads(main["votes"])["route"]["topics"]) if main["votes"] else ""
        category = topic or states.get(main["state"], "")
        parts.append(
            "<details><summary>"
            + h(
                main["seen"][11:19]
                + " · "
                + category
                + " · "
                + item["title"][:85]
                + "　("
                + str(len(group))
                + ")"
            )
            + "</summary>"
        )
        for r in reversed(group):
            e = json.loads(r["item"])
            tag = labels.get(e.get("novelty", r["version"]), "更新")
            if r["origin"] != "live":
                tag += " · 背景"
            delta = "、".join(e.get("changes", [])[:12])
            parts.append(
                "<p><small>"
                + h(r["seen"][5:19].replace("T", " ") + "　" + tag + "　" + e["source"])
                + "</small>　"
                + link(e["link"], e["title"])
                + "</p>"
            )
            if delta:
                parts.append("<p>新增线索　" + h(delta) + "</p>")
        parts.append("</details>")
    if not live and not changed:
        parts.append("<p>尚未收到实时消息或相关版本。</p>")
    return "".join(parts)


def alerts(db, hours=2):
    """One push per new live consensus. Repeats across restarts reuse the saved id set."""
    cutoff = (stamp(now()) - dt.timedelta(hours=hours)).isoformat()
    rows = db.execute(
        "SELECT * FROM stories WHERE origin='live' AND state='done' AND ready>=? ORDER BY ready",
        (cutoff,),
    ).fetchall()
    fresh = []
    for r in rows:
        votes = json.loads(r["votes"] or "{}")
        route = votes.get("route") or {}
        if route.get("topics"):
            fresh.append((r["id"], route["topics"], json.loads(r["item"])["title"]))
    saved = db.execute("SELECT detail FROM status WHERE job='alerts'").fetchone()
    seen = set(json.loads(saved[0]).get("ids", [])) if saved else set()
    new = [x for x in fresh if x[0] not in seen]
    if not new:
        return dict(sent=0)
    topics = "、".join(sorted({t for _, ts, _ in new for t in ts})[:4])
    message = (
        f"三地投研 {now()[11:16]} 实时共识 {len(new)} 条：{topics}"
        f" · {new[-1][2][:40]}"
    )
    try:
        import push

        statuses = push.send(message)
    except Exception as exc:
        statuses = [("push", type(exc).__name__)]
    es.status(
        db,
        "alerts",
        dict(ids=sorted({x[0] for x in fresh}), at=now(), sent=len(new), status=statuses),
    )
    return dict(sent=len(new), message=message, status=statuses)


def publish(db, cfg):
    at = now()
    cutoff = stamp(at)
    since = (cutoff - dt.timedelta(hours=24)).isoformat()
    feed = db.execute("SELECT * FROM feeds ORDER BY name").fetchall()
    rows = db.execute(
        "SELECT * FROM stories WHERE seen>=? AND seen<=? ORDER BY seen DESC,rowid DESC", (since, at)
    ).fetchall()
    status = {
        r["job"]: json.loads(r["detail"])
        for r in db.execute(
            "SELECT * FROM status WHERE job LIKE 'pulse_%' OR job LIKE 'worker_%' OR job LIKE '%_errors' OR job='cap'"
        )
    }
    state = Counter(r["state"] for r in rows)
    phases = Counter(json.loads(r["item"]).get("novelty", r["version"]) for r in rows)
    fresh = [r for r in rows if r["origin"] == "live"]
    ready = [r for r in fresh if r["state"] == "done"]
    delays = [(stamp(r["ready"]) - stamp(r["seen"])).total_seconds() for r in ready]
    routes = {r["id"]: json.loads(r["votes"])["route"] for r in ready}
    consensus = [r for r in ready if routes[r["id"]]["topics"]]
    research = db.execute(
        """SELECT r.*,a.item,a.votes,a.seen,a.ready,a.origin,a.version FROM reviews r JOIN stories a ON r.article=a.id
    WHERE r.completed IS NOT NULL AND r.completed>=? ORDER BY (a.origin='live') DESC,(r.status='done') DESC,r.completed DESC,r.priority DESC LIMIT 120""",
        (since,),
    ).fetchall()
    valid = {r["article"] for r in research if r["status"] == "done" and r["origin"] == "live"}
    scores = mw.audit(db, cutoff)
    cats = Counter(x["outcome"] for x in scores)
    den = cats["early"] + cats["late"] + cats["miss"]
    metrics = [
        ("已归档", len(rows)),
        ("双模型完成", state["done"]),
        (
            "增量归类覆盖",
            str(sum(1 for i in routes if routes[i]["topics"])) + " / " + str(len(routes)),
        ),
        ("增量共同命中", len(consensus)),
        ("增量点名研究", len(valid)),
        ("提前 / 可判定启动", str(cats["early"]) + " / " + str(den) if den else "待观察"),
    ]
    html = [
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>事件观察 · 三地投研</title>
<style>
*{box-sizing:border-box}body{margin:auto;padding:30px 4%;max-width:1150px;background:#f5f5ef;color:#163232;font:15px/1.65 system-ui,sans-serif}header{background:#123838;color:white;border-radius:16px;padding:24px}h1{font-size:clamp(26px,4vw,38px);margin:12px 0}h2{font-size:22px;margin:32px 0 10px}h4{margin:15px 0 6px;font-size:17px}small{font-size:13px;font-weight:500;color:#57706e}header small{color:#a7d6be;letter-spacing:1px}section{display:flex;flex-wrap:wrap;gap:16px}section div{flex:1;min-width:100px;font-size:13px}strong{display:block;color:#f6ce78;font-size:25px;font-variant-numeric:tabular-nums}details,.scroll{background:white;padding:12px 18px;margin:10px 0;border:1px solid #d7e1dc;border-radius:10px}.scroll{overflow:auto}p{margin:5px 0}summary{cursor:pointer;font-weight:600}table{width:100%;white-space:nowrap;border-collapse:collapse;font-size:14px}td,th{text-align:left;padding:7px 15px 7px 0;border-bottom:1px solid #e5eae5}a,b{color:#006c64}a{text-decoration:underline;text-underline-offset:3px}.warn{color:#994425}hr{border:none;border-top:1px solid #d7e1dc}nav a{display:inline-block;margin:12px 18px 0 0}body>p{max-width:980px}h4+small{display:block}
</style><header><small>AGENT FINANCE　/　A 股 · 港股 · 美股　/　个人研究</small><h1>事件出现后，价格走到了哪一步？</h1>""",
        "<p>" + h(at[:19].replace("T", " ")) + " 上海时间　·　消息及研究为过去 24 小时</p><section>",
        "".join("<div><strong>" + h(n) + "</strong>" + h(k) + "</div>" for k, n in metrics),
        '</section></header><nav><a href="#boards">板块与持仓</a><a href="#events">事件时间线</a><a href="#cards">公司证据</a><a href="#evaluation">提前量</a><a href="#operations">采集与预算</a></nav>',
        f'<p>新事件 {phases["new"]} 条，版本更新 {phases["update"]} 条，新增数字或阶段线索 {phases["increment"]} 条，转载与旧版本 {state["copy"]} 条。待分诊 {state["pending"]} 条，限本机 {state["local"]} 条。</p>',
        f'<p>剔除首次补采和历史回填后，增量 {len(fresh)} 条，其中 {len(ready)} 条双模型完成。采集至双模型完成的中位数为 {num(statistics.median(delays)," 秒") if delays else "—"}。分诊时钟采用双方均返回且结果入库的时间。</p>',
    ]
    mode = db.execute("SELECT detail FROM status WHERE job='monitor_mode'").fetchone()
    if mode and json.loads(mode[0]).get("cache_only"):
        html.append(
            '<p class="warn">上次启动使用仅缓存模式。未命中双模型缓存的新闻将保留在队列中。</p>'
        )
    failed = sum(bool(r["error"]) for r in feed)
    if failed:
        html.append(
            f'<p class="warn">最近一次请求有 {failed} / {len(feed)} 个来源异常。当前可能漏报，详见采集与预算。</p>'
        )
    heartbeat = es.HOME / "heartbeat"
    if not heartbeat.exists() or cutoff.timestamp() - heartbeat.stat().st_mtime > 30:
        html.append('<p class="warn">生成时未检测到近期心跳。当前为已保存快照，请核对监测进程。</p>')
    wait = Counter(r["state"] for r in fresh)
    html.append(
        f'<p>增量中待处理 {wait["pending"]} 条，限本机 {wait["local"]} 条，合并 {wait["copy"]} 条。两模型共同标签仅表示题材相关，未对事实真伪背书。</p>'
    )
    board_row = db.execute("SELECT detail FROM status WHERE job='boards'").fetchone()
    if board_row:
        import stream_boards

        summary = json.loads(board_row[0])
        html.append('<h2 id="boards">概念板块与持仓敞口</h2>')
        for kind, title, body in stream_boards.lines(summary):
            if kind == "h2":
                continue
            if kind == "section":
                html.append("<h4>" + h(title) + "</h4><p>" + h(body) + "</p>")
            else:
                html.append("<p>" + ("<b>" + h(title) + "</b>　" if title else "") + h(body) + "</p>")
    html.append(timeline(rows))
    html.append(
        '<h2 id="cards">公司证据</h2><p>只有直接点名且财报、同期估值和日线齐备的公司进入收益观察。仅作同行对照的公司不承接订单或利好。合同库以 A 股重大合同为主，港美股需补充公告。</p>'
    )
    seen = set()
    for r in research:
        key = (r["article"], r["topic"])
        if key in seen:
            continue
        seen.add(key)
        e = json.loads(r["item"])
        v = json.loads(r["votes"])
        cards = json.loads(r["content"])
        name = "增量" if r["origin"] == "live" else "背景"
        tag = "点名数据齐备" if r["status"] == "done" else "证据待补"
        html.append(
            "<details"
            + (" open" if len(seen) <= 2 else "")
            + "><summary>"
            + h(name + " · " + r["topic"] + " · " + tag + "　" + e["title"][:95])
            + "</summary>"
        )
        html.append(
            "<p>"
            + link(e["link"], e["source"])
            + " · "
            + h(
                "发布 "
                + str(e.get("published") or "未知")[:19]
                + "　采集 "
                + r["seen"][11:19]
                + "　分诊 "
                + r["ready"][11:19]
                + "　研究 "
                + r["completed"][11:19]
            )
            + "</p>"
        )
        if e.get("changes"):
            html.append(
                "<p>本次新增数字或阶段线索　" + h("、".join(e["changes"][:12])) + "　·　需核原文</p>"
            )
        html.append("<p>" + h(v["route"]["path"]) + "</p>")
        for x in cards:
            html.append("<hr>" + describe(x))
        html.append("</details>")
    if not research:
        html.append("<p>公司数据仍在准备中。</p>")
    html.append('<h2 id="evaluation">是否早于首次启动</h2>')
    html.append(
        "<p>独立监测各市场的固定样本股，等权涨幅至少 2%，跑赢本地 ETF 至少 1 个百分点，且上涨家数至少六成。单个市场、题材、交易日只计首次启动。中断、延迟和先后不明均单列。</p>"
    )
    html.append(
        table(
            ["市场", "报价返回 / 请求", "最近应收盘日", "该日报价", "有效盘中篮子"],
            [
                (
                    m,
                    str(a.get("received", "—")) + " / " + str(a.get("symbols", "—")),
                    a.get("expected_close"),
                    a.get("dated"),
                    a.get("baskets"),
                )
                for m in ("CN", "HK", "US")
                for a in [status.get("pulse_" + m, {})]
            ],
        )
    )
    html.append(
        "<p>"
        + (
            "近 35 天可判定启动中，提前发现占 " + num(cats["early"] * 100 / den, "%")
            if den
            else "还没有可判定的真实启动样本。"
        )
        + "</p>"
    )
    alert_n = cats["early"] + cats["late"] + cats["quiet_alert"]
    leads = [x["lead"] for x in scores if x["outcome"] == "early"]
    if alert_n:
        html.append(
            f'<p>已判定的 {alert_n} 个有信号交易日中，{cats["early"]} 个在信号后首次启动（{cats["early"]/alert_n:.1%}）。迟到和未启动计入分母。缺测、时序不明与尚未到期的样本不参与。</p>'
        )
    if leads:
        html.append(
            f"<p>提前样本的中位提前量为 {statistics.median(leads):.1f} 分钟，按自然时间计算，包含隔夜。</p>"
        )
    html.append(
        table(
            [
                "提前",
                "其中公司研究也提前",
                "迟到",
                "漏报",
                "发出后未启动",
                "时序不明",
                "观测不足",
                "等待收盘",
            ],
            [
                [
                    cats["early"],
                    sum(x["deep"] for x in scores),
                    cats["late"],
                    cats["miss"],
                    cats["quiet_alert"],
                    cats["ambiguous"],
                    cats["unobserved"],
                    cats["pending"],
                ]
            ],
        )
    )
    judged = [v for v in scores if v["outcome"] in ("early", "late", "miss", "ambiguous")]
    if judged:
        label = {"early": "提前", "late": "迟到", "miss": "漏报", "ambiguous": "时序不明"}
        html.append(
            table(
                ["交易日", "题材", "市场", "判断", "首次启动（上海）", "提前分钟", "公司研究也提前"],
                [
                    (
                        x["day"],
                        x["topic"],
                        x["market"],
                        label[x["outcome"]],
                        x["launch"][:19].replace("T", " "),
                        x["lead"],
                        "是" if x["deep"] else "—",
                    )
                    for x in sorted(judged, key=lambda x: x["launch"], reverse=True)[:100]
                ],
            )
        )
    n = db.execute("SELECT count(DISTINCT episode),count(*) FROM forecasts").fetchone()
    settled = db.execute("SELECT count(*) FROM labels").fetchone()[0]
    html.append(
        f"<p>已冻结 {n[0]} 个题材市场批次、{n[1]} 个公司与期限组合，已结算 {settled} 个。观察从研究完成后下一可交易开盘至第 1、3、5 个交易日收盘的相对收益，未扣费，不代表实际成交。</p>"
    )
    if settled:
        result = []
        for row in db.execute(
            "SELECT f.market,f.body,l.data FROM labels l JOIN forecasts f USING(id) ORDER BY l.observed DESC LIMIT 100"
        ):
            a, b = json.loads(row[1]), json.loads(row[2])
            result.append(
                (
                    a["topic"],
                    a["symbol"],
                    a["horizon"],
                    b["entry"][:10],
                    b["exit"][:10],
                    num(b.get("excess_pct", b["return_pct"] - b["benchmark_pct"]), " pp"),
                    {"up": "看涨", "down": "看跌", None: "未定"}.get(b.get("direction"), "未定"),
                    "—" if b.get("hit") is None else ("命中" if b["hit"] else "未中"),
                )
            )
        html.append(
            table(["题材", "代码", "期限", "入场", "退出", "超额", "方向", "结果"], result)
        )
    html.append('<h2 id="operations">采集与预算</h2>')
    cost = costs(cfg)
    html.append(
        table(
            ["模型", "回执数", "按用量核算（元）", "待确认笔数", "预留上限（元）"],
            [
                (r, v[0], f"{v[1]:.4f}", u[0], f"{u[1]:.4f}")
                for r in ("deepseek", "kimi")
                for v, u in [(cost.get((r, "reported"), (0, 0)), cost.get((r, "held"), (0, 0)))]
            ],
        )
    )
    html.append(
        f'<p>仅统计本地持续监测任务当日调用，按回执和配置费率计算，未扣缓存折扣。单日预算保护 {h(cfg["pipeline_daily_cap"])} 元，另受共用月度上限约束。未收到用量回执的请求按预留列示。</p>'
    )
    for k, v in status.items():
        if v.get("error"):
            html.append('<p class="warn">' + h(k + " · " + v["error"]) + "</p>")
    html.append(
        "<details><summary>各来源最近一次采集</summary>"
        + table(
            ["来源", "最后成功", "有效条数", "新增", "异常"],
            [(r["name"], (r["ok"] or "—")[:19], r["count"], r["added"], r["error"]) for r in feed],
        )
        + "</details>"
    )
    html.append(
        "<details><summary>模型分歧及未归类增量</summary>"
        + table(
            ["新闻", "DeepSeek", "Kimi"],
            [
                (
                    json.loads(r["item"])["title"][:48],
                    "、".join(v["deepseek"]["topics"]) or "—",
                    "、".join(v["kimi"]["topics"]) or "—",
                )
                for r in ready
                for v in [json.loads(r["votes"])]
                if not v["route"]["topics"] or v["route"].get("agreement") == "conflict"
            ][:120],
        )
        + "</details>"
    )
    html.append("<small>行情与聚合接口可能延迟或中断。观点仅供核对证据，不执行交易。</small></html>")
    # Keep factor rendering isolated so a partial company row cannot take down the monitor.
    if (es.HOME / "pipeline.sqlite").is_file():
        import factor_board

        try:
            factor_board.publish(es.HOME, quiet=True)
            html.insert(-1, '<p><a href="factors.html">查看个股因子与事件证据 →</a></p>')
        except (KeyError, ValueError, TypeError, OSError, pq.sqlite3.Error) as exc:
            html.insert(-1, '<p class="warn">个股因子更新失败 · ' + h(type(exc).__name__) + "</p>")
    dest = es.HOME / "latest.html"
    tmp = es.HOME / ("latest." + str(os.getpid()) + ".tmp")
    body = "".join(html)
    if 'href="factors.html"' in body:
        body = body.replace("<nav>", '<nav><a href="factors.html">个股因子</a>', 1)
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, dest)
    return dict(
        articles=len(rows),
        eligible=len(fresh),
        resolved=len(ready),
        consensus=len(consensus),
        reviewed=len(valid),
        launches=den,
        labels=settled,
    )
