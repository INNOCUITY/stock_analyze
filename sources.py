"""Collection adapters. Network is opt-in. URLs or titles from stories are never fetched."""

import datetime as dt
import email.utils
import json, sqlite3, math, re, os, subprocess, sys, urllib.request
from pathlib import Path
from feeds import fetch, valid_link
from llm import strict_json
from zoneinfo import ZoneInfo

CN = ZoneInfo("Asia/Shanghai")
ROOT = Path(__file__).resolve().parent


def now():
    return dt.datetime.now(CN).isoformat(timespec="milliseconds")


def stamp(value):
    try:
        x = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not re.search(r"[T ]\d{2}:\d{2}", value):
            raise ValueError()
    except (ValueError, TypeError):
        try:
            x = email.utils.parsedate_to_datetime(value)
        except (ValueError, TypeError, IndexError) as exc:
            raise ValueError("无法解析发布时间") from exc
    if x.tzinfo is None:
        raise ValueError("需要时区")
    return x.astimezone(CN)


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True)


def market(s):
    if s.endswith(".HK"):
        return "HK"
    return "CN" if s.isdigit() else "US"


def catalogue(themes):
    books = {}
    for t, (_p, _pos, _neg, _check, items) in themes.items():
        books[t] = {}
        for item in items.split("|"):
            code, name = item.split(" ", 1)
            books[t][code] = name.replace("_", " ").split("/")
    return books


def trend(db, timezone="Asia/Shanghai"):
    day = now()[:10]
    db = Path(str(db).replace("{date}", day))
    if db.is_dir():
        db = db / (day + ".db")
    # Read the two public TrendRadar formats without requiring their runtime.
    con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        tables = {x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables.intersection({"rss_items", "news_items"}):
            raise ValueError("TrendRadar 数据表不匹配")
        for tab, sql in [
            (
                "news_items",
                "SELECT title,url,platform_id,NULL FROM news_items ORDER BY id DESC LIMIT 400",
            ),
            (
                "rss_items",
                "SELECT title,url,feed_id,published_at FROM rss_items ORDER BY id DESC LIMIT 400",
            ),
        ]:
            if tab in tables:
                for title, url, src, pub in con.execute(sql):
                    if isinstance(pub, str) and re.fullmatch(
                        r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d(\.\d+)?)?", pub
                    ):
                        pub = (
                            dt.datetime.fromisoformat(pub).replace(tzinfo=ZoneInfo(timezone)).isoformat()
                        )
                    yield dict(title=title, link=url, source="TrendRadar/" + str(src), published=pub)
    finally:
        con.close()


def normal_event(e, at, history=False):
    if not valid_link(e["link"]) or not e["title"].strip():
        raise ValueError("无有效链接或标题")
    row = {k: str(e[k]).strip()[:900] for k in ("source", "title", "link")}
    seen = stamp(e["seen"]) if history else stamp(at)
    raw = e.get("published")
    if raw:
        try:
            pub = stamp(raw)
        except (ValueError, TypeError, OverflowError):
            raise ValueError("发布时间不可解析")
        if pub > stamp(at):
            raise ValueError("未来新闻")
    else:
        pub = None
    row.update(
        published=pub.isoformat() if pub else None,
        seen=seen.isoformat(),
        group=e.get("group", ""),
        title_remote=e.get("allow_remote", False) is True,
    )
    if e.get("allow_eval", True) is not True or e.get("allow_store", True) is not True:
        raise ValueError("未授权材料")

    if e.get("local_excerpt") is True:
        row.update(title_remote=False, local_excerpt=True)
    if e.get("date_only") is True:
        row["date_only"] = True
    if e.get("assumed_zone"):
        row["assumed_zone"] = str(e["assumed_zone"])[:60]
    if e.get("store_summary") is True and isinstance(e.get("summary"), str) and e.get("summary"):
        row.update(
            summary=e["summary"].strip()[:600], summary_remote=e.get("allow_summary_remote") is True and not e.get("local_excerpt")
        )
    return row


