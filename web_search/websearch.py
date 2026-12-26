"""Google, Bing and DuckDuckGo through the chromint MCP server, answered in
the shape of Google's Custom Search JSON API (`items[].title / link /
displayLink / snippet / formattedUrl`), so code written for `customsearch/v1`
needs few changes.

    python web_search/websearch.py "postgres vacuum full lock"
    python web_search/websearch.py "best web scraping api" --engines google,bing --pages 3
    python web_search/websearch.py "web scraping api" "serp api" --rank scrapingbee.com --pages 3

Each engine needs something different (see README.md), and an HTTP 200 is not
taken as an answer: the server's `block.status` says when a page is a bot
puzzle or has results for some other query. Output goes to
web_search/runs/<timestamp>/ (git-ignored), with every tool call and its cost.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from apify_client import ApifyClientAsync
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from loguru import logger

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE), str(HERE.parent / "google_search")]
import engines  # noqa: E402
import search as google  # noqa: E402  (google_search/search.py: client, ledger, Google flow)
import serp  # noqa: E402

ENGINES = ("google", "bing", "duckduckgo")
RETRIES = 4


class Bing:
    """Bing sends clients it doubts results for some other query, so: two plain
    fetches from new exits, then a minted session (which the server checks
    against queries Bing gets wrong), shared by every later request.
    Some queries get other results on every session, so two junk pages end the
    query; only a session that never answered anything is replaced."""

    PLAIN, ON_SESSION = 2, 2

    def __init__(self, server: google.Server, country: str, language: str, mints: int) -> None:
        self.server, self.country, self.language = server, country, language
        self.exit = google.Exit("residential", country)
        self.minter = google.Searcher(server, self.exit, mints)
        self.minting = asyncio.Lock()
        self.answered: set[str] = set()  # sessions that gave real results

    async def session(self, query: str, bad: str | None = None) -> str | None:
        """The shared session; a new one when there's none or it's `bad`."""
        async with self.minting:  # queries running side by side share one mint
            if self.exit.session == bad:
                self.exit.session = None
                results = engines.bing_url(query, self.country, self.language)
                await self.minter.mint(
                    {
                        "url": results,
                        "vendor": "bing",  # the server then checks the session's answers
                        "proxy": "residential",
                        "country": self.country,
                    }
                )
        return self.exit.session

    async def page(self, query: str, url: str) -> dict[str, Any] | None:
        if self.exit.session is None:
            for attempt in range(1, self.PLAIN + 1):
                proxy = "datacenter" if attempt < self.PLAIN else "residential"
                exit = {"proxy": proxy, "country": self.country}
                if parsed := await self.ask(url, exit, f"bing plain {attempt}"):
                    return parsed
        bad = None
        while session := await self.session(query, bad):
            for attempt in range(1, self.ON_SESSION + 1):
                if parsed := await self.ask(url, {"session": session}, f"bing session {attempt}"):
                    self.answered.add(session)
                    return parsed
            if session in self.answered:
                break
            bad = session
        return None

    async def ask(self, url: str, exit: dict[str, Any], note: str) -> dict[str, Any] | None:
        body = await whole_page(self.server, {"url": url, **exit}, note)
        if not body:
            return None
        parsed = engines.parse_bing(body)
        return parsed if parsed["items"] else None

    async def search(self, query: str, pages: int) -> list[dict[str, Any]]:
        url, found = engines.bing_url(query, self.country, self.language), []
        for number in range(1, pages + 1):
            parsed = await self.page(query, url)
            if parsed is None:
                break
            found += [{**i, "page": number} for i in parsed["items"]]
            url = parsed["next"]
            if not url:
                break
        return found


class DuckDuckGo:
    """No session: a new exit per request, one request at a time."""

    def __init__(self, server: google.Server, country: str, language: str) -> None:
        self.server, self.country, self.language = server, country, language
        self.turn = asyncio.Lock()

    async def search(self, query: str, pages: int) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for number in range(1, pages + 1):
            items = await self.page(query, number)
            if not items:
                break
            found += [{**i, "page": number} for i in items]
        return found

    async def page(self, query: str, number: int) -> list[dict[str, Any]]:
        url = engines.duckduckgo_url(query, self.country, self.language, number)
        for attempt in range(1, RETRIES + 1):
            proxy = "datacenter" if attempt == 1 else "residential"
            async with self.turn:
                body = await whole_page(
                    self.server,
                    {"url": url, "proxy": proxy, "country": self.country},
                    f"duckduckgo page {number} try {attempt}",
                )
            if body:
                return engines.parse_duckduckgo(body)["items"]
        return []


class Google:
    """The flow of google_search/: a session past reCAPTCHA, then plain
    fetches. Links are read from the breadcrumb, so they can be shortened
    (`linkIsExact: false`); the host is right."""

    def __init__(self, server: google.Server, country: str, language: str, mints: int) -> None:
        self.country, self.language = country, language
        self.searcher = google.Searcher(server, google.Exit("residential", country), mints)
        self.turn = asyncio.Lock()

    async def search(self, query: str, pages: int) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        async with self.turn:  # one session, one query at a time
            for number in range(1, pages + 1):
                url = google.search_url(query, number, self.country, self.language)
                got = await self.searcher.page(url, "html")
                if got is None:
                    break
                parsed = serp.parse(got[1])
                for result in parsed["organic"]:
                    link = result["breadcrumb_url"]
                    found.append(
                        {
                            "title": result["title"],
                            "link": link or result["google_link"],
                            "displayLink": urlsplit(link).hostname if link else None,
                            "snippet": result["snippet"],
                            "formattedUrl": result["displayed_url"],
                            "linkIsExact": False,
                            "date": result["date"],
                            "page": number,
                        }
                    )
                if not parsed["organic"]:
                    break
        return found


async def whole_page(server: google.Server, request: dict[str, Any], note: str) -> str | None:
    """The page's HTML with every (free) cursor chunk, or None when it isn't
    an answer: DuckDuckGo's puzzle and Bing's results for another query are
    HTTP 2xx, but the server's `block.status` isn't "clean" (nor charged)."""
    arguments = {**request, "format": "html", "max_chars": google.CHUNK}
    result = await server.call("fetch", arguments, note=note)
    if not result or not result.get("ok"):
        return None
    block = result.get("block") or {}
    if block.get("status") != "clean":
        logger.warning("{}: {}", note, block.get("reason") or block.get("status"))
        return None
    parts = [result["content"]]
    while result.get("next_cursor"):
        result = await server.call(
            "fetch", {**arguments, "cursor": result["next_cursor"]}, note="chunk"
        )
        if result is None:
            return None
        parts.append(result["content"])
    return "".join(parts)


def unique(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Engines repeat results across pages: keep the first, then number them."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for result in items:
        seen.setdefault((result["title"], result["link"]), result)
    return [{"rank": rank, **result} for rank, result in enumerate(seen.values(), 1)]


def position(items: list[dict[str, Any]], domain: str) -> dict[str, Any] | None:
    """The first result on `domain` or a subdomain of it."""
    domain = domain.lower().removeprefix("www.")
    for result in items:
        host = (result["displayLink"] or "").removeprefix("www.")
        if host == domain or host.endswith("." + domain):
            return result
    return None


async def run(args: argparse.Namespace, token: str, out_dir: Path) -> int:
    ledger = google.Ledger(path=out_dir / "calls.jsonl")
    apify = ApifyClientAsync(token)
    before = await google.standby_runs(apify)
    state: dict[str, Any] = {
        "before": {run_id: google._snapshot(found) for run_id, found in before.items()},
        "server_runs": list(before),
        "jobs": ledger.jobs,
    }
    transport = StreamableHttpTransport(
        google.SERVER_URL, headers={"Authorization": f"Bearer {token}"}
    )
    docs: list[dict[str, Any]] = []
    async with Client(transport, timeout=300) as client:
        server = google.Server(client, ledger)
        built = {
            "google": lambda: Google(server, args.country, args.language, args.max_mints),
            "bing": lambda: Bing(server, args.country, args.language, args.max_mints),
            "duckduckgo": lambda: DuckDuckGo(server, args.country, args.language),
        }
        clients = {name: built[name]() for name in args.engines}
        gate = asyncio.Semaphore(4)

        async def one(name: str, query: str) -> None:
            async with gate:
                started = time.monotonic()
                items = unique(await clients[name].search(query, args.pages))
            doc = {
                "engine": name,
                "query": query,
                "fetchedAt": datetime.now(UTC).isoformat(timespec="seconds"),
                "country": args.country,
                "seconds": round(time.monotonic() - started, 1),
                "items": items,
            }
            docs.append(doc)
            path = out_dir / f"{name}-{google.slug(query)}.json"
            path.write_text(json.dumps(doc, indent=2, ensure_ascii=False))
            logger.success("{} {!r}: {} results in {}s", name, query, len(items), doc["seconds"])

        await asyncio.gather(*(one(n, q) for n in args.engines for q in args.queries))

    docs.sort(key=lambda d: (args.queries.index(d["query"]), args.engines.index(d["engine"])))
    if args.rank:
        with (out_dir / "ranks.csv").open("w", newline="") as out:
            table = csv.writer(out)
            table.writerow(
                ["query", "engine", "domain", "rank", "link", "results_checked", "unknown_host"]
            )
            for doc in docs:
                hit = position(doc["items"], args.rank)
                row = [doc["query"], doc["engine"], args.rank]
                row += [hit["rank"], hit["link"]] if hit else ["", ""]
                # Google shows some results (forums, videos) without a URL: one
                # of those could be the domain, so say how many there were.
                hidden = sum(not result["displayLink"] for result in doc["items"])
                table.writerow([*row, len(doc["items"]), hidden])
                place = f"#{hit['rank']} {hit['link']}" if hit else "not found"
                print(
                    f"{doc['query']:<32} {doc['engine']:<11} {place} "
                    f"(of {len(doc['items'])}, {hidden} without a URL)"
                )
    else:
        for doc in docs:
            print(f"\n{doc['engine']}: {doc['query']}")
            for result in doc["items"][: args.show]:
                print(f"  {result['rank']:>2}. {result['title'][:70]}\n      {result['link']}")

    await asyncio.sleep(10)  # let the last calls reach Apify's run records
    for run_id in await google.standby_runs(apify):
        if run_id not in state["server_runs"]:
            state["server_runs"].append(run_id)
    state["after"] = {
        run_id: google._snapshot(google._run(await apify.run(run_id).get()))
        for run_id in state["server_runs"]
    }
    (out_dir / "apify_state.json").write_text(json.dumps(state, indent=2))
    await costs(apify, state, ledger.calls, out_dir)
    return 0 if all(doc["items"] for doc in docs) else 1


async def costs(
    apify: ApifyClientAsync, state: dict[str, Any], calls: list[google.Call], out_dir: Path
) -> None:
    read = await google.reconcile(apify, state, calls)
    (out_dir / "costs.json").write_text(json.dumps(read, indent=2))
    logger.log(
        "COST",
        "total ${:.4f}: events ${:.4f} {}, platform usage ${:.4f} (settles in a few minutes: "
        "--recheck {})",
        read["total_usd"],
        read["events_usd"],
        read["logged_events"],
        read["usage_usd"],
        out_dir,
    )


async def recheck(token: str, out_dir: Path) -> int:
    state = json.loads((out_dir / "apify_state.json").read_text())
    lines = (out_dir / "calls.jsonl").read_text().splitlines()
    calls = [google.Call(**json.loads(line)) for line in lines]
    await costs(ApifyClientAsync(token), state, calls, out_dir)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("queries", nargs="*")
    parser.add_argument("--engines", default="bing,duckduckgo", help="google,bing,duckduckgo")
    parser.add_argument("--pages", type=int, default=1, help="results pages per query")
    parser.add_argument("--country", default="US", help="exit country and the engine's market")
    parser.add_argument("--language", default="en")
    parser.add_argument("--rank", metavar="DOMAIN", help="where this domain ranks, as a CSV")
    parser.add_argument("--show", type=int, default=5, help="results printed per query")
    parser.add_argument("--max-mints", type=int, default=3, help="per engine")
    parser.add_argument("--recheck", type=Path, metavar="RUN_DIR", help="re-read a run's costs")
    args = parser.parse_args()
    args.engines = [name.strip() for name in args.engines.split(",")]
    if unknown := set(args.engines) - set(ENGINES):
        parser.error(f"unknown engine: {', '.join(sorted(unknown))}")
    token = os.environ.get("APIFY_TOKEN") or google.token_from_env_file()
    if not token:
        parser.error("APIFY_TOKEN is not set: put it in .env (see .env.example)")
    if args.recheck:
        google.setup_logging(args.recheck, False, "recheck.log")
        return asyncio.run(recheck(token, args.recheck))
    if not args.queries:
        parser.error("give at least one query")
    out_dir = HERE / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    out_dir.mkdir(parents=True)
    google.setup_logging(out_dir, False)
    return asyncio.run(run(args, token, out_dir))


if __name__ == "__main__":
    sys.exit(main())
