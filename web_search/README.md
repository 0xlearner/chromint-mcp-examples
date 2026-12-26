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
| Way in | a minted session, always | plain `fetch`, one at a time | a minted session, always |
| What a failure looks like | HTTP 200 with ten results for another query | HTTP 202 with a picture puzzle | HTTP 200 with a JavaScript check |
| Real URLs in the page | yes | yes | no (breadcrumb only) |
| Pages | several | several, 10 then 15 results | several |

- **Bing's junk results.** Without a session, Bing sends a thin page for bots,
  and `web scraping api` can come back as "WhatsApp Web" and "Google". On a
  minted session, twelve long queries got real answers 48 times out of 48 (four
  US sessions), against 21 of 24 with plain fetches in the same hour. Plain
  fetches vary a lot: an earlier batch, with `cc` and `setlang`, got 7 of 131.
- **Never add `cc` or `setlang` to a Bing search.** Either one gets the bot page,
  whatever the session. The country of the session's exit sets the market. (The
  server drops both on a session.)
- **Outside the US, sessions fail more often.** Most exits there have to pass a
  "Verify you are human" box first. 14 of 19 mints in Germany, France, Britain
  and Spain worked. Page 2 repeats page 1 on German sessions.
- **DuckDuckGo's later pages** hold 15 results each: `s=10`, then `s=25`, `s=40`.
  DuckDuckGo wants the image its results pages load and a token from page 1, or
  it sends the puzzle or page 1 again. The server does both inside the one
  `fetch`. On the live server 21 of 24 searches (pages 1 to 4, `site:` ones too)
  worked first time, the rest from another exit (residential for long queries).
- **The server recognizes both failures.** The puzzle is `block.status`
  `challenged`, Bing's junk is `suspected`, and neither is charged. It compares
  words, so it doesn't judge one-word queries, `site:` searches or languages
  written without spaces: check those yourself.

## Files

- `websearch.py`: the engines' flows, rank check, output and costs. It uses
  the MCP client and Google flow of [`google_search/`](../google_search/).
- `engines.py`: Bing and DuckDuckGo URLs, parsers (lxml, no network I/O).

Output goes to `web_search/runs/<timestamp>/`: one JSON file per engine and
query, `ranks.csv` with `--rank`, `calls.jsonl` and `costs.json`.

## What a run cost (verified 26 Dec 2026)

| Run | Results | `fetch` | `mint` | Total with platform usage |
|---|---|---|---|---|
| 8 queries on Bing and DuckDuckGo, 3 pages each | 543 | 48 | 1 | $0.163 |
| 2 queries on Google, Bing and DuckDuckGo, 3 pages each, `--rank` | 182 | 18 | 2 | $0.314 |

List prices of the Free and Bronze plans, each run alone on its own server
instance. The second includes $0.06 of Apify usage for a Google session that
failed: a failed session has no event charge, but its usage is billed.
