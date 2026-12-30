"""Company-level review built from local, timestamped data only."""

import datetime as dt
import json, re, sys, subprocess, os, math
from concurrent.futures import ThreadPoolExecutor
import event_stream as es, pipeline_queue as pq, market_watch as mw, desk, research, sources, price_sources as px, fundamentals
from sources import ROOT, now, stamp, dump, market
from pathlib import Path

import contracts, sectors, company_study

# A-share quarterly reports age out in ~7 months; HK/US annual statements legitimately lag a year.
STALE_DAYS = {"CN": 210, "HK": 450, "US": 450}
NEGATIVE_ALERT = re.compile(
    r"立案调查|被立案|涉嫌信息披露违法|监管函|警示函|行政处罚|终止上市|退市风险警示|"
    r"实施其他风险警示|违规担保|资金占用|账户冻结|股份被冻结|股东.*减持|减持计划|"
    r"减持不超|业绩预亏|由盈转亏|大幅下修",
    re.I,
)


def cached(db, kind, age, read):
    item = db.execute("SELECT at,detail FROM status WHERE job=?", (kind,)).fetchone()
    if item and (stamp(now()) - stamp(item["at"])).total_seconds() < age:
        return json.loads(item["detail"])
    try:
        data = read()
        if data is None:
            raise ValueError()
        es.status(db, kind, data)
        es.status(db, kind + "_errors", {})
        return data
    except Exception as ex:
        es.status(db, kind + "_errors", dict(error=type(ex).__name__))
        return json.loads(item["detail"]) if item else None


def isolated(kind):
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "PATH",
            "HOME",
            "LANG",
            "HTTPS_PROXY",
            "https_proxy",
            "NO_PROXY",
            "SSL_CERT_FILE",
            "TMPDIR",
        )
    }
    p = subprocess.run(
        [sys.executable, "-B", str(Path(__file__).resolve()), kind],
        cwd=ROOT,
        env=env,
        capture_output=True,
        timeout=45,
        check=True,
    )
    return json.loads(p.stdout.decode().strip().splitlines()[-1])


def extra_data(db):
    names = cached(db, "share_names", 86400, lambda: isolated("names")) or {}
    orders = (
        cached(
            db,
            "orders",
            14400,
            lambda: sources.poll("orders", timeout=45, payload=dict(days=30), logdir=es.HOME),
        )
        or []
    )
    at = stamp(now())
    private = ROOT / "private" / "contracts.local.json"
    if private.is_file():
        orders = orders + [contracts.validate(r, at) for r in json.loads(private.read_text())]
    for item in orders:
        names.setdefault(item["code"], item["name"])
    return names, contracts.current(orders, at)


def pick(book, title, names):
    direct = pq.mentions(title, book)
    # Only promote a unique explicit company prefix, never fuzzy-search industry names.
    first = re.match(r"^(?:【)?([^：:】]{2,15})[：:】]", title)
    more = [
        s for s, name in names.items() if first and name == first[1] and fundamentals.valid_code(s)
    ]
    if len(more) == 1 and more[0] not in direct:
        direct.insert(0, more[0])
    if not direct:
        # A wire bulletin may name the company without the 简称： prefix. Accept one unique hit only.
        hits = [
            s
            for s, name in names.items()
            if len(name) >= 3 and name in title and fundamentals.valid_code(s)
        ]
        if len(hits) == 1:
            direct.append(hits[0])
    peers = []
    for m in ("CN", "HK", "US"):
        if not any(market(s) == m for s in direct):
            choice = next((s for s in book if market(s) == m), None)
            if choice:
                peers.append(choice)

    def label(s):
        value = book.get(s) or names.get(s) or s
        return value[0] if isinstance(value, (list, tuple)) else value

    return {s: dict(name=label(s), named=s in direct) for s in (direct + peers)[:3]}


