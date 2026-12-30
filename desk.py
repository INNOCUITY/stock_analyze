"""Single-user research desk. Local output, no broker, no cloud scheduler."""

from pathlib import Path
import argparse, datetime as dt, sqlite3, sys, time, os, uuid
from sources import ROOT, now, dump, stamp, collect, catalogue, normal_event
from llm import strict_json
from research import make, position, key, evaluate
from briefing import render
import council, routing, components
from tracking import episodes, tracking_rows


def load(file):
    return strict_json(Path(file).read_text(encoding="utf-8"))


def save(file, data):
    with Path(file).open("x", encoding="utf-8") as f:
        f.write(data)


def write(file, obj):
    save(file, dump(obj) + "\n")


def lines(file):
    return [strict_json(x) for x in Path(file).read_text(encoding="utf-8").splitlines() if x.strip()]


def reauthorize(row, cfg):
    row = dict(row)
    if row.get("local_excerpt"):
        row.update(title_remote=False, summary_remote=False)
    elif row.get("origin") == "builtin":
        title = row["source"] in cfg.get("remote_sources", [])
        if row["source"] not in cfg.get("store_summaries", []):
            row.pop("summary", None)
        row.update(title_remote=title, summary_remote=bool(title and row.get("summary")
                   and row["source"] in cfg.get("remote_summary_sources", [])))
    return row


def memory(db, data, cfg=None):
    db.execute(
        "CREATE TABLE IF NOT EXISTS seen(k TEXT PRIMARY KEY,seen TEXT NOT NULL,item TEXT NOT NULL)"
    )
    current = []
    changed = set()
    earliest = (stamp(data["at"]) - dt.timedelta(hours=72)).isoformat()
    with db:
        for e in data["events"]:
            uid = key([e["source"], e["link"], e["title"]])
            inserted = db.execute("INSERT OR IGNORE INTO seen VALUES(?,?,?)", (uid, e["seen"], dump(e)))
            if inserted.rowcount:
                changed.add(uid)
            old = strict_json(db.execute("SELECT item FROM seen WHERE k=?", (uid,)).fetchone()[0])
            # A daily digest URL/title can be reused for genuinely different dated releases.
            if (old["seen"] < earliest and e.get("published")
                    and e["published"] != old.get("published")
                    and stamp(e["published"]) >= stamp(earliest)):
                for flag in ("title_remote", "summary_remote"):
                    old[flag] = old.get(flag) is True and e.get(flag) is True
                old.update(seen=e["seen"],published=e["published"])
                old.pop("revised", None)
                changed.add(uid)
                db.execute("UPDATE seen SET seen=? WHERE k=?", (e["seen"], uid))
            revision = old.get("revised")
            revision_delta = old.get("revision_delta")
            if (e.get("summary") and old.get("summary") != e["summary"]
                    and old.get("origin") == e.get("origin") in ("builtin", "import")):
                from stories import features
                revision_delta = sorted(features(e["summary"])-features(old.get("summary", "")))
                revision = e["seen"]
                changed.add(uid)
                old["summary"] = e["summary"]
            if e.get("local_excerpt"):
                old["local_excerpt"] = True
            if e.get("origin") == "builtin" and old.get("origin") not in ("import", "mixed"):
                # A fresh feed row is the evidence. Never reuse an imported or stale summary.
                old = dict(e, seen=old["seen"], local_excerpt=bool(old.get("local_excerpt")))
            else:
                if e.get("origin") != old.get("origin"):
                    old["origin"] = "mixed"
                for flag in ("title_remote", "summary_remote"):
                    old[flag] = old.get(flag) is True and e.get(flag) is True
                if not e.get("summary"):
                    old.pop("summary", None)
            if revision:
                old["revised"] = revision
                old["revision_delta"] = revision_delta or []
            if old.get("local_excerpt"):
                old.update(title_remote=False, summary_remote=False)
            db.execute("UPDATE seen SET item=? WHERE k=?", (dump(old), uid))
        for uid, s in db.execute("SELECT k,item FROM seen WHERE seen>=? ORDER BY seen,rowid", (earliest,)):
            row = strict_json(s)
            if cfg is not None and row.get("origin") == "builtin":
                row = reauthorize(row, cfg)
            row["fresh"] = uid in changed
            current.append(row)
    data["events"] = current


