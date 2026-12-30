"""Durable intraday extension. Same local config, monthly budget, cache and monitor lock as the desk."""

import argparse, json, os, plistlib, re, socket, subprocess, sys, time, threading, shutil
from contextlib import closing, contextmanager
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit
import event_stream as es, pipeline_queue as pq, market_watch as mw, pipeline_study as study
from sources import ROOT, now, stamp, dump

LABEL = "com.agentfinance.radarstream"
PLIST = es.HOME / (LABEL + ".plist")
PERIODS = {
    "collect": 30,
    "triage": 15,
    "prices": 60,
    "research": 120,
    "evaluate": 1800,
    "report": 60,
    "boards": 600,
}
# Background mode must see the same credentials as the foreground shell. Never logged.
PASS_ENV = (
    "BARK_KEY",
    "BARK_SERVER",
    "NTFY_TOPIC",
    "NTFY_SERVER",
    "SERVERCHAN_KEY",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "PUSH_WEBHOOK_URL",
    "RADAR_USER_AGENT",
    "EODHD_API_TOKEN",
    "DEEPSEEK_API_KEY",
    "DEEPSEEK_BASE_URL",
    "KIMI_API_KEY",
    "KIMI_BASE_URL",
    "GPT_API_KEY",
    "GPT_BASE_URL",
)


