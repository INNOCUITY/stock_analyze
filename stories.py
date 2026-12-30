"""Local, chronological story ledger. Preserve revisions and the sources of copies."""

import re
import unicodedata
from collections import Counter, defaultdict

from sources import stamp, valid_link

# Keep signed numbers and lifecycle changes even when two headlines are almost identical.
CHANGES = re.compile(
    r"拟签|签约|签署|签订|中标|落地|框架|交付|验收|量产|获批|否认|未获批|澄清|下调|上调|"
    r"大涨|大跌|上涨|下跌|增长|下降|推迟|取消|撤销|终止|暂停|恢复|未签|辟谣|否决|不再|未能|尚未|同比下降|同比增长|"
    r"\b(?:not|no|denies|raises|cuts|approves?|cancels?|delays?|rejects?|halts?|resumes?)\b",
    re.I,
)
NUMBER = re.compile(r"[+\-−]?\d+(?:\.\d+)?(?:万亿|亿元|万元|亿|万|美元|元|%|bp|bps|台|吨)?", re.I)
PREFIX = re.compile(
    r"^(?:【?(?:快讯|更新|转载|财联社|新华社|同花顺|东方财富)】?(?:\d+月\d+日)?[讯电：:丨 ]*)+"
)
NOISE = re.compile(r"[^a-z0-9\u4e00-\u9fff]")


def normalize(text):
    return PREFIX.sub("", unicodedata.normalize("NFKC", text).strip().lower())


def features(text):
    return set(NUMBER.findall(text.replace(",", ""))) | set(CHANGES.findall(text))


def grams(text):
    return {text[i : i + 3] for i in range(max(1, len(text) - 2))}


def build(events, at):
    """Replay and the daily desk use the live queue's matcher, not a second heuristic."""
    from research import key
    import event_stream as es

    rows, groups, copies = [], {}, []
    inverted = defaultdict(set)
    explicit = {}
    ids = set()
    for e in sorted(events, key=lambda r: stamp(r.get("revised") or r["seen"])):
        seen = stamp(e.get("revised") or e["seen"])
        pub = stamp(e.get("published") or e["seen"])
        if seen > at or not 0 <= (at - pub).total_seconds() <= 72 * 3600 or not valid_link(e["link"]):
            continue
        info = es.shape(e)
        clean, tokens = info[0], info[1]
        if not clean:
            continue
        # Keep the v5 reference for unchanged documents and locally authorised paraphrases.
        link = e["link"].split("#")[0]
        ident = "E" + key([link, NOISE.sub("", e["title"].lower())])[:9]
        root_id = ident
        if ident in ids or e.get("revised"):
            ident = "E" + key([ident, e["source"], clean, e.get("revised")])[:16]
        if ident in ids:
            continue
        ids.add(ident)
        facts = info[4]
        date = re.findall(r"(?:\d{4}年)?\d{1,2}月\d{1,2}日", clean)
        summary = es.norm(e.get("summary", ""))
        tag = e.get("group") if isinstance(e.get("group"), str) else ""
        if e.get("contract_code"):
            tag = "contract-" + key([e["contract_code"], e.get("contract_ref", e["title"])])
        # Candidate retrieval only. Shared topics, issuers and feed homepages do not suffice.
        options = Counter(i for token in tokens for i in inverted[token])
        parent = explicit.get(tag) if tag else None
        kind = "update" if parent is not None else None
        if parent is None:
            for i in sorted(options, reverse=True):
                prior = rows[i]
                if date and prior["date"] and date != prior["date"]:
                    continue
                if prior["tag"] and tag and prior["tag"] != tag:
                    continue
                pclean, ptokens = prior["info"][0], prior["info"][1]
                if clean != pclean and len(tokens & ptokens) < 0.19 * min(len(tokens), len(ptokens)):
                    continue
                delta = (pub - stamp(prior["item"].get("published") or prior["item"]["seen"])).total_seconds()
                if abs(delta) > 36 * 3600:
                    continue
                kind = es.match(e, prior["item"], info, prior["info"])
                if kind:
                    parent = i
                    break
        prior = rows[parent] if parent is not None else None
        gid = prior["item"]["story"] if prior else "S" + key(tag or root_id)[:14]
        group = groups.setdefault(
            gid, dict(first_seen=e["seen"], versions=set(), facts=set())
        )
        signature = (clean, frozenset(facts), e.get("summary") or "")
        version = "new"
        if prior:
            version = kind
            delta = (
                pub - stamp(prior["item"].get("published") or prior["item"]["seen"])
            ).total_seconds()
            if kind == "update" and delta < 0:
                version = "older"
            if signature in group["versions"] and (prior["item"]["link"] != e["link"] or delta <= 0):
                version = "repost"
        if version in ("repost", "older"):
            copies.append(
                dict(
                    story=gid,
                    of=prior["item"]["id"],
                    source=e["source"],
                    link=e["link"],
                    seen=e["seen"],
                    id=ident,
                )
            )
            prior["item"]["reprints"] += 1
            group["versions"].add(signature)
            continue
        delta_facts = sorted(facts - group["facts"]) if prior else e.get("revision_delta", [])
        removed = sorted(prior["facts"] - facts) if prior else []
        novelty = "increment" if delta_facts else version
        if version == "new" and e.get("revised"):
            novelty = "increment" if delta_facts else "update"
        item = dict(
            e,
            id=ident,
            published=e.get("published"),
            story=gid,
            novelty=novelty,
            first_seen=group["first_seen"],
            signal_at=seen.isoformat(),
            reprints=0,
            changes=delta_facts,
            removed=removed,
            parent=prior["item"]["id"] if prior else None,
        )
        i = len(rows)
        group["versions"].add(signature)
        group["facts"].update(facts)
        if tag:
            explicit[tag] = i
        for token in tokens:
            inverted[token].add(i)
        rows.append(dict(item=item, info=info, date=date, tag=tag, facts=facts, summary=summary))
    kept = [r["item"] for r in rows]
    counts = Counter(r["novelty"] for r in kept)
    return kept, dict(stories=len(groups), reprints=len(copies), copies=copies, **counts)


def freeze(data):
    """One cutoff for triage, company selection, research and holdout IDs."""
    data["story_cutoff"] = data["at"]
    items, summary = build(data["events"], stamp(data["at"]))
    data["story_audit"] = summary
    data["story_items"] = items
    return items
