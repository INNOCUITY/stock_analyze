"""Local append-only news intake and conservative rolling event identity."""

import datetime as dt
import json, re, sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feeds, policy_sources, sources, research, stories
from sources import ROOT, now, stamp, dump

HOME = ROOT / "runs" / "pipeline"
SCHEMA = """
CREATE TABLE IF NOT EXISTS feeds(name TEXT PRIMARY KEY, attempted TEXT, ok TEXT, count INTEGER, added INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS stories(id TEXT PRIMARY KEY, cluster TEXT, version TEXT, seen TEXT, published TEXT,
 origin TEXT, item TEXT, state TEXT, attempts INTEGER DEFAULT 0, retry TEXT, ready TEXT, votes TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS story_pending ON stories(state,origin,published);
CREATE INDEX IF NOT EXISTS story_seen ON stories(seen);
CREATE INDEX IF NOT EXISTS story_cluster ON stories(cluster);
CREATE TABLE IF NOT EXISTS signals(id TEXT PRIMARY KEY,cluster TEXT,topic TEXT, article TEXT, seen TEXT,ready TEXT,origin TEXT,
 votes TEXT,priority INTEGER,book TEXT, UNIQUE(cluster,topic));
CREATE TABLE IF NOT EXISTS reviews(id TEXT PRIMARY KEY, signal TEXT,article TEXT,topic TEXT,priority INTEGER,
 status TEXT, created TEXT, completed TEXT, content TEXT, error TEXT, attempts INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS revision_retry ON reviews(article,topic,attempts);
CREATE TABLE IF NOT EXISTS research_data(kind TEXT,symbol TEXT,cut TEXT,obtained TEXT,data TEXT, PRIMARY KEY(kind,symbol,cut));
CREATE TABLE IF NOT EXISTS ticks(topic TEXT, market TEXT,day TEXT,at TEXT,observed TEXT,book TEXT,
 count INTEGER,expected INTEGER,pct REAL,excess REAL,breadth REAL,hit INTEGER,PRIMARY KEY(topic,market,at));
CREATE INDEX IF NOT EXISTS ticks_day ON ticks(day,market);
CREATE TABLE IF NOT EXISTS forecasts(id TEXT PRIMARY KEY,signal TEXT,market TEXT,ready TEXT,episode TEXT,body TEXT);
CREATE TABLE IF NOT EXISTS labels(id TEXT PRIMARY KEY,observed TEXT,data TEXT);
CREATE TABLE IF NOT EXISTS status(job TEXT PRIMARY KEY, at TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS calls(id INTEGER PRIMARY KEY,stage TEXT,at TEXT,role TEXT,trace TEXT);
"""


def connect(path=HOME / "pipeline.sqlite"):
    if path == HOME / "pipeline.sqlite":
        HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def status(db, job, detail):
    with db:
        db.execute("INSERT OR REPLACE INTO status VALUES (?,?,?)", (job, now(), dump(detail)))


def record_calls(db, stage, traces):
    for t in traces:
        if t.get("spend_id"):
            db.execute(
                "INSERT OR IGNORE INTO calls VALUES (?,?,?,?,?)",
                (t["spend_id"], stage, t["at"], t["role"], dump(t)),
            )


def digest(e):
    # Exact raw identity includes substantive changes to policy Q&A.
    return research.key([e["source"], e["link"], e["title"], e.get("published"), e.get("summary")])


TR = str.maketrans(
    dict(
        zip(
            "網絡風險發佈資銀業訊臺幣擬後萬億數與漲價國機衛專責組實務應對計劃雲產電訊獲脅點擊購開啟變報",
            "网络风险发布资银业讯台币拟后万亿数与涨价国机卫专责组实务应对计划云产电讯获胁点击购开启变报",
        )
    )
)


def norm(t):
    t = t.lower().translate(TR)
    t = re.sub(
        r"^(?:财联社|新华社|证券时报|同花顺|东方财富)(?:\d+月\d+日)?(?:讯|电)?[，,:： ]*", "", t
    )
    return re.sub(r"[^a-z0-9一-鿿]+", "", t)


def shape(e):
    raw = e["title"]
    clean = norm(raw)
    tokens = {clean[i : i + 2] for i in range(len(clean) - 1)}
    nums = tuple(re.findall(r"[+−-]?\d+(?:\.\d+)?%?", raw))
    anchors = set(
        re.findall(
            r"[A-Za-z]{3,}|[\u4e00-\u9fff]{2,6}(?:股份|集团|银行|证券|科技|院|部|局|公司)", raw
        )
    )
    anchors.update(re.findall(r"(?:19|20)\d\d年|\d{6}(?!\d)", raw))
    facts = set(
        re.findall(
            r"中标|签约|签署|终止|取消|澄清|获批|申请|交付|下调|上调|撤回|否认|未签|辟谣|延期|修订|更正|追加|下跌|上涨|亏损|盈利",
            clean,
        )
    )
    facts.update(stories.features(stories.normalize(raw + " " + (e.get("summary") or ""))))
    return clean, tokens, nums, anchors, facts


