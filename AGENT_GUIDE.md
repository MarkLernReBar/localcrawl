# LocalCrawl agent integration guide

This guide explains how an AI coding agent connects to a self-hosted LocalCrawl server through REST, MCP, CLI, or the Python SDK.

## Local server defaults

| Field | Default |
| --- | --- |
| API URL | `http://localhost:8000` |
| Auth | Optional bearer token when `LOCALCRAWL_API_KEY` is set |
| Auth header | `Authorization: Bearer ${LOCALCRAWL_API_KEY}` |
| Health endpoint | `GET http://localhost:8000/health` |
| Search health | `GET http://localhost:8000/v1/search/health` |

## Verify a running server

```bash
# Check server health
curl -s http://localhost:8000/health | python3 -m json.tool

# Check search backend health
curl -s http://localhost:8000/v1/search/health \
	-H "Authorization: Bearer ${LOCALCRAWL_API_KEY}" | python3 -m json.tool

# Run a search
curl -s -X POST http://localhost:8000/v1/search \
	-H "Content-Type: application/json" \
	-H "Authorization: Bearer ${LOCALCRAWL_API_KEY}" \
	-d '{"query": "python asyncio documentation", "limit": 5}' | python3 -m json.tool
```

## SSRF protection

LocalCrawl validates every target URL with `localcrawl.core.url_safety.validate_url` before any outbound request runs.

The guard rejects:

- Non-`http` and non-`https` schemes such as `file://`, `ftp://`, `gopher://`, and `javascript:`
- Loopback hosts (`localhost`, `127.0.0.0/8`, `::1`, `0.0.0.0/8`)
- Private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `fc00::/7`, CGNAT `100.64.0.0/10`)
- Link-local and cloud metadata addresses (`169.254.0.0/16`, `169.254.169.254`, `fe80::/10`, `metadata.google.internal`)
- Internal DNS suffixes (`*.internal`, `*.local`, `*.localhost`, `*.localdomain`)
- Obfuscated IP literals (decimal integers, hex, octal, shortened IPv4, and IPv4-mapped IPv6)

HTTP endpoints return status `400` with `{"success": false, "error": "..."}` when a request targets a blocked address. MCP tools return a structured JSON error payload with `"blocked": true`.

## API endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Liveness check |
| `POST` | `/v1/scrape` | Scrape a URL to markdown, HTML, links, or metadata |
| `POST` | `/v1/search` | Multi-backend web search with headroom routing |
| `GET` | `/v1/search/health` | Per-backend health and token-bucket budget |
| `POST` | `/v1/map` | Discover site URLs via sitemaps and links |
| `POST` | `/v1/crawl` | Start an asynchronous BFS crawl job |
| `GET` | `/v1/crawl/{job_id}` | Poll crawl job status and results |
| `POST` | `/v1/batch/scrape` | Start a parallel batch scrape job |
| `GET` | `/v1/batch/scrape/{job_id}` | Poll batch scrape job status |
| `POST` | `/v1/extract` | Start an LLM structured extraction job |
| `GET` | `/v1/extract/{job_id}` | Poll extraction job status |
| `POST` | `/v1/browse` | Open and interact with a page in Playwright |
| `POST` | `/v1/download` | Save mapped site pages as local files |

See [docs/SEARCH.md](docs/SEARCH.md) for search routing details and request schemas.

## MCP server

Add LocalCrawl to your MCP client configuration:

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

Exposed MCP tools: `scrape`, `search`, `map`, `crawl`, `batch_scrape`, `browse`, `extract`, `download`, and `search_health`.

## Local development

```bash
pip install -e ".[dev]"

# Start the REST API server
localcrawl serve --host 127.0.0.1 --port 8000

# Start the stdio MCP server
python -m localcrawl.mcp.server

# Run the CLI
localcrawl status
localcrawl scrape https://example.com
```