def predictions(data):
    records = []
    for c in data["cards"]:
        answers = c.get("council", {}).get("answers", {})
        for x in tracking_rows(c):
            risk = c.get("risk_by_market", {}).get(x["market"], {})
            if "risk_by_market" not in c:
                risk = c
            for h in [1, 3, 5, 20, 126, 252]:
                field = {3: "short", 126: "long"}.get(h)
                fc = {
                    k: v[field]
                    for k, v in answers.items()
                    if field and v["symbol"] == x["symbol"] and v[field] != None
                }
                records.append(
                    dict(
                        id=key([data["kind"], data["at"], c["topic"], x["symbol"], h])[:24],
                        group=c["group"],
                        topic=c["topic"],
                        symbol=x["symbol"],
                        basis=c["basis"],
                        benchmark={"CN": "510300", "HK": "02800.HK", "US": "SPY"}[x["market"]],
                        kind=data["kind"],
                        finished=data["finished"],
                        horizon=h,
                        forecasts=fc,
                        stage=risk.get("stage", "缺行情"),
                        risk_score=risk.get("score"),
                        layer=x.get("layer"),
                        has_forecast=bool(fc),
                        stories=sorted({e["story"] for e in c.get("evidence",[]) if "story" in e}),
                        study=(x.get("study") or {}).get("state"),
                    )
                )
    return records


def verify(p):
    manifest = load(p / "manifest.json")
    if set(manifest) != set(
        ("snapshot.json", "research.json", "predictions.jsonl", "brief.md", "brief.html")
    ):
        raise ValueError("快照清单不完整")
    for file, expected in manifest.items():
        if key((p / file).read_text(encoding="utf-8")) != expected:
            raise ValueError("快照已改变 " + file)
    snapshot = load(p / "snapshot.json")
    if any("component_ref" in b for b in snapshot.get("boards", [])):
        components.restore(p.parent, snapshot)
    return manifest


def settings_hash(cfg):
    return key({k: v for k, v in cfg.items() if k not in ("analogs_file", "ledger_path")})


def code_hash():
    return key(
        {
            x.name: x.read_text(encoding="utf-8")
            for x in [*ROOT.glob("*.py"), ROOT / "filing_checks.json", ROOT / "industry_watch.json"]
            if not x.name.startswith(("test_", "check_"))
        }
    )


def probe(data, db, cfg, args):
    print("来源样本数", dump(data["stats"]))
    if data.get("note"):
        print(data["note"])
    for b in data.get("boards", []):
        from research import risk

        print(
            "板块检查",
            b.get("board_id", "外部"),
            "成分数",
            len(b.get("members", {})),
            "历史截止",
            b.get("history_asof"),
            "风险读数",
            risk(b)[0],
        )
    for name in ("events", "finance", "boards", "bars"):
        rows = data.get(name)
        if rows:
            print(name, "字段", sorted(rows[0]) if isinstance(rows, list) else "代码 → 日期 → 收盘价")
    if args.models or getattr(args, "triage", False):
        # Use only a synthetic item. The opt-in call shares the study's monthly ledger.
        role = getattr(args, "probe_role", "deepseek")
        try:
            packet = {
                "items": [{"id": "i0", "kind": "news", "text": "模拟联调样本，无市场信息"}],
                "topics": [],
            }
            obj, trace = council.ask(db, cfg, role, packet, system_override=routing.PROMPT)
            routing.parse(obj, {"i0"}, {})
            print(role, "响应字段", sorted(obj["items"][0]), dump(trace["usage"]))
        except council.ModelError as exc:
            data["errors"].append(role + " " + str(exc))
        except (TypeError, ValueError, KeyError, OSError) as exc:
            data["errors"].append(role + " " + type(exc).__name__)
    for msg in data["errors"]:
        print(msg)
    if data["errors"]:
        raise ValueError("联调有异常，请检查以上来源和配置")
    print("联调结束，未写预测或行情段")


