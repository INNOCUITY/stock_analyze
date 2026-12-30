"""Read independent concept universes without conflating their constituents."""

import datetime as dt
import json, math, re, time, os, uuid
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from market_data import number
from llm import strict_json

SINA = "新浪财经概念"
URL = "https://finance.sina.com.cn/stock/sl/"


def read(url, params):
    req = Request(url + "?" + urlencode(params), headers={"User-Agent": "IndependentResearchDesk/3.0"})
    with urlopen(req, timeout=14) as resp:
        raw = resp.read(3000001)
    if len(raw) > 3000000:
        raise ValueError("过大响应")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gb18030")


def sina_boards(only=None):
    text = read("https://money.finance.sina.com.cn/q/view/newFLJK.php", {"param": "class"})
    obj = strict_json(text[text.index("{") :].strip().rstrip(";"))
    out = []
    for label, raw in obj.items():
        row = raw.split(",")
        if len(row) < 8 or not re.fullmatch("gn_[A-Za-z0-9_]+", label) or label != row[0]:
            continue
        pct = number(row[5])
        size = number(row[2])
        if pct is None or not size or size < 1 or abs(pct) > 50:
            continue
        if only is not None and label not in only:
            continue
        out.append(
            dict(
                board_id=label,
                name=row[1],
                src=SINA,
                market="CN",
                members={},
                pct=pct,
                expected_members=int(size),
                link=URL + "#" + label,
                watch_only=only is not None,
            )
        )
    if not out:
        raise ValueError("新浪概念无可用板块")
    return dict(boards=sorted(out, key=lambda x: -abs(x["pct"])), warnings=[])


def sina_members(b):
    label = b["board_id"]
    if not re.fullmatch("gn_[A-Za-z0-9_]+", label):
        raise ValueError("板块标识不合法")
    count = b["expected_members"]
    names = {}
    ranking = {}
    moves = {}
    for page in range(1, min(10, math.ceil(count / 80)) + 1):
        rows = strict_json(
            read(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                dict(page=page, num=80, sort="symbol", asc=1, node=label, symbol="", _s_r_a="page"),
            )
        )
        if not isinstance(rows, list) or not rows:
            break
        for row in rows:
            sym = str(row["code"])
            if not re.fullmatch("[0-9]{6}", sym) or not row["name"]:
                continue
            names[sym] = str(row["name"])
            # Sina market cap is quoted in ten-thousands.
            size = number(row.get("mktcap"))
            ranking[sym] = [number(row.get("amount")), size * 10000 if size else None]
            moves[sym] = number(row.get("changepercent"))
        if len(rows) < 80:
            break
    if len(names) != count:
        raise ValueError("成分不完整")
    b.update(members=names, member_stats=ranking, **near_limits(moves, names))
    if all(v is not None for v in moves.values()):
        b.update(up=sum(v > 0 for v in moves.values()), down=sum(v < 0 for v in moves.values()))


def details(boards):
    warnings = []
    for b in boards:
        try:
            sina_members(b)
        except Exception as exc:
            warnings.append(b["name"] + " 新浪成分缺失 " + type(exc).__name__)
    return {"boards": boards, "warnings": warnings}


def circuit(logdir, provider, set_for=0):
    path = Path(logdir) / ("boards-" + provider + ".json")
    try:
        if set_for:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix("." + uuid.uuid4().hex)
            tmp.write_text(json.dumps({"until": time.time() + set_for}))
            os.replace(tmp, path)
        if path.exists():
            return 0 < json.loads(path.read_text())["until"] - time.time() <= 86400
    except (OSError, TypeError, ValueError, KeyError):
        pass
    return False


def choose(cfg, targeted, logdir):
    import sources

    order = cfg.get("board_providers", ["eastmoney", "sina"])
    if not order or len(set(order)) != len(order) or any(x not in ("eastmoney", "sina") for x in order):
        raise ValueError("板块源配置不合法")
    reasons = []
    notes = []
    for provider in order:
        if circuit(logdir, provider):
            reasons.append(provider + " 冷却中")
            continue
        try:
            if provider == "eastmoney":
                obj = sources.poll(
                    "watch" if targeted else "ak",
                    payload=cfg.get("board_watch", {}) if targeted else None,
                    logdir=logdir,
                    timeout=45,
                )
            else:
                obj = sources.poll(
                    "sina",
                    payload=cfg.get("sina_watch", ["gn_xxaq"]) if targeted else None,
                    logdir=logdir,
                    timeout=25,
                )
            if not obj.get("boards"):
                if "RateLimit" in str(obj.get("warnings")):
                    raise sources.AdapterError("RateLimitError")
                raise sources.AdapterError("empty")
            if reasons:
                notes.append("板块切换 " + " / ".join(reasons))
            notes.append(
                f"板块源 {provider}，{len(obj['boards'])} 个板块" + ("，仅指定范围" if targeted else "")
            )
            if provider == "sina":
                notes.append("新浪概念口径独立，成分等权估计与官方指数分开标记")
            return obj, provider, notes
        except (
            OSError,
            RuntimeError,
            ValueError,
            TimeoutError,
            sources.subprocess.TimeoutExpired,
        ) as exc:
            reason = sources.failure(exc)
            reasons.append(provider + " " + reason)
            circuit(logdir, provider, 1800 if "RateLimit" in reason else 180)
    # Compatibility for explicitly configured single-provider studies.
    if not targeted and order == ["eastmoney"] and cfg.get("board_watch"):
        obj = sources.poll("watch", payload=cfg["board_watch"], logdir=logdir)
        obj.setdefault("warnings", []).append(
            "全市场板块榜不可用 " + " / ".join(reasons) + "，仅尝试指定板块"
        )
        return obj, "eastmoney", ["仅指定板块"]
    return {"boards": [], "warnings": ["板块数据缺失 " + " / ".join(reasons)]}, "none", []


