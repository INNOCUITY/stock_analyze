"""A private, read-only cross-section of the latest company research in the live queue."""

import json
import os
import sqlite3
from contextlib import closing
from html import escape
from pathlib import Path

import contracts
import price_sources
from sources import stamp, now, market, valid_link


def read(path, cut):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        records = db.execute(
            """SELECT r.content,r.topic,r.completed,a.origin,a.item
            FROM reviews r JOIN stories a ON r.article=a.id JOIN signals s ON s.id=r.signal
            WHERE r.completed IS NOT NULL AND r.status IN ('done','partial')
            ORDER BY r.completed DESC,r.id"""
        )
        rows = {}
        for r in records:
            age = (cut - stamp(r["completed"])).total_seconds()
            if not 0 <= age <= 72 * 3600:
                continue
            for x in json.loads(r["content"]):
                code = x["symbol"]
                if code not in rows:
                    rows[code] = dict(
                        x, market=market(code), asof=r["completed"], topics=[], events=[]
                    )
                row = rows[code]
                if r["topic"] not in row["topics"]:
                    row["topics"].append(r["topic"])
                event = json.loads(r["item"])
                if x["named"] and valid_link(event["link"]):
                    note = dict(
                        topic=r["topic"],
                        title=event["title"],
                        link=event["link"],
                        live=r["origin"] == "live",
                        at=r["completed"],
                    )
                    if note not in row["events"]:
                        row["events"].append(note)
        counts = dict(
            db.execute("SELECT state,count(*) FROM stories WHERE origin='live' GROUP BY state")
        )
        health = db.execute(
            "SELECT count(*),sum(error IS NULL AND ok IS NOT NULL),max(ok) FROM feeds"
        ).fetchone()
        measures = {
            name: db.execute("SELECT count(*) FROM " + name).fetchone()[0]
            for name in ("forecasts", "labels")
        }
        orders = db.execute("SELECT detail,at FROM status WHERE job='orders'").fetchone()
        contract_count = len(json.loads(orders[0])) if orders else None
        errors = db.execute("SELECT detail FROM status WHERE job='orders_errors'").fetchone()
        order_error = bool(errors and json.loads(errors[0]))
    return list(rows.values()), dict(
        states=counts,
        feeds=list(health),
        contracts=contract_count,
        order_error=order_error,
        contract_at=orders[1] if orders else None,
        **measures,
    )


def h(value):
    return escape(str(value), quote=True)


def cell(v):
    if v is None:
        return '<td class="na">—</td>'
    return f'<td data-v="{float(v)}">{float(v):,.2f}</td>'


def company(x, cut):
    q = x.get("price") or {}
    f = x.get("financials") or {}
    orders = x.get("orders") or []
    missing = set(x.get("errors", {}))
    val = x.get("valuation", {})
    day, calendar = price_sources.expected(x["market"], cut)
    verified = q.get("asof") == day and not q.get("uncertain") and calendar != "weekday_estimate"
    notes = []
    if not verified:
        notes.append("行情日期、日历或复权待核，技术列留空")
    if missing:
        notes.append("缺 " + "/".join(sorted(missing)))
    if q:
        notes.append(
            f'{q.get("asof")} · {q.get("provider")} · 基准 {q.get("benchmark")} · 回归 {q.get("n","—")} 日'
        )
    if f:
        notes.append(f'{f.get("period","")} · 报表币种 {f.get("currency","待核")}')
    notes.extend(x.get("risks", []))
    notes.extend((x.get("check") or {}).get("risks", []))
    lines = [h(" · ".join(dict.fromkeys(notes)))]
    if f and valid_link(f["link"]):
        lines.append(f'<a href="{h(f["link"])}" rel="noreferrer" target="_blank">查看财报来源 ↗</a>')
    for order in orders[:3]:
        if not valid_link(order["link"]):
            continue
        scale = ""
        if order["stage"] in ("sale", "award") and order.get("amount") and order.get("prior_sales"):
            scale = f' · 占上年收入 {100*order["amount"]/order["prior_sales"]:.2f}%'
        label = (
            order["date"]
            + " · "
            + contracts.STAGES[order["stage"]]
            + " · "
            + order["contract"]
            + scale
        )
        lines.append(
            f'<a href="{h(order["link"])}" rel="noreferrer" target="_blank">{h(label)} ↗</a>'
        )
    for e in x["events"][:4]:
        label = ("增量" if e["live"] else "背景") + " · " + e["topic"] + " · " + e["title"]
        lines.append(f'<a href="{h(e["link"])}" rel="noreferrer" target="_blank">{h(label)} ↗</a>')
    if not x["events"]:
        lines.append("同行对照，未确认公司与事件的业务关联。")
    lines.append(h(x.get("long", "")))
    group = "live" if any(e["live"] for e in x["events"]) else "named" if x["events"] else "peer"
    label = {"live": "增量点名", "named": "背景点名", "peer": "同行对照"}[group]

    def rank(k):
        v = val.get(k, {})
        return (
            v.get("percentile") if v.get("date") == day and calendar != "weekday_estimate" else None
        )

    keys = (
        "alpha_bp",
        "beta",
        "r2",
        "residual5_pct",
        "ex5",
        "ex20",
        "gap5_pct",
        "gap20_pct",
        "gap60_pct",
        "rsi14",
        "vol20_pct",
        "drawdown20_pct",
    )
    values = [q.get(k) if verified else None for k in keys] + [
        f.get("yoy"),
        f.get("margin_pct"),
        rank("pe"),
        rank("pb"),
    ]
    label_text = h(x["name"]) + " · " + h(x["symbol"])
    caption = h(x["market"]) + "　" + label + "　" + h(x["asof"][5:16].replace("T", " "))
    return (
        f'<tr data-market="{x["market"]}" data-kind="{group}" data-ok="{int(verified)}">'
        f"<td><details><summary>{label_text}<small>{caption}</small></summary>"
        f'<aside>{"<br>".join(lines)}</aside></details></td>'
        f'<td>{"<br>".join(map(h,x["topics"]))}</td>' + "".join(cell(v) for v in values) + "</tr>"
    )


