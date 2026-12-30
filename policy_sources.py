"""Official-site headline readers. Never follow arbitrary URLs from a page."""

import datetime as dt
import re
from zoneinfo import ZoneInfo
from urllib.request import Request, HTTPRedirectHandler
from urllib.parse import urljoin, urlsplit
from llm import strict_json
from feeds import clean, valid_link

SITES = {
    "白宫总统行动": "https://www.whitehouse.gov/presidential-actions/",
    "商务部发言人": "https://www.mofcom.gov.cn/xwfb/index.html",
    "外交部发言人": "https://www.mfa.gov.cn/fyrbt_673021/",
    "美国联邦公报 BIS": "https://www.federalregister.gov/api/v1/documents.json?conditions%5Bagencies%5D%5B%5D=industry-and-security-bureau&per_page=20&order=newest",
}


def parse(name, raw, cut):
    url = SITES[name]
    result = {}

    def add(link, title, day):
        href = urljoin(url, link)
        if (
            not valid_link(href)
            or urlsplit(url).netloc != urlsplit(href).netloc
            or not href.startswith("https://")
        ):
            return
        if not title or not day:
            return
        precision = len(day) == 10
        if precision:
            region = (
                "America/New_York"
                if name in ("美国联邦公报 BIS", "白宫总统行动")
                else "Asia/Shanghai"
            )
            published = dt.datetime.combine(dt.date.fromisoformat(day), dt.time(), ZoneInfo(region))
        else:
            published = dt.datetime.fromisoformat(day.replace("Z", "+00:00"))
        if not published.tzinfo or published > cut:
            return
        result[href] = dict(
            title=clean(title),
            source=name,
            link=href,
            published=published.isoformat(),
            date_only=precision,
        )

    if name == "美国联邦公报 BIS":
        for item in strict_json(raw)["results"]:
            add(item["html_url"], item["title"], item["publication_date"])
    else:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw.decode("utf-8"), "html.parser")
        if name == "白宫总统行动":
            for li in soup.select("li.wp-block-post"):
                t = li.select_one("time[datetime]")
                for a in li.select("a[href]"):
                    if (
                        t
                        and re.search(r"/presidential-actions/20\d\d/\d\d/", a["href"])
                        and a.get_text(strip=True)
                    ):
                        add(a["href"], a.get_text(" ", strip=True), t["datetime"])
                        break
        else:
            for a in soup.select("a[href]"):
                href = a["href"]
                if name == "商务部发言人":
                    if not re.search(r"/xwfb/(?:xwfyrth|xwfbh|lxxwfbh)/art/",href):
                        continue
                elif not re.search(r"/(?:jzhsl_673025|dhdw_673027)/\d{6}/t\d{8}_\d+\.shtml", href):
                    continue
                match = re.search(r"20\d\d-\d\d-\d\d", a.parent.get_text())
                if match:
                    add(href, a.get("title") or a.get_text(strip=True), match[0])
    if not result:
        raise ValueError("政策页结构变化或无可用内容")
    return sorted(result.values(), key=lambda x: x["published"], reverse=True)[:25]


def questions(raw):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(raw.decode("utf-8"), "html.parser")
    main = soup.select_one(".TRS_Editor, .trs_editor, #zoom, .content, .article-content, article") or soup
    unique = []
    for p in main.select("p, h3, h4, strong, b"):
        text = clean(p.get_text("",strip=True))
        if not text:
            continue
        if re.match(r"^(?:.{0,30}记者(?:提问)?|问|提问|Q|【[^】]{1,24}记者】)[:：]?", text):
            text = re.split(r"[:：]",text,maxsplit=1)[-1]
        elif p.name == "p" and "？" not in text:
            continue
        if len(text) < 6 or text in unique or text.endswith(("记者：","发言人：")):
            continue
        if any(text in old for old in unique):
            continue
        unique.append(text[:90])
    return " / ".join(unique)[:600]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def read_page(name,url):
    from urllib.request import build_opener
    parsed = urlsplit(url)
    if parsed.netloc != urlsplit(SITES[name]).netloc or parsed.scheme != "https":
        raise ValueError("拒绝非本域政策链接")
    request = Request(url, headers={"User-Agent": "IndependentResearchDesk/5.1"})
    with build_opener(NoRedirect).open(request,timeout=16) as r:
        raw = r.read(4_000_001)
    if len(raw)>4_000_000:
        raise ValueError("政策页过大")
    return raw


def fetch(name, cut, *, summaries=False):
    rows = parse(name, read_page(name,SITES[name]), cut)
    if summaries and name in ("商务部发言人","外交部发言人"):
        for row in rows[:5]:
            if not re.search("例行(?:记者会|新闻发布会)",row["title"]):
                continue
            if cut-dt.datetime.fromisoformat(row["published"])>dt.timedelta(hours=72):
                continue
            try:
                row["summary"] = questions(read_page(name,row["link"]))
                if not row["summary"]:
                    row["summary_missing"] = True
            except (OSError,ValueError,ImportError):
                row["summary_missing"] = True
    return rows
