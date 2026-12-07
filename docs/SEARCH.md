# LocalCrawl search system

## Overview

LocalCrawl runs web search without paid search APIs. It routes queries across free backends (DuckDuckGo, Bing, Yahoo, and optional Cloudflare Worker proxy lanes) with per-backend token buckets, relevance filtering, health tracking, and automatic failover.

## Architecture

```
Client request (REST API, MCP, Python SDK, or CLI)
  -> SearchRouter
     1. Check shared TTL cache for (query, limit)
     2. Refill per-backend per-minute token buckets
     3. Rank healthy backends by remaining token headroom with jitter
     4. Execute fastest eligible backend under per-backend timeout
     5. Filter off-topic and bot-degraded SERPs via relevance scoring
     6. Fail over to next healthy backend on timeout, error, or low relevance
     7. Cache relevant results
```

## Search backends

### DuckDuckGo (direct and proxy lanes)

- Method: `ddgs` Python library (`region="us-en"`) plus optional HTML fetch through `LOCALCRAWL_SEARCH_PROXY_URL` (`duckduckgo_proxy`).
- Rate limiting: concurrency semaphore, minimum delay, and per-minute token bucket (`LOCALCRAWL_SEARCH_BUDGET_DUCKDUCKGO`, `LOCALCRAWL_SEARCH_BUDGET_DUCKDUCKGO_PROXY`).
- Proxy rotation: comma-separated proxy URLs via `LOCALCRAWL_SEARCH_PROXY_URLS`.

### Bing (HTML scrape)

- Method: HTTP GET to `bing.com/search` with US locale parameters (`setlang=en-US`, `cc=US`, `mkt=en-US`) and curl-cffi TLS impersonation.
- Redirect unwrapping: decodes `/ck/a?u=a1...` base64 redirect URLs and normalizes breadcrumb URLs (`host › path`) to real destination URLs.
- Bot degradation guard: `results_are_relevant()` drops first-token-only SERPs and triggers failover.

### Yahoo (HTML scrape)

- Method: HTTP GET to `search.yahoo.com/search` with US locale parameters (`ei=UTF-8`, `vl=lang_en`).
- Redirect unwrapping: extracts `/RU=.../RK=` destination URLs and filters out Yahoo internal subdomains.

## Headroom routing (`SearchRouter`)

`SearchRouter` in `localcrawl/core/searcher.py` distributes traffic before any single backend hits an upstream rate limit.

- Token buckets: each backend holds a continuous per-minute token budget and spends one token per upstream attempt.
- Ordering: healthy backends are sorted by remaining tokens (with small random jitter to prevent synchronized bursts), using rolling average latency only to break ties.
- Cooldowns: repeated failures trigger exponential cooldowns (`30s`, `60s`, `120s`, capped at `480s`). Three consecutive successes clear the cooldown.
- Caching: relevant results are cached per `(query, limit)` key for `LOCALCRAWL_SEARCH_CACHE_TTL` seconds.

## Usage

### REST API

Base URL: `http://localhost:8000` (or your self-hosted instance).

```bash
# Search with headroom routing
curl -s -X POST http://localhost:8000/v1/search \
	-H "Content-Type: application/json" \
	-H "Authorization: Bearer ${LOCALCRAWL_API_KEY}" \
	-d '{"query": "fastapi lifespan context manager", "limit": 5, "scrape": false}'

# Force a specific backend
curl -s -X POST http://localhost:8000/v1/search \
	-H "Content-Type: application/json" \
	-H "Authorization: Bearer ${LOCALCRAWL_API_KEY}" \
	-d '{"query": "python asyncio taskgroup", "backend": "bing"}'

# Check backend health and remaining token budgets
curl -s http://localhost:8000/v1/search/health \
	-H "Authorization: Bearer ${LOCALCRAWL_API_KEY}"
```

### Python SDK

```python
from localcrawl.sdk import LocalCrawl

client = LocalCrawl(base_url="http://localhost:8000", api_key="your-api-key")

results = client.search("python asyncio documentation", limit=5)
page = client.scrape("https://example.com", formats=["markdown", "links"])
site_map = client.map("https://example.com", search="docs", limit=50)
```

### CLI

```bash
localcrawl search "python asyncio documentation" --limit 5 --json
localcrawl scrape https://example.com --format markdown
localcrawl map https://example.com --search docs
localcrawl crawl https://docs.example.com --limit 20 --max-depth 2
localcrawl status
```

## API reference

### `POST /v1/search`

| Parameter | Type | Default | Description |
| --- | --- | --- | --- |
| `query` | string | required | Search query |
| `limit` | int | `10` | Maximum results |
| `scrape` | bool | `false` | Scrape full page content for each result |
| `scrape_formats` | list[str] | `["markdown"]` | Output formats when `scrape` is true |
| `sources` | list[str] | `null` | Source filters (`web`, `images`, `news`) |
| `categories` | list[str] | `null` | Category filters for SearXNG |
| `tbs` | string | `null` | Time filter (`qdr:h`, `qdr:d`, `qdr:w`, `qdr:m`, `qdr:y`) |
| `country` | string | `null` | Country code |
| `location` | string | `null` | Location string |
| `backend` | string | `null` | Override router with a specific backend |

### `GET /v1/search/health`

Returns per-backend health metrics: `healthy`, `consecutive_failures`, `consecutive_successes`, `cooldown_remaining`, `avg_latency`, `total_requests`, `budget_per_min`, and `tokens_remaining`.

## Configuration

| Variable | Default | Description |
| --- | --- | --- |
| `LOCALCRAWL_API_KEY` | unset | Bearer token required on all API endpoints when set |
| `LOCALCRAWL_SEARCH_FALLBACKS` | `bing,yahoo` | Comma-separated fallback backends |
| `LOCALCRAWL_SEARCH_PROXY_URL` | unset | Single Cloudflare Worker proxy URL for search |
| `LOCALCRAWL_SEARCH_PROXY_URLS` | unset | Comma-separated proxy URLs for rotation |
| `LOCALCRAWL_SEARCH_CACHE_TTL` | `3600` | Result cache TTL in seconds |
| `LOCALCRAWL_SEARCH_BUDGET_DUCKDUCKGO` | `20.0` | Direct DuckDuckGo requests per minute |
| `LOCALCRAWL_SEARCH_BUDGET_DUCKDUCKGO_PROXY` | `15.0` | Proxy DuckDuckGo requests per minute |
| `LOCALCRAWL_SEARCH_BUDGET_BING` | `12.0` | Bing HTML requests per minute |
| `LOCALCRAWL_SEARCH_BUDGET_YAHOO` | `12.0` | Yahoo HTML requests per minute |
