"""Content-addressed board membership for repeated scans within the same day."""

import re
from pathlib import Path
from llm import strict_json
from research import key
from sources import dump


def location(root, day, digest):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("成分引用无效")
    return Path(root) / "components" / day / (digest + ".json")


def artifact(root, day, digest):
    value = strict_json(location(root, day, digest).read_text(encoding="utf-8"))
    if key(value) != digest:
        raise ValueError("板块成分文件与快照不一致")
    return value


def compact(root, data, result):
    day = data["at"][:10]

    def pack(b):
        if not b.get("members"):
            return
        payload = {k: b.pop(k) for k in ("members", "member_stats") if k in b}
        digest = key(payload)
        path = location(root, day, digest)
        path.parent.mkdir(exist_ok=True, parents=True)
        try:
            with path.open("x", encoding="utf-8") as f:
                f.write(dump(payload))
        except FileExistsError:
            artifact(root, day, digest)
        b["component_ref"] = digest
        b["member_count"] = len(payload["members"])

    for b in data["boards"]:
        pack(b)
    for c in result["cards"]:
        for b in c["boards"]:
            pack(b)
        c["universe_total"] = len(c["universe"])
        c["universe"] = [x for x in c["universe"] if x["layer"] != "snapshot"]


def restore(root, snapshot):
    day = snapshot["at"][:10]
    for b in snapshot["boards"]:
        if "component_ref" in b:
            b.update(artifact(root, day, b.pop("component_ref")))
    return snapshot