def render(rows, metrics, cut):
    rows = sorted(
        rows,
        key=lambda x: (
            not any(e["live"] for e in x["events"]),
            not x["events"],
            x["market"],
            x["symbol"],
        ),
    )
    header = [
        "公司与证据",
        "题材",
        "日 α · bp",
        "β",
        "R²",
        "5 日残差 %",
        "5 日超额 pp",
        "20 日超额 pp",
        "距 MA5 %",
        "距 MA20 %",
        "距 MA60 %",
        "RSI14",
        "年化波动 %",
        "最大回撤 %",
        "营收同比 %",
        "净利占比 %",
        "PE 分位 %",
        "PB 分位 %",
    ]
    body = "".join(company(x, cut) for x in rows)
    count = sum(bool(x["events"]) for x in rows)
    contracts_text = (
        "接口异常，待核"
        if metrics["order_error"]
        else (
            "未取得"
            if metrics["contracts"] is None
            else str(metrics["contracts"]) + " 条 · " + metrics["contract_at"][5:16].replace("T", " ")
        )
    )
    total, healthy, last = metrics["feeds"]
    feed_summary = f'最近请求无异常 {healthy or 0}/{total} 个来源，末次成功 {str(last or "—")[:19]}'
    stats = [
        ("去重公司", len(rows)),
        ("曾被点名", count),
        ("已完成增量分诊", metrics["states"].get("done", 0)),
        ("公司预测已结算", f'{metrics["labels"]} / {metrics["forecasts"]}'),
    ]
    return (
        '<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>个股因子与事件证据</title>"
        + STYLE
        + "<main><header><p>三地市场　/　过去 72 小时完成的研究</p>"
        "<h1>个股因子与事件证据</h1><p>"
        + h(cut.strftime("%Y-%m-%d %H:%M:%S"))
        + " 上海时间 · 静态快照</p><section>"
        + "".join(f"<div>{h(text)}<strong>{h(n)}</strong></div>" for text, n in stats)
        + "</section></header>"
        '<p class="hint">'
        + h(feed_summary)
        + "。重大合同库　"
        + h(contracts_text)
        + "　·　这是全库记录数。点开公司名查看与该公司匹配的合同和风险。</p>"
        '<nav><a href="latest.html">事件观察</a><input type="search" placeholder="搜索代码、公司或题材" aria-label="搜索">'
        '<select id="market" aria-label="市场"><option value="">全部市场</option><option value="CN">A 股</option><option value="HK">港股</option><option value="US">美股</option></select>'
        '<select id="kind" aria-label="关联"><option value="">全部关联</option><option value="live">增量点名</option><option value="named">背景点名</option><option value="peer">同行对照</option></select>'
        '<label><input type="checkbox"> 仅可比行情</label><b id="count"></b></nav>'
        '<div class="scroll"><table><thead><tr>'
        + "".join(
            "<th>" + (h(t) if i < 2 else "<button>" + h(t) + " ↕</button>") + "</th>"
            for i, t in enumerate(header)
        )
        + "</tr></thead><tbody>"
        + body
        + "</tbody></table></div>"
        "<footer>点击表头排序。技术列要求已收盘、同日、同源基准且复权已确认。日 α 是历史回归截距，β 是市场敏感度。"
        "五日残差用前段收益估计市场模型。超额按百分点计，波动和回撤取 20 日。估值取近一年正值样本分位。"
        "公司可能同时出现在多条消息中，点名不代表受益。各市场交易日可能不同，空值不作零值处理。</footer></main>"
        + SCRIPT
        + "</html>"
    )


