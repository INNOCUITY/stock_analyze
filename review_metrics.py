"""Frozen holdout preparation, multilabel recall, and an observation-day audit."""

from pathlib import Path
import argparse, os, re
import desk, research, sources

MARKET_POS = re.compile(
    r"股价|涨幅|跌幅|涨停|跌停|A股|港股|美股|纳斯达克|标普|道指|恒生|沪指|深成|创业板|科创|板块|概念|"
    r"市值|营收|利润|净利|财报|业绩|预告|回购|增持|减持|定增|重组|并购|收购|上市|IPO|招股|聆讯|"
    r"发行|分红|订单|合同|中标|获批|专利|出口|关税|制裁|实体清单|监管|处罚|罚款|立案|调查|降息|加息|"
    r"央行|利率|CPI|PMI|GDP|非农|通胀|融资|估值|市盈率|ETF|基金|券商|投行|美元|美债|原油|黄金|"
    r"期货|库存|销量|产能|芯片|半导体|人工智能|大模型|算力|机器人|新能源|储能|电池|光伏|医药|"
    r"创新药|疫苗|航运|银行|保险|地产|消费|电商|广告|订阅|付费"
)
MARKET_NEG = re.compile(
    r"交通措施|交通管制|封路|道路|巴士|避寒中心|民政事务总署|康文署|郊野|狗隻|公園|公园|藝趣坊|"
    r"体育活动|马拉松|赛马|跑马地|防火|环保署|检控|食物|防腐剂|牌照|天气|台风|暴雨|疫苗接種|接种"
)


def market_relevant(title, themes=None, books=None):
    if MARKET_NEG.search(title):
        return False
    if themes is not None and research.lookup(title, themes, books):
        return True
    return bool(MARKET_POS.search(title))


def distinct_titles(events):
    # Deduplicate common cross-source rewrites, keeping the original frozen ID.
    seen = set()
    for item in events:
        if item.get("local_excerpt"):
            continue
        title = item["title"].lower().translate(str.maketrans("幣兌間價匯銀創報點東漲", "币兑间价汇银创报点东涨"))
        title = re.sub(r"^(?:财联社|新华社|中新社|证券时报|同花顺|东方财富)(?:\d+月\d+日)?(?:讯|电)?", "", title)
        title = re.sub(r"[^a-z0-9一-鿿]", "", title)
        day = (item.get("published") or item["seen"])[:10]
        if "中间价" in title and re.search(r"人民币兑美元|美元兑人民币|人民币对美元", title):
            title = "人民币美元中间价"
        k = (day, title)
        if k not in seen:
            seen.add(k)
            yield item


def sample(folder, out, count=30, market_only=False):
    desk.verify(folder)
    snapshot = desk.load(folder / "snapshot.json")
    events = research.documents(snapshot, historical=True)
    events = list(distinct_titles(events))
    if market_only:
        graph = desk.load(sources.ROOT / "themes.json")
        books = sources.catalogue(graph)
        events = [e for e in events if market_relevant(e["title"], graph, books)]
    if len(events) < count or count < 1:
        raise ValueError("去重线索不足")
    tag = "holdout-v3" if market_only else "holdout-v3-general"
    rows = sorted(events, key=lambda e: research.key([tag, e["id"]]))[:count]
    items = [dict(id=e["id"], title=e["title"], source=e["source"], link=e["link"]) for e in rows]
    record = dict(version=tag, snapshot=research.key(desk.verify(folder)), items=items)
    # The hash binds the evidence, not the independent answers.
    out.mkdir(parents=True, exist_ok=False)
    desk.write(out / "questions.json", dict(record, digest=research.key(record)))
    desk.write(out / "labels.json", {e["id"]: None for e in items})
    print(len(items), "条已冻结，标签为空。独立标注时填写主题数组，确无主题填 []。")


