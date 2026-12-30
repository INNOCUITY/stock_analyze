"""One durable queue for all topics. Each provider keeps its own content-addressed cache."""

import datetime as dt
import json, re, sqlite3
from contextlib import closing
import council, desk, dual_triage as dual, event_stream as es, research, sources, sectors
from sources import ROOT, stamp, now, dump


def config():
    p = ROOT / "config.local.json"
    cfg = desk.load(p if p.exists() else ROOT / "config.json")
    return dict(cfg, pipeline_daily_cap=cfg.get("pipeline_daily_cap", 5.5))


def ledger(cfg):
    path = council.ledger_file(cfg, ROOT / "runs" / "forward")
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    return sqlite3.connect(path, timeout=30)


def books(cfg):
    graph = desk.load(ROOT / "themes.json")
    # Keep every alias: 亚信集团/亚信安全, Alphabet/谷歌 are both usable for matching.
    out = {
        t: {s: list(ns) for s, ns in group.items()}
        for t, group in sources.catalogue(sectors.extend(graph)).items()
    }
    for entry in cfg.get("international_baskets", []):
        group = out.setdefault(entry["topic"], {})
        for s, n in entry["members"].items():
            names = [n] if isinstance(n, str) else list(n)
            group[s] = list(dict.fromkeys([*group.get(s, []), *names]))
    for t, items in desk.load(ROOT / "industry_watch.json").items():
        group = out.setdefault(t, {})
        for s, n in items.items():
            names = [n] if isinstance(n, str) else list(n)
            group[s] = list(dict.fromkeys([*group.get(s, []), *names]))
    return {t: out.get(t, {}) for t in dual.catalog(graph)}


ORDER = r"中标|招标|签约|供货|采购|订单|合同|框架协议|contract\b|orders?\b|awarded"


def mentions(text, book):
    low = text.lower()
    out = []
    for s, names in book.items():
        aliases = names if isinstance(names, (list, tuple)) else [names]
        if any(
            2 <= len(str(n).rstrip("H")) and str(n).rstrip("H").lower() in low for n in aliases
        ) or (len(s) >= 3 and re.search(r"(?<![A-Za-z0-9])" + re.escape(s) + r"(?![A-Za-z0-9])", text)):
            out.append(s)
    return out


def signal_origin(row, e, ready):
    from discovery import PRICE_NEWS

    origin = row["origin"]
    if origin == "live" and PRICE_NEWS.search(e["title"]):
        return "price_news"
    if origin == "live" and (stamp(ready) - stamp(row["seen"])).total_seconds() > 1800:
        return "backlog"
    return origin


def register(db, row, route, votes, ready, catalog):
    ident = row["id"]
    e = json.loads(row["item"])
    origin = signal_origin(row, e, ready)
    db.execute(
        "UPDATE stories SET state='done',ready=?,votes=?,error=NULL WHERE id=?",
        (ready, dump(votes), ident),
    )
    for topic in route["topics"]:
        book = catalog[topic]
        impact = (route.get("directions") or {}).get(topic, route.get("impact", "unknown"))
        priority = (
            4 * bool(mentions(e["title"], book))
            + 2 * bool(re.search(ORDER, e["title"], re.I))
            + int(impact != "unknown")
            + int(row["version"] == "update")
            + 10 * (origin == "live")
        )
        # A background item cannot backdate or suppress the first eligible live revision.
        group = row["cluster"]
        prior = db.execute(
            "SELECT origin FROM signals WHERE cluster=? AND topic=?", (group, topic)
        ).fetchone()
        if origin == "live" and prior and prior[0] != "live":
            group += ":live"
        priority += 2 * int(e.get("novelty") == "increment")
        # A disagreement is worth checking, behind agreement and behind named companies.
        priority -= 3 * int(route.get("agreement") == "conflict")
        sid = research.key([group, topic])
        db.execute(
            "INSERT OR IGNORE INTO signals VALUES(?,?,?,?,?,?,?,?,?,?)",
            (sid, group, topic, ident, row["seen"], ready, origin, dump(votes), priority, dump(book)),
        )
        # A revision without new numbers or stages belongs to the review already opened.
        if e.get("novelty") == "update" and db.execute(
            "SELECT 1 FROM reviews WHERE signal=?", (sid,)
        ).fetchone():
            continue
        db.execute(
            "INSERT OR IGNORE INTO reviews(id,signal,article,topic,priority,status,created) VALUES(?,?,?,?,?,'queued',?)",
            (research.key([sid, ident]), sid, ident, topic, priority, ready),
        )


