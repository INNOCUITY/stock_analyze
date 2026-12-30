import hashlib, re, math, statistics as stat, datetime as dt, itertools
from sources import stamp, market, dump, catalogue, valid_link


def key(obj):
    return hashlib.sha256(dump(obj).encode()).hexdigest()


def entities(text, names):
    for code, aliases in names.items():
        for x in [code] + aliases:
            if not x or (x.isascii() and len(x)<2):
                continue
            if x.isascii():
                if re.search(r"(?<![a-z0-9])" + re.escape(x) + r"(?![a-z0-9])", text, re.I):
                    return True
            elif x in text:
                return True
    return False


def cluster(events, at):
    from stories import build
    return build(events, at)[0]


def documents(data, historical=False):
    # Preserve the exact question set for v5 holdouts and cached reviews.
    if "story_items" in data:
        return [dict(x) for x in data["story_items"]]
    method = legacy_cluster if historical else cluster
    return method(data["events"], stamp(data["at"]))


def legacy_cluster(events, at):
    out = []
    titles = []
    links = set()
    for e in sorted(events, key=lambda x: x["seen"]):
        first = stamp(e["seen"])
        pub = stamp(e["published"]) if e.get("published") else first
        if first > at or not 0 <= (at - pub).total_seconds() <= 72 * 3600:
            continue
        if not valid_link(e["link"]):
            continue
        raw = re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", e["title"].lower())
        tri = {raw[i : i + 3] for i in range(max(1, len(raw) - 2))}
        link = e["link"].split("#")[0]
        if (link, raw) in links:
            continue
        if any(len(tri & x) / max(1, len(tri | x)) >= 0.81 for x in titles):
            continue
        links.add((link, raw))
        titles.append(tri)
        out.append(dict(e, published=e.get("published"), id="E" + key([link, raw])[:9]))
    return out


def lin(xs, ys):
    if len(xs) < 20 or stat.pvariance(xs) < 1e-12:
        return {}
    mx, my = stat.mean(xs), stat.mean(ys)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (len(xs) * stat.pvariance(xs))
    return dict(
        beta=round(slope, 3),
        alpha_bp=round(10000 * (stat.mean(ys) - slope * stat.mean(xs)), 2),
        n=len(xs),
    )


def quantify(bars, bench, at, expected=None):
    data = {}
    for code, ps in bars.items():
        base = bars.get(bench.get(market(code)), {})
        days = []
        for k in sorted((d for d in base if d <= at.date().isoformat()), reverse=True)[:61]:
            if k not in ps or min(ps[k], base[k]) <= 0:
                break
            days.append(k)
        days.reverse()
        target = (expected or {}).get(market(code), {}).get("date")
        if len(days) < 2 or (
            days[-1] != target if target else (at.date() - dt.date.fromisoformat(days[-1])).days > 5
        ):
            continue
        if max(k for k in ps if k <= at.date().isoformat()) != days[-1]:
            continue

        def ret(src):
            return [src[b] / src[a] - 1 for a, b in zip(days, days[1:])]

        stock = ret(ps)
        index = ret(base)
        row = dict(
            asof=days[-1],
            pct=round(stock[-1] * 100, 2),
            benchmark=bench[market(code)],
            **lin(index, stock)
        )
        for h in [5, 20]:
            if len(days) > h:
                row["ex" + str(h)] = round(
                    100 * (ps[days[-1]] / ps[days[-1 - h]] - base[days[-1]] / base[days[-1 - h]]), 2
                )
        from factors import technical
        row.update(technical([ps[d] for d in days], stock, index))
        data[code] = row
    return data


def position(c):
    # All amounts must be in the same currency. A result is a cap, never an order.
    price, loss, stop, stock, theme, liquid, lot, minimum = [
        c[k]
        for k in ("price", "loss", "stop", "stock_room", "theme_room", "liquidity", "step", "minimum")
    ]
    if (
        not all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0
            for v in [price, loss, stop, stock, theme, liquid, lot, minimum]
        )
        or price <= stop
        or type(lot) != int
        or type(minimum) != int
        or min(lot, minimum) < 1
    ):
        raise ValueError("仓位参数错误")
    if c.get("blocked") is not False or c.get("reviewed") is not True:
        return 0
    shares = min(loss / (price - stop), stock / price, theme / price, liquid / price)
    return 0 if shares < minimum else minimum + math.floor((shares - minimum) / lot) * lot