def grade(labels, predictions):
    if not labels or set(labels) != set(predictions):
        raise ValueError("留出集编号不一致")
    tp = fp = fn = secondary = secondary_hits = 0
    for i, truth in labels.items():
        pred = predictions[i]
        for v in (truth, pred):
            if (
                not isinstance(v, list)
                or not all(isinstance(t, str) and t.strip() for t in v)
                or len(set(v)) != len(v)
            ):
                raise ValueError("缺独立标注或含重复标签")
        tp += len(set(pred) & set(truth))
        fp += len(set(pred) - set(truth))
        fn += len(set(truth) - set(pred))
        secondary += len(truth[1:])
        secondary_hits += len(set(pred) & set(truth[1:]))
    return dict(
        n=len(labels),
        tp=tp,
        fp=fp,
        fn=fn,
        precision=tp / (tp + fp) if tp + fp else None,
        recall=tp / (tp + fn) if tp + fn else None,
        secondary_recall=secondary_hits / secondary if secondary else None,
    )


def frozen(folder, out):
    questions = desk.load(out / "questions.json")
    digest = questions.pop("digest")
    if digest != research.key(questions) or research.key(desk.verify(folder)) != questions["snapshot"]:
        raise ValueError("题目或基线改变")
    snapshot = desk.load(folder / "snapshot.json")
    originals = {e["id"]: e for e in research.documents(snapshot, historical=True)}
    rows = []
    for q in questions["items"]:
        e = originals.get(q["id"])
        if not e or any(q[k] != e[k] for k in ("title", "source", "link")):
            raise ValueError("题目与原始素材不一致")
        rows.append(e)
    if len({e["id"] for e in rows}) != len(rows) or not rows:
        raise ValueError("题库为空或含重复编号")
    return digest, snapshot["at"], rows


def evaluate_frozen(folder, out, cfg, root, execute=False):
    import routing, council, sqlite3, uuid
    from contextlib import closing
    digest, at, rows = frozen(folder, out)
    # Old snapshots lack ingestion metadata. Only allow explicit per-snapshot opt-in.
    approved = research.key(desk.verify(folder)) in cfg.get("legacy_feed_snapshots", [])
    for i, e in enumerate(rows):
        if approved and not e.get("origin") and e["source"] in set(cfg.get("feeds", {})) | {
                "财联社电报", "东方财富快讯", "同花顺快讯", "商务部发言人", "外交部发言人",
                "白宫总统行动", "美国联邦公报 BIS", "DefiLlama"}:
            e = dict(e, origin="builtin")
        rows[i] = desk.reauthorize(e, cfg)
        rows[i].pop("summary", None)  # identical title-only task for both systems
    blocked = [e["id"] for e in rows if not council.allowed(e,cfg)]
    print("题数",len(rows),"禁止外发",len(blocked),"待授权来源",sorted({e["source"] for e in rows if e["id"] in blocked}))
    if not execute:
        return
    if blocked:
        raise ValueError("存在未授权或本地摘录，不调用模型")
    graph = desk.load(sources.ROOT / "themes.json")
    data = dict(at=at, boards=[], errors=[], events=rows)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(council.ledger_file(cfg, root), timeout=15)) as db:
        routes = routing.classify(db, data, graph, cfg)
    record = dict(holdout=digest, graph=research.key(graph), routes=routes, triage=data["triage"],
                  errors=data["errors"], settings=desk.settings_hash(cfg), code=desk.code_hash(),
                  finished=sources.now())
    path = out/("evaluation-"+uuid.uuid4().hex[:12]+".json")
    desk.write(path, dict(record,digest=research.key(record)))
    print(path,"模型覆盖",len(routes),"/",len(rows))
    if len(routes) != len(rows):
        raise ValueError("仅记录部分结果，不报告完整召回率")
    return path


def holdout_predictions(folder, out, run):
    digest, _, items = frozen(folder, out)
    questions = {"items":items}
    graph = desk.load(sources.ROOT / "themes.json")
    books = sources.catalogue(graph)
    keys = {q["id"] for q in questions["items"]}
    preds = {q["id"]: research.lookup(q["title"], graph, books) for q in questions["items"]}
    if run:
        if run.is_file():
            snap = desk.load(run)
            if (snap.pop("digest") != research.key(snap) or snap.get("holdout") != digest
                    or snap.get("graph") != research.key(graph)):
                raise ValueError("模型结果与冻结版本不一致")
        else:
            desk.verify(run)
            snap = desk.load(run / "snapshot.json")
        routed = snap.get("routes", {})
        if not keys <= set(routed):
            raise ValueError("模型未覆盖所有题目，不能报告完整召回率")
        for code in keys:
            preds[code] = list(dict.fromkeys(preds[code] + routed[code]["topics"]))
    return preds


