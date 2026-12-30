"""Quote-clock independent of the news queue. Local exchange dates, Shanghai audit stamps."""

import datetime as dt
from collections import defaultdict, Counter
from concurrent.futures import ThreadPoolExecutor
import json, math, re, urllib.request
import event_stream as es, pipeline_queue as pq, price_sources as px, research, settle
from sources import now, stamp, dump, market, BENCHMARKS, CN

D = dt.timedelta
# Short-term (1/3/5d) plus core medium-term swing horizons (10/20d = 2-4 weeks).
HORIZONS = (1, 3, 5, 10, 20)


def hours(m, day):
    end, how = px.closing(m, day)
    if end is None or how == "weekday_estimate":
        return []

    def at(h, minute=0):
        return dt.datetime.combine(day, dt.time(h, minute), px.zone(m))

    if m == "US" or end <= at(12):
        return [(at(9, 30), end)]
    return [(at(9, 30), at(11, 30) if m == "CN" else at(12)), (at(13), end)]


def trading(m, at):
    return any(a <= at <= b for a, b in hours(m, at.astimezone(px.zone(m)).date()))


def key(s):
    return "us" + s if market(s) == "US" else px.tencent_symbol(s)


def parse(m, raw, wanted):
    fmt = dict(CN="%Y%m%d%H%M%S", HK="%Y/%m/%d %H:%M:%S", US="%Y-%m-%d %H:%M:%S")[m]
    out = {}
    for name, body in re.findall(r'v_([a-zA-Z0-9.]+)="([^"]*)"', raw):
        x = body.split("~")
        try:
            s = wanted[name]
            if x[2].split(".")[0] != s.split(".")[0]:
                continue
            t = dt.datetime.strptime(x[30], fmt).replace(tzinfo=px.zone(m))
            p, prev, pct = map(float, (x[3], x[4], x[32]))
            if (
                all(math.isfinite(v) for v in (p, prev, pct))
                and min(p, prev) > 0
                and abs(100 * (p / prev - 1) - pct) < 0.15
            ):
                out[s] = (t, pct, p, prev)
        except (IndexError, ValueError, KeyError):
            continue
    return out


def fetch(m, group):
    wanted = {key(s): s for s in group}
    if not all(re.fullmatch(r"[a-zA-Z0-9.]+", k) for k in wanted):
        raise ValueError("code")
    with urllib.request.urlopen("https://qt.gtimg.cn/q=" + ",".join(wanted), timeout=9) as f:
        return parse(m, f.read(800000).decode("gb18030", "replace"), wanted)


def measure(db, book, m, prices, at):
    ref = prices.get(BENCHMARKS[m])
    count = 0

    def valid(t):
        return trading(m, t) and 0 <= (at - t).total_seconds() <= 150

    if not ref or not valid(ref[0]) or not trading(m, at):
        return 0
    for topic, members in book.items():
        group = sorted(s for s in members if market(s) == m)
        data = [
            prices[s]
            for s in group
            if s in prices
            and valid(prices[s][0])
            and abs((prices[s][0] - ref[0]).total_seconds()) <= 60
        ]
        if len(data) < max(2, len(group) * 0.8):
            continue
        values = [v[1] for v in data]
        pct = sum(values) / len(values)
        ex = pct - ref[1]
        breadth = sum(p > 0 for p in values) / len(values)
        hit = int(pct >= 2 and ex >= 1 and breadth >= 0.6)
        # Earliest exchange timestamp is a conservative lower bound on lead.
        tick = min([ref[0]] + [v[0] for v in data])
        digest = research.key([group, "threshold-v1"])
        db.execute(
            "INSERT OR IGNORE INTO ticks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                topic,
                m,
                str(tick.date()),
                tick.astimezone(CN).isoformat(timespec="milliseconds"),
                at.astimezone(CN).isoformat(timespec="milliseconds"),
                digest,
                len(values),
                len(group),
                pct,
                ex,
                breadth,
                hit,
            ),
        )
        count += 1
    return count