def system_proxy():
    """macOS system HTTPS proxy. urllib reads it itself, so it must not be shadowed."""
    try:
        out = subprocess.run(
            ["scutil", "--proxy"], capture_output=True, text=True, timeout=3
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    if not re.search(r"HTTPSEnable\s*:\s*1", out):
        return None
    host = re.search(r"HTTPSProxy\s*:\s*(\S+)", out)
    port = re.search(r"HTTPSPort\s*:\s*(\d+)", out)
    return (host.group(1), int(port.group(1))) if host and port else None


def reachable(pair, timeout=1.5):
    try:
        with socket.create_connection(pair, timeout=timeout):
            return True
    except OSError:
        return False


def proxy_env():
    """Pin only a proxy that answers now. A stale one must never shadow the system proxy."""
    notes = []
    for name in ("HTTPS_PROXY", "https_proxy"):
        value = os.getenv(name, "")
        u = urlsplit(value)
        if not (
            u.scheme in ("http", "https")
            and u.hostname in ("localhost", "127.0.0.1", "::1")
            and not u.username
            and not u.password
            and not u.path.strip("/")
            and not u.query
            and not u.fragment
        ):
            continue
        pair = (u.hostname, u.port or (443 if u.scheme == "https" else 80))
        if reachable(pair):
            return {"HTTPS_PROXY": value, "https_proxy": value}, notes
        notes.append(f"{name} {pair[0]}:{pair[1]} 不可达，忽略")
    host = system_proxy()
    if host:
        notes.append(
            f"系统代理 {host[0]}:{host[1]} " + ("可达" if reachable(host) else "不可达")
        )
    else:
        notes.append("未检出系统代理")
    return {}, notes


def health(db):
    """A feed that keeps failing is invisible unless reported next to the heartbeat."""
    rows = db.execute("SELECT name,ok,error,attempted,count FROM feeds").fetchall()
    fails = {
        r["name"]: r["error"]
        for r in rows
        if r["error"] and (not r["ok"] or stamp(r["attempted"]) > stamp(r["ok"]))
    }
    recent = [
        r["name"]
        for r in rows
        if r["ok"] and (stamp(now()) - stamp(r["ok"])).total_seconds() <= 900
    ]
    verdict = "ok"
    if not recent:
        verdict = "down"
    elif fails:
        verdict = "degraded"
    return dict(
        verdict=verdict,
        feeds=len(rows),
        failing=len(fails),
        failing_names=sorted(fails)[:12],
        recent_success=len(recent),
        proxy=system_proxy(),
        proxy_ok=reachable(system_proxy()) if system_proxy() else None,
    )


@contextmanager
def exclusive():
    from fcntl import flock, LOCK_EX, LOCK_NB

    p = ROOT / "runs" / "logs"
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (p / "pipeline.lock").open("a") as f:
        flock(f, LOCK_EX | LOCK_NB)
        yield


def incremental(db, cfg):
    cap = db.execute("SELECT at FROM status WHERE job='cap'").fetchone()
    if cap and cap[0][:10] == now()[:10] and (stamp(now()) - stamp(cap[0])).total_seconds() < 1800:
        return {"paused": "budget"}
    return pq.triage(db, cfg, cfg["personal_news"].get("batch_size", 14), False)


def update(task, limit=None, cache_only=False):
    cfg = pq.config()
    with closing(es.connect()) as db:
        try:
            if task == "collect":
                result = dict(sources=es.collect(db, cfg))
            elif task == "triage" and cache_only:
                result = pq.recover(db, cfg)
            elif task == "triage":
                result = incremental(db, cfg) if not limit else pq.triage(db, cfg, limit)
            elif task in ("prices", "snapshot"):
                result = mw.prices(db, cfg, task == "snapshot")
            elif task == "research":
                result = study.review(db, cfg, limit or 2)
            elif task == "evaluate":
                result = mw.evaluate(db, cfg)
            elif task == "boards":
                import stream_boards

                result = stream_boards.scan(db, cfg)
                result["deep"] = stream_boards.deep(db, cfg)
            elif task == "report":
                import stream_report

                result = stream_report.publish(db, cfg)
                result["alerts"] = stream_report.alerts(db)
            else:
                raise ValueError(task)
            es.status(db, "worker_" + task, result)
            return result
        except Exception as exc:
            es.status(db, "worker_" + task, dict(error=type(exc).__name__))
            raise


def monitor(cache_only=False):
    import signal

    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    active = {}
    due = {}
    last = time.monotonic()
    es.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(es.connect()) as db:
        es.status(db, "monitor_mode", dict(cache_only=cache_only))
    stopping = es.HOME / "stop.request"
    stopping.unlink(missing_ok=True)
    heartbeat = es.HOME / "heartbeat"
    heartbeat.touch()
    with ThreadPoolExecutor(len(PERIODS)) as pool:
        while not stop.is_set() and not stopping.exists():
            heartbeat.touch()
            tick = time.monotonic()
            if tick - last > 100:
                due.clear()
            last = tick
            for name, period in PERIODS.items():
                if name in active:
                    if not active[name].done():
                        continue
                    try:
                        result = active.pop(name).result()
                    except Exception as ex:
                        print(now(), name, type(ex).__name__, flush=True)
                        due[name] = tick + max(60, period)
                        continue
                    if name == "collect" and result["sources"]:
                        due["triage"] = tick
                    if name == "triage" and result.get("resolved", 0) + result.get("recovered", 0):
                        due["research"] = due["report"] = tick
                    if name == "research" and result.get("reviews"):
                        due["report"] = tick
                if due.get(name, 0) <= tick:
                    due[name] = tick + period
                    active[name] = pool.submit(update, name, cache_only=cache_only)
            stop.wait(2)
    heartbeat.unlink(missing_ok=True)
    stopping.unlink(missing_ok=True)


def ctl(action, cache_only=False):
    domain = "gui/" + str(os.getuid())
    label = domain + "/" + LABEL
    running = (
        bool(shutil.which("launchctl"))
        and subprocess.run(["launchctl", "print", label], capture_output=True).returncode == 0
    )
    if action == "status":
        hb = es.HOME / "heartbeat"
        try:
            age = round(time.time() - hb.stat().st_mtime)
        except FileNotFoundError:
            age = None
        try:
            with exclusive():
                locked = False
        except BlockingIOError:
            locked = True
        print(
            "registered",
            running,
            "lock",
            locked,
            "heartbeat_age_s",
            age,
            "active",
            locked and age is not None and 0 <= age < 15,
        )
        with closing(es.connect()) as db:
            mode = db.execute("SELECT detail FROM status WHERE job='monitor_mode'").fetchone()
            if mode:
                print("last_mode", mode[0])
            feeds = db.execute("SELECT COUNT(*),COUNT(error),MAX(ok) FROM feeds").fetchone()
            print("feeds", feeds[0], "errors", feeds[1], "latest_success", feeds[2])
            print("health", dump(health(db)))
            for name, error in db.execute(
                "SELECT name,error FROM feeds WHERE error IS NOT NULL ORDER BY name"
            ):
                print("  fail", name, error)
            print(
                "live",
                dict(
                    db.execute(
                        "SELECT state,COUNT(*) FROM stories WHERE origin='live' GROUP BY state"
                    )
                ),
            )
            print("research", dict(db.execute("SELECT status,COUNT(*) FROM reviews GROUP BY status")))
            for row in db.execute("SELECT * FROM status WHERE job LIKE 'worker_%'"):
                print(*row)
        return
    if action == "stop":
        (es.HOME / "stop.request").touch()
        if running:
            subprocess.run(["launchctl", "bootout", label], check=True)
        return
    if running:
        return
    with exclusive():
        env = {
            "PYTHONNOUSERSITE": "1",
            "LANG": "en_US.UTF-8",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        }
        proxy, notes = proxy_env()
        env.update(proxy)
        for key in PASS_ENV:
            if os.environ.get(key):
                env[key] = os.environ[key]
        for note in notes:
            print("代理", note, flush=True)
        config = dict(
            Label=LABEL,
            ProgramArguments=[sys.executable, "-Bu", str(ROOT / "radar_stream.py"), "watch"],
            WorkingDirectory=str(ROOT),
            RunAtLoad=True,
            KeepAlive=dict(SuccessfulExit=False),
            ThrottleInterval=90,
            StandardErrorPath=str(es.HOME / "monitor.log"),
            StandardOutPath="/dev/null",
            EnvironmentVariables=env,
        )
        if cache_only:
            config["ProgramArguments"].append("--cache-only")
        PLIST.write_bytes(plistlib.dumps(config))
        PLIST.chmod(0o600)
    if (
        not shutil.which("launchctl")
        or subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)]).returncode
    ):
        raise SystemExit(
            "后台注册失败。可在本机终端使用 radar_stream.py watch，停止用 radar_stream.py stop。"
        )


