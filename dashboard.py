"""Local read-only interactive dashboard server for Agent Finance (127.0.0.1 only)."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs, urlparse
import webbrowser

import contracts
import desk
import event_stream as es
import market_watch as mw
import pipeline_queue as pq
import pipeline_study as ps
import portfolio
import sectors
import sources
import stream_boards as sb
import stream_report as sr
from dashboard_ui import HTML_PAGE
from sources import BENCHMARKS, ROOT, dump, market, now, stamp

OVERSEAS_OR_POLICY = frozenset(
    {
        "白宫总统行动",
        "美国联邦公报 BIS",
        "Federal Reserve",
        "商务部发言人",
        "外交部发言人",
        "国家统计局",
        "香港政府新闻公报",
        "香港电台财经",
        "CNBC",
        "MarketWatch",
        "OpenAI News",
        "Hugging Face",
        "Hacker News",
        "BleepingComputer",
        "CoinDesk",
        "DefiLlama",
        "SEC",
    }
)
PHASE_ORDER = {"early": 0, "follow": 1, "watch": 2, "crowded": 3, "avoid": 4}


def open_ro(db_path):
    path = Path(db_path)
    if not path.exists():
        return es.connect(":memory:")
    try:
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5.0)
        con.execute("SELECT 1").fetchone()
    except sqlite3.OperationalError:
        con = sqlite3.connect(str(path), timeout=5.0)
        con.execute("PRAGMA query_only = ON")
    con.row_factory = sqlite3.Row
    return con


def _safe_json(raw, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _status_map(db):
    out = {}
    for row in db.execute("SELECT job, at, detail FROM status"):
        out[row["job"]] = {"at": row["at"], "data": _safe_json(row["detail"], {})}
    return out


def _quotes_map(status):
    quotes = {}
    for m in ("CN", "HK", "US"):
        raw = (status.get("quotes_" + m) or {}).get("data") or {}
        if isinstance(raw, dict):
            for sym, arr in raw.items():
                if isinstance(arr, list) and len(arr) >= 4:
                    quotes[sym] = {
                        "at": arr[0],
                        "pct": arr[1],
                        "price": arr[2],
                        "prev": arr[3],
                    }
    return quotes


def _board_lookup(status):
    boards_job = (status.get("boards") or {}).get("data") or {}
    if not isinstance(boards_job, dict):
        return [], {}
    risk_rows = boards_job.get("risk") or []
    by_topic = defaultdict(list)
    for b in risk_rows:
        for t in b.get("topics") or []:
            by_topic[t].append(b)
    for t in by_topic:
        by_topic[t].sort(key=lambda x: (x.get("score") is None, -(x.get("score") or 0), -abs(x.get("pct") or 0)))
    return risk_rows, dict(by_topic)


def _topic_dir_from_votes(votes, topic):
    if not isinstance(votes, dict):
        return "unknown"
    route = votes.get("route") or {}
    d = (route.get("directions") or {}).get(topic)
    if d in ("up", "down", "unknown"):
        return d
    vals = []
    for role in ("deepseek", "kimi"):
        rv = votes.get(role) or {}
        topics = rv.get("topics") or []
        dirs = rv.get("directions") or []
        if topic in topics:
            idx = topics.index(topic)
            sym = dirs[idx] if idx < len(dirs) else rv.get("direction")
            if sym == "+":
                vals.append("up")
            elif sym == "-":
                vals.append("down")
    if vals and len(set(vals)) == 1:
        return vals[0]
    return route.get("impact", "unknown") if route.get("impact") in ("up", "down") else "unknown"


def _enrich_company(card, topic, topic_dir, board_score, quotes, completed_at, events=None):
    sym = card["symbol"]
    m = market(sym)
    q = dict(card.get("price") or {})
    f = dict(card.get("financials") or {})
    val = card.get("valuation") or {}
    live_q = quotes.get(sym)
    risks = list(card.get("risks") or [])
    phase = ps.entry_phase(q, card.get("intraday"), risks, topic_dir, board_score)
    orders_out = []
    for o in (card.get("orders") or [])[:3]:
        scale = o.get("scale")
        if scale is None and o.get("amount") and o.get("prior_sales") and o.get("stage") in ("sale", "award"):
            scale = round(o["amount"] / o["prior_sales"] * 100, 2)
        orders_out.append(
            {
                "date": o.get("date"),
                "stage": contracts.STAGES.get(o.get("stage"), o.get("stage", "合同")),
                "contract": o.get("contract"),
                "signatory": o.get("signatory") or "签署主体待核",
                "amount": o.get("amount"),
                "currency": o.get("currency", ""),
                "scale_pct": scale,
                "link": o.get("link") if sources.valid_link(o.get("link", "")) else None,
            }
        )
    pe = val.get("pe")
    pb = val.get("pb")
    return {
        "symbol": sym,
        "name": card.get("name") or sym,
        "market": m,
        "topic": topic,
        "direction": topic_dir,
        "named": bool(card.get("named")),
        "stage": card.get("stage") or "",
        "short": card.get("short") or "",
        "long": card.get("long") or "",
        "phase": phase,
        "risks": risks,
        "check_risks": (card.get("check") or {}).get("risks") or [],
        "claim": card.get("claim"),
        "quote": live_q
        or (
            {"at": q.get("asof"), "pct": q.get("pct"), "price": None, "prev": None}
            if q.get("pct") is not None
            else None
        ),
        "quant": {
            "asof": q.get("asof"),
            "benchmark": q.get("benchmark") or BENCHMARKS.get(m),
            "provider": q.get("provider"),
            "pct": q.get("pct"),
            "ex5": q.get("ex5"),
            "ex20": q.get("ex20"),
            "residual5_pct": q.get("residual5_pct"),
            "beta": q.get("beta"),
            "alpha_bp": q.get("alpha_bp"),
            "r2": q.get("r2"),
            "rsi14": q.get("rsi14"),
            "vol20_pct": q.get("vol20_pct"),
            "drawdown20_pct": q.get("drawdown20_pct"),
            "mom5_pct": q.get("mom5_pct"),
            "mom20_pct": q.get("mom20_pct"),
            "mom60_pct": q.get("mom60_pct"),
            "breakout20": q.get("breakout20"),
            "uncertain": bool(q.get("uncertain")),
        },
        "valuation": {
            "pe": pe,
            "pb": pb,
        },
        "financials": {
            "period": f.get("period") or f.get("period_end"),
            "period_end": f.get("period_end"),
            "currency": f.get("currency"),
            "revenue": f.get("revenue"),
            "profit": f.get("profit"),
            "yoy": f.get("yoy"),
            "margin_pct": f.get("margin_pct"),
            "ocf_ratio": f.get("ocf_ratio"),
            "src": f.get("src"),
            "link": f.get("link") if sources.valid_link(f.get("link", "")) else None,
        }
        if f
        else None,
        "orders": orders_out,
        "events": events or [],
        "completed": completed_at,
    }


def build_snapshot(db_path=None, cfg=None, hours=72):
    cfg = cfg or pq.config()
    db_file = db_path or (es.HOME / "pipeline.sqlite")
    cut = stamp(now())
    catalog = sectors.extend(desk.load(ROOT / "themes.json"))

    with closing(open_ro(db_file)) as db:
        status = _status_map(db)
        quotes = _quotes_map(status)
        board_rows, boards_by_topic = _board_lookup(status)

        # 1. Feeds & market sessions
        feed_rows = [
            {
                "name": r["name"],
                "attempted": r["attempted"],
                "ok": r["ok"],
                "count": r["count"],
                "added": r["added"],
                "error": r["error"],
                "healthy": bool(r["ok"] and not r["error"]),
            }
            for r in db.execute("SELECT * FROM feeds ORDER BY error IS NOT NULL DESC, name")
        ]
        sessions = {
            m: {
                "open": mw.trading(m, cut),
                "pulse": (status.get("pulse_" + m) or {}).get("data") or {},
            }
            for m in ("CN", "HK", "US")
        }

        # 2. Reprints count & named-article lookup
        reprints = dict(
            db.execute("SELECT cluster, sum(version='repost') FROM stories GROUP BY cluster").fetchall()
        )
        named_by_article = defaultdict(list)
        reviews_by_topic = defaultdict(list)
        all_done_reviews = []
        for r in db.execute(
            """SELECT r.*, a.item AS article_item, a.votes AS article_votes, a.origin AS article_origin
               FROM reviews r JOIN stories a ON r.article = a.id
               WHERE r.status IN ('done', 'partial') AND r.completed IS NOT NULL
               ORDER BY r.completed DESC"""
        ):
            cards = _safe_json(r["content"], [])
            item = _safe_json(r["article_item"], {})
            votes = _safe_json(r["article_votes"], {})
            for c in cards:
                if c.get("named"):
                    label = f'{c.get("name", c["symbol"])}({c["symbol"]})'
                    if label not in named_by_article[r["article"]]:
                        named_by_article[r["article"]].append(label)
            entry = (r, cards, item, votes)
            all_done_reviews.append(entry)
            age_h = (cut - stamp(r["completed"])).total_seconds() / 3600.0
            if hours <= 0 or age_h <= hours:
                reviews_by_topic[r["topic"]].append(entry)

        # 3. Rolling news stream (exclude raw repost duplicates, show reprint badge instead)
        news_stream = []
        for r in db.execute(
            """SELECT id, cluster, version, seen, published, origin, item, state, votes
               FROM stories WHERE version != 'repost'
               ORDER BY seen DESC LIMIT 140"""
        ):
            item = _safe_json(r["item"], {})
            votes = _safe_json(r["votes"], {})
            route = votes.get("route") or {}
            topics = route.get("topics") or []
            directions = route.get("directions") or {}
            if not topics:
                # Check if signals table linked topics to this article
                pass
            src = item.get("source") or "未知来源"
            news_stream.append(
                {
                    "id": r["id"],
                    "cluster": r["cluster"],
                    "seen": r["seen"],
                    "published": r["published"] or item.get("published") or r["seen"],
                    "source": src,
                    "title": item.get("title") or "",
                    "link": item.get("link") if sources.valid_link(item.get("link", "")) else None,
                    "novelty": item.get("novelty") or r["version"] or "new",
                    "changes": item.get("changes") or [],
                    "reprints": int(reprints.get(r["cluster"]) or 0),
                    "state": r["state"],
                    "topics": topics,
                    "directions": directions,
                    "impact": route.get("impact", "unknown"),
                    "named": named_by_article.get(r["id"], []),
                    "overseas_policy": src in OVERSEAS_OR_POLICY,
                }
            )

        # 4. Hot Topic Clusters from signals + reviews
        sig_rows = db.execute(
            """SELECT s.*, a.item AS article_item, a.votes AS article_votes, a.version AS article_version
               FROM signals s JOIN stories a ON s.article = a.id
               ORDER BY s.seen DESC"""
        ).fetchall()

        topic_signals = defaultdict(list)
        for s in sig_rows:
            age_h = (cut - stamp(s["seen"])).total_seconds() / 3600.0
            if hours > 0 and age_h > hours:
                continue
            topic_signals[s["topic"]].append(s)

        # If window has no signals (e.g., after long holiday), fall back to all signals
        effective_hours = hours
        if not topic_signals and sig_rows:
            effective_hours = 0
            for s in sig_rows:
                topic_signals[s["topic"]].append(s)
            reviews_by_topic.clear()
            for entry in all_done_reviews:
                reviews_by_topic[entry[0]["topic"]].append(entry)

        clusters = []
        global_companies = {"CN": {}, "HK": {}, "US": {}}
        factor_pool = {}

        for topic, sigs in topic_signals.items():
            dir_counts = Counter()
            events = []
            queued_books = {}
            for s in sigs:
                item = _safe_json(s["article_item"], {})
                votes = _safe_json(s["article_votes"], {}) or _safe_json(s["votes"], {})
                t_dir = _topic_dir_from_votes(votes, topic)
                dir_counts[t_dir] += 1
                ds_reason = (votes.get("deepseek") or {}).get("reason") or ""
                km_reason = (votes.get("kimi") or {}).get("reason") or ""
                for sym, aliases in (_safe_json(s["book"], {}) or {}).items():
                    queued_books.setdefault(sym, aliases[0] if isinstance(aliases, list) and aliases else str(aliases))
                if len(events) < 25:
                    events.append(
                        {
                            "signal_id": s["id"],
                            "article_id": s["article"],
                            "seen": s["seen"],
                            "title": item.get("title") or "",
                            "source": item.get("source") or "",
                            "link": item.get("link") if sources.valid_link(item.get("link", "")) else None,
                            "direction": t_dir,
                            "novelty": item.get("novelty") or s["article_version"] or "new",
                            "named": named_by_article.get(s["article"], []),
                            "deepseek_reason": ds_reason,
                            "kimi_reason": km_reason,
                            "priority": s["priority"],
                        }
                    )

            up_n, down_n = dir_counts["up"], dir_counts["down"]
            if up_n > down_n and up_n > 0:
                consensus_dir = "up"
            elif down_n > up_n and down_n > 0:
                consensus_dir = "down"
            elif up_n > 0 and down_n > 0:
                consensus_dir = "mixed"
            else:
                consensus_dir = "unknown"

            matched_boards = boards_by_topic.get(topic, [])
            top_board = matched_boards[0] if matched_boards else None
            board_score = top_board.get("score") if top_board else None

            # Gather latest company cards for this topic
            by_sym = {}
            sym_events = defaultdict(list)
            for r, cards, item, votes in reviews_by_topic.get(topic, []):
                t_dir = _topic_dir_from_votes(votes, topic)
                if t_dir == "unknown" and consensus_dir in ("up", "down"):
                    t_dir = consensus_dir
                ev_note = {
                    "title": item.get("title") or "",
                    "source": item.get("source") or "",
                    "link": item.get("link") if sources.valid_link(item.get("link", "")) else None,
                    "at": r["completed"],
                    "direction": t_dir,
                }
                for c in cards:
                    sym = c["symbol"]
                    if c.get("named") and len(sym_events[sym]) < 5:
                        sym_events[sym].append(ev_note)
                    if sym not in by_sym or (c.get("named") and not by_sym[sym][0].get("named")):
                        by_sym[sym] = (c, t_dir, r["completed"])

            markets = {"CN": [], "HK": [], "US": []}
            for sym, (c, t_dir, comp_at) in by_sym.items():
                enriched = _enrich_company(
                    c, topic, t_dir, board_score, quotes, comp_at, sym_events.get(sym, [])
                )
                m = enriched["market"]
                markets[m].append(enriched)
                prev_g = global_companies[m].get(sym)
                if not prev_g or (enriched["named"] and not prev_g["named"]):
                    global_companies[m][sym] = enriched
                if sym not in factor_pool or (enriched["named"] and not factor_pool[sym]["named"]):
                    factor_pool[sym] = dict(enriched, topics=[topic])
                elif topic not in factor_pool[sym]["topics"]:
                    factor_pool[sym]["topics"].append(topic)

            # Fallback if reviews for this cluster are still queued
            if not any(markets.values()) and queued_books:
                for sym, name in list(queued_books.items())[:9]:
                    m = market(sym)
                    q_live = quotes.get(sym)
                    markets[m].append(
                        {
                            "symbol": sym,
                            "name": name,
                            "market": m,
                            "topic": topic,
                            "direction": consensus_dir if consensus_dir in ("up", "down") else "unknown",
                            "named": False,
                            "stage": "队列核验中，待财报与估值落库",
                            "short": "后台正在拉取财报与估值数据，稍后自动补齐",
                            "long": (catalog.get(topic) or ["", "", "", ""])[3],
                            "phase": {"code": "watch", "label": "核验排队", "reason": "研究队列正在处理该线索"},
                            "risks": [],
                            "check_risks": [],
                            "claim": None,
                            "quote": q_live,
                            "quant": {"benchmark": BENCHMARKS.get(m)},
                            "valuation": {"pe": None, "pb": None},
                            "financials": None,
                            "orders": [],
                            "events": [],
                            "completed": None,
                        }
                    )

            for m in ("CN", "HK", "US"):
                markets[m].sort(
                    key=lambda x: (
                        not x["named"],
                        PHASE_ORDER.get(x["phase"]["code"], 9),
                        -(x["quant"].get("residual5_pct") if x["quant"].get("residual5_pct") is not None else -999),
                    )
                )

            meta = catalog.get(topic) or [[], "待补充传导路径", "待补充反方条件", "待补充验证指标"]
            named_total = sum(1 for m in markets.values() for x in m if x["named"])
            clusters.append(
                {
                    "topic": topic,
                    "signal_count": len(sigs),
                    "named_count": named_total,
                    "direction": consensus_dir,
                    "dir_counts": {"up": up_n, "down": down_n, "unknown": dir_counts["unknown"]},
                    "latest_seen": sigs[0]["seen"],
                    "max_priority": max((s["priority"] or 0) for s in sigs),
                    "chain": meta[1],
                    "downside": meta[2],
                    "verify": meta[3],
                    "board": top_board,
                    "boards": matched_boards[:4],
                    "events": events,
                    "markets": markets,
                }
            )

        clusters.sort(
            key=lambda c: (
                c["signal_count"],
                c["named_count"],
                c["max_priority"],
                c["latest_seen"],
            ),
            reverse=True,
        )

        all_markets = {}
        for m in ("CN", "HK", "US"):
            arr = list(global_companies[m].values())
            arr.sort(
                key=lambda x: (
                    not x["named"],
                    PHASE_ORDER.get(x["phase"]["code"], 9),
                    -(x["quant"].get("residual5_pct") if x["quant"].get("residual5_pct") is not None else -999),
                )
            )
            all_markets[m] = arr

        # 5. Forward settlement ledger & model spend
        fc_by_horizon = defaultdict(lambda: {"total": 0, "up": 0, "down": 0, "unknown": 0, "settled": 0, "hits": 0, "excess_sum": 0.0})
        labels_map = {
            r["id"]: _safe_json(r["data"], {})
            for r in db.execute("SELECT id, data FROM labels")
        }
        recent_forecasts = []
        for r in db.execute("SELECT id, market, ready, body FROM forecasts ORDER BY ready DESC"):
            body = _safe_json(r["body"], {})
            h = body.get("horizon")
            if not h:
                continue
            slot = fc_by_horizon[h]
            slot["total"] += 1
            d_code = body.get("direction", "unknown")
            slot[d_code if d_code in ("up", "down") else "unknown"] += 1
            lbl = labels_map.get(r["id"])
            if lbl:
                slot["settled"] += 1
                if lbl.get("hit") is True:
                    slot["hits"] += 1
                if isinstance(lbl.get("excess_pct"), (int, float)):
                    slot["excess_sum"] += lbl["excess_pct"]
            if len(recent_forecasts) < 60:
                recent_forecasts.append(
                    {
                        "id": r["id"],
                        "ready": r["ready"],
                        "market": r["market"],
                        "symbol": body.get("symbol"),
                        "topic": body.get("topic"),
                        "horizon": h,
                        "direction": d_code,
                        "benchmark": body.get("benchmark"),
                        "settled": lbl,
                    }
                )

        horizon_summary = []
        for h in sorted(fc_by_horizon):
            s = fc_by_horizon[h]
            settled_n = s["settled"]
            horizon_summary.append(
                {
                    "horizon": h,
                    "total": s["total"],
                    "up": s["up"],
                    "down": s["down"],
                    "unknown": s["unknown"],
                    "settled": settled_n,
                    "hit_rate_pct": round(s["hits"] / settled_n * 100, 1) if settled_n else None,
                    "mean_excess_pct": round(s["excess_sum"] / settled_n, 2) if settled_n else None,
                }
            )

        raw_costs = sr.costs(cfg)
        spend_roles = {}
        total_today_cny = 0.0
        for (role, state), (cnt, cost) in raw_costs.items():
            c_val = round(float(cost or 0.0), 4)
            entry = spend_roles.setdefault(role, {"settled_cny": 0.0, "held_cny": 0.0, "calls": 0})
            if state == "settled":
                entry["settled_cny"] = round(entry["settled_cny"] + c_val, 4)
                entry["calls"] += int(cnt or 0)
                total_today_cny += c_val
            elif state == "held":
                entry["held_cny"] = round(entry["held_cny"] + c_val, 4)
                total_today_cny += c_val

        # 6. Portfolio status
        port_data = get_portfolio_view(db, cfg, board_rows)

        review_counts = dict(
            db.execute("SELECT status, count(*) FROM reviews GROUP BY status").fetchall()
        )
        story_counts = dict(
            db.execute("SELECT state, count(*) FROM stories WHERE origin='live' GROUP BY state").fetchall()
        )

    return {
        "at": now(),
        "window_hours": effective_hours,
        "sessions": sessions,
        "feeds": {
            "total": len(feed_rows),
            "healthy": sum(1 for x in feed_rows if x["healthy"]),
            "failing": [x["name"] for x in feed_rows if not x["healthy"]],
            "items": feed_rows,
        },
        "queue": {
            "stories": story_counts,
            "reviews": review_counts,
            "signals_total": len(sig_rows),
        },
        "budget": {
            "daily_cap_cny": cfg.get("pipeline_daily_cap", 5.5),
            "monthly_budget_cny": cfg.get("budget_cny", 500),
            "today_cny": round(total_today_cny, 4),
            "roles": spend_roles,
        },
        "boards": {
            "state": ((status.get("boards") or {}).get("data") or {}).get("boards", "closed"),
            "at": (status.get("boards") or {}).get("at"),
            "items": board_rows[:16],
        },
        "news": news_stream,
        "clusters": clusters,
        "all_markets": all_markets,
        "factors": sorted(
            factor_pool.values(),
            key=lambda x: (
                not x["named"],
                -(x["quant"].get("residual5_pct") if x["quant"].get("residual5_pct") is not None else -999),
            ),
        ),
        "portfolio": port_data,
        "ledger": {
            "horizons": horizon_summary,
            "recent": recent_forecasts,
        },
    }


def get_portfolio_view(db, cfg, board_rows=None):
    raw_book = sb.book(cfg)
    local_file = ROOT / "private" / "portfolio.local.json"
    sample_file = ROOT / "docs" / "portfolio.sample.json"
    configured = raw_book is not None
    template = raw_book
    if template is None:
        if sample_file.is_file():
            template = _safe_json(sample_file.read_text(encoding="utf-8"), None)
        if not template:
            template = {
                "asof": now(),
                "nav_cny": 200000,
                "max_stock_pct": 10,
                "max_theme_pct": 25,
                "fx_to_cny": {"HKD": 0.92, "USD": 7.20},
                "positions": [{"symbol": "601919", "shares": 1000, "price": 14.5, "lot": 100}],
            }
    if configured:
        since = (stamp(now()) - dt.timedelta(hours=24)).isoformat()
        recent_topics = [
            r[0] for r in db.execute("SELECT DISTINCT topic FROM signals WHERE seen >= ?", (since,)).fetchall()
        ]
        try:
            report = sb.holdings(cfg, now(), board_rows or (), recent_topics)
        except Exception as exc:
            report = {"configured": True, "error": str(exc)}
    else:
        report = {"configured": False}
    return {
        "configured": configured,
        "path": "private/portfolio.local.json" if local_file.is_file() or not cfg.get("portfolio") else "config",
        "book": template,
        "analysis": report,
    }


def save_portfolio_book(payload, db_path=None, cfg=None):
    if not isinstance(payload, dict):
        raise ValueError("持仓格式必须为 JSON 对象")
    at_now = now()
    clean = {
        "asof": at_now,
        "nav_cny": float(payload["nav_cny"]),
        "max_stock_pct": float(payload["max_stock_pct"]),
        "max_theme_pct": float(payload["max_theme_pct"]),
        "fx_to_cny": {
            "HKD": float((payload.get("fx_to_cny") or {})["HKD"]),
            "USD": float((payload.get("fx_to_cny") or {})["USD"]),
        },
        "positions": [],
    }
    for p in payload.get("positions") or []:
        sym = str(p.get("symbol", "")).strip().upper()
        if not sym:
            continue
        item = {
            "symbol": sym,
            "shares": int(p["shares"]),
            "price": float(p["price"]),
            "lot": int(p.get("lot") or (100 if market(sym) == "CN" else 1)),
        }
        if p.get("themes"):
            item["themes"] = [str(t).strip() for t in p["themes"] if str(t).strip()]
        clean["positions"].append(item)
    cfg_use = dict(cfg or pq.config(), portfolio=clean)
    themes_all = sb.themes()
    cutoff_iso = (stamp(at_now) + dt.timedelta(seconds=1)).isoformat()
    portfolio.analyze(clean, {"at": cutoff_iso, "cards": []}, themes_all, cfg_use)
    target = ROOT / "private" / "portfolio.local.json"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = target.with_name(f".portfolio.local.{os.getpid()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(json.dumps(clean, ensure_ascii=False, indent=2) + "\n")
    os.replace(tmp, target)
    with closing(open_ro(db_path or (es.HOME / "pipeline.sqlite"))) as db:
        board_rows, _ = _board_lookup(_status_map(db))
        return get_portfolio_view(db, cfg_use, board_rows)


def build_social_drafts(cluster):
    """Generate compliant, de-sensitized 4-platform scripts (no stock recommendations or buy/sell calls)."""
    topic = cluster["topic"]
    n_sig = cluster["signal_count"]
    chain = cluster["chain"]
    downside = cluster["downside"]
    verify = cluster["verify"]
    board = cluster.get("board")
    dir_text = {"up": "偏正向催化", "down": "偏逆风承压", "mixed": "多空分歧明显"}.get(
        cluster["direction"], "线索发酵待定"
    )
    events = cluster.get("events") or []
    lead_ev = events[0] if events else {"title": f"{topic}领域出现多条新动态", "source": "公开快讯", "seen": now()}
    date_str = (lead_ev.get("seen") or now())[:10]

    all_cards = [x for m in ("CN", "HK", "US") for x in (cluster.get("markets") or {}).get(m, [])]
    high_val_n = sum(
        1
        for x in all_cards
        if "至少一项估值居近一年正值样本前20%" in (x.get("risks") or [])
    )
    crowded_n = sum(1 for x in all_cards if (x.get("phase") or {}).get("code") == "crowded")
    order_n = sum(1 for x in all_cards if x.get("orders"))
    loss_n = sum(1 for x in all_cards if "亏损" in (x.get("risks") or []))

    board_line = (
        f"盘中对应概念板块「{board['name']}」变动 {board.get('pct', 0):+.2f}%，追高温度 {board.get('score', '—')}/100（{board.get('stage', '观察')}）。"
        if board
        else "当前处于非交易时段或板块尚未出现极端异动，正好适合冷静拆解基本面传导链。"
    )
    risk_stat = (
        f"交叉核验样本池内 {len(all_cards)} 家三地代表公司：其中 {order_n} 家近 30 日有公开合同公告线索，"
        f"{high_val_n} 家估值已处近一年前 20% 高分位，{crowded_n} 家短期超额进入拥挤区，{loss_n} 家最近报告期亏损。"
        if all_cards
        else "当前正在对三地产业链样本做财报与估值分位交叉核验。"
    )

    douyin = "\n".join(
        [
            f"【0–3s 钩子｜直视镜头】",
            f"“{topic}今天密集刷屏了 {n_sig} 条线索，但先别急着冲，看懂这条跨市场传导链和排雷数据再说。”",
            "",
            f"【3–15s 事实层｜配 Dashboard 脱敏热点卡片截图】",
            f"“截至 {date_str}，公开信源连续出现关键动态——代表线索来自{lead_ev.get('source') or '公开报道'}：《{lead_ev.get('title')}》。{board_line}”",
            "",
            f"【15–40s 传导与基本面排雷｜配三地分位对比图】",
            f"“为什么市场在关注它？核心传导路径是：{chain}",
            f"但有热点不代表都能追。{risk_stat} 真正有持续性的方向，必须把纯蹭概念和有真实订单、合理估值的环节区分开。”",
            "",
            f"【40–55s 反方证伪与后续观察点】",
            f"“什么情况下这条逻辑会被证伪？重点警惕：{downside}",
            f"接下来 1 到 4 周，建议只盯一个硬指标：{verify}”",
            "",
            "【55–60s 合规边界声明】",
            "“以上仅为公开信息与产业链逻辑拆解，不构成任何投资建议。”",
        ]
    )

    xhs = "\n".join(
        [
            f"📌 标题建议：{topic} {n_sig}条线索密集发酵！先别追高，看清这3层逻辑",
            f"🖼️ 封面大字：{topic}升温｜传导链与排雷清单（建议搭配 Dashboard 脱敏截图）",
            "",
            f"今天（{date_str}）跟踪到「{topic}」方向出现 {n_sig} 条关联线索（整体{dir_text}），最新催化来自 {lead_ev.get('source') or '公开快讯'}：{lead_ev.get('title')}。",
            f"{board_line}",
            "",
            "我用三地跨市场框架把它拆成 3 层：",
            f"1️⃣ 产业链怎么传导？\n{chain}",
            f"2️⃣ 基本面与拥挤度排雷（拒绝盲目追风口）：\n{risk_stat}",
            f"3️⃣ 什么时候要踩刹车（反方证伪）？\n{downside}",
            "",
            f"🔍 接下来重点跟踪的硬核兑现指标：\n· {verify}",
            "",
            "⚠️ 免责声明：本文仅为公开资料与行业研究方法记录，不涉及任何个股推荐或买卖建议，市场有风险。",
            f"#A股 #港股 #美股 #跨市场投研 #行业研究 #{topic.replace(' ', '')} #基本面排雷",
        ]
    )

    ev_bullets = "\n".join(
        f"- [{(e.get('seen') or '')[11:16]}] ({e.get('source')}) {e.get('title')}"
        for e in events[:4]
    )
    xueqiu = "\n".join(
        [
            f"# 【跨市场事件复盘】{topic}：{n_sig} 条催化线索汇总、三地传导链与基本面风控核验（{date_str}）",
            "",
            "## 一、核心催化脉络",
            ev_bullets or f"- {lead_ev.get('title')}",
            "",
            f"当前双模型交叉分诊倾向：**{dir_text}**。{board_line}",
            "",
            "## 二、产业链一阶与二阶传导机制",
            chain,
            "",
            "## 三、三地（A股 / 港股 / 美股）基本面与估值风控横截面",
            risk_stat,
            "- **风控原则**：事件驱动最忌在板块热度高潮期（追高分 > 70）或近 5 日特质残差已大幅抢跑后接盘；优先关注尚未大幅透支预期、且具备真实合同/现金流支撑的环节。",
            "",
            "## 四、反方逻辑与未来 1–4 周验证清单",
            f"- **核心反方 / 风险点**：{downside}",
            f"- **跟踪验证指标**：{verify}",
            "",
            "> 注：以上内容基于公开披露信息整理，仅供个人投研框架交流，不构成任何证券投资建议。",
        ]
    )

    x_thread = "\n".join(
        [
            f"1/ Cross-Market Event Watch — [{topic}] ({date_str})",
            f"Tracked {n_sig} clustered catalysts across CN / HK / US feeds (consensus bias: {cluster['direction'].upper()}).",
            f"Lead trigger ({lead_ev.get('source') or 'Wire'}): {lead_ev.get('title')}",
            "",
            f"2/ Value-Chain Transmission & Fundamental Filter:",
            f"Mechanism: {chain}",
            f"Across {len(all_cards)} tracked CN/HK/US peers: {order_n} have recent disclosed contract filings, while {high_val_n} sit in the top 20% 1Y valuation percentile and {crowded_n} show crowded 5d excess residuals.",
            "",
            f"3/ Falsification & What to Watch Next (2–4W Swing Window):",
            f"Bear case / invalidation: {downside}",
            f"Key fundamental check: {verify}",
            "Not financial advice. Public data research only.",
        ]
    )

    return {
        "topic": topic,
        "at": now(),
        "douyin": douyin,
        "xiaohongshu": xhs,
        "xueqiu": xueqiu,
        "x_thread": x_thread,
    }


def make_handler(db_path=None, cfg=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, html_str):
            body = html_str.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _check_local_host(self):
            host = (self.headers.get("Host") or "").split(":")[0].lower()
            return host in ("127.0.0.1", "localhost", "::1")

        def do_GET(self):
            if not self._check_local_host():
                return self._send_json(403, {"error": "forbidden_host"})
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            if parsed.path in ("/", "/index.html"):
                return self._send_html(HTML_PAGE)
            if parsed.path == "/api/snapshot":
                try:
                    hours = int((qs.get("hours") or ["72"])[0])
                except ValueError:
                    hours = 72
                snap = build_snapshot(db_path=db_path, cfg=cfg, hours=hours)
                return self._send_json(200, snap)
            if parsed.path == "/api/draft":
                topic = (qs.get("topic") or [""])[0]
                snap = build_snapshot(db_path=db_path, cfg=cfg, hours=0)
                target = next((c for c in snap["clusters"] if c["topic"] == topic), None)
                if not target and snap["clusters"]:
                    target = snap["clusters"][0]
                if not target:
                    return self._send_json(404, {"error": "当前暂无可用热点聚类"})
                return self._send_json(200, build_social_drafts(target))
            return self._send_json(404, {"error": "not_found"})

        def do_POST(self):
            if not self._check_local_host():
                return self._send_json(403, {"error": "forbidden_host"})
            if self.headers.get("X-Agent-Finance") != "1":
                return self._send_json(403, {"error": "missing_csrf_header"})
            origin = self.headers.get("Origin") or ""
            if origin:
                o_host = (urlparse(origin).hostname or "").lower()
                if o_host not in ("127.0.0.1", "localhost", "::1"):
                    return self._send_json(403, {"error": "forbidden_origin"})
            parsed = urlparse(self.path)
            if parsed.path == "/api/portfolio":
                try:
                    length = int(self.headers.get("Content-Length") or "0")
                    if length <= 0 or length > 512_000:
                        raise ValueError("请求体大小异常")
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                    updated = save_portfolio_book(payload, db_path=db_path, cfg=cfg)
                    return self._send_json(200, {"ok": True, "portfolio": updated})
                except Exception as exc:
                    return self._send_json(400, {"ok": False, "error": str(exc)})
            return self._send_json(404, {"error": "not_found"})

    return Handler


def serve(host="127.0.0.1", port=8787, open_browser=False, db_path=None, cfg=None):
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("安全限制：Dashboard 仅允许绑定本机回环地址 (127.0.0.1 / localhost)")
    server = ThreadingHTTPServer((host, port), make_handler(db_path=db_path, cfg=cfg))
    url = f"http://{host}:{server.server_port}"
    print(f"Agent Finance 实时投研工作台已启动: {url} (按 Ctrl+C 停止)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止 Dashboard 服务", flush=True)
    finally:
        server.server_close()


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="127.0.0.1", help="仅限本机回环地址，默认 127.0.0.1")
    p.add_argument("--port", type=int, default=8787, help="监听端口，默认 8787")
    p.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    p.add_argument("--db", type=Path, default=None, help="指定 SQLite 路径，默认 runs/pipeline/pipeline.sqlite")
    args = p.parse_args(argv)
    serve(host=args.host, port=args.port, open_browser=args.open, db_path=args.db)


if __name__ == "__main__":
    main()
