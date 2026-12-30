"""Opt-in mobile push. Reads credentials from the environment; never logs them."""

import json
import os
import urllib.parse
import urllib.request

CHANNELS = ("ntfy", "bark", "serverchan", "telegram", "webhook")


def _post(url, data=None, headers=None, timeout=8):
    body = (
        None if data is None else (data if isinstance(data, bytes) else json.dumps(data).encode())
    )
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("推送只支持 HTTPS")
    req = urllib.request.Request(
        url, data=body, headers=headers or {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if not 200 <= r.status < 300:
            raise ValueError("push_http")
        if isinstance(data, dict) and "device_key" in data:
            if json.loads(r.read(65536)).get("code") != 200:
                raise ValueError("bark_rejected")
        return r.status


def send(message, channels=None):
    """Return list of (channel, ok). Channels are chosen by config order or env availability."""
    if channels is None:
        channels = [c for c in CHANNELS if enabled(c)]
    results = []
    for name in channels:
        try:
            if name == "ntfy":
                topic = os.environ["NTFY_TOPIC"]
                server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
                _post(
                    server + "/" + urllib.parse.quote(topic, safe=""),
                    message.encode(),
                    {"Content-Type": "text/plain"},
                )
            elif name == "bark":
                key = os.environ["BARK_KEY"]
                server = os.environ.get("BARK_SERVER", "https://api.day.app").rstrip("/")
                if not key:
                    raise ValueError("empty_key")
                _post(
                    server + "/push",
                    {"device_key": key, "title": "三地投研", "body": message},
                    {"Content-Type": "application/json; charset=utf-8"},
                )
            elif name == "serverchan":
                key = os.environ["SERVERCHAN_KEY"]
                _post(
                    "https://sctapi.ftqq.com/" + urllib.parse.quote(key) + ".send",
                    urllib.parse.urlencode({"title": "三地投研", "desp": message}).encode(),
                    {"Content-Type": "application/x-www-form-urlencoded"},
                )
            elif name == "telegram":
                token = os.environ["TELEGRAM_BOT_TOKEN"]
                _post(
                    "https://api.telegram.org/bot" + token + "/sendMessage",
                    {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": message},
                )
            elif name == "webhook":
                _post(os.environ["PUSH_WEBHOOK_URL"], {"text": message})
            else:
                raise ValueError("unknown channel")
            results.append((name, True))
        except Exception as exc:
            results.append((name, type(exc).__name__))
    return results


def enabled(name):
    return {
        "ntfy": bool(os.getenv("NTFY_TOPIC")),
        "bark": bool(os.getenv("BARK_KEY")),
        "serverchan": bool(os.getenv("SERVERCHAN_KEY")),
        "telegram": bool(os.getenv("TELEGRAM_BOT_TOKEN") and os.getenv("TELEGRAM_CHAT_ID")),
        "webhook": bool(os.getenv("PUSH_WEBHOOK_URL")),
    }.get(name, False)


def summary(result):
    cards = result["cards"][: min(result.get("max_cards", 3), 3)]
    lines = []
    for c in cards:
        topic = " ".join(c["topic"].split())[:32]
        value = c.get("score")
        risk = "追高未量化" if value is None else f"追高 {value}/100"
        lead = " · 盘前美股领先" if c.get("lead") == "US" else ""
        lines.append(f'{topic} · {c["basis"]} · {c["stage"]} · {risk}{lead}')
    if not lines:
        lines.append("本轮无展示主题")
    if "portfolio" in result:
        alerts = sum(
            bool(
                x["alerts"]
                or (x.get("scenario_shares") is not None and x["scenario_shares"] < x["shares"])
            )
            for x in result["portfolio"]["positions"]
        )
        lines.append(f"持仓提示 {alerts} 项")
    if result.get("errors"):
        lines.append(f'另有 {len(result["errors"])} 项数据提示，详见本机')
    return "\n".join(lines)


def notify(folder, result, channels):
    import subprocess, sys
    from sources import now, dump

    message = summary(result)
    statuses = []
    if sys.platform == "darwin":
        # Pass content as data, never interpolate news into AppleScript.
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "三地投研"\nend run'
        try:
            subprocess.run(
                ["osascript", "-e", script, "--", message],
                check=True,
                timeout=8,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            statuses.append(("local", True))
        except (OSError, subprocess.SubprocessError) as exc:
            statuses.append(("local", type(exc).__name__))
    for channel in channels:
        if channel in CHANNELS:
            statuses.extend(send(message, [channel]))
        else:
            statuses.append(("unknown", "unsupported_channel"))
    # Dispatch follows immutable report creation. Never log content or endpoints.
    meta = dict(at=now(), batch=folder.name, status=statuses)
    for channel, status in statuses:
        if status is not True:
            print("推送失败", channel, status, flush=True)
    root = folder.parent.parent / "logs"
    root.mkdir(parents=True, exist_ok=True)
    with (root / "push.log").open("a", encoding="utf-8") as f:
        print(dump(meta), file=f)
    with (folder / "push.json").open("x", encoding="utf-8") as f:
        print(dump(meta), file=f)
