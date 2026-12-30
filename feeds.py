"""Public RSS and Atom discovery, local user-configured sources."""

import re, os, html
from urllib.parse import urlsplit, urljoin
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

LIMIT = 6000000


def clean(value):
    return " ".join(str(value or "").split())[:500]


def valid_link(link):
    u = urlsplit(link)
    return u.scheme in ("http", "https") and bool(u.hostname) and u.username is None


def parse_feed(raw, source, base):
    if len(raw) > LIMIT or re.search(rb"<!DOCTYPE|<!ENTITY", raw, re.I):
        raise ValueError("拒绝超限或声明外部实体的 XML")
    root = ET.fromstring(raw)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    if root.tag not in ("rss", "feed", "RDF"):
        raise ValueError("响应不是 RSS / Atom")
    for x in root.iter():
        if x.tag not in ("entry", "item"):
            continue
        title = clean("".join(x.find("title").itertext())) if x.find("title") is not None else ""
        links = [
            el.get("href") or el.text
            for el in x.findall("link")
            if el.get("rel", "alternate") == "alternate"
        ]
        link = urljoin(base, links[0].strip()) if links and links[0] else ""
        if title and valid_link(link):
            summary = clean(
                re.sub(
                    "<[^>]*>",
                    " ",
                    html.unescape(x.findtext("summary") or x.findtext("description") or ""),
                )
            )
            yield dict(
                title=title,
                summary=summary,
                link=link,
                source=source,
                published=clean(
                    x.findtext("pubDate")
                    or x.findtext("published")
                    or x.findtext("date")
                    or x.findtext("updated")
                ),
            )


def fetch(source, url):
    if not valid_link(url) or not url.startswith("https://"):
        raise ValueError("请提供 HTTPS 订阅地址")
    ua = os.environ.get("RADAR_USER_AGENT", "IndependentResearchDesk/1.0")
    if urlsplit(url).hostname in ("sec.gov", "www.sec.gov") and "@" not in ua:
        raise ValueError("请先在 RADAR_USER_AGENT 设置真实机构或名称和联系邮箱")
    req = Request(
        url,
        headers={
            "User-Agent": ua,
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml",
        },
    )
    # RTHK sometimes takes over 12s just to complete its TLS handshake.
    timeout = 30 if urlsplit(url).hostname == "rthk.hk" else 12
    with urlopen(req, timeout=timeout) as f:
        return list(parse_feed(f.read(LIMIT + 1), source, f.geturl()))