def daily(cfg, syms):
    data = px.daily({"selection": {s: [] for s in syms}}, cfg, False, es.HOME)
    audit = data["quote_audit"]
    chosen = audit["chosen"]
    out = {}
    for provider, bases in data["provider_benchmarks"].items():
        local = {
            s: series
            for s, series in data["bars"].items()
            if chosen.get(s, {}).get("provider") == provider
        }
        metrics = research.quantify(
            dict(local, **bases), data["benchmarks"], stamp(now()), audit.get("expected")
        )
        for s in local:
            if s not in metrics:
                continue
            b = data["benchmarks"][market(s)]
            uncertain = chosen[s].get("basis") == "day_unconfirmed" or any(
                r.get("provider") == provider and r.get("basis") == "day_unconfirmed"
                for r in audit.get("history", {}).get(b, [])
            )
            out[s] = dict(metrics[s], provider=provider, uncertain=uncertain)
    return out


def evidence(db, cfg, syms):
    at = stamp(now())
    targets = {s: px.expected(market(s), at)[0] for s in syms}
    result = {s: {} for s in syms}
    with ThreadPoolExecutor(4) as pool:
        requests = {}
        for k in ("financials", "pe", "pb", "daily"):
            missing = []
            for s in syms:
                old = db.execute(
                    "SELECT * FROM research_data WHERE kind=? AND symbol=? AND cut=?",
                    (k, s, targets[s]),
                ).fetchone()
                if old:
                    val = json.loads(old["data"])
                    if (at - stamp(old["obtained"])).total_seconds() < (
                        900 if "error" in val else 10800
                    ):
                        result[s][k] = val
                        continue
                missing.append(s)
            if not missing:
                continue
            f = (
                pool.submit(daily, cfg, missing)
                if k == "daily"
                else pool.submit(
                    sources.poll,
                    "company",
                    timeout=70,
                    logdir=es.HOME,
                    payload={"kind": k, "symbols": missing},
                )
            )
            requests[f] = k, missing
        for f, (k, missing) in requests.items():
            try:
                rows = f.result()
                if not isinstance(rows, dict):
                    raise ValueError()
            except Exception as ex:
                rows = {s: {"error": type(ex).__name__} for s in missing}
            with db:
                for s in missing:
                    v = rows.get(s) or {"error": "unavailable"}
                    if k == "daily" and v.get("asof") != targets[s]:
                        v = {"error": "unaligned"}
                    result[s][k] = v
                    db.execute(
                        "INSERT OR REPLACE INTO research_data VALUES(?,?,?,?,?)",
                        (k, s, targets[s], now(), dump(v)),
                    )
    return result


def price_reaction(db, s, seen, cut):
    """Daily change from the previous close, sampled after intake. Not event P&L."""
    m = market(s)
    r = db.execute("SELECT detail,at FROM status WHERE job=?", ("quotes_" + m,)).fetchone()
    if not r or stamp(r["at"]) > cut:
        return None
    data = json.loads(r["detail"])
    b = sources.BENCHMARKS[m]
    if s not in data or b not in data:
        return None
    t, u = [stamp(data[x][0]) for x in (s, b)]
    if (
        not mw.trading(m, t)
        or not mw.trading(m, u)
        or min(t, u) < seen
        or max(t, u) > cut
        or (cut - min(t, u)).total_seconds() > 150
    ):
        return None
    return dict(asof=min(t, u).isoformat(), pct=data[s][1], excess=round(data[s][1] - data[b][1], 2))


def aligned(v, day):
    return (
        bool(day)
        and v.get("date") == day
        and all(
            type(v.get(k)) in (int, float) and math.isfinite(v[k])
            for k in ("n", "value", "percentile")
        )
        and v["n"] >= 60
        and v["value"] > 0
        and 0 <= v["percentile"] <= 100
    )


def eligible(card):
    q = card.get("price") or {}
    return (
        card.get("named")
        and (card.get("financials") or {}).get("period_end")
        and not q.get("uncertain")
        and not q.get("provisional")
        and q.get("basis") != "day_unconfirmed"
        and any(aligned(v, q.get("asof")) for v in card.get("valuation", {}).values())
    )