def ratio(a, b):
    return round(a / b, 4) if b else None


def metrics(s, r):
    audit = s.get("quote_audit", {})
    count = len(audit.get("history", {}))
    direct = sum(not x.get("recovered_at") for x in audit.get("chosen", {}).values())
    triage = s.get("triage", {})
    batches = triage.get("batches", [])
    eligible = [b for b in s["boards"] if b.get("history_requested") and (b.get("pct") or 0) > 0]
    votes = [c for c in r["cards"] if c.get("council", {}).get("answers", {}).get("gpt")]
    return dict(
        at=s["at"],
        quotes=count,
        direct=ratio(direct, count),
        direct_count=direct,
        unverified_daily=sum(
            x.get("basis") == "day_unconfirmed" for x in audit.get("chosen", {}).values()
        ),
        failed_batches=sum(bool(b.get("error") or b.get("rejected")) for b in batches),
        board=s.get("board_source"),
        proxy_scored=ratio(sum(research.risk(b)[0] is not None for b in eligible), len(eligible)),
        proxy_positive_boards=len(eligible),
        news=r["n_events"],
        unmapped=len(r["unmapped"]),
        unresolved=ratio(len(r["unmapped"]), r["n_events"]),
        triage_eligible=triage.get("eligible"),
        triage_resolved=triage.get("resolved"),
        blocked=triage.get("blocked"),
        batch_fail=ratio(sum(bool(b.get("error") or b.get("rejected")) for b in batches), len(batches)),
        batches=len(batches),
        month_cny=r.get("month_cny", {}),
        gpt_reviewed=len(votes),
        errors=s.get("errors", []),
    )


def early_hits(early, boards):
    """Only score an available full closing list and published morning cards."""
    if early is None or len(boards) < 10:
        return None
    leaders = sorted(boards, key=lambda row: -row["pct"])[:10]
    return dict(hits=sum(bool(set(row["topics"]) & early) for row in leaders), denominator=10)


def settlement_coverage(scores):
    latest = {}
    for report in scores:
        run = report["run"]
        if run not in latest or report["at"] > latest[run]["at"]:
            latest[run] = report
    matched = sum(len(x["results"]) for x in latest.values())
    missing = sum(sum(v != "not_mature" for v in x["issues"].values()) for x in latest.values())
    return dict(
        runs=len(latest),
        matched=matched,
        unresolved=missing,
        coverage_excluding_known_immature=ratio(matched, matched + missing),
    )


