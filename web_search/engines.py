"""Bing and DuckDuckGo results pages: the request to send, and the HTML that
comes back as plain data. No network I/O here.

Both engines put the real URL of every result in the page (Google doesn't):

- Bing links go through `/ck/a?...&u=a1<base64url of the URL>`.
- DuckDuckGo's go through `/l/?uddg=<percent-encoded URL>`.

Both can also answer 200 or 202 with a page that isn't an answer:

- DuckDuckGo sends HTTP 202 and a "select all squares containing a duck"
  page (`challenged()`).
- Bing sends ten well-formed results for some other query, usually the first
  word of yours (`off_topic()`).
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from lxml import html

_SPACE = re.compile(r"\s+")
_WORD = re.compile(r"\w+")
_DATED = re.compile(
    r"^(?P<date>[A-Z][a-z]{2} \d{1,2}, \d{4}|\d+ (?:minute|hour|day|week|month|year)s? ago) · "
)
BING = "https://www.bing.com/search"
DUCKDUCKGO = "https://html.duckduckgo.com/html/"


def text(node: Any) -> str:
    return _SPACE.sub(" ", node.text_content()).strip()


def has_class(name: str) -> str:
    return f"contains(concat(' ',normalize-space(@class),' '),' {name} ')"


def item(title: str, link: str, snippet: str | None, shown: str | None) -> dict[str, Any]:
    """One result, with the Custom Search JSON API's field names."""
    return {
        "title": title,
        "link": link,
        "displayLink": urlsplit(link).hostname,
        "snippet": snippet,
        "formattedUrl": shown,
    }


# --- Bing -------------------------------------------------------------------


def bing_url(query: str, country: str, language: str) -> str:
    """Page 1. Later pages are the Next link of the page before (`next`)."""
    params = {"q": query, "cc": country, "setlang": f"{language}-{country}"}
    return f"{BING}?{urlencode(params)}"


def bing_link(href: str) -> str:
    """The site's URL from a `/ck/a` link; any other link as it is."""
    packed = parse_qs(urlsplit(href).query).get("u", [""])[0]
    if not packed.startswith("a1"):
        return href
    body = packed[2:]
    try:
        return base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode()
    except (binascii.Error, UnicodeDecodeError):
        return href


def parse_bing(html_text: str) -> dict[str, Any]:
    doc = html.fromstring(html_text)
    items = []
    for block in doc.xpath(f"//*[@id='b_results']/li[{has_class('b_algo')}]"):
        links = block.xpath(".//h2//a[@href]")
        if not links:
            continue
        snippet, date = None, None
        for paragraph in block.xpath(f".//*[{has_class('b_caption')}]//p"):
            for more in paragraph.xpath(f".//a[{has_class('b_algoReadMore')}]"):
                more.drop_tree()
            snippet = text(paragraph)
            break
        if snippet and (dated := _DATED.match(snippet)):
            date, snippet = dated.group("date"), snippet[dated.end() :]
        cite = block.xpath(".//cite")
        found = item(
            text(links[0]),
            bing_link(links[0].get("href")),
            snippet,
            text(cite[0]) if cite else None,
        )
        items.append({**found, "date": date})
    # Follow Bing's own link: `first=11` alone often repeats page 1.
    more = doc.xpath(f"//a[{has_class('sb_pagN')}][@href]")
    following = urljoin(BING, more[0].get("href")) if more else None
    return {"items": items, "next": following}


# --- DuckDuckGo -------------------------------------------------------------


def duckduckgo_url(query: str, country: str, language: str) -> str:
    """The first ten results, which is all there is: the page's Next form gets
    the puzzle, and `s=10` without the form's token gets page 1 again."""
    region = {"GB": "uk"}.get(country, country.lower())
    return f"{DUCKDUCKGO}?{urlencode({'q': query, 'kl': f'{region}-{language}'})}"


def duckduckgo_link(href: str) -> str:
    return parse_qs(urlsplit(href).query).get("uddg", [urljoin(DUCKDUCKGO, href)])[0]


def parse_duckduckgo(html_text: str) -> dict[str, Any]:
    doc = html.fromstring(html_text)
    items = []
    for block in doc.xpath(f"//div[{has_class('result')}][not({has_class('result--ad')})]"):
        links = block.xpath(f".//a[{has_class('result__a')}][@href]")
        if not links:
            continue
        snippet = block.xpath(f".//*[{has_class('result__snippet')}]")
        shown = block.xpath(f".//a[{has_class('result__url')}]")
        items.append(
            item(
                text(links[0]),
                duckduckgo_link(links[0].get("href")),
                text(snippet[0]) if snippet else None,
                text(shown[0]) if shown else None,
            )
        )
    return {"items": items, "next": None}


# --- is it an answer? -------------------------------------------------------


def challenged(html_text: str) -> bool:
    """DuckDuckGo's bot check: HTTP 202 and a picture puzzle."""
    return "anomaly-modal" in html_text or "bots use DuckDuckGo too" in html_text


def off_topic(query: str, items: list[dict[str, Any]]) -> bool:
    """True when most results miss most of the query's words. A real first
    page rarely does; Bing's stand-in results ("Best Buy" for `best web
    scraping api`) always did. Works on words, so for queries of two words or
    more, in languages that put spaces between them."""
    words = {w for w in _WORD.findall(re.sub(r"\S+:\S+", " ", query.lower())) if len(w) > 2}
    if len(words) < 2 or not items:
        return False
    hits = 0
    for result in items:
        seen = f"{result['title']} {result['snippet'] or ''} {result['link']}".lower()
        hits += sum(w in seen for w in words) * 2 > len(words)
    return hits * 2 < len(items)
