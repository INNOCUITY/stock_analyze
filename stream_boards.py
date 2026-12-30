"""Intraday concept-board scan, chase-risk score and local holding exposure for the stream."""

import datetime as dt
import json

import board_sources
import council
import desk
import event_stream as es
import market_watch as mw
import pipeline_queue as pq
import portfolio
import research
import sectors
import sources
from sources import ROOT, now, stamp

HOT = ("连续涨停预警", "高热", "下行异动", "上行异动", "扩散")
DEFAULT_BOOK = "private/portfolio.local.json"


def book(cfg):
    """An inline book wins; otherwise read the local file named in config. Never a remote endpoint."""
    value = cfg.get("portfolio")
    if value is None:
        # Convenience default: the local sample can be dropped in without editing config.
        value = cfg.get("portfolio_path") or (DEFAULT_BOOK if (ROOT / DEFAULT_BOOK).is_file() else None)
    if not value:
        return None
    if isinstance(value, dict) and "positions" in value:
        return value
    path = value.get("path") if isinstance(value, dict) else value
    if not isinstance(path, str) or not path:
        return None
    target = (ROOT / path).resolve()
    if ROOT.resolve() not in target.parents or not target.is_file():
        return None
    return desk.load(target)


def themes():
    """The 12 graph themes plus the 33 extended industries and industry_watch names."""
    graph = desk.load(ROOT / "themes.json")
    out = {t: list(v) for t, v in sectors.extend(graph).items()}
    for topic, items in desk.load(ROOT / "industry_watch.json").items():
        if topic not in out or not isinstance(items, dict):
            continue
        have = {x.split(" ", 1)[0] for x in str(out[topic][4]).split("|") if x}
        extra = [f"{s} {n}" for s, n in items.items() if s not in have]
        if extra:
            out[topic][4] = "|".join([str(out[topic][4]), *extra])
    return out


def cards(rows, books, signals=()):
    """One card per topic so holdings link to live boards and recent routed signals."""
    out = {}
    for x in rows:
        for t in x.get("topics") or []:
            c = out.setdefault(
                t,
                dict(
                    topic=t,
                    universe=[dict(symbol=s, reason="板块成分") for s in list(books.get(t, {}))[:10]],
                    risk_by_market={},
                ),
            )
            prev = c["risk_by_market"].get("CN") or {}
            if x.get("stage") and (x.get("score") or 0) >= (prev.get("score") or 0):
                c["risk_by_market"]["CN"] = dict(stage=x["stage"], score=x.get("score"))
    for t in signals:
        out.setdefault(
            t,
            dict(
                topic=t,
                universe=[dict(symbol=s, reason="信号主题") for s in list(books.get(t, {}))[:10]],
                risk_by_market={},
            ),
        )
    return list(out.values())


def holdings(cfg, at, board_rows=(), recent=()):
    store = book(cfg)
    if not store:
        return dict(configured=False)
    book_map = pq.books(cfg)
    summary = portfolio.analyze(
        store, dict(at=at, cards=cards(board_rows, book_map, recent)), themes(), cfg
    )
    return dict(configured=True, **summary)


def enrich(boards, provider, cfg):
    """Fetch member breadth and five-day excess for the boards worth scoring."""
    from market_data import select

    threshold = cfg.get("min_move_pct", 2.0)
    chosen = select(boards, 0 if provider == "sina" else threshold, cfg.get("max_board_details", 4))
    if not chosen:
        return []
    notes = []
    try:
        detail = sources.poll(
            "sina_details" if provider == "sina" else "details",
            payload=chosen,
            logdir=es.HOME,
            timeout=45,
        )
        notes.extend(detail.get("warnings") or [])
        for b, extra in zip(chosen, detail.get("boards") or []):
            b.update(extra)
    except Exception as exc:
        notes.append("板块详情缺失 " + type(exc).__name__)
    if provider == "sina":
        try:
            _daily, issues = board_sources.add_history(chosen, cfg, es.HOME)
            notes.extend(issues or [])
        except Exception as exc:
            notes.append("板块五日超额缺失 " + type(exc).__name__)
    return notes