def akboards(ak, threshold=2, maximum=4):
    from market_data import overview, select, enrich

    result = overview(ak)
    enrich(ak, select(result["boards"], threshold, maximum), stamp(now()), result["warnings"])
    return result


def yahoo(s):
    if market(s) == "HK":
        return s[:-3].lstrip("0").zfill(4) + ".HK"
    if market(s) == "CN":
        if len(s) != 6 or s.startswith(("4", "8", "92")):
            return None
        if s.startswith(("5", "6", "900")):
            return s + ".SS"
        if s.startswith(("0", "1", "2", "3")):
            return s + ".SZ"
        return None
    return s


BENCHMARKS = {"CN": "510300", "HK": "02800.HK", "US": "SPY"}


def quotes(yf, books, requested=None):
    # Only closed, aligned sessions for return calculations. Conservative local closing buffer.
    benchmarks = BENCHMARKS.copy()
    symbols = (
        sorted(set(benchmarks.values()).union(*(set(x) for x in books.values())))
        if requested is None
        else requested
    )
    warnings = ["当前行情源不支持 " + s for s in symbols if not yahoo(s)]
    symbols = [s for s in symbols if yahoo(s)]
    df = yf.download(
        [yahoo(s) for s in symbols],
        period="6mo",
        interval="1d",
        auto_adjust=True,
        threads=3,
        progress=False,
        group_by="ticker",
        ignore_tz=True,
        timeout=12,
    )
    bars = {}
    for s in symbols:
        try:
            closed = dt.datetime.now(
                ZoneInfo("America/New_York" if market(s) == "US" else "Asia/Shanghai")
            )
            xs = df[yahoo(s)]["Close"].dropna()
            bars[s] = {
                str(k.date()): float(v)
                for k, v in xs.items()
                if v > 0
                and math.isfinite(v)
                and (k.date() < closed.date() or (k.date() == closed.date() and closed.hour >= 18))
            }
        except (KeyError, TypeError, AttributeError, ValueError):
            continue
    bars = {k: v for k, v in bars.items() if v}
    if not bars:
        raise ValueError("空行情")
    for m, code in benchmarks.items():
        if requested is None and code not in bars:
            warnings.append(m + " 基准缺失 " + yahoo(code) + "，无法计算相对收益")
    if len(bars) < len(symbols):
        warnings.append("日线缺少 " + str(len(symbols) - len(bars)) + " 只证券")
    return dict(bars=bars, benchmarks=benchmarks, source="yfinance · 日线", warnings=warnings)