def triage(db, cfg, limit=16, include_history=True):
    policy = cfg.get("personal_news", {})
    if policy.get("enabled") is not True:
        raise ValueError("请先在本机配置个人分诊")
    graph = desk.load(ROOT / "themes.json")
    catalog = books(cfg)
    stats = dict(
        checked=0, cached=0, resolved=0, routed=0, conflict=0, blocked=0, failed=0, requests=0
    )
    with closing(ledger(cfg)) as conn:
        # Active items always check each model cache in evaluate(). Avoid scanning thousands
        # of cold historical keys on every empty 15-second poll.
        last = db.execute("SELECT at FROM status WHERE job='cache_scan'").fetchone()
        if not cfg.get("cache_warmed") and (
            include_history or not last or (stamp(now()) - stamp(last[0])).total_seconds() >= 600
        ):
            stats["recovered"] = warm(db, conn, cfg, graph, catalog)
            es.status(db, "cache_scan", {"recovered": stats["recovered"]})
        while stats["checked"] < limit:
            n = min(policy.get("batch_size", 16), limit - stats["checked"])
            if not 1 <= n <= 32:
                raise ValueError("invalid batch size")
            rows = db.execute(
                """SELECT * FROM stories WHERE state='pending' AND (retry IS NULL OR retry<=?) AND (? OR origin='live')
              ORDER BY (origin='live') DESC, published DESC, seen DESC LIMIT ?""",
                (now(), include_history, n),
            ).fetchall()
            if not rows:
                break
            msgs = {}
            for row in rows:
                e = json.loads(row["item"])
                entry = dual.prepared([e], policy)
                if entry:
                    msgs[row["id"]] = entry[e["id"]]
            routes, log, answers = dual.evaluate(conn, msgs, graph, cfg)
            ready = now()
            traces = log["batches"]
            exhausted = any(t.get("error") == "budget_limit" for t in traces)
            with db:
                es.record_calls(db, "news", traces)
                for row in rows:
                    i = row["id"]
                    if i not in msgs:
                        db.execute(
                            "UPDATE stories SET state='local',error='source_policy' WHERE id=?", (i,)
                        )
                    elif i in routes:
                        votes = dict(route=routes[i], **{r: v[i] for r, v in answers.items()})
                        register(db, row, routes[i], votes, ready, catalog)
                    else:
                        delay = 1800 if exhausted else min(3600, 90 * 2 ** min(6, row["attempts"]))
                        retry = (stamp(ready) + dt.timedelta(seconds=delay)).isoformat(
                            timespec="milliseconds"
                        )
                        db.execute(
                            "UPDATE stories SET attempts=attempts+1,retry=?,error=? WHERE id=?",
                            (retry, "budget" if exhausted else "incomplete", i),
                        )
            stats["checked"] += len(rows)
            stats["cached"] += log["cached"]
            stats["resolved"] += len(routes)
            stats["routed"] += sum(1 for route in routes.values() if route["topics"])
            stats["conflict"] += sum(
                1 for route in routes.values() if route.get("agreement") == "conflict"
            )
            stats["blocked"] += len(rows) - len(msgs)
            stats["failed"] += len(msgs) - len(routes)
            stats["requests"] += sum(bool(t.get("spend_id")) for t in traces)
            print(stats, flush=True)
            es.status(db, "triage", stats)
            if exhausted:
                es.status(db, "cap", {"at": now()})
                break
            if msgs and not routes:
                break
    return stats


def recover(db, cfg):
    path = council.ledger_file(cfg, ROOT / "runs" / "forward")
    if not cfg.get("personal_news", {}).get("enabled") or not path.exists():
        return {"recovered": 0, "cache_only": True}
    # A cache-only worker may observe the shared ledger, but never writes to it.
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='dual_cache'").fetchone():
            return {"recovered": 0, "cache_only": True}
        count = warm(db, conn, cfg, desk.load(ROOT / "themes.json"), books(cfg), readonly=True)
    return {"recovered": count, "cache_only": True}


def warm(db, conn, cfg, graph, catalog, readonly=False):
    """Reconcile previously cached results first, including a kill between providers."""
    if not readonly:
        dual.setup(conn)
        conn.commit()
    rows = db.execute(
        "SELECT * FROM stories WHERE state='pending' ORDER BY (origin='live') DESC,published DESC LIMIT 2000"
    ).fetchall()
    msgs = {}
    for row in rows:
        e = json.loads(row["item"])
        prepared = dual.prepared([e], cfg["personal_news"])
        if prepared:
            msgs[row["id"]] = prepared[e["id"]]
    routes, _, answers = dual.evaluate(conn, msgs, graph, cfg, execute=False)
    ready = now()
    with db:
        for row in rows:
            i = row["id"]
            if i not in msgs:
                db.execute("UPDATE stories SET state='local',error='source_policy' WHERE id=?", (i,))
            elif i in routes:
                register(
                    db,
                    row,
                    routes[i],
                    dict(route=routes[i], **{r: v[i] for r, v in answers.items()}),
                    ready,
                    catalog,
                )
    return len(routes)
