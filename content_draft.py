"""Write a local industry-only draft. No network, verbatim evidence or securities."""

import argparse
from pathlib import Path
import os
import desk


# Only curated industry labels and mechanisms can flow into a public-facing draft.
def draft(result, themes):
    cards = result.get("cards", [])[:1]
    if not cards or cards[0]["topic"] not in themes:
        raise ValueError("无已审定的行业主题，不自动出稿")
    card = cards[0]
    name = card["topic"]
    chain, downside, verify = themes[name][1:4]
    evidence_count = len(card.get("evidence", []))
    boards = len(card.get("boards", []))
    if not boards and not evidence_count:
        raise ValueError("没有可用证据")
    lines = [
        f"# {name}｜行业观察草稿",
        "",
        f"截至 {result['at'][:10]}，工作台记录了 {evidence_count} 条线索和 {boards} 组市场观察。",
        "发稿前，请补入已获授权、经核对的原始事实与出处。",
        "",
        "## 可能的传导路径",
        "",
        chain,
        "",
        "## 相反的可能",
        "",
        downside,
        "",
        "## 如何验证",
        "",
        verify,
        "",
        "仅供研究。未经事实和授权复核，请勿发布。",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    desk.verify(args.folder)
    text = draft(desk.load(args.folder / "research.json"), desk.load(desk.ROOT / "themes.json"))
    target = desk.ROOT / "private" / ("draft-" + args.folder.name + ".md")
    target.parent.mkdir(parents=True, exist_ok=True)
    desk.save(target, text)
    print(target)