def finance(data, at):
    result = {}
    for row in sorted(
        data, key=lambda x: (x.get("period_end") or x.get("date") or "", x.get("date") or "")
    ):
        if (row.get("src") == "AKShare / 东方财富财务指标"
                and row.get("code","").endswith(".HK") and not row.get("currency_code")):
            continue
        if not valid_link(row["link"]):
            continue
        if row.get("observed") and stamp(row["observed"]) > at:
            continue
        if row.get("date") is None:
            if (
                not row.get("observed")
                or not row.get("period_end")
                or dt.date.fromisoformat(row["period_end"]) >= at.date()
            ):
                continue
        elif dt.date.fromisoformat(row["date"]) >= at.date():
            continue
        from fundamentals import reconcile_reporting_currency
        try:
            f = dict(reconcile_reporting_currency(row))
        except ValueError:
            continue
        if f.get("valuation"):
            from price_sources import expected
            cutoff = expected(market(f["code"]),at)[0]
            f["valuation"] = {k:v for k,v in f["valuation"].items() if k in ("pe","pb")
                              and isinstance(v,dict) and v.get("date")==cutoff
                              and all(type(v.get(field)) in (float,int) and math.isfinite(v[field])
                                      for field in ("n","value","percentile"))
                              and v["n"]>=60 and v["value"]>0 and 0<=v["percentile"]<=100}
        a = f.get("revenue")
        if a and a > 0 and f.get("ocf") is not None:
            f["ocf_ratio"] = round(100 * f["ocf"] / a, 1)
        result[f["code"]] = f
    return result


def risk(b):
    if not b:
        return None, "缺行情"
    alert = (b.get("streak") or 0) >= 3
    p = b.get("pct")
    if p is None or p < 0:
        return None, (
            "连续涨停预警"
            if alert
            else "仅有方向线索" if p is None else "下行异动" if p <= -2 else "回落"
        )
    up = b.get("up")
    down = b.get("down")
    if up is None or down is None or min(up, down) < 0 or up + down < 3 or b.get("ex5") is None:
        return None, ("连续涨停预警" if alert else "上行异动" if p >= 2 else "待观察")
    width = up / (up + down)
    score = round(min(35, max(0, 7 * p)) + min(40, max(0, 4 * b["ex5"])) + 25 * width)
    stage = (
        "连续涨停预警"
        if alert
        else "高热" if score >= 70 else "分歧" if width < 0.45 else "扩散" if score >= 45 else "观察"
    )
    return score, stage


def risk_parts(b):
    """Expose the heuristic components so a saturated score is visible, not hidden."""
    if not b:
        return None
    p, ex5, up, down = b.get("pct"), b.get("ex5"), b.get("up"), b.get("down")
    if p is None or p < 0 or up is None or down is None or min(up, down) < 0 or up + down < 3 or ex5 is None:
        return None
    width = up / (up + down)
    return dict(
        move=round(min(35, max(0, 7 * p)), 2),
        excess=round(min(40, max(0, 4 * ex5)), 2),
        breadth=round(25 * width, 2),
        capped=bool(p >= 5 or ex5 >= 10),
        basis="heuristic",
    )


def heat(b):
    p, u, d = (b.get(k) for k in ("pct", "up", "down"))
    if not all(type(x) in (int, float) and math.isfinite(x) for x in (p, u, d)):
        return None
    if min(u, d) < 0 or p <= 0 or u + d < 3:
        return None
    return round(60 * min(1, p / 6) + 40 * u / (u + d))


def lookup(text, themes, books=None):
    return [
        t
        for t, v in themes.items()
        if re.search(v[0], text, re.I) or (books and entities(text, books[t]))
    ]


def hot(b, cfg):
    return (
        abs(b.get("pct") or 0) >= cfg["min_move_pct"]
        or (b.get("streak") or 0) >= 3
        or b.get("reported_move") is True
    )


