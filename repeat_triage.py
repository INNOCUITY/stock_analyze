"""Audit a verified snapshot against the local two-model topic cache. No model calls."""

import argparse
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import council
import desk
import dual_triage
import research
import sources


def replay(folder, cfg, db):
    manifest = desk.verify(folder)
    snap = desk.load(folder / "snapshot.json")
    base = desk.load(folder / "research.json")
    if not cfg.get("personal_news", {}).get("enabled"):
        raise ValueError("未启用个人分诊配置")
    events = research.documents(snap, historical=True)
    messages = dual_triage.prepared(events, cfg["personal_news"])
    graph = snap["themes"]
    routes, log, reviews = dual_triage.evaluate(db, messages, graph, cfg, execute=False)
    if log["resolved"] != len(events):
        raise ValueError("有未获准或未缓存的题目，本命令不外发、不报告完整结果")
    counts = dual_triage.score_replay(base, events, reviews, graph)
    return dict(
        snapshot=research.key(manifest),
        code=desk.code_hash(),
        settings=desk.settings_hash(cfg),
        mode="offline-review",
        baseline=snap["at"],
        reviewed=sources.now(),
        counts=counts,
        log=log,
        votes=reviews,
        routes=routes,
    )


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    cli.add_argument("--config", type=Path, default=sources.ROOT / "config.local.json")
    cli.add_argument("--ledger-root", type=Path, default=sources.ROOT / "runs/forward")
    cli.add_argument("--save", action="store_true")
    args = cli.parse_args()
    cfg = desk.load(args.config)
    dbpath = council.ledger_file(cfg, args.ledger_root)
    if not dbpath.is_file():
        raise ValueError("缺少原始分诊缓存")
    with closing(sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        result = replay(args.folder, cfg, db)
    print(json.dumps(result["counts"], ensure_ascii=False, indent=2))
    if args.save:
        dst = sources.ROOT / "private" / ("review-" + research.key(result)[:16] + ".json")
        dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        desk.write(dst, result)
        print(dst)


if __name__ == "__main__":
    main()