def match(a, b, x=None, y=None):
    p, q = urlsplit(a["link"]), urlsplit(b["link"])
    same = (
        p.hostname == q.hostname
        and p.path == q.path
        and len(p.path) > 9
        and bool(re.search(r"\d{5,}|\.htm[l]?$", p.path))
    )
    x = x or shape(a)
    y = y or shape(b)
    if a.get("group") and b.get("group"):
        if a["group"] != b["group"]:
            return None
        if x[0] != y[0]:
            return "update"
    # Different dated trading bulletins should not become revisions of yesterday's bulletin.
    if not same and not a.get("group"):
        dates = [set(re.findall(r"\d{1,2}月\d{1,2}日", t["title"])) for t in (a, b)]
        if all(dates) and dates[0].isdisjoint(dates[1]):
            return None
    if x[0] == y[0]:
        if x[2] != y[2] or x[4] != y[4]:
            return "update"
        # The same source revising its own Q&A keeps the summary change as a revision.
        if same and a.get("summary") != b.get("summary"):
            return "update"
        # Two wires carrying an identical title and facts differ only by an optional digest.
        return "repost" if len(x[0]) >= 8 else None
    score = len(x[1] & y[1]) / max(1, len(x[1] | y[1]))
    overlap = len(x[1] & y[1]) / max(1, min(len(x[1]), len(y[1])))
    shared = bool(x[3] & y[3])
    conflict = x[3] and y[3] and not shared
    if same and score >= 0.2:
        return "update"
    if conflict or min(len(x[0]), len(y[0])) < 9:
        return None
    if score >= 0.64 or (overlap >= 0.91 and score >= 0.48):
        # Added clauses, numbers and changed actions require fresh analysis.
        if x[2] != y[2] or x[4] != y[4] or score < 0.76 or a.get("summary") != b.get("summary"):
            return "update"
        return "repost"
    if shared and score >= 0.45 and (x[2] != y[2] or x[4] != y[4]):
        return "update"
    return None


def accept(db, events, first=False):
    # Most polls repeat the previous page. Avoid rebuilding the rolling index in that case.
    unseen = {}
    for e in events:
        ident = digest(e)
        if not db.execute("SELECT 1 FROM stories WHERE id=?", (ident,)).fetchone():
            unseen.setdefault(ident, e)
    if not unseen:
        return 0
    events = list(unseen.values())
    recent = (stamp(events[0]["seen"]) - dt.timedelta(hours=48)).isoformat()
    window = []
    known = {}
    first_seen = {}
    versions = {}
    for row in db.execute(
        "SELECT cluster,item,origin FROM stories WHERE seen>=? ORDER BY seen DESC,rowid DESC LIMIT 6000",
        (recent,),
    ):
        item = json.loads(row["item"])
        g = row["cluster"]
        info = shape(item)
        window.append((item, info, g, row["origin"]))
        known.setdefault(g, set()).update(info[4])
        first_seen[g] = item.get("first_seen") or item["seen"]
        versions.setdefault(g, set()).add((info[0], frozenset(info[4]), item.get("summary") or ""))
    additions = 0
    with db:
        for ident, e in unseen.items():
            items = research.cluster([e], stamp(e["seen"]))
            if not items:
                continue
            e = dict(e, id=items[0]["id"])
            origin = "bootstrap" if first or not e.get("published") or e.get("date_only") else "live"
            if (
                origin == "live"
                and (stamp(e["seen"]) - stamp(e["published"])).total_seconds() > 10800
            ):
                origin = "backfill"
            es = shape(e)
            cluster = ident
            ver = "new"
            parent = None
            signature = (es[0], frozenset(es[4]), e.get("summary") or "")
            for prev, ps, g, prior in window:
                if (
                    not e.get("group")
                    and es[0] != ps[0]
                    and len(es[1] & ps[1]) < 0.19 * min(len(es[1]), len(ps[1]))
                ):
                    continue
                delta = (
                    stamp(e.get("published") or e["seen"])
                    - stamp(prev.get("published") or prev["seen"])
                ).total_seconds()
                if abs(delta) > 36 * 3600:
                    continue
                kind = match(e, prev, es, ps)
                if kind:
                    ver = kind
                    cluster = g
                    parent = prev["id"]
                    if signature in versions[g] and (prev["link"] != e["link"] or delta <= 0):
                        ver = "repost"
                    elif delta < 0 and kind == "update":
                        ver = "older"
                    if prior == "bootstrap" and ver != "update":
                        origin = "bootstrap"
                    break
            delta = sorted(es[4] - known.get(cluster, set())) if ver == "update" else []
            e.update(
                first_seen=first_seen.setdefault(cluster, e["seen"]),
                parent=parent,
                novelty="increment" if delta else ver,
                changes=delta,
            )
            known.setdefault(cluster, set()).update(es[4])
            versions.setdefault(cluster, set()).add(signature)
            state = "copy" if ver in ("repost", "older") else "pending"
            db.execute(
                "INSERT INTO stories(id,cluster,version,seen,published,origin,item,state) VALUES(?,?,?,?,?,?,?,?)",
                (ident, cluster, ver, e["seen"], e.get("published"), origin, dump(e), state),
            )
            window.insert(0, (e, es, cluster, origin))
            additions += 1
    return additions