def execute(args, collected=None):
    cfg = load(args.config)
    if getattr(args, "pipeline_daily", False):
        cfg.setdefault("pipeline_daily_cap", 5.5)
    council.budget(cfg)
    themes = load(ROOT / "themes.json")
    if not 1 <= cfg["max_cards"] <= 10:
        raise ValueError("卡片数应为 1 至 10")
    live = args.mode == "run"
    root = Path(args.out) / ("forward" if live else "replay")
    root.mkdir(parents=True, exist_ok=True)
    if live:
        if getattr(args, "watch", False) and args.ak:
            raise ValueError("--watch 和 --ak 请选择一个")
        if (
            type(cfg.get("max_board_details", 4)) != int
            or not 1 <= cfg.get("max_board_details", 4) <= 20
        ):
            raise ValueError("板块详情数应为 1 至 20")
        if not (
            args.input
            or args.trend
            or any(
                getattr(args, k, False)
                for k in (
                    "rss",
                    "ak",
                    "daily",
                    "sec",
                    "wire",
                    "hot",
                    "hacks",
                    "orders",
                    "dry_run",
                    "watch",
                    "international",
                    "policy",
                    "board_history",
                    "fundamentals",
                    "companies",
                )
            )
        ):
            raise ValueError("至少选择一种来源")
        if getattr(args, "board_history", False) and not (args.ak or getattr(args, "watch", False)):
            raise ValueError("--board-history 需要 --ak 或 --watch")
        if getattr(args, "caps", False) and not (args.ak or getattr(args, "watch", False)):
            raise ValueError("--caps 需要 --ak")
        if not args.allow_store_eval:
            raise ValueError("请确认数据许可后添加 --allow-store-eval")
        if (
            (args.models or getattr(args, "triage", False))
            and not cfg["remote_sources"]
            and not cfg.get("personal_news",{}).get("enabled")
            and not getattr(args, "dry_run", False)
        ):
            print("外发白名单为空，保留规则简报。", flush=True)
        if getattr(args, "valuation", False) and not (args.fundamentals or args.companies):
            raise ValueError("估值需要 --fundamentals 或 --companies")
        data = collect(cfg, args) if collected is None else collected
    else:
        data = load(ROOT / "example/midday.json")
        data["events"] = [normal_event(e, data["at"], True) for e in data["events"]]
        from stories import freeze
        freeze(data)

    def companies():
        import fundamentals as fm

        selected = getattr(args, "companies", None)
        if selected:
            if len(selected) > 60 or not all(fm.valid_code(s) for s in selected):
                raise ValueError("公司代码或数量有误")
            syms = list(dict.fromkeys(selected))
        else:
            cards = make(data, themes, cfg)["cards"][: cfg["max_cards"]]
            syms = fm.choose(cards, catalogue(themes), cfg.get("company_limit", 30))
        if args.dry_run:
            syms = syms[:3]
        fm.collect(data, cfg, syms, Path(args.out) / "logs", getattr(args, "valuation", False))

    want_company = live and (getattr(args, "fundamentals", False) or getattr(args, "companies", None))
    db = sqlite3.connect(council.ledger_file(cfg, root), timeout=15)
    try:
        if live and getattr(args, "dry_run", False):
            if want_company:
                companies()
            return probe(data, db, cfg, args)
        if live:
            memory(db, data, cfg)
            from stories import freeze
            freeze(data)
            if args.models or getattr(args, "triage", False):
                if cfg.get("personal_news",{}).get("enabled") is True:
                    import dual_triage
                    data["routes"] = dual_triage.live(db, data, themes, cfg)
                else:
                    data["routes"] = routing.classify(db, data, themes, cfg)
        if want_company:
            companies()
        if live and getattr(args, "companies", None):
            data["requested_companies"] = list(dict.fromkeys(args.companies))
        log = []
        for name in ["events", "bars", "boards", "finance", "orders"]:
            log.append(
                dict(
                    tool=name,
                    count=len(data.get(name, [])),
                    at=data["at"],
                    digest=key(data.get(name, [])),
                )
            )
        result = make(data, themes, cfg)
        if live:
            episodes(db, result, cfg)
            if cfg.get("analogs_file"):
                from history import analogs

                try:
                    archive = load(Path(args.config).parent / cfg["analogs_file"])
                    analogs(result, archive, key([settings_hash(cfg), key(themes), code_hash()]))
                except (ValueError, TypeError, KeyError, OSError, AttributeError):
                    data["errors"].append("历史类比不可用，请检查版本、格式和时间")
        else:
            result["case_notes"] = data.get("case_notes", [])
        if want_company or data.get("finance"):
            from research import finance

            result["company_panel"] = [
                x for x in finance(data["finance"], stamp(data["at"])).values()
                if x.get("src") and x.get("period") and x.get("currency")
            ]
        if "triage" in data:
            result["triage"] = data["triage"]
        if live and args.models:
            for c in result["cards"][: cfg["max_cards"]]:
                c["council"] = council.run(db, cfg, c, themes, catalogue(themes))
                for role, trace in c["council"].get("trace", {}).items():
                    if trace.get("error"):
                        data["errors"].append(c["topic"] + " " + role + " " + trace["error"])
        if getattr(args, "holdings", None):
            from portfolio import analyze

            result["portfolio"] = analyze(load(args.holdings), result, themes, cfg)
        result.update({k: data[k] for k in ("at", "kind", "stats", "errors")})
        result.update(
            pipeline_version=6,
            signal_mode=("dual" if data.get("triage", {}).get("dual") else
                         "single" if "triage" in data else "rules") + ("+council" if live and args.models else ""),
            collection=data.get("collection", {}),
            note=data.get("note", ""),
            max_cards=cfg["max_cards"],
            finished=now(),
            tools=log,
            month_cny=council.ledger(db),
            code=code_hash(),
            graph=key(themes),
            settings=settings_hash(cfg),
        )
    finally:
        db.close()
    folder = root / (data["at"][:19].replace(":", "") + "-" + uuid.uuid4().hex[:7])
    folder.mkdir()
    md, web = render(result)
    # Use a time after rendering; a slow model or slow report cannot predate the open.
    if live:
        result["finished"] = now()
    records = predictions(result)
    if live and getattr(args, "repeat", None):
        components.compact(root, data, result)
    write(folder / "snapshot.json", dict(data, themes=themes))
    write(folder / "research.json", result)
    save(folder / "predictions.jsonl", "".join(dump(x) + "\n" for x in records))
    save(folder / "brief.md", md)
    save(folder / "brief.html", web)
    write(
        folder / "manifest.json",
        {p.name: key(p.read_text(encoding="utf-8")) for p in folder.iterdir() if p.is_file()},
    )
    verify(folder)
    for f in ("brief.md", "brief.html"):
        tmp = root / (folder.name + "-" + f)
        save(tmp, (folder / f).read_text())
        tmp.replace(root / ("latest-" + f))
    print(
        "简报",
        folder / "brief.html",
        "|",
        len(result["cards"]),
        "个主题 |",
        len(result["errors"]),
        "项异常",
        flush=True,
    )
    if result["errors"]:
        print(" / ".join(result["errors"]), flush=True)
    if live and args.notify:
        import push
        try:
            push.notify(folder, result, cfg.get("push_channels") or [])
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print("推送或日志写入失败", type(exc).__name__, flush=True)
    return folder


