"""Local readiness report, or three explicitly authorized synthetic provider calls."""

import argparse, os, math, sqlite3, uuid
from pathlib import Path
import desk, council, routing
from sources import ROOT, now
from llm import Client, ModelError
from research import key

ROLES = ("deepseek", "kimi", "gpt")


def check_config(cfg):
    council.budget(cfg)
    readiness = {}
    for role in ROLES:
        rates = cfg["roles"][role]
        missing = [
            s
            for s in ("in", "out")
            if type(rates.get(s)) not in (int, float) or not math.isfinite(rates[s]) or rates[s] <= 0
        ]
        if not council.model_name(cfg, role):
            missing.append(role.upper() + "_MODEL")
        if not council.credential(cfg, role):
            missing.append(role.upper() + "_API_KEY")
        readiness[role] = missing
    return readiness


def probe(db, cfg, role):
    """No user input, no news or portfolio is ever included."""
    env = role.upper()
    url = os.getenv(env + "_BASE_URL", cfg["roles"][role]["url"])
    remote = Client(
        True,
        dict(
            FIN_API_KEY=council.credential(cfg, role) or "",
            FIN_MODEL=council.model_name(cfg, role) or "",
            FIN_BASE_URL=url,
        ),
    ).remote
    headline = "模拟研究样本：网络安全服务需求尚未获得订单证实"
    if role == "deepseek":
        prompt = {
            "topics": ["网络安全", "AI 应用"],
            "items": [{"id": "i0", "text": headline, "kind": "news"}],
        }
        answer, trace = council.ask(db, cfg, role, prompt, system_override=routing.PROMPT)
        routing.parse(answer, {"i0"}, {"网络安全": None, "AI 应用": None})
    else:
        packet = dict(
            topic="网络安全",
            pool={"DEMO": ["模拟研究企业"]},
            documents={"E0": headline},
            routed=["E0"],
            boards=[],
            company={},
        )
        answer, trace = council.ask(db, cfg, role, packet)
        council.check(answer, packet, "网络安全")
    return dict(remote=remote, valid=True, **trace)


def cost_estimate(cfg, role, input_tokens=2500):
    """Upper-bound estimate of one synthetic probe in CNY, using configured prices."""
    c = cfg["roles"][role]
    price_in, price_out = c.get("in"), c.get("out")
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in (price_in, price_out)):
        return None
    return round(
        (input_tokens * price_in + c.get("max_tokens", 1800) * price_out) / 1e6, 4
    )


def run(cfg, root, execute=False, roles=ROLES):
    readiness = check_config(cfg)
    for role, missing in readiness.items():
        est = cost_estimate(cfg, role)
        probe_cost = "" if est is None else f"（合成联调单次上限约 {est:.4f} 元）"
        print(role, "缺少 " + ", ".join(missing) if missing else "参数已配置" + probe_cost)
    if not cfg.get("remote_sources"):
        print("未授权外发任何真实来源。合成联调不需要放开真实材料。")
    if not roles or not execute or any(readiness[k] for k in roles):
        return False
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(council.ledger_file(cfg, root), timeout=15)
    report = dict(
        at=now(), settings=desk.settings_hash(cfg), code=desk.code_hash(), synthetic=True, roles={}
    )
    try:
        for role in dict.fromkeys(roles):
            try:
                r = probe(db, cfg, role)
            except ModelError as e:
                r = dict(valid=False, error=str(e))
            except (ValueError, KeyError, TypeError, AttributeError, OSError):
                r = dict(valid=False, error="configuration_or_schema")
            report["roles"][role] = r
            print(role, "通过" if r["valid"] else r["error"])
    finally:
        db.close()
    ok = all(x.get("remote") and x["valid"] for x in report["roles"].values())
    report["all_remote_ok"] = ok and set(report["roles"]) == set(ROLES)
    report["finished"] = now()
    path = root / ("probe-" + uuid.uuid4().hex[:12] + ".json")
    desk.write(path, dict(report, digest=key(report)))
    print(path)
    return ok


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config.json")
    parser.add_argument("--out", type=Path, default=ROOT / "runs")
    parser.add_argument("--allow-model-calls", action="store_true")
    parser.add_argument("--roles", nargs="+", choices=ROLES, default=ROLES)
    a = parser.parse_args()
    passed = run(desk.load(a.config), a.out / "forward", a.allow_model_calls, a.roles)
    if a.allow_model_calls and not passed:
        raise SystemExit("未通过指定模型的远端联调")