WIRES = ("财联社电报", "东方财富快讯", "同花顺快讯")


def interval(name, at):
    # All days, including cross-market holidays. No dependence on CN trading days.
    m = at.hour * 60 + at.minute
    if name in WIRES:
        return (
            120 if 360 <= m <= 575 else (300 if m > 575 and m <= 960 or m >= 1080 or m < 360 else 600)
        )
    if name in policy_sources.SITES:
        return 600 if 360 <= m <= 575 else 900
    return 300 if 360 <= m <= 575 else (600 if m >= 1080 or m < 360 else 900)


def fetch(name, cfg):
    if name in WIRES:
        raw = sources.poll(
            "wire",
            timeout=32,
            logdir=HOME,
            payload={"source": name, "local": cfg.get("local_brief_sources", [])},
        )["events"]
    elif name == "DefiLlama":
        raw = sources.poll("hacks", logdir=HOME, timeout=25)["events"]
    elif name in policy_sources.SITES:
        raw = policy_sources.fetch(
            name, stamp(now()), summaries=name in cfg.get("store_summaries", [])
        )
    else:
        raw = list(feeds.fetch(name, cfg["feeds"][name]))
    at = now()
    output = []
    for x in raw:
        try:
            if x.get("source") != name:
                continue
            pub = x.get("published")
            zone = cfg.get("feed_timezones", {}).get(name)
            if (
                zone
                and isinstance(pub, str)
                and re.fullmatch(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?", pub)
            ):
                x = dict(
                    x,
                    published=dt.datetime.fromisoformat(pub)
                    .replace(tzinfo=ZoneInfo(zone))
                    .isoformat(),
                )
            e = sources.normal_event(
                dict(x, store_summary=name in cfg.get("store_summaries", [])), at
            )
            if e.get("published") and (stamp(at) - stamp(e["published"])).total_seconds() > 259200:
                continue
            output.append(dict(e, origin="builtin"))
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
    if not raw and name != "DefiLlama":
        raise ValueError("empty")
    return sorted(output, key=lambda x: x.get("published") or at)


def source_health(db, results, at):
    """Track consecutive failures so a dead proxy cannot look like a quiet news day."""
    previous = db.execute("SELECT detail FROM status WHERE job='source_health'").fetchone()
    old = json.loads(previous[0]) if previous else {}
    fails = dict(old.get("fails", {}))
    for name, ok in results:
        fails[name] = 0 if ok else fails.get(name, 0) + 1
    attempted = len(results)
    failed = sum(1 for _, ok in results if not ok)
    chronic = sorted(n for n, count in fails.items() if count >= 3)
    verdict = "idle"
    if attempted:
        verdict = "down" if failed == attempted else ("degraded" if failed or chronic else "ok")
    report = dict(
        at=at,
        attempted=attempted,
        failed=failed,
        chronic=chronic,
        verdict=verdict,
        fails={k: v for k, v in fails.items() if v},
    )
    status(db, "source_health", report)
    last = old.get("alerted")
    quiet = last and (stamp(at) - stamp(last)).total_seconds() < 1800
    if verdict in ("down", "degraded") and old.get("verdict") != verdict and not quiet:
        alert = (
            f"采集{verdict}：{failed}/{attempted} 源失败"
            + ("，长期失败 " + "、".join(chronic[:6]) if chronic else "")
            + "。请检查代理与网络。"
        )
        try:
            import push

            if push.send(alert):
                report["alerted"] = at
                status(db, "source_health", report)
        except Exception:
            pass
    return report


def collect(db, cfg, force=False):
    import os

    at = now()
    jobs = [*WIRES, *policy_sources.SITES, "DefiLlama", *cfg["feeds"]]
    previous = {x["name"]: x for x in db.execute("SELECT * FROM feeds")}
    running = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for n in jobs:
            if n == "SEC" and "@" not in os.getenv("RADAR_USER_AGENT", ""):
                continue
            old = previous.get(n)
            delay = interval(n, stamp(at))
            if old and old["error"]:
                delay = min(delay, 180)
            if (
                not force
                and old
                and (stamp(at) - stamp(old["attempted"])).total_seconds() < delay - 5
            ):
                continue
            running[pool.submit(fetch, n, cfg)] = n
        results = []
        for future in as_completed(running):
            n = running[future]
            old = previous.get(n)
            last = old["ok"] if old else None
            err = None
            count = added = 0
            try:
                rows = future.result()
                count = len(rows)
                added = accept(db, rows, not last)
                last = now()
            except Exception as exc:
                err = type(exc).__name__
            results.append((n, err is None))
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO feeds VALUES(?,?,?,?,?,?)",
                    (n, at, last, count, added, err),
                )
            print(n, count, added, err or "ok", flush=True)
    if results:
        source_health(db, results, now())
    return len(running)