def dashboard(root, score_files=()):
    baseline = desk.load(root / "baseline.json") if (root / "baseline.json").exists() else {}
    probes = []
    for f in root.glob("probe-*.json"):
        x = desk.load(f)
        digest = x.pop("digest", None)
        if x.get("all_remote_ok") and digest == research.key(x):
            probes.append(x)
    batches = []
    days = {}
    versions = {}
    run_ids = set()
    for f in sorted(root.glob("20*-*")):
        if f.name in baseline:
            continue
        run_ids.add(research.key(desk.verify(f)))
        s = desk.load(f / "snapshot.json")
        r = desk.load(f / "research.json")
        row = metrics(s, r)
        gate = any(
            p["settings"] == r["settings"] and p["code"] == r["code"] and p["finished"] < s["at"]
            for p in probes
        )
        row["eligible_for_observation"] = gate and bool(row["batches"] and row["triage_resolved"])
        from price_sources import closing

        end, kind = closing("CN", sources.stamp(r["finished"]).date())
        row["eligible_for_observation"] = bool(
            row["eligible_for_observation"] and end and kind != "weekday_estimate"
        )
        version = research.key([r["code"], r["settings"], r["graph"]])
        day = r["finished"][:10]
        row["version"] = version[:12]
        daily = days.setdefault((day, version), {"morning": None, "close": [], "markets": []})
        daily["markets"].append(row)
        if r["finished"][11:16] < "10:00":
            if daily["morning"] is None:
                daily["morning"] = set()
            for c in r["cards"][: r["max_cards"]]:
                daily["morning"].add(c["topic"])
                daily["morning"].update(b["name"] for b in c["boards"] if b.get("market") == "CN")
        if end and kind != "weekday_estimate" and s.get("board_source") in ("eastmoney", "sina"):
            ranks = [
                b
                for b in s["boards"]
                if b.get("market") == "CN"
                and not b.get("watch_only")
                and b.get("observed")
                and sources.stamp(b["observed"]) >= end
                and b.get("pct") is not None
            ]
            if len(ranks) >= 10:
                daily["close"] = [
                    dict(pct=b["pct"], topics=[b["name"]] + research.lookup(b["name"], s["themes"]))
                    for b in ranks
                ]
        batches.append(row)
    for (day, version), v in days.items():
        rows = v["markets"]
        attempts = [row for row in rows if row.get("board") is not None]
        versions.setdefault(version[:12], {})[day] = dict(
            top10_before_1000=early_hits(v["morning"], v["close"]),
            eastmoney_selected=ratio(sum(r["board"] == "eastmoney" for r in attempts), len(attempts)),
            direct_coverage=ratio(sum(r["direct_count"] for r in rows), sum(r["quotes"] for r in rows)),
            batch_failure=ratio(sum(r["failed_batches"] for r in rows), sum(r["batches"] for r in rows)),
            provisional=sum(r["unverified_daily"] for r in rows),
            post_triage_unmapped=next(
                (r["unresolved"] for r in reversed(rows) if r["triage_resolved"]), None
            ),
            latest_month_spend=rows[-1]["month_cny"],
        )
    scores = [desk.load(x) for x in score_files]
    if any(x["run"] not in run_ids for x in scores):
        raise ValueError("结算结果与当前观察目录不一致")
    return dict(
        daily_by_version=versions,
        settlement=settlement_coverage(scores),
        baselines=len(baseline),
        probes=len(probes),
        batches=batches,
        observation_candidates=sorted({x["at"][:10] for x in batches if x["eligible_for_observation"]}),
    )


def rule_coverage(folder, holdout):
    """Rule-only hit rate on the frozen holdout; labels are not required."""
    questions = desk.load(holdout / "questions.json")
    graph = desk.load(sources.ROOT / "themes.json")
    books = sources.catalogue(graph)
    rows = []
    for q in questions["items"]:
        hit = research.lookup(q["title"], graph, books)
        rows.append(dict(id=q["id"], title=q["title"], topics=hit))
    total = len(rows)
    return dict(
        n=total,
        matched=sum(bool(x["topics"]) for x in rows),
        unmatched=[x for x in rows if not x["topics"]],
        rows=rows,
    )


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["sample", "grade", "dashboard", "coverage", "eval-holdout"])
    cli.add_argument("--config", type=Path, default=sources.ROOT/"config.json")
    cli.add_argument("--allow-model-calls", action="store_true")
    cli.add_argument("--folder", type=Path)
    cli.add_argument("--holdout", type=Path, default=sources.ROOT / "private/holdout")
    cli.add_argument("--model-run", type=Path)
    cli.add_argument("--root", type=Path, default=sources.ROOT / "runs/forward")
    cli.add_argument("--score-files", nargs="+", type=Path, default=[])
    cli.add_argument("--market-only", action="store_true", help="只保留与市场相关的标题")
    args = cli.parse_args()
    if args.mode == "coverage":
        print(sources.dump(rule_coverage(args.folder, args.holdout)))
    elif args.mode == "dashboard":
        print(sources.dump(dashboard(args.root, args.score_files)))
    elif not args.folder:
        cli.error("需要提供基线批次 --folder")
    elif args.mode == "eval-holdout":
        evaluate_frozen(args.folder, args.holdout, desk.load(args.config), args.root, args.allow_model_calls)
    elif args.mode == "sample":
        sample(args.folder, args.holdout, market_only=args.market_only)
    else:
        answer = desk.load(args.holdout / "labels.json")
        print(
            sources.dump(grade(answer, holdout_predictions(args.folder, args.holdout, args.model_run)))
        )