def make(data, themes, cfg):
    from tracking import select_universe

    at = stamp(data["at"])
    from sectors import extend, SECTORS
    themes = extend(themes)
    books = catalogue(themes)
    events = documents(data)
    facts = finance(data.get("finance", []), at)
    quotes = data.get("bars", {})
    bench = data.get("benchmarks", {})
    audit = data.get("quote_audit", {})
    chosen = audit.get("chosen", {})
    remote = cfg.get("remote_metrics", [])
    q = {}
    if chosen:
        for provider, bases in data.get("provider_benchmarks", {}).items():
            local = {
                s: series
                for s, series in quotes.items()
                if chosen.get(s, {}).get("provider") == provider
            }
            metrics = quantify(dict(local, **bases), bench, at, audit.get("expected"))
            for sym in local:
                if sym not in metrics:
                    continue
                basis = chosen[sym]["basis"]
                provisional = basis == "day_unconfirmed" or any(
                    h["provider"] == provider and h.get("basis") == "day_unconfirmed"
                    for h in audit.get("history", {}).get(bench[market(sym)], [])
                )
                q[sym] = dict(
                    metrics[sym],
                    provider=provider,
                    basis=basis,
                    provisional=provisional,
                    recovered_at=chosen[sym].get("recovered_at"),
                    allow_remote=provider in remote
                    and not provisional
                    and not chosen[sym].get("recovered_at"),
                )
    else:
        q = quantify(quotes, bench, at)
        if data.get("source") == "yfinance · 日线" and "yfinance" in remote:
            for v in q.values():
                v["allow_remote"] = True
    panels = {}
    for mkt in ("CN", "HK", "US"):
        feeds = data.get("region_feeds", {}).get(mkt, [])
        if mkt not in audit.get("expected", {}) and not feeds:
            continue
        ref = bench.get(mkt)
        articles = sorted(
            (e for e in events if e["source"] in feeds),
            key=lambda x: x.get("published") or x["seen"],
            reverse=True,
        )
        panels[mkt] = dict(
            benchmark=ref,
            quote=q.get(ref),
            target=audit.get("expected", {}).get(mkt),
            baskets=[],
            news=articles[:3],
            news_count=len(articles),
            covered=sum(market(s) == mkt and s != ref for s in q),
            requested=sum(market(s) == mkt and s != ref for s in audit.get("history", {})),
        )
    groups = {(x["topic"], x["market"]): x for x in data.get("international_baskets", [])}
    routes = data.get("routes", {})

    def resolve(item, ref, field, aliases=None):
        item.pop("_route", None)
        text = item[field]
        if field == "title" and item.get("summary"):
            text = text + "\n" + item["summary"]
        known = lookup(text, themes, aliases)
        if ref not in routes:
            return known
        route = routes[ref]
        if route["topics"] or route["proposal"]:
            item["_route"] = route
        extra = route["topics"] or (["待核 · " + route["proposal"]] if route["proposal"] else [])
        return list(dict.fromkeys(known + extra))

    # Cross-market alias index: static books, baskets and live board members.
    alias_index = {}
    for t, names in books.items():
        for code, aliases in names.items():
            for a in [code] + list(aliases):
                if isinstance(a, str) and len(a) >= 3:
                    alias_index.setdefault(a, code)
    for x in data.get("international_baskets", []):
        for code, name in x.get("members", {}).items():
            alias_index.setdefault(str(name), code)
            if len(code)>1:
                alias_index.setdefault(code, code)
    for raw in data.get("boards", []):
        for code, name in raw.get("members", {}).items():
            if isinstance(name, str) and len(name) >= 3:
                alias_index.setdefault(name, code)
    boardmap = {}
    matches = {}
    unmapped = []
    for e in events:
        related = resolve(e, e["id"], "title", books)
        if not related and e.get("contract_code"):
            related = ["重大合同待核"]
        if not related:
            unmapped.append(e)
        for t in related:
            matches.setdefault(t, []).append(e)
    for i, raw in enumerate(data.get("boards", [])):
        b = dict(raw)
        if b.get("observed") and stamp(b["observed"]) > at:
            continue
        if not valid_link(b["link"]):
            continue
        topics = resolve(b, "B" + str(i), "name")
        canonical = cfg.get("board_aliases", {}).get(b["name"])
        if canonical:
            topics = list(dict.fromkeys([canonical] + topics))
        if b["name"] in cfg.get("muted_boards", []) and not any(t in matches for t in topics):
            continue
        if not topics and hot(b, cfg):
            topics = [b["name"]]
        for t in topics:
            boardmap.setdefault(t, []).append(b)
    for t, names in books.items():
        for mkt in ("CN", "HK", "US"):
            basket = groups.get((t, mkt))
            members = basket["members"] if basket else names
            rows = [q[x] for x in members if x in q and market(x) == mkt]
            if basket:
                overview = dict(
                    name=basket["name"],
                    count=len(rows),
                    total=len(members),
                    pct=None,
                    ex5=None,
                    provisional=sum(bool(x.get("provisional")) for x in rows),
                )
                if mkt in panels:
                    panels[mkt]["baskets"].append(overview)
                if len(rows) < 3 or len(rows) * 4 < len(members) * 3:
                    continue
            if not rows:
                continue
            end = max(x["asof"] for x in rows)
            rows = [x for x in rows if x["asof"] == end]
            if len(rows) < 2:
                continue
            avg = stat.mean(x["pct"] for x in rows)
            trailing = [x["ex5"] for x in rows if "ex5" in x]
            vendors = sorted({x.get("provider", "yfinance") for x in rows})
            from price_sources import HOME

            if basket:
                overview.update(
                    pct=round(avg, 2),
                    ex5=round(stat.mean(trailing), 2) if len(trailing) == len(rows) else None,
                )
            boardmap.setdefault(t, []).append(
                dict(
                    name=basket["name"] if basket else t,
                    market=mkt,
                    pct=round(avg, 2),
                    up=sum(x["pct"] > 0 for x in rows),
                    down=sum(x["pct"] < 0 for x in rows),
                    ex5=round(stat.mean(trailing), 2) if len(trailing) == len(rows) else None,
                    src="自选样本等权 "
                    + "/".join(vendors)
                    + " "
                    + end
                    + ("（含复权未确认样本）" if any(x.get("provisional") for x in rows) else ""),
                    link=HOME[vendors[0]],
                    members={s: n for s, n in members.items() if s in q} if basket else {},
                    sample_count=len(rows),
                    sample_asof=end,
                )
            )
    cards = []
    for t in sorted(set(matches) | set(boardmap)):
        ev = sorted(matches.get(t, []), key=lambda x: x.get("signal_at", x["seen"]), reverse=True)
        # A prior close cannot override a newer live board for the same market.
        candidates = boardmap.get(t, [])
        live_markets = {b["market"] for b in candidates if not b.get("sample_asof")
                        and b.get("observed") and b.get("pct") is not None
                        and stamp(b["observed"]).date() == at.date() and at.time() >= dt.time(9,30)}
        boards = sorted(
            (b for b in candidates if not (b.get("sample_asof") and b["market"] in live_markets
                                            and b["sample_asof"] < at.date().isoformat())),
            key=lambda x: (x["market"] in live_markets and not x.get("sample_asof"),
                           (x.get("streak") or 0), abs(x.get("pct") or 0)),
            reverse=True,
        )
        movers = [x for x in boards if hot(x, cfg)]
        if not ev and not movers:
            continue
        names = {code: (a[0], "业务待核") for code, a in books.get(t, {}).items()}
        for b in boards:
            for code, name in b.get("members", {}).items():
                names.setdefault(code, (name, "板块成分"))
        for e in ev:
            if e.get("contract_code"):
                names[e["contract_code"]] = (e["contract_name"], "资料点名")
        notes = " ".join(x["title"] + " " + x.get("summary", "") for x in ev)
        for code, (name, reason) in list(names.items()):
            if reason == "板块成分" and (
                (name and name in notes) or (len(code) > 1 and entities(notes, {code: []}))
            ):
                names[code] = (name, "资料点名")
        for code, aliases in books.get(t, {}).items():
            if entities(notes, {code: aliases}):
                names[code] = (aliases[0], "资料点名")
        if t not in books or t in SECTORS:
            # A model-proposed or newly discovered topic has no static book yet.
            # Recover companies explicitly named in the evidence from the global index.
            for alias, code in alias_index.items():
                if code in names or len(alias)<2:
                    continue
                hit = (
                    re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", notes, re.I)
                    if alias.isascii()
                    else alias in notes
                )
                if hit and not re.search(re.escape(alias) + r"\s*[:：]", notes):
                    names[code] = (alias, "线索点名")
        basis = "事件＋异动" if ev and movers else "异动先行" if movers else "事件先行"
        _, up, dn, watch, _ = themes.get(
            t,
            [
                "",
                "成分异动，先核查需求端",
                "成分股可能仅随市场波动",
                "查公告、板块广度与同时间市场基准",
                "",
            ],
        )
        grade, stage = risk(boards[0] if boards else {})
        by_market = {}
        for b in boards:
            if b["market"] in by_market:
                continue
            value, phase = risk(b)
            by_market[b["market"]] = dict(score=value, stage=phase, source=b["src"])
        frozen = [
            dict(symbol=c, name=n, market=market(c), reason=tag, finance=facts.get(c), quant=q.get(c))
            for c, (n, tag) in names.items()
        ]
        cross = {}
        for b in boards:
            m = b["market"]
            if m not in cross and b.get("pct") is not None:
                cross[m] = dict(
                    pct=b["pct"],
                    asof=b.get("sample_asof") or b.get("date") or b.get("observed") or b.get("history_asof"),
                    src=b.get("src"),
                )
        lead = None
        us = cross.get("US")
        cn = cross.get("CN")
        if (us and cn and dt.time(5,15) <= at.time() <= dt.time(9,25,59)
                and us["pct"] >= cfg.get("min_move_pct", 2) and cn["pct"] <= us["pct"]-1):
            from price_sources import expected, closing
            # Current feed observations can lack a price date. Never promote stale US bars.
            us_day = str(us["asof"] or "")[:10]
            cn_day = str(cn["asof"] or "")[:10]
            if (closing("CN", at.date())[0] and us_day and us_day == expected("US", at)[0]
                    and cn_day in (expected("CN", at)[0], at.date().isoformat())):
                lead = "US"
        priority = (
            5 * bool(movers)
            + 3 * bool(ev)
            + min(3, len({e["story"] for e in ev}))
            + 2 * any(e["novelty"] == "increment" and e.get("fresh") for e in ev)
            + min(4, max([(x.get("streak") or 0) for x in boards] + [0]))
            + min(3, abs((boards and boards[0].get("pct")) or 0) / 3)
            + (3 if lead == "US" else 0)
        )
        cards.append(
            dict(
                topic=t,
                basis=basis,
                score=grade,
                stage=stage,
                up=up,
                down=dn,
                watch=watch,
                risk_by_market=by_market,
                score_market=boards[0]["market"] if boards else None,
                evidence=ev,
                boards=boards,
                universe=frozen,
                priority=round(priority, 2),
                heat=heat(boards[0]) if boards and grade is None else None,
                group=key([t, data["at"][:10]])[:20],
                cross_market=cross,
                lead=lead,
                score_parts=risk_parts(boards[0]) if boards else None,
            )
        )
        select_universe(cards[-1], cfg.get("extension_limit", 5))
        from company_study import annotate
        annotate(cards[-1], data, at, books.get(t, {}))
    cards.sort(key=lambda c: (-c["priority"], -len({x["market"] for x in c["universe"]}), c["topic"]))
    # Reserve one visible position for recent news without a price trigger.
    # Reprints cannot refresh the clock. Stale backfills cannot displace live news.
    for card in cards:
        active = [e for e in card["evidence"]
                  if (at - stamp(e["signal_at"])).total_seconds() <= 18*3600
                  and (not e.get("published") or e.get("date_only") or
                       (at-stamp(e["published"])).total_seconds() <= 24*3600)]
        card["recent_stories"] = len({e["story"] for e in active})
        card["fresh_evidence"] = sum(bool(e.get("fresh")) for e in active)
        card["last_signal"] = max((e["signal_at"] for e in active), default=None)
    eligible = [c for c in cards if c["basis"] == "事件先行" and c["recent_stories"] and c["tracked"]]
    limit = cfg.get("max_cards",3)
    if eligible and not any(c in eligible for c in cards[:limit]):
        candidate = max(eligible, key=lambda c:(c["priority"],c["last_signal"]))
        cards.remove(candidate)
        cards.insert(limit-1, candidate)
        candidate["reserved"] = True
    requested = []
    if data.get("requested_companies"):
        labels = {s:v[0] for b in books.values() for s,v in b.items()}
        for code in data["requested_companies"]:
            requested.append(dict(symbol=code, name=labels.get(code,code), market=market(code),
                                  reason="指定公司",layer="core",quant=q.get(code),finance=facts.get(code)))
        # User-selected tickers stay separate from automatically discovered themes.
        custom = dict(evidence=events,universe=requested,tracked=[x["symbol"] for x in requested])
        from company_study import annotate
        annotate(custom,data,at,{s:[v] for s,v in labels.items()},requested=True)
    return dict(
        requested=requested,
        orders_status=data.get("orders_status","import" if data.get("orders") else "off"),
        cards=cards,
        panels=panels,
        watch_boards=[
            dict(
                name=b["name"],
                score=risk(b)[0],
                stage=risk(b)[1],
                src=b["src"],
                pct=b.get("pct"),
                covered=b.get("history_covered"),
                requested=b.get("history_requested"),
                ex5=b.get("ex5"),
                date=b.get("history_asof"),
                near=b.get("near_limit_count"),
                provisional=b.get("history_provisional"),
            )
            for b in data.get("boards", [])
            if b.get("watch_only")
        ],
        unmapped=unmapped,
        n_events=len(events),
        story_audit={k:v for k,v in data.get("story_audit", {}).items() if k != "copies"},
        at=data["at"],
        session_days=data.get("session_days"),
    )


