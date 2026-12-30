"""Continuous research monitor. Single writer, independent acquisition and enrichment timers."""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from copy import deepcopy
import os
from pathlib import Path
import sqlite3
import time
from contextlib import closing as close_db

import briefing
import components
import council
import desk
import dual_triage
import fundamentals
import price_sources
import research
import sectors
import sources
import stories

ROOT = sources.ROOT


def timetable(at):
    t = sources.stamp(at)
    minute = 60 * t.hour + t.minute
    end, how = price_sources.closing("CN", t.date())
    trading = bool(end and how != "weekday_estimate")
    pre = trading and 360 <= minute < 570
    session = trading and (570 <= minute <= 690 or 780 <= minute <= 900)
    close = trading and 905 <= minute <= 935
    night = minute >= 1080 or minute < 360
    phase = "盘前" if pre else "盘中" if session else "收盘" if close else "隔夜" if night else "常规"
    return dict(
        phase=phase,
        wire=120 if pre else 300 if session or night else 600,
        feeds=600 if pre or night else 1200,
        orders=1200 if pre else 3600,
        boards=600 if session or close else None,
        prices=1800 if pre or close else 7200,
        finance=1800 if pre else 7200,
    )


def options(cli, **kwargs):
    opts = dict(
        mode="run",
        config=cli.config,
        out=cli.out,
        models=False,
        notify=False,
        allow_store_eval=cli.allow_store_eval,
        input=None,
        trend=[],
        watch=False,
        triage=False,
        companies=None,
        dry_run=False,
        repeat=None,
        wire=False,
        policy=False,
        rss=False,
        ak=False,
        daily=False,
        international=False,
        fundamentals=False,
        valuation=False,
        orders=False,
        hacks=False,
        sec=False,
        hot=False,
    )
    opts["pipeline_daily"] = True
    return argparse.Namespace(**dict(opts, **kwargs))


def check(cli, cfg):
    if not cli.allow_store_eval:
        raise ValueError("实时采集需要 --allow-store-eval")
    if cli.triage:
        import model_check

        policy = cfg.get("personal_news", {})
        ready = model_check.check_config(cfg)
        if (
            policy.get("enabled") is not True
            or not any(policy.get(k) for k in ("feeds", "imports", "facts"))
            or any(ready[k] for k in dual_triage.ROLES)
        ):
            raise ValueError("请配置个人分诊白名单及 DeepSeek、Kimi 两家的凭据、模型和费率")