def sec(trial=False, extra=()):
    import time

    ua = os.getenv("RADAR_USER_AGENT", "")
    if "@" not in ua:
        raise ValueError("SEC 需要 RADAR_USER_AGENT")
    req = urllib.request.Request(
        "https://www.sec.gov/files/company_tickers.json", headers={"User-Agent": ua}
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        mapping = {x["ticker"].upper(): str(int(x["cik_str"])).zfill(10) for x in json.load(r).values()}
    books = catalogue(strict_json((ROOT / "themes.json").read_text(encoding="utf-8")))
    symbols = sorted(
        {k for names in books.values() for k in names if market(k) == "US"}
        | {s for s in extra if market(s) == "US"}
    )
    result = []
    warnings = []
    for code in symbols[:1] if trial else symbols:
        cik = mapping.get(code.replace(".", "-"))
        if not cik:
            warnings.append(code + " 缺 CIK")
            continue
        time.sleep(0.18)
        prior = len(result)
        try:
            url = "https://data.sec.gov/api/xbrl/companyfacts/CIK" + cik + ".json"
            req = urllib.request.Request(url, headers={"User-Agent": ua})
            with urllib.request.urlopen(req, timeout=12) as r:
                facts = json.load(r)["facts"]["us-gaap"]
            rows = {}
            for name, keys in [
                ("revenue", ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues"]),
                ("profit", ["NetIncomeLoss"]),
                ("ocf", ["NetCashProvidedByUsedInOperatingActivities"]),
            ]:
                for key in keys:
                    for f in facts.get(key, {}).get("units", {}).get("USD", []):
                        if f.get("form") not in ("10-K", "20-F") or not f.get("start"):
                            continue
                        days = (dt.date.fromisoformat(f["end"]) - dt.date.fromisoformat(f["start"])).days
                        if not 350 <= days <= 380:
                            continue
                        ident = (f["end"], f["start"], f["accn"], f["filed"])
                        rows.setdefault(ident, {}).setdefault(name, round(f["val"] / 1e8, 4))
            for (end, start, acc, filed), data in sorted(rows.items(), reverse=True):
                if len(data) == 3 and filed < now()[:10]:
                    result.append(
                        dict(
                            src="SEC",
                            code=code,
                            period=end + " 年报",
                            period_end=end,
                            currency="美元",
                            date=filed,
                            link="https://www.sec.gov/Archives/edgar/data/"
                            + str(int(cik))
                            + "/"
                            + acc.replace("-", "")
                            + "/"
                            + acc
                            + "-index.html",
                            **data,
                        )
                    )
                    break
            if prior == len(result):
                warnings.append(code + " 缺同口径年报")
        except Exception as exc:
            warnings.append(code + " SEC " + type(exc).__name__)
            if getattr(exc, "code", 0) in (403, 429):
                warnings.append("SEC 已停止后续请求")
                break
    return dict(finance=result, warnings=warnings)


class AdapterError(RuntimeError):
    """Contains only a sanitized exception type from the child."""


def failure(exc):
    return str(exc) if isinstance(exc, AdapterError) else type(exc).__name__


def poll(kind, timeout=100, payload=None, logdir=None):
    # Isolate optional dependencies and block indefinitely hanging upstream adapters.
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        in (
            "HOME",
            "PATH",
            "LANG",
            "LC_ALL",
            "TMPDIR",
            "USER",
            "RADAR_USER_AGENT",
            "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE",
            "HTTPS_PROXY",
            "NO_PROXY",
            "https_proxy",
            "no_proxy",
            "SYSTEMROOT",
            "WINDIR",
            "VIRTUAL_ENV",
        )
    }
    if kind == "prices" and payload.get("provider") == "eodhd" and os.getenv("EODHD_API_TOKEN"):
        env["EODHD_API_TOKEN"] = os.environ["EODHD_API_TOKEN"]
    x = subprocess.run(
        [sys.executable, "-B", str(ROOT / "sources.py"), kind],
        capture_output=True,
        timeout=timeout,
        env=env,
        input=dump(payload).encode() if payload is not None else b"",
    )
    if x.returncode and logdir:
        # Retain useful frames and error class, never request bodies, URLs, secrets or response text.
        logdir.mkdir(parents=True, exist_ok=True)
        diagnostic = []
        for line in x.stderr.decode(errors="replace").splitlines():
            match = re.search(r'File "[^"]*/([a-zA-Z0-9_.-]+.py)", line (\d+)', line)
            if match:
                diagnostic.append(":".join(match.groups()))
            if re.match(r"^[a-zA-Z0-9_.]+(Error|Exception|Timeout):", line):
                diagnostic.append(line.split(":")[0])
        with (logdir / "sources.log").open("a") as log:
            print(now(), kind, x.returncode, " ".join(diagnostic[-12:]), file=log)
    if x.returncode:
        matches = re.findall(
            r"(?m)^(?:[a-zA-Z0-9_]+\.)*([A-Za-z0-9_]+(?:Error|Exception|Timeout)):",
            x.stderr.decode(errors="replace"),
        )
        raise AdapterError(matches[-1] if matches else "AdapterError")
    return strict_json(x.stdout.decode().rsplit("\nRESULT:", 1)[-1].removeprefix("RESULT:"))


def daily_batches(books, trial, logdir):
    # Put all benchmarks first. Keep every successful batch even when another times out.
    symbols = list(dict.fromkeys([*BENCHMARKS.values(), *(s for book in books.values() for s in book)]))
    if trial:
        samples = []
        for m in BENCHMARKS:
            x = next((s for s in symbols if market(s) == m and s not in BENCHMARKS.values()), None)
            if x:
                samples.append(x)
        symbols = list(BENCHMARKS.values()) + samples
    warnings = []
    bars = {}
    for i in range(0, len(symbols), 16):
        batch = symbols[i : i + 16]
        try:
            obj = poll("daily", payload={"symbols": batch}, logdir=logdir, timeout=115)
            bars.update(obj["bars"])
            warnings.extend(obj["warnings"])
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired, KeyError) as exc:
            warnings.append(f"日线第 {i//16+1} 批 {failure(exc)}，本批 {len(batch)} 只缺失")
    for m, code in BENCHMARKS.items():
        if code not in bars:
            warnings.append(m + " 基准缺失 " + yahoo(code) + "，无法计算相对收益")
    return dict(bars=bars, benchmarks=BENCHMARKS.copy(), source="yfinance · 日线", warnings=warnings)