STYLE = """<style>
*{box-sizing:border-box}body{margin:0;background:#f5f5ef;color:#173632;font:14px/1.55 system-ui,-apple-system,sans-serif}
main{width:min(96%,1570px);margin:22px auto}header{padding:22px 30px;background:#123838;color:white;border-radius:14px}
header p{margin:0;color:#bcddd3}h1{font-size:26px;margin:5px 0}section,nav{display:flex;flex-wrap:wrap;gap:14px;align-items:center}
section div{flex:1;min-width:112px;margin-top:16px;font-size:13px}strong{display:block;font-size:25px;color:#f7d588}
select,input,button{font:inherit;color:inherit}select,input[type=search]{padding:8px 10px;border-radius:7px;border:1px solid #b5c9c4;background:white}
button{cursor:pointer;border:0;background:none;padding:0;font-weight:650}nav b{margin-left:auto}
.scroll{overflow:auto;max-height:66vh;border:1px solid #d5e0da;border-radius:10px;margin:12px 0;background:white}
table{border-spacing:0;min-width:100%;font-variant-numeric:tabular-nums}td,th{padding:10px 13px;white-space:nowrap;text-align:right;border-bottom:1px solid #e0e8e2}
th{position:sticky;top:0;background:#dcebe4;z-index:2}td:nth-child(-n+2),th:nth-child(-n+2){text-align:left}
td:first-child,th:first-child{position:sticky;left:0;box-shadow:1px 0 #e0e8e2}td:first-child{background:white;z-index:1}th:first-child{z-index:3}
tr:hover td{background:#f2f9f4}summary{cursor:pointer;font-weight:650}small{display:block;font-weight:400;color:#527469;margin-top:4px}
aside{white-space:normal;width:min(64vw,400px);margin:10px 0;font-size:13px;overflow-wrap:anywhere}a{color:#006c64}.na{color:#9eaca5}
footer,.hint{color:#4f655d;font-size:13px;max-width:98ch}footer{padding-bottom:20px}
@media(max-width:600px){main{width:94%}header{padding:15px}td,th{padding:8px 9px}summary{max-width:150px;white-space:normal}}
</style>"""
SCRIPT = """<script>
const body=document.querySelector('tbody'),rows=[...body.rows],search=document.querySelector('input[type=search]'),
m=document.querySelector('#market'),k=document.querySelector('#kind'),ok=document.querySelector('input[type=checkbox]');
function update(){
let n=0;
for(const r of rows){
 r.hidden=Boolean((m.value&&r.dataset.market!==m.value)||(k.value&&r.dataset.kind!==k.value)||
 (ok.checked&&r.dataset.ok!=='1')||!r.textContent.toLowerCase().includes(search.value.trim().toLowerCase()));
 if(!r.hidden)n++;
}
document.querySelector('#count').textContent=n+' 家';
}
document.querySelector('nav').addEventListener('input',update);update();
let sort=-1,dir=-1;
document.querySelectorAll('button').forEach(b=>b.onclick=()=>{
const i=b.parentElement.cellIndex;dir=sort===i?-dir:-1;sort=i;
rows.sort((a,c)=>{const x=a.cells[i].dataset.v,y=c.cells[i].dataset.v;
return x==null?Number(y!=null):y==null?-1:dir*(Number(x)-Number(y))});
body.append(...rows);
document.querySelectorAll('th').forEach(t=>t.removeAttribute('aria-sort'));
b.parentElement.setAttribute('aria-sort',dir===1?'ascending':'descending');
});
</script>"""


def publish(root, quiet=False):
    cut = stamp(now())
    rows, meta = read(root / "pipeline.sqlite", cut)
    target = root / "factors.html"
    tmp = root / ("factors." + str(os.getpid()) + ".tmp")
    tmp.write_text(render(rows, meta, cut), encoding="utf-8")
    tmp.replace(target)
    if not quiet:
        print(target, len(rows), "家公司", sum(bool(x["events"]) for x in rows), "家点名", meta)
    return target