def monitor_once(args):
    try:
        opts = argparse.Namespace(**vars(args))
        t = stamp(now())
        local = t.hour * 60 + t.minute
        sessions = load(args.config).get("session_days")
        if (
            t.weekday() >= 5
            or (sessions and str(t.date()) not in sessions)
            or not (570 <= local <= 690 or 780 <= local <= 905)
        ):
            opts.ak = opts.hot = opts.caps = opts.watch = False
        if any(
            (
                opts.ak,
                getattr(opts, "watch", False),
                opts.hot,
                opts.rss,
                getattr(opts, "policy", False),
                opts.trend,
                opts.wire,
                opts.hacks,
            )
        ):
            execute(opts)
    except Exception as exc:
        message = now() + " 本轮异常 " + type(exc).__name__
        print(message, flush=True)
        try:
            logs = Path(args.out) / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            with (logs / "monitor.log").open("a") as log:
                print(message, file=log)
        except OSError:
            print("日志目录不可写", flush=True)


def main():
    os.umask(0o077)
    if sys.argv[1:2]==["stream"]:
        import radar_stream
        return radar_stream.main(sys.argv[2:])
    if sys.argv[1:2]==["dashboard"]:
        import dashboard
        return dashboard.main(sys.argv[2:])
    top = argparse.ArgumentParser()
    sub = top.add_subparsers(dest="mode", required=True)
    sub.add_parser("stream",help="持续事件监测、公司研究和前瞻评测，详见 stream --help")
    sub.add_parser("dashboard",help="启动本机实时交互投研 Dashboard (127.0.0.1:8787)")
    for name in ["demo", "run"]:
        p = sub.add_parser(name)
        p.add_argument("--config", default=str(ROOT / "config.json"))
        p.add_argument("--out", type=Path, default=ROOT / "runs")
        p.add_argument("--holdings", type=Path)
        if name == "run":
            for flag in (
                "rss",
                "ak",
                "daily",
                "international",
                "policy",
                "board-history",
                "fundamentals",
                "valuation",
                "sec",
                "models",
                "notify",
                "allow-store-eval",
                "wire",
                "hot",
                "hacks",
                "orders",
                "dry-run",
                "triage",
                "caps",
                "watch",
            ):
                p.add_argument("--" + flag, action="store_true")
            p.add_argument("--probe-role", choices=("deepseek", "kimi", "gpt"), default="deepseek")
            p.add_argument("--companies", nargs="+")
            p.add_argument("--input", type=Path)
            p.add_argument("--trend", type=Path, action="append", default=[])
            p.add_argument("--repeat", type=int, help="本地轮询的分钟间隔，可用 Ctrl-C 停止")
    p = sub.add_parser("score")
    p.add_argument("folder", type=Path)
    p.add_argument("--labels", required=True)
    p = sub.add_parser("size")
    p.add_argument("params", type=Path)
    sub.add_parser("verify").add_argument("folder", type=Path)
    args = top.parse_args()
    if args.mode == "size":
        print("模拟股数上限", position(load(args.params)))
        return
    if args.mode in ("verify", "score"):
        manifest = verify(args.folder)
        if args.mode == "verify":
            print("完整性检查通过", key(manifest))
            return
        print(dump(evaluate(lines(args.folder / "predictions.jsonl"), lines(args.labels), stamp(now()))))
        return
    if args.mode == "run" and args.repeat is not None:
        if not args.allow_store_eval or not any(
            (args.rss, args.trend, args.ak, args.watch, args.hot, args.wire, args.hacks, args.policy)
        ):
            raise ValueError("循环需要授权和有效来源")
        if args.triage:
            from model_check import check_config

            cfg = load(args.config)
            personal = cfg.get("personal_news", {})
            if personal.get("enabled"):
                ready = check_config(cfg)
                if (not any(personal.get(k) for k in ("feeds", "imports", "facts")) or
                        any(ready[role] for role in ("deepseek", "kimi"))):
                    raise ValueError("双模型轮询缺少来源授权、模型或费率")
            elif not cfg["remote_sources"] or check_config(cfg)["deepseek"]:
                raise ValueError("分诊轮询需要配置来源授权、DeepSeek 模型、密钥和费率")
        if (
            args.repeat < 10
            or args.models
            or args.dry_run
            or args.daily
            or args.fundamentals
            or args.companies
            or args.valuation
            or args.international
            or args.sec
            or args.input
        ):
            raise ValueError(
                "循环只允许 RSS、TrendRadar、快讯、热榜、链上与盘中板块，间隔至少 10 分钟。完整交叉复核和三地日线请用单次任务"
            )
        while True:
            monitor_once(args)
            time.sleep(args.repeat * 60)
    else:
        execute(args)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("停止本地监测")
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        sys.exit(
            "任务未完成 "
            + type(exc).__name__
            + " "
            + (
                str(exc)
                if isinstance(exc, ValueError) and any(ord(c) > 127 for c in str(exc))
                else "请核对配置与输入"
            )
        )