def scan(db, cfg):
    at = now()
    result = dict(at=at)
    if not mw.trading("CN", stamp(at)):
        result["boards"] = "closed"
        result["holdings"] = holdings(cfg, at)
        es.status(db, "boards", result)
        return result
    graph = desk.load(ROOT / "themes.json")
    themes_ext = themes()
    books = pq.books(cfg)
    try:
        obj, provider, notes = board_sources.choose(cfg, False, es.HOME)
    except (OSError, ValueError, RuntimeError, TimeoutError) as exc:
        result.update(boards="failed", error=type(exc).__name__)
        result["holdings"] = holdings(cfg, at)
        es.status(db, "boards", result)
        return result
    muted = set(cfg.get("muted_boards", []))
    aliases = cfg.get("board_aliases", {})
    boards = [b for b in obj.get("boards") or [] if b.get("name") not in muted]
    notes = list(notes) + enrich(boards, provider, cfg)
    rows = []
    for b in boards:
        score, stage = research.risk(b)
        name = aliases.get(b.get("name"), b.get("name")) or ""
        rows.append(
            dict(
                name=b.get("name"),
                pct=b.get("pct"),
                ex5=b.get("ex5"),
                src=b.get("src"),
                score=score,
                stage=stage,
                topics=research.lookup(name, themes_ext, books)[:3],
            )
        )
    rows.sort(key=lambda x: (-(x["score"] or 0), -abs(x["pct"] or 0)))
    recent = [
        r["topic"]
        for r in db.execute(
            "SELECT topic FROM signals WHERE ready>=? GROUP BY topic",
            ((stamp(at) - dt.timedelta(hours=24)).isoformat(),),
        )
    ]
    result.update(
        boards=len(rows),
        provider=provider,
        notes=notes,
        risk=rows[:20],
        alerts=[x for x in rows if x["stage"] in HOT][:10],
        holdings=holdings(cfg, at, rows, recent),
    )
    es.status(db, "boards", result)
    return result


def deep(db, cfg, limit=1):
    """Opt-in deep review of the strongest board topic. Off unless config asks for it."""
    if cfg.get("deep_review") is not True:
        return dict(skipped="disabled")
    status = db.execute("SELECT * FROM status WHERE job='boards'").fetchone()
    if not status:
        return dict(skipped="no_boards")
    previous = json.loads(status["detail"]).get("deep_at")
    if previous and (stamp(now()) - stamp(previous)).total_seconds() < 1800:
        return dict(skipped="cooldown")
    data = json.loads(status["detail"])
    topics = [t for x in data.get("alerts", []) for t in x.get("topics") or []]
    if not topics:
        return dict(skipped="no_topic")
    topic = topics[0]
    books = pq.books(cfg)
    since = (stamp(now()) - dt.timedelta(hours=6)).isoformat()
    evidence = []
    for row in db.execute(
        "SELECT item,votes FROM stories WHERE state='done' AND seen>=? ORDER BY seen DESC LIMIT 300",
        (since,),
    ):
        route = json.loads(row["votes"])["route"]
        if topic in route["topics"]:
            item = json.loads(row["item"])
            item["_route"] = route
            evidence.append(item)
        if len(evidence) >= 5:
            break
    if not evidence:
        return dict(skipped="no_evidence")
    card = dict(
        topic=topic,
        evidence=evidence,
        boards=[],
        universe=[dict(symbol=s, reason="资料点名") for s in list(books.get(topic, {}))[:5]],
    )
    outcome = council.run(db, cfg, card, desk.load(ROOT / "themes.json"), books)
    with db:
        db.execute(
            "UPDATE status SET detail=? WHERE job='boards'",
            (sources.dump(dict(data, deep_at=now(), deep=dict(topic=topic, status=outcome["status"]))),),
        )
    return dict(topic=topic, status=outcome["status"])


def lines(summary):
    yield "h2", "概念板块与持仓敞口", ""
    text = "交易时段每 10 分钟扫描一次全市场概念板块；追高分 0–100 为启发式，不是收益预测。"
    yield "p", "", text
    for x in summary.get("alerts") or []:
        note = " · ".join(x["topics"]) or "未映射题材"
        yield "p", x["name"], f"{x['stage']} · 涨跌 {x['pct']}% · 追高分 {x['score'] or '—'} · {note}"
    held = summary.get("holdings") or {}
    if held.get("configured"):
        for kind, title, body in portfolio.lines(held):
            yield kind, title, body
