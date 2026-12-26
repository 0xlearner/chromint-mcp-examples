"""Bing and DuckDuckGo results pages: the request to send, and the HTML that
comes back as plain data. No network I/O here.

Both engines put the real URL of every result in the page (Google doesn't):

- Bing links go through `/ck/a?...&u=a1<base64url of the URL>`.
- DuckDuckGo's go through `/l/?uddg=<percent-encoded URL>`.

Both can also answer 200 or 202 with a page that isn't an answer (a duck
puzzle, results for some other query). The server says so in `block`, so
these parsers only see real results pages.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from lxml import html

_SPACE = re.compile(r"\s+")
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


def duckduckgo_url(query: str, country: str, language: str, page: int = 1) -> str:
    """Ten results on page 1, 15 on each later one (`s=10`, 25, 40, ...). The
    server adds the token DuckDuckGo wants with a later page."""
    region = {"GB": "uk"}.get(country, country.lower())
    params = {"q": query, "kl": f"{region}-{language}"}
    if page > 1:
        params["s"] = str(10 + 15 * (page - 2))
    return f"{DUCKDUCKGO}?{urlencode(params)}"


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
