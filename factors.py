"""Descriptive factors on aligned closes. No forward returns enter a signal."""

import math
import statistics as stat


def technical(closes, stock, index):
    out = {}
    for window in (5, 20, 60):
        if len(closes) >= window:
            ma = stat.mean(closes[-window:])
            out[f"ma{window}"] = round(ma, 4)
            out[f"gap{window}_pct"] = round(100 * (closes[-1] / ma - 1), 3)
        if len(stock) >= window:
            out[f"mom{window}_pct"] = round(100 * (closes[-1] / closes[-window - 1] - 1), 3)
    if len(stock) >= 14:
        # Simple rolling RSI (Cutler), not Wilder smoothing.
        diffs = [b - a for a, b in zip(closes[-15:], closes[-14:])]
        move = sum(map(abs, diffs))
        if move:
            out["rsi14"] = round(100 * sum(max(x, 0) for x in diffs) / move, 1)
    if len(stock) < 20:
        return out
    out["vol20_pct"] = round(100 * stat.stdev(stock[-20:]) * math.sqrt(252), 2)
    out["breakout20"] = closes[-1] > max(closes[-21:-1])
    peak = closes[-21]
    drawdown = 0
    for price in closes[-20:]:
        peak = max(peak, price)
        drawdown = min(drawdown, price / peak - 1)
    out["drawdown20_pct"] = round(100 * drawdown, 2)
    if stat.pvariance(index) >= 1e-12 and stat.pvariance(stock) > 1e-12:
        mx, my = stat.mean(index), stat.mean(stock)
        cov = stat.mean((x - mx) * (y - my) for x, y in zip(index, stock))
        out["r2"] = round(cov**2 / (stat.pvariance(index) * stat.pvariance(stock)), 4)
    # Estimate the market model strictly BEFORE the five-day residual window.
    if len(stock) >= 25:
        xs, ys = index[:-5], stock[:-5]
        variance = stat.pvariance(xs)
        if variance >= 1e-12:
            mx, my = stat.mean(xs), stat.mean(ys)
            beta = stat.mean((x - mx) * (y - my) for x, y in zip(xs, ys)) / variance
            alpha = my - beta * mx
            residuals = [y - alpha - beta * x for x, y in zip(index[-5:], stock[-5:])]
            out["residual5_pct"] = round(100 * sum(residuals), 3)
            out["estimation_n"] = len(xs)
    return out


def peer_context(rows):
    """Within a single topic, market and as-of, compare only tracked, adjusted shares."""
    groups = {}
    for x in rows:
        q = x.get("quant") or {}
        if (
            x.get("layer") != "snapshot"
            and "ex5" in q
            and not q.get("provisional")
            and q.get("basis") != "day_unconfirmed"
        ):
            groups.setdefault((x["market"], q["asof"]), []).append(x)
    for members in groups.values():
        if len(members) < 3:
            continue
        for x in members:
            rest = [p["quant"]["ex5"] for p in members if p is not x]
            v = x["quant"]["ex5"]
            x["peers"] = dict(
                n=len(rest),
                relative5_pp=round(v - stat.mean(rest), 3),
                rank=1 + sum(y > v for y in rest),
                above=sum(y > 0 for y in rest),
            )