def stale(f, s, cut):
    limit = 450 if f.get("src") == fundamentals.CN_SOURCE else STALE_DAYS[market(s)]
    return (cut.date() - dt.date.fromisoformat(f["period_end"])).days > limit


def direction(route, topic):
    """Per-topic direction; falls back to the primary impact for older routes."""
    return (route.get("directions") or {}).get(topic, route.get("impact", "unknown"))


def entry_phase(q, live, flags, dir_code, board_score=None):
    """Classify signal timing to separate early catalysts from crowded 'sell-the-news' traps."""
    hard = {"立案/监管/减持等硬性负面警示", "亏损", "缺有效财报", "经营现金流为负"}
    if dir_code == "down" or hard.intersection(flags or ()):
        return dict(code="avoid", label="风险规避", reason="利空方向或存在基本面/监管硬伤，规避追涨")
    q = q or {}
    res5 = q.get("residual5_pct")
    if res5 is None:
        res5 = q.get("ex5")
    ex5 = q.get("ex5")
    rsi = q.get("rsi14")
    intra = (live or {}).get("excess")
    if (
        (board_score is not None and board_score >= 70)
        or (res5 is not None and res5 >= 8.0)
        or (ex5 is not None and ex5 >= 8.0)
        or (rsi is not None and rsi >= 78)
        or (intra is not None and intra >= 4.0)
    ):
        return dict(code="crowded", label="拥挤禁追", reason="短期超额或板块热度已处高位拥挤区，防利好兑现见光死")
    if dir_code == "up" and q and not q.get("uncertain"):
        high_val = "至少一项估值居近一年正值样本前20%" in (flags or ())
        if (
            (res5 is None or -4.0 <= res5 < 3.5)
            and (ex5 is None or ex5 < 4.0)
            and (board_score is None or board_score < 50)
            and not high_val
        ):
            return dict(code="early", label="首发起爆", reason="近5日未明显抢跑且估值未过热，属早期催化观察窗口")
        if res5 is None or res5 >= -4.0:
            return dict(code="follow", label="扩散跟随", reason="趋势已启动或估值偏高，仅宜分批跟踪忌盲目追高")
    return dict(code="watch", label="观察等待", reason="多空方向待确认或前期走势偏弱，等待放量与反证核验")


