"""Optional discovery adapters. Rankings carry no causal or price signal."""

import datetime as dt
import json
import re
from urllib.request import Request, urlopen
from feeds import valid_link, clean
from market_data import attempt, frame, number, api


def field(row, k):
    v = clean(row.get(k))
    return "" if v.lower() in ("nan", "none", "nat", "<na>", "--") else v


def wires(ak, only=None, local_briefs=()):
    events = []
    warnings = []
    for src, default, request in [
        (
            "财联社电报",
            "https://www.cls.cn/telegraph",
            lambda: api(ak, "stock_info_global_cls")(symbol="全部"),
        ),
        ("东方财富快讯", "https://kuaixun.eastmoney.com/", lambda: api(ak, "stock_info_global_em")()),
        ("同花顺快讯", "https://news.10jqka.com.cn/", lambda: api(ak, "stock_info_global_ths")()),
    ]:
        if only and only != src:
            continue
        rows = attempt(warnings, src, lambda: frame(request()))
        skipped = 0
        for row in rows or []:
            title = field(row, "标题")
            # Local excerpts from untitled bulletins are never eligible for external routing.
            excerpt = False
            if not title and src in local_briefs:
                title = field(row, "内容")[:120]
                excerpt = True
            when = field(row, "发布时间")
            if field(row, "发布日期") and re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", when):
                when = field(row, "发布日期") + " " + when.zfill(8 if when.count(":") == 2 else 5)
            try:
                if not title or not re.search(r"[ T]\d\d:\d\d", when):
                    raise ValueError()
                pub = dt.datetime.fromisoformat(when)
                if not pub.tzinfo:
                    pub = pub.replace(tzinfo=dt.timezone(dt.timedelta(hours=8)))
                url = field(row, "链接")
                events.append(
                    dict(
                        title=title,
                        source=src,
                        local_excerpt=excerpt,
                        summary="" if excerpt else field(row, "内容") or field(row, "摘要"),
                        link=url if valid_link(url) else default,
                        published=pub.isoformat(),
                    )
                )
            except ValueError:
                skipped += 1
        if skipped:
            warnings.append(f"{src} 忽略 {skipped} 条标题或时间缺失的记录")
    return dict(events=events, warnings=warnings)


def attention(ak):
    events = []
    for row in frame(ak.stock_hot_rank_em())[:30]:
        code = field(row, "代码").upper()
        name = field(row, "股票名称") or field(row, "名称")
        rank = number(row.get("当前排名"))
        if re.fullmatch("(SH|SZ|BJ)[0-9]{6}", code) and name and rank and rank > 0:
            events.append(
                dict(
                    title=f"关注度排名 {int(rank)} · {name} {code[2:]}（仅热度）",
                    source="东方财富人气榜",
                    link="https://guba.eastmoney.com/rank/",
                )
            )
    return dict(events=events)


def losses(rows, at):
    events = []
    invalid = 0
    if not isinstance(rows, list) or not rows:
        raise ValueError("事件源无有效列表")
    for x in rows:
        try:
            date = dt.datetime.fromtimestamp(int(x["date"]), tz=dt.timezone.utc)
            name = clean(x["name"])
            if not name:
                raise ValueError()
            if not dt.timedelta() <= at - date <= dt.timedelta(hours=72):
                continue
            amount = number(x.get("amount"))
            suffix = f"，报告损失约 {amount:,.0f} 美元" if amount and amount > 0 else ""
            events.append(
                dict(
                    title=f"链上资产被盗事件 · {name}{suffix}，待核实",
                    source="DefiLlama",
                    link="https://defillama.com/hacks",
                    published=date.isoformat(),
                )
            )
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            invalid += 1
    return dict(events=events, warnings=[f"被盗事件源丢弃 {invalid} 条异常记录"] if invalid else [])


def hacks(at):
    req = Request("https://api.llama.fi/hacks", headers={"Accept": "application/json"})
    with urlopen(req, timeout=12) as resp:
        raw = resp.read(8000001)
    if len(raw) > 8000000:
        raise ValueError("数据超限")
    return losses(json.loads(raw), at)
