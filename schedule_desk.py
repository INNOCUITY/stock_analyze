"""Generate (never install) a local LaunchAgent. Use a single job to prevent overlap."""

import argparse
import os
import plistlib
import sys

import desk
from sources import ROOT, now, stamp
from price_sources import closing

SLOTS = {
    520: "pre",
    565: "pulse",
    600: "pulse",
    695: "pulse",
    785: "pulse",
    885: "pulse",
    915: "close",
}
TEMPLATE = ROOT / "deploy/com.agentfinance.monitor.plist.template"
FLAGS = {
    "pre": "--daily --international --policy --wire --rss --hacks --ak --fundamentals --triage --notify",
    "pulse": "--wire --ak --hacks --triage --notify",
    "close": "--ak --daily --wire",
}


def slot(at):
    local = stamp(at)
    end, source = closing("CN", local.date())
    if not end or source == "weekday_estimate":
        return None
    minute = 60 * local.hour + local.minute
    return next((mode for t, mode in SLOTS.items() if 0 <= minute - t < 10), None)


def prepare(root=ROOT):
    # launchd opens its logs before handing control to this script.
    path = root / "runs/logs"
    path.mkdir(parents=True, exist_ok=True)
    job = plistlib.loads(TEMPLATE.read_bytes())
    job = {
        k: v.replace("__PROJECT__", str(root)) if isinstance(v, str) else v for k, v in job.items()
    }
    job["ProgramArguments"] = [v.replace("__PROJECT__", str(root)) for v in job["ProgramArguments"]]
    target = path.parent / (job["Label"] + ".plist")
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(plistlib.dumps(job))
    tmp.replace(target)
    return target


def run(at):
    kind = slot(at)
    if not kind:
        print(at, "休市、无可信日历或已过任务窗口，跳过", flush=True)
        return
    path = ROOT / "config.local.json"
    cfg = desk.load(path)
    if kind != "close" and not cfg.get("remote_sources"):
        print("未授权分诊来源，本轮仅采集", flush=True)
    if not cfg.get("local_models") and kind != "close" and cfg.get("remote_sources"):
        import subprocess
        import getpass

        if not os.getenv("DEEPSEEK_API_KEY"):
            value = subprocess.run(
                [
                    "/usr/bin/security",
                    "find-generic-password",
                    "-a",
                    getpass.getuser(),
                    "-s",
                    "DEEPSEEK_API_KEY",
                    "-w",
                ],
                capture_output=True,
                timeout=8,
                stdin=subprocess.DEVNULL,
                text=True,
            )
            if value.returncode or not value.stdout.strip():
                raise SystemExit("钥匙串未就绪，未启动付费任务")
            os.environ["DEEPSEEK_API_KEY"] = value.stdout.strip()
    print(at, kind, flush=True)
    sys.argv = ["desk.py", "run", "--config", str(path), "--allow-store-eval", *FLAGS[kind].split()]
    desk.main()


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("prepare", "run", "preview"))
    cli.add_argument("--at", help="仅供 preview，带时区时间")
    args = cli.parse_args()
    if args.at and args.action != "preview":
        cli.error("--at 只能与 preview 一起使用")
    if args.action == "prepare":
        print(prepare())
    elif args.action == "preview":
        mode = slot(args.at or now())
        print(mode or "skip", FLAGS.get(mode, ""))
    else:
        run(now())