def assess(s, target, info, orders, e, topic, route, cut, live=None):
    details = info["financials"]
    f = research.finance([details], cut).get(s, {}) if "error" not in details else {}
    q = info["daily"] if "error" not in info["daily"] else {}
    if q and q.get("asof") != px.expected(market(s), cut)[0]:
        q = {}
    valuation = {
        k: info[k]
        for k in ("pe", "pb")
        if aligned(info[k], q.get("asof"))
        and (not info[k].get("observed") or stamp(info[k]["observed"]) <= cut)
    }
    if f and f.get("period_end", "") and f["period_end"] >= str(cut.date()):
        f = {}
    agreements = [
        dict(o)
        for o in orders
        if o["code"] == s and o["date"] <= str(cut.date()) and stamp(o["observed"]) <= cut
    ][:4]
    for order in agreements:
        if order.get("amount") and order.get("prior_sales") and order["stage"] in ("sale", "award"):
            order["scale"] = round(order["amount"] / order["prior_sales"] * 100, 2)
    named = target["named"]
    order_hint = named and bool(re.search(pq.ORDER + "|重大项目", e["title"], re.I))
    claim = None
    if order_hint:
        title = e["title"]
        kind = "销售" if "销售合同" in title else "采购" if "采购合同" in title else ""
        stage_code = contracts.stage(kind, title)
        claim = dict(
            label=contracts.STAGES[stage_code],
            amounts=re.findall(r"[0-9.]+(?:亿|万)?(?:美元|港元|元)", title),
            signatory="子公司" if "子公司" in title else "待查公告",
        )
        if re.search("股权|产权交易|出售资产", title):
            claim["label"] = "资产交易，排除主营订单"
    stage = "仅对照同行，未确认公司敞口"
    if named:
        stage = "已点名，待查业务影响"
    if order_hint:
        stage = claim["label"] + "线索，需核对签署方和交付期"
    if named and direction(route, topic) == "down":
        stage = "先核查不利影响"
    price_note = "行情不足"
    if q:
        end = px.closing(market(s), dt.date.fromisoformat(q["asof"]))[0]
        price_note = (
            "收盘早于采集，只作基准"
            if not end or end < stamp(e["seen"])
            else "含采集前走势，不作事件归因"
        )
    flags = []
    if not f or not f.get("period_end"):
        flags.append("缺有效财报")
    elif stale(f, s, cut):
        flags.append("报告期偏旧")
    if f.get("profit") is not None and f["profit"] < 0:
        flags.append("亏损")
    if f.get("ocf_ratio") is not None and f["ocf_ratio"] < 0:
        flags.append("经营现金流为负")
    if not valuation:
        flags.append("无同日有效估值")
    elif any(v["percentile"] >= 80 for v in valuation.values()):
        flags.append("至少一项估值居近一年正值样本前20%")
    if not q or q.get("uncertain"):
        flags.append("行情或复权待核")
    elif q.get("ex5", 0) >= 5:
        flags.append("五日相对涨幅已达5个百分点")
    if live and live["excess"] >= 2:
        flags.append("盘中已明显跑赢基准")
    text_blob = e.get("title", "") + " " + e.get("summary", "")
    if (named or (target.get("name") and target["name"] in text_blob)) and NEGATIVE_ALERT.search(text_blob):
        flags.append("立案/监管/减持等硬性负面警示")
    dir_code = direction(route, topic)
    phase = entry_phase(q, live, flags, dir_code)
    test = sectors.extend(desk.load(ROOT / "themes.json"))[topic][3]
    if not named:
        short = "只观察行业联动，先确认公司业务关联"
    elif flags:
        short = "暂缓判断，先排除风险项"
    elif dir_code != "up":
        short = "缺一致正向判断，跟踪反证"
    elif phase["code"] == "crowded":
        short = "短期涨幅或热度已拥挤，严控追高防兑现"
    else:
        short = "优先核验增量催化，观察下一可交易开盘相对基准的强弱"
    check = company_study.examine(
        dict(
            quant=dict(q, provisional=q.get("uncertain")) if q else {},
            finance=dict(f, valuation=valuation) if f else {},
        ),
        [e] if named else [],
        agreements,
        None,
        cut,
    )
    if check["risks"]:
        short = "先核查风险及反证"
    return dict(
        symbol=s,
        **target,
        check=check,
        claim=claim,
        stage=stage,
        orders=agreements,
        financials=f,
        valuation=valuation,
        price=q,
        price_note=price_note,
        intraday=live,
        phase=phase,
        risks=flags,
        short=short,
        long=test,
        errors={k: v["error"] for k, v in info.items() if "error" in v}
    )


def repair(db):
    """Append at most two retries per incomplete article/topic. Never move completion times."""
    v = db.execute("SELECT detail FROM status WHERE job='share_names'").fetchone()
    names = json.loads(v[0]) if v else {}
    at = stamp(now())
    with db:
        for r in db.execute(
            """SELECT r.*,a.item,s.book,a.origin FROM reviews r JOIN stories a ON r.article=a.id
             JOIN signals s ON r.signal=s.id WHERE r.status='partial' AND r.attempts<2
             AND NOT EXISTS(SELECT 1 FROM reviews n WHERE n.article=r.article AND n.topic=r.topic
                 AND (n.attempts>r.attempts OR n.status IN ('done','queued')))
             ORDER BY r.completed DESC LIMIT 500"""
        ).fetchall():
            previously_named = any(x["named"] for x in json.loads(r["content"]))
            if previously_named:
                # Wait until the negative data cache has expired, prioritize fresh events.
                age = (at - stamp(r["completed"])).total_seconds()
                if r["origin"] != "live" or age < (960 if not r["attempts"] else 1800):
                    continue
                if (at - stamp(json.loads(r["item"])["seen"])).total_seconds() > 3600:
                    continue
            else:
                if not names:
                    continue
                data = pick(json.loads(r["book"]), json.loads(r["item"])["title"], names)
                if not any(x["named"] for x in data.values()):
                    continue
            db.execute(
                "INSERT OR IGNORE INTO reviews(id,signal,article,topic,priority,status,created,attempts) VALUES(?,?,?,?,?,'queued',?,?)",
                (
                    research.key([r["id"], "evidence"]),
                    r["signal"],
                    r["article"],
                    r["topic"],
                    r["priority"],
                    now(),
                    r["attempts"] + 1,
                ),
            )


