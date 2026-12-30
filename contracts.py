"""Local order evidence. Keep signatory, disclosure day, and amount basis explicit."""

import datetime as dt
import re
from market_data import number
from sources import stamp, valid_link, now

URL = "https://data.eastmoney.com/zdht/mx.html"
SOURCE = "东方财富重大合同"
STAGES = {
    "sale": "销售合同",
    "award": "中标",
    "framework": "框架意向",
    "purchase": "采购支出",
    "cancelled": "取消或终止",
    "unknown": "性质待核",
}


def stage(kind, name):
    text = kind + " " + name
    if re.search("终止|取消|解除|撤销|作废|未中标", text):
        return "cancelled"
    if re.search("框架|意向|备忘录|预中标|候选|拟签", text):
        return "framework"
    if "中标" in text:
        return "award"
    if "销售" in kind:
        return "sale"
    if "采购" in kind:
        return "purchase"
    return "unknown"


def from_feed(records, at, days):
    output = []
    for r in records:
        code = str(r.get("股票代码", "")).removesuffix(".0").zfill(6)
        try:
            day = dt.date.fromisoformat(str(r["公告日期"])[:10])
        except (ValueError, KeyError):
            continue
        if not re.fullmatch(r"[036]\d{5}", code) or not 0 <= (at.date() - day).days < days:
            continue
        kind, name = str(r.get("合同类型", "")), str(r.get("合同名称", ""))
        amount, sales = number(r.get("合同金额")), number(r.get("上年度营业收入"))
        if not amount or amount <= 0:
            amount = None
        output.append(
            dict(
                code=code,
                name=str(r["股票简称"]),
                contract=name[:180],
                signatory=str(r.get("签署主体", "")),
                counterparty=str(r.get("其他签署方", "")),
                relation=str(r.get("签署主体-与上市公司关系", "")),
                stage=stage(kind, name),
                amount=amount,
                currency="CNY",
                prior_sales=sales if sales and sales > 0 else None,
                date=str(day),
                observed=at.isoformat(),
                link=URL,
                src=SOURCE,
            )
        )
    return output


def fetch(days=30):
    import akshare as ak

    end = stamp(now()).date()
    frame = ak.stock_zdhtmx_em(
        start_date=(end - dt.timedelta(days=days - 1)).strftime("%Y%m%d"),
        end_date=end.strftime("%Y%m%d"),
    )
    records = frame.to_dict("records")
    rows = from_feed(records, stamp(now()), days)
    if records and not rows:
        raise ValueError("重大合同字段或日期不匹配")
    return rows


def validate(row, at):
    from fundamentals import valid_code

    if not (
        row.get("allow_store") is True
        and row.get("allow_eval") is True
        and valid_code(row.get("code"))
        and valid_link(row["link"])
        and row.get("stage") in STAGES
        and row.get("currency") in ("CNY", "HKD", "USD", "EUR", "GBP")
        and dt.date.fromisoformat(row["date"]) <= stamp(row["observed"]).date() <= at.date()
        and stamp(row["observed"]) <= at
        and all(isinstance(row.get(k), str) and row[k].strip() for k in ("name", "contract", "src"))
    ):
        raise ValueError("合同缺少授权、名称、时间或来源")
    for k in ("amount", "prior_sales"):
        if row.get(k) is not None and (
            type(row[k]) not in (float, int) or not number(row[k]) or row[k] <= 0
        ):
            raise ValueError("合同金额和上年收入应按同一原币正数填写")
    return {
        k: v
        for k, v in row.items()
        if k
        in (
            "code",
            "name",
            "contract",
            "date",
            "observed",
            "link",
            "stage",
            "currency",
            "amount",
            "prior_sales",
            "src",
            "signatory",
            "relation",
            "counterparty",
        )
    }


def current(rows, at):
    # Do not sum amendments, subsidiaries' awards or multiple listings as independent revenue.
    unique = {}
    for row in sorted(rows, key=lambda x: (x["date"], stamp(x["observed"]))):
        day = dt.date.fromisoformat(row["date"])
        if (
            stamp(row["observed"]) > at
            or not 0 <= (at.date() - day).days < 90
            or not valid_link(row["link"])
        ):
            continue
        identity = (row["code"], row["contract"], row.get("signatory"), row.get("counterparty"))
        if (
            identity in unique
            and unique[identity]["date"] == row["date"]
            and unique[identity]["stage"] == "cancelled"
        ):
            continue
        unique[identity] = row
    return sorted(unique.values(), key=lambda x: (x["date"], stamp(x["observed"])), reverse=True)


def events(rows, at):
    """Only short local references. Date-only disclosures use observation time for latency."""
    for r in current(rows, at):
        if (at.date() - dt.date.fromisoformat(r["date"])).days > 2:
            continue
        amount = f' {r["amount"]:g} {r["currency"]}' if r.get("amount") else ""
        yield dict(
            title=f'{r["name"]} {r["code"]} {STAGES[r["stage"]]} {r["contract"]}{amount} {r["date"]}',
            contract_ref=r["contract"],
            contract_code=r["code"],
            contract_name=r["name"],
            source=r["src"],
            link=r["link"],
            published=r["date"] + "T00:00:00+08:00",
            date_only=True,
            seen=at.isoformat(),
            origin="contract",
            title_remote=False,
            summary_remote=False,
        )