def prices(db, cfg, snapshot=False):
    book = pq.books(cfg)
    out = {}
    for m, b in BENCHMARKS.items():
        if not snapshot and not trading(m, stamp(now())):
            continue
        syms = sorted({s for group in book.values() for s in group if market(s) == m})
        values = {}
        failures = 0
        with ThreadPoolExecutor(3) as pool:
            requests = [
                pool.submit(fetch, m, [b] + syms[i : i + 38]) for i in range(0, len(syms), 38)
            ]
            for future in requests:
                try:
                    values.update(future.result())
                except Exception:
                    failures += 1
        at = stamp(now())
        target = px.expected(m, at, 0)[0]
        with db:
            num = measure(db, book, m, values, at)
            shots = {s: [t.isoformat(), v, p, prev] for s, (t, v, p, prev) in values.items()}
            es.status(db, "quotes_" + m, shots)
        out[m] = dict(
            symbols=len(syms) + 1,
            received=len(values),
            failed=failures,
            expected_close=target,
            dated=sum(str(x[0].date()) == target for x in values.values()),
            baskets=num,
            session=trading(m, at),
        )
        es.status(db, "pulse_" + m, out[m])
    return out


def next_day(m, t, entry=False):
    local = t.astimezone(px.zone(m))
    for d in range(21):
        day = local.date() + D(days=d)
        h = hours(m, day)
        if h and t < (h[0][0] if entry else h[-1][1]):
            return str(day)
    return None


def enough(m, day, times, until):
    # Max 4-minute uncovered window, with the midday break removed.
    for start, stop in hours(m, dt.date.fromisoformat(day)):
        if until <= start:
            break
        end = min(stop, until)
        sample = [start] + [t for t in times if start <= t <= end] + [end]
        if any((b - a).total_seconds() > 240 for a, b in zip(sample, sample[1:])):
            return False
    return bool(times)


def classify(m, day, ticks, alerts, cut):
    """One judgment per sector-session. Unknown coverage never counts as a success."""
    h = hours(m, dt.date.fromisoformat(day))
    if not h:
        return None
    tick = next((r for r in ticks if r["hit"]), None)
    if not tick and cut < h[-1][1]:
        return None
    end = stamp(tick["at"]) if tick else h[-1][1]
    series = [t for t in ticks if stamp(t["at"]) <= end]
    times = [stamp(t["at"]) for t in series]
    result = dict(launch=tick["at"] if tick else None, alert=bool(alerts), lead=None, deep=False)
    if not enough(m, day, times, end) or len({t["book"] for t in series}) != 1:
        return dict(result, outcome="unobserved")
    if alerts and any(a.get("watch") and a["watch"] != series[0]["book"] for a in alerts):
        return dict(result, outcome="unobserved")
    if not tick:
        return dict(result, outcome="quiet_alert" if alerts else "quiet")
    if not alerts:
        return dict(result, outcome="miss" if cut >= h[-1][1] else "pending")
    first = min(stamp(a["ready"]) for a in alerts)
    lead = (end - first).total_seconds() / 60
    if first >= end:
        return dict(result, outcome="late")

    # A non-hit sample after readiness, or a pre-open signal with a near-open first tick.
    def proven(t):
        return t < h[0][0] or any(t <= obs < end for obs in times)

    if not proven(first):
        return dict(result, outcome="ambiguous")
    result.update(
        lead=round(lead, 2),
        deep=any(
            a["completed"] and stamp(a["completed"]) < end and proven(stamp(a["completed"]))
            for a in alerts
        ),
    )
    return dict(result, outcome="early")