def run(argv):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=[*PERIODS, "snapshot", "once", "watch", "start", "stop", "status"]
    )
    parser.add_argument("--limit", type=int, help="手动分诊时包含历史，研究时为最多题材数")
    parser.add_argument(
        "--cache-only", action="store_true", help="采集联网，分诊仅读本地双模型缓存，禁止调用模型"
    )
    cli = parser.parse_args(argv)
    if cli.cache_only and (
        cli.action not in ("start", "once", "watch", "triage") or cli.limit is not None
    ):
        parser.error("--cache-only 仅用于 start、watch、once 或未指定数量的 triage")
    if cli.limit is not None and (
        cli.action not in ("research", "triage")
        or not 1 <= cli.limit <= (8 if cli.action == "research" else 2000)
    ):
        parser.error("检查 --limit 的范围和操作")
    es.HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cli.action in ("start", "watch", "once", "triage") and not cli.cache_only:
        import pipeline
        from types import SimpleNamespace

        pipeline.check(SimpleNamespace(allow_store_eval=True, triage=True), pq.config())
    if cli.action in ("start", "stop", "status"):
        return ctl(cli.action, cli.cache_only)
    if cli.action in ("report", "snapshot"):
        return print(dump(update(cli.action)))
    with exclusive():
        if cli.action == "watch":
            return monitor(cli.cache_only)
        if cli.action == "once":
            for job in PERIODS:
                print(job, update(job, cache_only=cli.cache_only))
        else:
            print(dump(update(cli.action, cli.limit, cli.cache_only)))


def main(argv=None):
    try:
        return run(argv)
    except BlockingIOError:
        raise SystemExit("已有监测进程持锁，跳过重复启动")


if __name__ == "__main__":
    main()