def evaluate(records, labels, cut):
    # Matched, independently prepared local sessions. Do not invent fills or reuse future prices.
    pred = {x["id"]: x for x in records}
    if len(pred) != len(records):
        raise ValueError("重复预测")
    seen = set()
    joined = []
    for y in labels:
        if y["id"] not in pred or y["id"] in seen:
            raise ValueError("未知或重复标签")
        seen.add(y["id"])
        r = pred[y["id"]]
        if any(r[k] != y[k] for k in ("horizon", "symbol", "benchmark", "group")):
            raise ValueError("标签口径不一致")
        if stamp(y["available"]) > cut:
            continue
        if not stamp(r["finished"]) < stamp(y["entry"]) < stamp(y["exit"]) <= stamp(y["available"]):
            raise ValueError("时点错误")
        if y["horizon"] != y["verified_sessions"]:
            raise ValueError("期限不匹配")
        if y["filled"] not in ("unknown", "yes", "no"):
            raise ValueError("成交状态错误")
        for k in ("return_pct", "benchmark_pct", "drawdown_pct"):
            if type(y[k]) not in (float, int) or not math.isfinite(y[k]) or y[k] < -100:
                raise ValueError(k)
        if y["drawdown_pct"] > 0:
            raise ValueError("回撤为负或零")
        diff = y["return_pct"] - y["benchmark_pct"]
        joined.append(
            dict(
                id=y["id"],
                topic=r["topic"],
                group=r["group"],
                market=market(r["symbol"]),
                horizon=r["horizon"],
                excess=round(diff, 4),
                drawdown=y["drawdown_pct"],
                fill=y["filled"],
                score=r.get("risk_score"),
                layer=r.get("layer"),
                brier={k: (p - int(diff > 1)) ** 2 for k, p in r["forecasts"].items()},
            )
        )
    buckets = {}
    for z in joined:
        g = (z["topic"], z["market"], z["horizon"], z["group"])
        buckets.setdefault(g, []).append(z)
    summary = []
    for g, rows in buckets.items():
        summary.append(
            dict(
                topic=g[0],
                market=g[1],
                horizon=g[2],
                group=g[3],
                n=len(rows),
                risk_score=rows[0]["score"],
                excess=round(stat.mean(x["excess"] for x in rows), 4),
                worst_drawdown=min(x["drawdown"] for x in rows),
                unconfirmed=sum(x["fill"] != "yes" for x in rows),
            )
        )
    pairs = []
    for h in sorted({x["horizon"] for x in joined}):
        rows = [x for x in joined if x["horizon"] == h]
        roles = sorted(set().union(*(set(x["brier"]) for x in rows)))
        for first, last in itertools.combinations(roles, 2):
            diffs = {}
            for x in rows:
                if first in x["brier"] and last in x["brier"]:
                    diffs.setdefault(x["group"], []).append(x["brier"][first] - x["brier"][last])
            pairs.append(
                dict(
                    horizon=h,
                    first=first,
                    second=last,
                    groups=len(diffs),
                    matched=sum(len(v) for v in diffs.values()),
                    mature=len(rows),
                    first_minus_second=(
                        round(stat.mean(stat.mean(v) for v in diffs.values()), 6) if diffs else None
                    ),
                )
            )
    return dict(pending=len(records) - len(joined), results=joined, baskets=summary, paired_brier=pairs)