def audit(db, cut):
    from discovery import PRICE_NEWS

    since = (cut.date() - D(days=35)).isoformat()
    signals = defaultdict(list)
    samples = defaultdict(list)
    from pipeline_study import eligible

    completions = {}
    # A completed CN review cannot establish a lead for this topic in HK or the US.
    for row in db.execute(
        """SELECT r.signal,r.completed,r.content,a.origin,a.item,a.ready,a.seen
            FROM reviews r JOIN stories a ON a.id=r.article JOIN signals s ON s.id=r.signal
            WHERE s.origin='live' AND s.ready>=? AND r.status='done' ORDER BY r.completed""",
        (since,),
    ):
        if (
            stamp(row["completed"]) > cut
            or pq.signal_origin(row, json.loads(row["item"]), row["ready"]) != "live"
        ):
            continue
        for card in json.loads(row["content"]):
            if eligible(card):
                completions.setdefault((row["signal"], market(card["symbol"])), row["completed"])
    for r in db.execute(
        """SELECT s.*,a.item FROM signals s JOIN stories a ON s.article=a.id
           WHERE s.origin='live' AND s.ready>=?""",
        (since,),
    ):
        if PRICE_NEWS.search(json.loads(r["item"])["title"]):
            continue
        for m in {market(s) for s in json.loads(r["book"])}:
            d = next_day(m, stamp(r["ready"]))
            if d and stamp(r["ready"]) <= cut:
                group = sorted(s for s in json.loads(r["book"]) if market(s) == m)
                signals[(r["topic"], m, d)].append(
                    dict(
                        r,
                        completed=completions.get((r["id"], m)),
                        watch=research.key([group, "threshold-v1"]),
                    )
                )
    for r in db.execute(
        "SELECT * FROM ticks WHERE day>=? AND observed<=? ORDER BY at",
        (since, cut.isoformat(timespec="milliseconds")),
    ):
        samples[r["topic"], r["market"], r["day"]].append(r)
    rows = []
    for k in sorted(samples.keys() | signals.keys()):
        t, m, d = k
        item = classify(m, d, samples[k], signals[k], cut)
        if item:
            rows.append(dict(item, topic=t, market=m, day=d))
    return rows


def freeze(db, sid, ready, topic, picks, direction="unknown"):
    """Freeze direction and threshold with the entry so the record can be scored, not just described."""
    for m, bench in BENCHMARKS.items():
        sel = [x for x in picks if market(x) == m]
        if not sel:
            continue
        day = next_day(m, stamp(ready), True)
        if not day:
            continue
        episode = research.key([topic, m, day])
        # The slot is per symbol, so an 08:10 resignation notice cannot hide a 10:00 major order.
        prior = {}
        for row in db.execute("SELECT body FROM forecasts WHERE episode=?", (episode,)):
            body = json.loads(row[0])
            prior[body["symbol"]] = body
        for s in sel[:3]:
            old = prior.get(s)
            # A known direction outranks an earlier unknown one for the same symbol and day.
            if old and (old.get("direction") in ("up", "down") or direction == "unknown"):
                continue
            for h in HORIZONS:
                ident = research.key([episode, s, h])
                r = dict(
                    id=ident,
                    kind="live",
                    finished=ready,
                    topic=topic,
                    symbol=s,
                    benchmark=bench,
                    group=episode,
                    horizon=h,
                    direction=direction if direction in ("up", "down") else "unknown",
                    threshold=2.0,
                    rule="excess_pct >= threshold (up) / <= -threshold (down)",
                )
                db.execute(
                    "INSERT OR REPLACE INTO forecasts VALUES(?,?,?,?,?,?)",
                    (ident, sid, m, ready, episode, dump(r)),
                )


def evaluate(db, cfg):
    cut = stamp(now())
    pending = []
    for row in db.execute(
        """SELECT f.* FROM forecasts f LEFT JOIN labels l USING(id) WHERE l.id IS NULL ORDER BY f.ready"""
    ):
        body = json.loads(row["body"])
        m = row["market"]
        d = next_day(m, stamp(row["ready"]), True)
        if not d:
            continue
        try:
            days = px.sessions_between(m, d, px.expected(m, cut)[0])
        except ValueError:
            continue
        if len(days) >= body["horizon"]:
            pending.append(body)
    issues = {}
    labels = []
    for i in range(0, len(pending), 75):
        records = pending[i : i + 75]
        bars, meta = settle.fetch_routed(records, cfg, cut)
        labels += settle.targets(records, bars, stamp(now()), issues, meta["expected"])
    with db:
        for r in labels:
            db.execute("INSERT OR IGNORE INTO labels VALUES(?,?,?)", (r["id"], now(), dump(r)))
    result = dict(mature=len(pending), settled=len(labels), missing=dict(Counter(issues.values())))
    es.status(db, "settlement", result)
    return result