def collect(cfg, args):
    events = []
    errors = []
    stats = {}
    data = dict(boards=[], finance=[], bars={}, benchmarks={})
    trial = getattr(args, "dry_run", False)
    notes = []

    def accept(tag, items, external=False, feed=False):
        tested = set()
        n = 0
        rejected = 0
        for a in items:
            try:
                src = a["source"]
                if trial and src in tested:
                    continue
                if feed and cfg.get("feed_timezones", {}).get(src):
                    raw = a.get("published", "")
                    if isinstance(raw, str) and re.fullmatch(
                        r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d)?", raw
                    ):
                        zone = cfg["feed_timezones"][src]
                        a = dict(
                            a,
                            published=dt.datetime.fromisoformat(raw)
                            .replace(tzinfo=ZoneInfo(zone))
                            .isoformat(),
                            assumed_zone=zone,
                        )
                if external:
                    if "allow_eval" not in a or "allow_store" not in a:
                        raise ValueError("材料缺少授权字段")
                else:
                    a = dict(
                        a,
                        allow_remote=src in cfg["remote_sources"],
                        allow_summary_remote=src in cfg.get("remote_summary_sources", []),
                    )
                a = dict(
                    a,
                    store_summary=src in cfg.get("store_summaries", [])
                    and (not external or a.get("store_summary") is True),
                )
                item = normal_event(a, now())
                item["origin"] = "import" if external else "builtin"
                events.append(item)
                n += 1
                tested.add(src)
            except (TypeError, KeyError, ValueError, AttributeError):
                rejected += 1
        stats[tag] = stats.get(tag, 0) + n
        if rejected:
            errors.append(tag + " 剔除 " + str(rejected) + " 条无效记录")
        if not n:
            errors.append(tag + " 无可用记录")

    regional = getattr(args, "international", False)
    region_feeds = {src for feeds in cfg.get("international_feeds", {}).values() for src in feeds}
    if args.rss or regional:
        for k, url in cfg["feeds"].items():
            if not args.rss and k not in region_feeds:
                continue
            if k == "SEC" and "@" not in os.getenv("RADAR_USER_AGENT", ""):
                notes.append("SEC 订阅未启用，缺少 RADAR_USER_AGENT 联系信息")
                continue
            try:
                accept(k, fetch(k, url), feed=True)
            except Exception as exc:
                errors.append(k + " " + type(exc).__name__)
    if getattr(args, "policy", False):
        import policy_sources

        for name in policy_sources.SITES:
            try:
                rows = policy_sources.fetch(name, stamp(now()), summaries=name in cfg.get("store_summaries",[]))
                if any(r.get("summary_missing") for r in rows):
                    errors.append(name + " 部分问答摘要缺失，仅保留标题")
                accept(name, rows)
            except Exception as exc:
                errors.append(name + " " + type(exc).__name__)
        notes.append("仅公布日期的政策按当地日期筛查，发现时点取系统首见")
    for path in args.trend:
        try:
            accept("TrendRadar", trend(path, cfg.get("trend_timezone", "Asia/Shanghai")))
        except Exception as exc:
            errors.append("TrendRadar " + type(exc).__name__)
    if args.input:
        ext = strict_json(Path(args.input).read_text(encoding="utf-8"))
        if ext.get("kind") != "live":
            raise ValueError("不能将回放包作为实时输入")
        accept("外部输入", ext.get("events", []), True) if ext.get("events") else None
        if ext.get("orders"):
            import contracts
            data["orders"] = [contracts.validate(row, stamp(now())) for row in ext["orders"]]
        for key in ("boards", "finance"):
            for row in ext.get(key, []):
                if row.get("allow_store") is not True or row.get("allow_eval") is not True:
                    raise ValueError("外部资料缺少授权字段")
                if (
                    key == "boards"
                    and not 0 <= (stamp(now()) - stamp(row["observed"])).total_seconds() / 3600 < 18
                ):
                    raise ValueError("板块快照未来或已过期")
                if not valid_link(row["link"]):
                    raise ValueError("外部资料缺少来源")
                if key == "finance":
                    if type(row.get("revenue")) not in (int, float) or row["revenue"] < 0:
                        raise ValueError("财报缺少有效营收")
                    for k in ("profit", "ocf", "yoy"):
                        if row.get(k) is None:
                            row.pop(k, None)
                        elif type(row[k]) not in (int, float):
                            raise ValueError("财务字段无效")
                if key == "boards":
                    if "component_ref" in row:
                        raise ValueError("外部材料不得包含内部快照引用")
                    if (
                        not row.get("name")
                        or not row.get("src")
                        or row.get("market") not in ("CN", "HK", "US")
                    ):
                        raise ValueError("板块来源、名称或市场缺失")
                    for k in (
                        "pct",
                        "ex5",
                        "ex20",
                        "up",
                        "down",
                        "streak",
                        "amount_percentile",
                        "broken_pct",
                    ):
                        if row.get(k) is not None and (
                            type(row[k]) not in (int, float) or not math.isfinite(row[k])
                        ):
                            raise ValueError("板块数值无效")
                    if not isinstance(row.get("members", {}), dict):
                        raise ValueError("成分表格式有误")
                data[key].append(row)
    logdir = Path(getattr(args, "out", ROOT / "runs")) / "logs"
    if getattr(args, "orders", False):
        try:
            rows = poll("orders", timeout=45, payload={"days": 3 if trial else 30}, logdir=logdir)
            data.setdefault("orders", []).extend(rows)
            stats["重大合同"] = len(rows)
            data["orders_status"] = "ok" if rows else "empty"
        except Exception as exc:
            data["orders_status"] = "failed"
            errors.append("重大合同 " + failure(exc))
    if data.get("orders"):
        import contracts
        events.extend(contracts.events(data["orders"], stamp(now())))
    if getattr(args, "wire", False):
        for wire in ("财联社电报", "东方财富快讯", "同花顺快讯"):
            try:
                obj = poll(
                    "wire",
                    timeout=35,
                    payload={"source": wire, "local": cfg.get("local_brief_sources", [])},
                    logdir=logdir,
                )
                errors.extend(obj.get("warnings", []))
                accept(wire, obj["events"])
            except Exception as exc:
                errors.append(wire + " " + type(exc).__name__)
    for k in ("ak", "hot", "hacks", "daily", "sec"):
        targeted = k == "ak" and getattr(args, "watch", False)
        if not getattr(args, k, False) and not targeted and not (regional and k == "daily"):
            continue
        try:
            if k == "daily":
                from sectors import extend
                books = catalogue(extend(strict_json((ROOT / "themes.json").read_text(encoding="utf-8"))))
                from fundamentals import valid_code
                extra = list(getattr(args, "companies", None) or [])
                extra.extend(r["code"] for r in data.get("orders", [])[:60])
                if extra:
                    books["补充跟踪"] = {s:[s] for s in extra if valid_code(s)}
                import price_sources

                data["international_baskets"] = cfg.get("international_baskets", []) if not trial else []
                for sector in data["international_baskets"]:
                    if sector["topic"] not in books or any(
                        market(s) != sector["market"] for s in sector["members"]
                    ):
                        raise ValueError("样本池主题或市场无效")
                    books.setdefault(sector["topic"], {}).update(
                        {s: [n] for s, n in sector["members"].items()}
                    )
                if regional and not args.daily:
                    books = {
                        t: {k: v for k, v in b.items() if market(k) != "CN"} for t, b in books.items()
                    }
                obj = price_sources.daily(books, cfg, trial, logdir)
                audit = obj["quote_audit"]
                notes.append(
                    "日线来源 "
                    + "、".join(
                        f"{a['provider']} 可用 {a['usable']}/{a['requested']}" for a in audit["attempts"]
                    )
                )
                recovered = [
                    f"{sym}（{meta['recovered_at'][:16]}）"
                    for sym, meta in audit["chosen"].items()
                    if meta.get("recovered_at")
                ]
                if recovered:
                    notes.append(
                        f"{len(recovered)} 个代码复用同交易日已校验快照，含 " + "、".join(recovered[:6])
                    )
                provisional = sum(x["basis"] == "day_unconfirmed" for x in audit["chosen"].values())
                if provisional:
                    notes.append(f"{provisional} 个代码仅返回普通日线，复权未确认，不用于自动结算")
            elif k == "sec":
                extra = [s for b in cfg.get("international_baskets", []) for s in b["members"]]
                obj = poll("sec", logdir=logdir, payload=dict(trial=trial, extra=extra), timeout=210)
            elif k == "ak":
                import board_sources

                obj, board_provider, messages = board_sources.choose(cfg, targeted, logdir)
                notes.extend(messages)
                data["board_source"] = board_provider
            else:
                obj = poll(k, logdir=logdir, payload={"trial": trial})
            errors.extend(obj.pop("warnings", []))
            if k == "ak":
                from market_data import select

                boards = obj["boards"]
                for b in boards:
                    b["observed"] = now()
                if trial:
                    del boards[1:]
                chosen = select(
                    [b for b in boards if targeted or b["name"] not in cfg.get("muted_boards", [])],
                    0 if trial or targeted else cfg["min_move_pct"],
                    1 if trial else cfg.get("max_board_details", 4),
                )
                if chosen:
                    limited = False
                    try:
                        detail = poll(
                            "sina_details" if board_provider == "sina" else "details",
                            payload=chosen,
                            logdir=logdir,
                        )
                        errors.extend(detail["warnings"])
                        limited = "RateLimit" in str(detail["warnings"])
                        for b, extra in zip(chosen, detail["boards"]):
                            b.update(extra)
                    except Exception as exc:
                        limited = "RateLimit" in failure(exc)
                        errors.append("板块详情缺失，保留涨跌榜 " + type(exc).__name__)
                    if limited and targeted and not trial and board_provider == "eastmoney":
                        backup = board_sources.watch_backup(cfg, boards, logdir)
                        if backup:
                            data["board_source"] = board_provider = "sina"
                            obj["boards"] = backup
                            notes.append("东财成分限流，指定板块整体切换为新浪独立口径")
                    if getattr(args, "caps", False) and board_provider == "eastmoney":
                        missing = {
                            s
                            for b in chosen
                            for s, pair in b.get("member_stats", {}).items()
                            if not pair[1]
                        }
                        if missing:
                            try:
                                caps = poll("caps", timeout=45, payload=sorted(missing), logdir=logdir)
                                stats["市值补录"] = len(caps)
                                for b in chosen:
                                    for sym, pair in b.get("member_stats", {}).items():
                                        if not pair[1] and sym in caps:
                                            pair[1] = caps[sym]
                                if len(caps) < len(missing):
                                    errors.append(f"仍缺 {len(missing)-len(caps)} 家市值")
                            except Exception as exc:
                                errors.append("市值补录失败 " + type(exc).__name__)
            if "events" in obj:
                if k == "hacks" and not obj["events"]:
                    stats[k] = 0
                else:
                    accept(k, obj["events"])
                continue
            for field, v in obj.items():
                if field in ("finance", "boards"):
                    if trial:
                        v = v[:1]
                    for row in v:
                        row.setdefault("observed", now())
                        row["allow_remote"] = row["src"] in (
                            cfg["remote_sources"] if field == "boards" else cfg.get("remote_metrics", [])
                        )
                    data[field].extend(v)
                else:
                    data[field] = v
            stats[k] = len(obj.get("boards") or obj.get("bars") or obj.get("finance") or [])
            if trial and k == "sec":
                stats[k] = min(1, stats[k])
        except Exception as exc:
            errors.append(k + " " + failure(exc) + "，请检查网络、依赖和权限")
    if (
        data.get("board_source") == "sina"
        and (
            getattr(args, "board_history", False)
            or getattr(args, "daily", False)
            or cfg.get("auto_sina_history", False)
        )
        and not trial
    ):
        import board_sources

        try:
            history, issues = board_sources.add_history(data["boards"], cfg, logdir)
            data["board_history"] = history
            if history.get("cached_at"):
                notes.append("新浪板块成分历史复用同交易日缓存 " + history["cached_at"][:16])
            errors.extend(issues)
            notes.append("新浪板块五日超额按当前成分等权估计，非历史指数，接近涨停为粗略估计")
        except Exception as exc:
            errors.append("新浪成分代理超额缺失 " + type(exc).__name__)
    if regional or args.rss:
        data["region_feeds"] = cfg.get("international_feeds", {})
    if data.get("benchmarks"):
        for m, sym in data["benchmarks"].items():
            if data["bars"].get(sym):
                notes.append(m + " 基准日线截至 " + max(data["bars"][sym]))
        notes.append("以各市场已收盘日线为准，自选股等权涨跌不代表盘中板块行情")
    local_count = sum(e.get("local_excerpt", False) for e in events)
    if local_count:
        notes.append(f"{local_count} 条无标题快讯仅在本地按摘录筛查")
    data.update(events=events, errors=errors, stats=stats, at=now(), kind="live", note="。".join(notes))
    return data