def near_limits(moves, names):
    # Intraday approximation only. No claims about exact limit prices or fills.
    usable = {}
    for code, pct in moves.items():
        if pct is None or "ST" in names[code].upper() or names[code].startswith(("N", "C", "退")):
            continue
        if code.startswith(("30", "68")):
            threshold = 20
        elif code.startswith(("00", "60")):
            threshold = 10
        else:
            continue
        if abs(pct) <= threshold + 0.2:
            usable[code] = pct >= threshold - 0.2
    return {"near_limit_count": sum(usable.values()), "limit_universe": len(usable)} if usable else {}


def add_history(boards, cfg, logdir):
    """Separate proxy so extra board members never enter the main daily universe."""
    import price_sources as prices
    from sources import now, stamp
    from research import quantify

    cap = cfg.get("board_history_cap", 30)
    if type(cap) != int or not 3 <= cap <= 120:
        raise ValueError("板块成分上限无效")
    wanted = {}
    for b in boards:
        if b.get("src") != SINA or not b.get("members"):
            continue
        ordered = sorted(
            b["members"], key=lambda s: (-(b.get("member_stats", {}).get(s, [0])[0] or 0), s)
        )
        wanted[b["board_id"]] = ordered[:cap]
    if not wanted:
        return {}, []
    cut = stamp(now())
    cfg = dict(cfg, price_routing=dict(cfg.get("price_routing", {}), same_session_recovery=False))
    from research import key
    from sources import dump

    target, calendar = prices.expected("CN", cut, cfg["price_routing"].get("grace_minutes", 15))
    cache = Path(logdir) / ("sina-" + key([target, calendar, cfg["price_routing"], wanted]) + ".json")
    daily = None
    if calendar != "weekday_estimate" and cache.is_file():
        try:
            obj = strict_json(cache.read_bytes())
            if (
                obj["digest"] == key(obj["prices"])
                and 0 <= (cut - stamp(obj["observed"])).total_seconds() <= 86400
            ):
                daily = obj["prices"]
                daily["cached_at"] = obj["observed"]
        except (ValueError, KeyError, OSError, TypeError):
            pass
    if (
        daily is not None
        and daily.get("warnings")
        and (cut - stamp(daily["cached_at"])).total_seconds() > 900
    ):
        daily = None
    if daily is None:
        daily = prices.daily(wanted, cfg, False, logdir, cut)
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix("." + uuid.uuid4().hex)
            tmp.write_text(
                dump(dict(prices=daily, observed=cut.isoformat(), digest=key(daily))), encoding="utf-8"
            )
            os.replace(tmp, cache)
        except OSError:
            pass
    audit = daily["quote_audit"]
    scores = {}
    for provider, bases in daily["provider_benchmarks"].items():
        local = {s: v for s, v in daily["bars"].items() if audit["chosen"][s]["provider"] == provider}
        scores.update(
            {
                s: r
                for s, r in quantify(
                    dict(local, **bases), daily["benchmarks"], cut, audit["expected"]
                ).items()
                if s in local
            }
        )
    warnings = list(daily["warnings"])
    for b in boards:
        ids = wanted.get(b["board_id"])
        if not ids:
            continue
        good = [s for s in ids if "ex5" in scores.get(s, {})]
        stale = [
            s
            for s in ids
            if s not in good
            and any(
                t.get("status") == "stale"
                and t.get("last")
                and (cut.date() - dt.date.fromisoformat(t["last"])).days > 30
                for t in audit["history"].get(s, [])
            )
        ]
        b.update(
            stale_members=stale,
            history_requested=len(ids),
            history_covered=len(good),
            history_symbols=good,
            history_provisional=sum(audit["chosen"][s]["basis"] == "day_unconfirmed" for s in good),
        )
        if len(good) < 3 or len(good) < 0.8 * len(ids):
            warnings.append(b["name"] + " 成分行情覆盖不足，未计算代理超额")
            continue
        b.update(
            history_asof=scores[good[0]]["asof"],
            history_base="510300，当前成分等权估计",
            ex5=round(sum(scores[s]["ex5"] for s in good) / len(good), 2),
            history_proxy=True,
        )
    return daily, warnings


def watch_backup(cfg, primary, logdir):
    """Only replace a targeted feed as a whole, after confirming matching themes."""
    import sources

    order = cfg.get("board_providers", ["eastmoney", "sina"])
    ids = cfg.get("sina_watch")
    if (not ids or order != ["eastmoney", "sina"] or circuit(logdir, "sina")
            or not primary or any(b.get("members") for b in primary)):
        return None
    aliases = cfg.get("board_aliases", {})

    def themes(rows):
        return sorted(aliases.get(b["name"], b["name"]) for b in rows)

    try:
        rows = sources.poll("sina", payload=ids, logdir=logdir, timeout=25)["boards"]
        if themes(rows) != themes(primary):
            return None
        observed = sources.now()
        obj = sources.poll("sina_details", payload=rows, logdir=logdir)
        if obj.get("warnings") or themes(obj["boards"]) != themes(primary):
            return None
        for b in obj["boards"]:
            if (b["src"] != SINA or not b.get("members")
                    or len(b["members"]) != b.get("expected_members")):
                return None
            b["observed"] = observed
        return obj["boards"]
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, sources.subprocess.TimeoutExpired):
        return None
