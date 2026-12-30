"""Select an observation basket and keep follow-up news in one episode."""

import datetime as dt
from sources import stamp, yahoo
from research import key


def select_universe(card, limit=5):
    if type(limit) != int or not 0 <= limit <= 50:
        raise ValueError("扩展层数量应介于 0 和 50")
    amounts = {}
    for b in card["boards"]:
        for s, pair in b.get("member_stats", {}).items():
            a, m = pair
            amounts[s] = (a or 0, m or 0)
    stale = {s for b in card["boards"] for s in b.get("stale_members", [])}
    selected = []
    extension = []
    for x in card["universe"]:
        if x["reason"] != "板块成分":
            x["layer"] = "core"
            selected.append(x)
        else:
            x["layer"] = "snapshot"
            extension.append(x)
    # Equal weight on turnover rank and size rank. Missing values rank last.
    ranks = {x["symbol"]: 0 for x in extension}
    for j in (0, 1):
        values = sorted({amounts.get(k, (0, 0))[j] for k in ranks}, reverse=True)
        order = {v: i for i, v in enumerate(values)}
        for k in ranks:
            ranks[k] += order[amounts.get(k, (0, 0))[j]]
    ordered = sorted(extension, key=lambda x: (ranks[x["symbol"]], x["symbol"]))
    usable = [x for x in ordered if x["symbol"] not in stale]
    for x in usable[:limit]:
        x["layer"] = "extension"
        selected.append(x)
    card["universe"] = selected + [x for x in ordered if x["layer"] == "snapshot"]
    card["tracked"] = [x["symbol"] for x in selected]
    card["unsupported"] = [s for s in card["tracked"] if yahoo(s) is None]
    if extension:
        fields = [
            label
            for j, label in enumerate(("成交额", "市值"))
            if any(amounts.get(k, (0, 0))[j] > 0 for k in ranks)
        ]
        card["extension_basis"] = (
            "按"
            + "、".join(fields)
            + "排名"
            + ("之和" if len(fields) > 1 else "")
            + "，缺项靠后，同分按代码"
            if fields
            else "缺排名数据，按代码取样"
        )


def tracking_rows(card):
    picks = {v["symbol"] for v in card.get("council", {}).get("answers", {}).values() if v.get("symbol")}
    if "tracked" not in card:
        select_universe(card)
    return [
        dict(x, layer="model") if x["layer"] == "snapshot" else x
        for x in card["universe"]
        if x["layer"] != "snapshot" or x["symbol"] in picks
    ]


def idle_days(last, today, sessions=None):
    if sessions is not None:
        return sum(last < dt.date.fromisoformat(d) < today for d in set(sessions))
    return sum((last + dt.timedelta(days=i)).weekday() < 5 for i in range(1, (today - last).days))


def episodes(db, result, cfg):
    """Treat the configured number of wholly silent sessions as an episode boundary."""
    today = stamp(result["at"]).date()
    days = cfg.get("episode_silence", 3)
    if type(days) != int or days < 1:
        raise ValueError("行情段间隔应为正数")
    sessions = cfg.get("session_days") or result.get("session_days")
    if sessions and (
        not all(isinstance(d, str) for d in sessions)
        or max(sessions) < (today - dt.timedelta(days=7)).isoformat()
    ):
        sessions = None
    db.execute(
        "CREATE TABLE IF NOT EXISTS episodes(topic TEXT PRIMARY KEY, gid TEXT, opened TEXT, last_day TEXT)"
    )
    with db:
        db.execute("BEGIN IMMEDIATE")
        for card in result["cards"]:
            topic = card["topic"]
            row = db.execute(
                "SELECT gid,opened,last_day FROM episodes WHERE topic=?", (topic,)
            ).fetchone()
            if row and row[2] > str(today):
                raise ValueError("行情段禁止倒序写入")
            source_day = max([stamp(e.get("signal_at", e["seen"])).date() for e in card["evidence"]] + [dt.date.min])
            if card["basis"] != "事件先行":
                source_day = today
            last = dt.date.fromisoformat(row[2]) if row else today
            precise = sessions if sessions and min(sessions) <= str(last) else None
            new = not row or (source_day > last and idle_days(last, source_day, precise) >= days)
            if new:
                opened = result["at"]
                gid = key(["episode-v2", topic, opened])[:20]
                last = source_day
            else:
                gid, opened = row[:2]
                last = max(last, source_day)
            db.execute(
                "INSERT OR REPLACE INTO episodes VALUES(?,?,?,?)", (topic, gid, opened, str(last))
            )
            card.update(
                group=gid,
                episode_open=opened,
                active_through=str(last),
                calendar="交易日序列" if precise else "工作日近似",
            )