def replay(folder, cli, cfg):
    """Use only the verified historical inputs and read-only model caches."""
    digest = research.key(desk.verify(folder))
    data = components.restore(folder.parent, desk.load(folder / "snapshot.json"))
    graph = data["themes"]
    data.update(
        kind="replay", routes={}, note="离线回放，按原始采集时间截断。不写前瞻预测，不调用模型。"
    )
    data.pop("triage", None)
    data.pop("news_reviews", None)
    items = stories.freeze(data)
    if cfg.get("personal_news", {}).get("enabled") is True:
        dbpath = council.ledger_file(cfg, folder.parent)
        if dbpath.is_file():
            with close_db(sqlite3.connect(dbpath.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                messages = dual_triage.prepared(items, cfg["personal_news"])
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='dual_cache'").fetchone():
                    routes, log, reviews = dual_triage.evaluate(
                        db, messages, graph, cfg, execute=False
                    )
                    log["blocked"] = len(items) - len(messages)
                    data.update(routes=routes, triage=log, news_reviews=reviews)
    result = research.make(data, graph, cfg)
    result.update({k: data[k] for k in ("kind", "note", "stats", "errors", "at")})
    if "triage" in data:
        result["triage"] = data["triage"]
    result.update(max_cards=cfg["max_cards"], source_digest=digest, code=desk.code_hash())
    dest = cli.out / "replay" / ("v6-" + research.key([digest, result])[:12])
    md, html = briefing.render(result)
    dest.mkdir(parents=True, exist_ok=True)
    for name, content in (
        ("brief.html", html),
        ("brief.md", md),
        ("research.json", sources.dump(result) + "\n"),
        ("stories.json", sources.dump(data["story_audit"]) + "\n"),
    ):
        path = dest / name
        if not path.exists():
            desk.save(path, content)
        elif path.read_text(encoding="utf-8") != content:
            raise ValueError("回放输出已更改")
    print(
        dest / "brief.html",
        result["story_audit"],
        "共同缓存",
        data.get("triage", {}).get("cached", 0),
        "主题",
        len(result["cards"]),
        "有候选",
        sum(bool(c["tracked"]) for c in result["cards"]),
    )
    return dest


def pull(task, cli, cfg, symbols):
    if task == "finance":
        data = dict(errors=[], stats={}, finance=[], events=[], at=sources.now())
        fundamentals.collect(data, cfg, symbols, cli.out / "logs", valuation=True)
        return data
    flags = {
        "wire": dict(wire=True),
        "feeds": dict(rss=True, policy=True),
        "prices": dict(daily=True, companies=symbols or None),
        "orders": dict(orders=True),
        "boards": dict(ak=True),
    }
    return sources.collect(cfg, options(cli, **flags[task]))


def assemble(cache, changed, now, cfg):
    """Never carry board pulses into a different session, or old bars past their target."""
    cut = sources.stamp(now)
    data = dict(
        at=now,
        kind="live",
        bars={},
        benchmarks={},
        finance=[],
        boards=[],
        orders=[],
        events=[],
        stats={},
        errors=[],
        note="",
        collection=dict(phase=timetable(now)["phase"], refreshed=sorted(changed), asof={}),
    )
    notes = []
    for task, part in cache.items():
        age = (cut - sources.stamp(part["at"])).total_seconds()
        if age < 0:
            continue
        data["collection"]["asof"][task] = part["at"]
        data["errors"].extend(part["errors"])
        if task in changed:
            data["events"].extend(part.get("events", []))
        if task == "boards" and (age > 900 or not timetable(now)["boards"]):
            continue
        if task == "prices":
            targets = part.get("quote_audit", {}).get("expected", {})
            grace = cfg.get("price_routing", {}).get("grace_minutes", 15)
            if any(v["date"] != price_sources.expected(m, cut, grace)[0] for m, v in targets.items()):
                data["errors"].append("收盘日已切换，等待更新行情")
                continue
        if task in ("finance", "orders") and age > 86400:
            continue
        for k in (
            "boards",
            "board_source",
            "board_history",
            "finance",
            "fundamental_symbols",
            "orders",
            "orders_status",
            "bars",
            "benchmarks",
            "provider_benchmarks",
            "quote_audit",
            "region_feeds",
            "international_baskets",
            "source",
        ):
            if part.get(k):
                data[k] = deepcopy(part[k])
        data["stats"].update(part["stats"])
        if part.get("note"):
            notes.append(part["note"])
    data["note"] = "。".join(notes)
    return data


def monitor(cli, cfg):
    """Polling is independent of the finance worker. Only this thread publishes snapshots."""
    from fcntl import flock, LOCK_EX, LOCK_NB

    logs = cli.out / "logs"
    logs.mkdir(exist_ok=True, parents=True)
    books = sources.catalogue(sectors.extend(desk.load(ROOT / "themes.json")))
    due, busy, cache = {}, {}, {}
    symbols = []
    last_phase = None
    last_signature = None
    scoring = None
    opts = options(cli, wire=True, triage=cli.triage, repeat=True)
    with (logs / "pipeline.lock").open("a") as lock, ThreadPoolExecutor(max_workers=6) as pool:
        flock(lock, LOCK_EX | LOCK_NB)
        while True:
            tick = time.monotonic()
            plan = timetable(sources.now())
            phase = plan.pop("phase")
            if last_phase != phase:
                due.clear()
                last_phase = phase
            if scoring and scoring.done():
                try:
                    scoring.result()
                except Exception as exc:
                    print(sources.now(), "前瞻评测未完成", type(exc).__name__, flush=True)
                scoring = None
            if cli.evaluate and not scoring:
                import discovery

                local = sources.stamp(sources.now())
                # Once per local day after the CN/HK close, including a restart in the evening.
                dest = cli.out / "discovery" / str(local.date())
                if local.hour >= 17 and not dest.exists() and tick >= due.get("evaluation", 0):
                    scoring = pool.submit(discovery.run, cli.out / "forward", cfg, dest)
                    due["evaluation"] = tick + 3600
            for name, seconds in plan.items():
                if (
                    not seconds
                    or name in busy
                    or tick < due.get(name, 0)
                    or (name == "finance" and not symbols)
                ):
                    continue
                busy[name] = pool.submit(pull, name, cli, cfg, list(symbols))
                due[name] = tick + seconds
            if busy:
                wait(busy.values(), timeout=3, return_when=FIRST_COMPLETED)
            else:
                time.sleep(3)
            changed = set()
            for name, future in list(busy.items()):
                if not future.done():
                    continue
                del busy[name]
                try:
                    cache[name] = future.result()
                except Exception as exc:
                    cache[name] = dict(
                        errors=[name + " " + type(exc).__name__],
                        events=[],
                        stats={},
                        at=sources.now(),
                    )
                changed.add(name)
            if not changed:
                continue
            data = assemble(cache, changed, sources.now(), cfg)
            signature = research.key(
                [
                    phase,
                    {
                        k: v.get("events", [])
                        and [
                            (e["source"], e["title"], e["link"], e.get("published"), e.get("summary"))
                            for e in v["events"]
                        ]
                        for k, v in cache.items()
                        if k in ("wire", "feeds", "orders")
                    },
                    data["errors"],
                ]
            )
            with (logs / "pipeline.log").open("a", encoding="utf-8") as log:
                print(
                    data["at"],
                    phase,
                    ",".join(sorted(changed)),
                    len(data["events"]),
                    "异常",
                    len(data["errors"]),
                    file=log,
                )
            if signature == last_signature and changed <= {"wire", "feeds"}:
                continue
            try:
                folder = desk.execute(opts, collected=data)
                report = desk.load(folder / "research.json")
                if not report.get("triage", {}).get("unresolved"):
                    last_signature = signature
                else:
                    last_signature = None
                picks = fundamentals.choose(
                    report["cards"][: cfg["max_cards"]], books, cfg.get("company_limit", 30)
                )
                if not report["cards"]:
                    picks = []
                if picks != symbols:
                    if set(picks) - set(symbols):
                        due["finance"] = min(due.get("finance", 0), time.monotonic() + 180)
                        if set(picks) - set(data["bars"]):
                            due["prices"] = min(due.get("prices", 0), time.monotonic() + 300)
                    symbols = picks
            except Exception as exc:
                print(sources.now(), "处理失败", type(exc).__name__, flush=True)
                last_signature = None


def main():
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("preview", "once", "watch", "replay", "factors"))
    p.add_argument("--at")
    p.add_argument("--folder", type=Path)
    p.add_argument("--config", type=Path, default=ROOT / "config.json")
    p.add_argument("--out", type=Path, default=ROOT / "runs")
    p.add_argument("--allow-store-eval", action="store_true")
    p.add_argument("--triage", action="store_true")
    p.add_argument("--evaluate", action="store_true", help="每日 17 点后下载已收盘行情并结算首发题材")
    cli = p.parse_args()
    if cli.evaluate and cli.action != "watch":
        p.error("--evaluate 仅适用于 watch")
    if cli.at and cli.action != "preview":
        p.error("仅预览接受 --at")
    if cli.action == "preview":
        print(sources.dump(timetable(cli.at or sources.now())))
        return
    if cli.action == "factors":
        from factor_board import publish

        return publish(cli.out / "pipeline")
    cfg = desk.load(cli.config)
    if cli.action == "replay":
        if not cli.folder or cli.triage:
            p.error("回放需要 --folder，禁止 --triage")
        return replay(cli.folder, cli, cfg)
    check(cli, cfg)
    if cli.action == "once":
        from fcntl import flock, LOCK_EX, LOCK_NB

        logdir = cli.out / "logs"
        logdir.mkdir(parents=True, exist_ok=True)
        with (logdir / "pipeline.lock").open("a") as lock:
            flock(lock, LOCK_EX | LOCK_NB)
            return desk.execute(
                options(
                    cli,
                    wire=True,
                    policy=True,
                    rss=True,
                    daily=True,
                    orders=True,
                    ak=bool(timetable(sources.now())["boards"]),
                    triage=cli.triage,
                    fundamentals=True,
                    valuation=True,
                )
            )
    monitor(cli, cfg)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        raise SystemExit("已有采集进程持锁，跳过重复启动")
    except KeyboardInterrupt:
        print("停止本地采集")