if __name__ == "__main__":
    k = sys.argv[1]
    if k in ("ak", "details", "wire", "hot", "caps", "watch"):
        import akshare
        import market_data, news

        if k == "ak":
            answer = market_data.overview(akshare)
        elif k == "details":
            answer = dict(boards=strict_json(sys.stdin.read()), warnings=[])
            market_data.enrich(akshare, answer["boards"], stamp(now()), answer["warnings"])
        elif k == "wire":
            params = strict_json(sys.stdin.read())
            answer = news.wires(akshare, params["source"], params["local"])
        elif k == "watch":
            answer = market_data.watch(akshare, strict_json(sys.stdin.read()))
        elif k == "caps":
            answer = market_data.market_caps(akshare, strict_json(sys.stdin.read()))
        else:
            answer = news.attention(akshare)
    elif k == "hacks":
        import news

        answer = news.hacks(stamp(now()))
    elif k in ("sina", "sina_details"):
        import board_sources

        obj = strict_json(sys.stdin.read() or "null")
        answer = board_sources.sina_boards(obj) if k == "sina" else board_sources.details(obj)
    elif k == "prices":
        import price_sources

        answer = price_sources.batch(**strict_json(sys.stdin.read()))
    elif k == "daily":
        import yfinance

        books = catalogue(strict_json((ROOT / "themes.json").read_text()))
        requested = strict_json(sys.stdin.read() or "{}").get("symbols")
        answer = quotes(yfinance, books, requested)
    elif k == "sec":
        answer = sec(**strict_json(sys.stdin.read() or "{}"))
    elif k == "orders":
        import contracts
        answer = contracts.fetch(**strict_json(sys.stdin.read()))
    elif k == "company":
        from fundamentals import batch

        answer = batch(**strict_json(sys.stdin.read()))
    else:
        raise ValueError(k)
    print("RESULT:" + dump(answer))
