# Bing, DuckDuckGo and Google through chromint-mcp

Web search in the shape of Google's Custom Search JSON API, which stops on
1 January 2027.

```bash
python web_search/websearch.py "postgres vacuum full lock"
python web_search/websearch.py "serp api" --engines google,bing,duckduckgo --pages 3
python web_search/websearch.py "web scraping api" "serp api" --rank scrapingbee.com --engines google,bing
```

Results have the names you already parse (`title`, `link`, `displayLink`,
`snippet`, `formattedUrl`), plus `rank` and `page`. See `sample_output.json`.

## What each engine needs

| | Bing | DuckDuckGo | Google |
|---|---|---|---|
| Way in | plain `fetch`, a minted session when that gets junk | plain `fetch`, one at a time | a minted session, always |
| What a failure looks like | HTTP 200 with ten results for another query | HTTP 202 with a picture puzzle | HTTP 200 with a JavaScript check |
| Real URLs in the page | yes | yes | no (breadcrumb only) |
| Pages | several, but they repeat results | one, ten results | several |

- **Bing's junk results.** `web scraping api` can come back as "WhatsApp Web"
  and "Google". It depends on the exit. On four queries picked for being
  difficult, 49 of 120 plain fetches were real answers, against 56 of 60 on a
  minted session. `engines.off_topic()` catches these pages. The client tries
  three exits, then mints on Bing's **home page** (a mint on the results page
  failed), and replaces a session that gives junk twice.
- **Bing's page 2** has to be the page's own Next link. `first=11` alone
  repeated page 1.
- **DuckDuckGo's page 2** got the puzzle by every route tried, and so did
  every `site:` query. Bursts and a macOS identity did worse than one Windows
  request at a time.
- **The server calls both failures `clean`** most of the time, so they're
  charged as a `fetch`. The checks have to be in the client, and they are.
- **`off_topic()` compares words.** It skips one-word queries, and can be wrong
  about languages without spaces. No results for an obscure query can mean Bing
  has nothing.

## Files

- `websearch.py`: the engines' flows, rank check, output and costs. It uses
  the MCP client and Google flow of [`google_search/`](../google_search/).
- `engines.py`: Bing and DuckDuckGo URLs, parsers and checks (lxml, no network
  I/O).

Output goes to `web_search/runs/<timestamp>/`: one JSON file per engine and
query, `ranks.csv` with `--rank`, `calls.jsonl` and `costs.json`.

## What a run cost (verified 26 Dec 2026)

| Run | Results | `fetch` | `mint` | Total with platform usage |
|---|---|---|---|---|
| 8 queries on Bing (up to 3 pages) and DuckDuckGo | 183 | 41 | 1 | $0.147 |
| 2 queries on Google and Bing (3 pages) and DuckDuckGo, `--rank` | 94 | 17 | 2 | $0.205 |

List prices of the Free and Bronze plans. Junk pages and retries are in there.
