# localcrawl

**Self-hosted scraping servers expose internal networks and cloud metadata endpoints to SSRF, while hosted Firecrawl SaaS bills per page and couples agent loops to external quotas.** `localcrawl` enforces deterministic SSRF validation across every HTTP fetch, redirect hop, sitemap entry, crawler link, CLI command, and MCP tool while exposing a drop-in Firecrawl-compatible FastAPI server, Python SDK, Typer CLI, and stdio MCP server on Python 3.11 through 3.14.

[![CI](https://github.com/MarkLernReBar/localcrawl/actions/workflows/ci.yml/badge.svg)](https://github.com/MarkLernReBar/localcrawl/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![Tests](https://img.shields.io/badge/tests-191%20passed-brightgreen.svg)](tests/)
[![Typed](https://img.shields.io/badge/typing-PEP%20561%20py.typed-blue.svg)](localcrawl/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

## Why standard approaches break

| Failure mode | Hosted Firecrawl SaaS or naive self-hosted scrapers | What `localcrawl` guarantees mechanically |
| --- | --- | --- |
| SSRF and redirect-to-IMDS | Naive fetchers follow `302` redirects into `169.254.169.254`, `127.0.0.1`, RFC1918 networks, or decimal/hex/octal IP literals. | `localcrawl.core.url_safety.validate_url` and `ssrf_httpx_request_hook` block non-HTTP(S) schemes, loopback, RFC1918, link-local, CGNAT, `*.internal`, and obfuscated IP literals before opening a socket and on every redirect hop. |
| Per-page SaaS billing and vendor limits | Hosted Firecrawl meters scrapes, maps, and crawls per credit and routes private research prompts through third-party servers. | Runs locally or on your own host with zero external scraping keys and full control over concurrency, timeouts, and caching. |
| Single-engine search throttling and bot-degraded SERPs | Querying one free engine triggers rapid 429s, and datacenter Bing returns off-topic first-token results with HTTP 200. | `SearchRouter` distributes load across DuckDuckGo, Bing, Yahoo, and optional proxy lanes by remaining per-minute token headroom and rejects low-relevance SERPs via `results_are_relevant`. |
| TLS fingerprint blocking | Plain `httpx` and `requests` clients fail JA3/HTTP2 checks on protected sites. | `Scraper` impersonates real browser TLS handshakes via `curl-cffi` by default and falls back cleanly to `httpx` or optional Playwright rendering. |
| Fragmented agent interfaces | Teams write separate glue for REST jobs, CLI runs, Python scripts, and MCP tool servers. | One core engine backs Firecrawl-compatible `/v1/*` REST routes, `LocalCrawl` and `AsyncLocalCrawl` SDK classes, `localcrawl` CLI commands, and 9 stdio MCP tools. |

## Verify in 30 seconds

Install the package in editable mode and run the offline test suite and demo with zero API keys or outbound network access:

```bash
pip install -e ".[dev]"
ruff check localcrawl tests examples
mypy --ignore-missing-imports localcrawl
pytest -q
python examples/demo.py
```

Running `python examples/demo.py` produces:

```text
1. Offline scrape-to-Markdown:
   title: Acme Runtime Documentation
   links: ['https://docs.example.com/docs/quickstart', 'https://docs.example.com/docs/security', 'https://docs.example.com/login']
   markdown preview: # Runtime Overview

2. Offline sitemap mapping (unsafe entries dropped):
   discovered (2): ['https://docs.example.com/docs/quickstart', 'https://docs.example.com/docs/security']

3. SSRF guard refusal on cloud metadata endpoint:
   guard raised SSRFBlockedError: Blocked URL (link-local or cloud metadata IP address): http://169.254.169.254/latest/meta-data/iam/security-credentials/

4. Firecrawl-compatible /v1/scrape API payloads:
{
  "status_code": 200,
  "success": true,
  "url": "https://docs.example.com/overview",
  "title": "Acme Runtime Documentation",
  "links_count": 3,
  "ssrf_status_code": 400,
  "ssrf_payload": {
    "success": false,
    "error": "Blocked URL (link-local or cloud metadata IP address): http://169.254.169.254/latest/meta-data/iam/security-credentials/",
    "blocked": true
  }
}
```

## Architecture

```mermaid
flowchart LR
    CLI["Typer CLI (localcrawl)"] --> Guard["url_safety.validate_url"]
    API["FastAPI REST (/v1/*)"] --> Guard
    MCP["Stdio MCP Server (9 tools)"] --> Guard
    SDK["Python SDK (LocalCrawl)"] --> API

    Guard -->|Blocked target| Refusal["SSRFBlockedError / HTTP 400 / blocked JSON"]
    Guard -->|Public HTTP/HTTPS| Core["Core Engine"]

    subgraph Core["Core Engine"]
        Scraper["Scraper (curl-cffi / httpx / Playwright)"]
        Mapper["Mapper (robots.txt + sitemaps + links)"]
        Crawler["Crawler (BFS + path filters)"]
        Batch["BatchProcessor (parallel semaphore)"]
        Downloader["Downloader (safe local files)"]
        Router["SearchRouter (token-bucket headroom)"]
    end

    Scraper --> Formats["Markdown, HTML, links, metadata, emails, phones"]
    Mapper --> URLs["Normalized same-domain URLs"]
    Router --> SERP["Relevance-filtered SearchResult list"]
```

### Core modules

- `localcrawl/core/url_safety.py` enforces scheme checks, exact hostname blocks (`localhost`, `metadata.google.internal`, `instance-data.ec2.internal`), suffix blocks (`.localhost`, `.internal`, `.local`, `.localdomain`, `.home.arpa`), IPv4 and IPv6 range blocks (`127.0.0.0/8`, `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `100.64.0.0/10`, `0.0.0.0/8`, `::1`, `fc00::/7`, `fe80::/10`), obfuscated IP literal parsing (decimal integer, hex, octal, shortened IPv4, IPv4-mapped IPv6), optional DNS resolution checks, and an `httpx` request hook for redirect chains.
- `localcrawl/core/scraper.py` fetches static pages with `curl-cffi` TLS impersonation and hop-by-hop redirect validation, detects JS anti-bot challenge pages, and converts HTML to markdown, links, metadata, emails, and phone numbers.
- `localcrawl/core/searcher.py` runs `SearchRouter` with per-backend per-minute token buckets, exponential failure cooldowns, TTL caching, Bing `/ck/a` redirect unwrapping, and relevance filtering.
- `localcrawl/core/mapper.py`, `localcrawl/core/crawler.py`, `localcrawl/core/batch.py`, and `localcrawl/core/downloader.py` implement sitemap mapping, bounded BFS crawling, parallel batch scraping, and path-traversal-safe local downloads.
- `localcrawl/api/server.py`, `localcrawl/mcp/server.py`, `localcrawl/sdk/client.py`, and `localcrawl/cli.py` expose the core engine through four consistent interfaces.

## API, CLI, SDK, and MCP

### CLI

```bash
localcrawl scrape "https://example.com" -o page.md
localcrawl search "python asyncio documentation" --limit 5 --json
localcrawl map "https://docs.example.com" --search "auth"
localcrawl crawl "https://docs.example.com" --limit 20 --wait
localcrawl serve --host 127.0.0.1 --port 8000
localcrawl mcp
```

### Firecrawl-compatible REST API

Start the API server with `localcrawl serve --port 8000` or `python -m localcrawl.api.server`.

- `GET /health` checks server liveness.
- `POST /v1/scrape` scrapes a single URL into requested formats (`markdown`, `html`, `rawHtml`, `links`, `metadata`, `text`, `emails`, `phones`, `screenshot`).
- `POST /v1/search` runs headroom-routed web search with optional page scraping.
- `GET /v1/search/health` reports per-backend latency, cooldowns, and remaining token budgets.
- `POST /v1/map` discovers same-domain URLs from `robots.txt`, XML sitemaps, and page links.
- `POST /v1/crawl` and `GET /v1/crawl/{job_id}` run and poll BFS crawl jobs.
- `POST /v1/batch/scrape` and `GET /v1/batch/scrape/{job_id}` run and poll parallel batch scrapes.
- `POST /v1/extract` and `GET /v1/extract/{job_id}` run LLM-backed structured extraction with a JSON schema.
- `POST /v1/browse` opens an interactive Playwright session (install `pip install "localcrawl[browser]"` and `playwright install chromium`).
- `POST /v1/download` saves mapped pages as local files.

Every endpoint that accepts URLs returns HTTP `400` with `{"success": false, "blocked": true, "error": "..."}` when a URL targets a blocked network or scheme.

### Python SDK

```python
from localcrawl.sdk import LocalCrawl

client = LocalCrawl(base_url="http://localhost:8000", api_key="optional-key")

page = client.scrape("https://example.com", formats=["markdown", "links"])
hits = client.search("python asyncio", limit=5)
urls = client.map("https://docs.example.com", search="auth")
```

Pass `local=True` to `LocalCrawl(local=True)` to run core modules directly in-process without starting the FastAPI server.

### MCP server

Configure any MCP client (Claude Desktop, Cursor, Antigravity, or Codex) to launch the stdio server:

```json
{
	"mcpServers": {
		"localcrawl": {
			"command": "python",
			"args": ["-m", "localcrawl.mcp.server"]
		}
	}
}
```

The MCP server exposes `scrape`, `search`, `map`, `crawl`, `batch_scrape`, `browse`, `extract`, `download`, and `search_health`, and supports both `mcp` 1.x and 2.x SDKs.

## Configuration

Set environment variables or place them in `.env` (see [.env.example](.env.example)):

| Variable | Default | Description |
| --- | --- | --- |
| `LOCALCRAWL_HOST` | `0.0.0.0` | API server bind host |
| `LOCALCRAWL_PORT` | `8000` | API server port |
| `LOCALCRAWL_API_KEY` | unset | Bearer token required on `/v1/*` endpoints when set |
| `LOCALCRAWL_MAX_CONCURRENCY` | `10` | Maximum parallel scrape workers |
| `LOCALCRAWL_TIMEOUT` | `30` | HTTP request timeout in seconds |
| `LOCALCRAWL_IMPERSONATE` | `chrome` | `curl-cffi` TLS fingerprint (`chrome`, `safari`, `firefox`, or empty to disable) |
| `LOCALCRAWL_SEARCH_BACKEND` | `duckduckgo` | Default direct search backend |
| `LOCALCRAWL_SEARCH_FALLBACKS` | `bing,yahoo` | Comma-separated fallback search backends |
| `LOCALCRAWL_SEARCH_CACHE_TTL` | `3600` | Search result cache TTL in seconds |
| `LOCALCRAWL_PROXY_URL` | unset | Optional Cloudflare Worker URL for retrying 403/429/503 scrapes |
| `LOCALCRAWL_SEARCH_PROXY_URL` | unset | Optional Cloudflare Worker URL for DuckDuckGo HTML proxy routing |
| `LOCALCRAWL_LLM_PROVIDER` | `openai` | LLM provider for `extract` and `browse` (`openai` or `anthropic`) |
| `LOCALCRAWL_LLM_MODEL` | `gpt-4o-mini` | Default model for LLM extraction |

## Optional Cloudflare Worker proxy

When running on datacenter IPs that trigger IP-reputation blocks, deploy the included SSRF-hardened worker in [cloudflare/proxy.js](cloudflare/proxy.js):

```bash
cd cloudflare
npx wrangler secret put PROXY_KEY
npx wrangler deploy proxy.js --name localcrawl-proxy
```

Set `LOCALCRAWL_PROXY_URL` and `LOCALCRAWL_SEARCH_PROXY_URL` to your deployed worker URL. See [docs/SEARCH.md](docs/SEARCH.md) and [AGENT_GUIDE.md](AGENT_GUIDE.md) for deployment and search routing details.

## License

MIT. See [LICENSE](LICENSE).

<!-- PORTFOLIO_STACK_START -->
## Part of the Proof-Carrying Agents stack

This repository belongs to **Layer 1. Honest perception, prospect intelligence, and grounded decisions** in Mark Lerner's open-source [Proof-Carrying Agents portfolio](https://github.com/MarkLernReBar). Every repository replaces prompt guesswork with a mechanical check you can verify offline.

| Repository | Mechanical guarantee |
| --- | --- |
| [openprospect](https://github.com/MarkLernReBar/openprospect) | Open-source, provider-agnostic B2B prospect research and enrichment plugin for Claude Code, Codex, Cursor, and Antigravity (8 skills, 10 MCP tools) |
| [domain-footprint-probe](https://github.com/MarkLernReBar/domain-footprint-probe) | Zero-LLM operational software fingerprinter, static-plus-XHR inventory counter, zero-eval recipe compiler, and public registry clients |
| **localcrawl** (this repo) | Self-hosted, SSRF-hardened Firecrawl-compatible API, CLI, Python SDK, and MCP server |
| [conformal-discovery-bandit](https://github.com/MarkLernReBar/conformal-discovery-bandit) | Cold-start conformal threshold calibrator, 4-channel SPRT discovery bandit, and ground-truth-free decision-drift ledger |
| [decision-spec](https://github.com/MarkLernReBar/decision-spec) | YAML decision compiler with selection over generation and conformal calibration |
| [evidence-web](https://github.com/MarkLernReBar/evidence-web) | SSRF DNS-pinned web fetch, HTTP 200 CAPTCHA guards, and CDP render checks |
| [quotebank](https://github.com/MarkLernReBar/quotebank) | Zero-AWS TypeScript HMAC search relays, R2 Page Bank, DO pacer, and 0ms quote verification |
| [fact-truth-spine](https://github.com/MarkLernReBar/fact-truth-spine) | Prompt-injection HTML sanitizer, exact-offset UUIDv5 fact spine, 6-stage eligibility DAG, and 9-dim supply safety |
| [mail-oracle](https://github.com/MarkLernReBar/mail-oracle) | Pure-Python RFC 1035 DNS topology, 4-tier email lattice, and zero-false-verified QA |
| [measured-osint-skills](https://github.com/MarkLernReBar/measured-osint-skills) | Holdout-measured OSINT agent skills with explicit refusal contracts |
| [mobile-intel-waterfall](https://github.com/MarkLernReBar/mobile-intel-waterfall) | 4-tier early-stop mobile discovery waterfall with cached Twilio Lookup validation |

Explore all 6 layers and the complete 50-repository architecture map on the [MarkLernReBar profile](https://github.com/MarkLernReBar).
<!-- PORTFOLIO_STACK_END -->