def review(db, cfg, limit=3):
    repair(db)
    jobs = db.execute(
        """SELECT r.*,a.origin,s.origin AS signal_origin,s.book,a.item,a.votes,a.version,a.seen,a.ready FROM reviews r JOIN signals s ON r.signal=s.id
       JOIN stories a ON r.article=a.id WHERE r.status='queued' ORDER BY r.priority DESC,r.created DESC LIMIT 100"""
    ).fetchall()
    if not jobs:
        return dict(reviews=0)
    names, orders = extra_data(db)
    selected = {}
    count = 0
    for row in jobs:
        if row["topic"] in selected:
            continue
        e = json.loads(row["item"])
        selection = pick(json.loads(row["book"]), e["title"], names)
        if not selection:
            continue
        selected[row["topic"]] = row, e, selection
        if len(selected) >= limit:
            break
    syms = list(dict.fromkeys(s for _, _, book in selected.values() for s in book))
    values = {}
    for i in range(0, len(syms), 6):
        values.update(evidence(db, cfg, syms[i : i + 6]))
    for topic, (r, e, book) in selected.items():
        cut = stamp(now())
        votes = json.loads(r["votes"])
        cards = [
            assess(
                s,
                p,
                values[s],
                orders,
                e,
                topic,
                votes["route"],
                cut,
                price_reaction(db, s, stamp(r["seen"]), cut),
            )
            for s, p in book.items()
        ]
        finished = now()
        valid = [x["symbol"] for x in cards if eligible(x)]
        route = votes["route"]
        impact = (route.get("directions") or {}).get(topic, route.get("impact", "unknown"))
        # A sector-wide lead without a named company is finished research, not missing evidence.
        named = any(x["named"] for x in cards)
        sector = [] if named else [x["symbol"] for x in cards][:3]
        live = r["signal_origin"] == "live" and pq.signal_origin(r, e, r["ready"]) == "live"
        with db:
            db.execute(
                "UPDATE reviews SET status=?,content=?,completed=? WHERE id=?",
                ("done" if valid or sector else "partial", dump(cards), finished, r["id"]),
            )
            if live and 0 <= (stamp(finished) - stamp(r["seen"])).total_seconds() < 3600:
                if valid:
                    mw.freeze(db, r["signal"], finished, topic, valid, impact)
                elif sector and impact in ("up", "down"):
                    # Only a directional industry-level consensus is allowed to label a basket.
                    mw.freeze(db, r["signal"], finished, topic, sector, impact)
        count += 1
    return dict(reviews=count, symbols=len(syms), contracts=len(orders), names=len(names))


if __name__ == "__main__":
    if sys.argv[1] == "names":
        import urllib.request

        with urllib.request.urlopen(
            "https://www.cninfo.com.cn/new/data/szse_stock.json", timeout=12
        ) as f:
            table = json.load(f)["stockList"]
        mapping = {
            r["code"]: r["zwjc"]
            for r in table
            if r.get("category") == "A股" and re.fullmatch("[036][0-9]{5}", r.get("code", ""))
        }
        if len(mapping) < 1000:
            raise ValueError("empty catalog")
        print(dump(mapping))
