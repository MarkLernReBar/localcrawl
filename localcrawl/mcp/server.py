"""MCP server for LocalCrawl exposing SSRF-hardened web tools over stdio."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Any, cast

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from ..config import CrawlOptions, ScrapeOptions
from ..core.agent import Agent
from ..core.batch import BatchProcessor
from ..core.browser import Browser
from ..core.crawler import Crawler
from ..core.downloader import Downloader
from ..core.mapper import Mapper
from ..core.scraper import Scraper
from ..core.searcher import Searcher, SearchRouter
from ..core.url_safety import SSRFBlockedError, validate_url, validate_urls


def _make_tool(name: str, description: str, input_schema: dict[str, Any]) -> Tool:
    """Build a Tool compatible with both mcp 1.x and mcp 2.x schemas."""
    return Tool.model_validate(
        {
            "name": name,
            "description": description,
            "inputSchema": input_schema,
        }
    )


TOOLS: list[Tool] = [
    _make_tool(
        name="scrape",
        description=(
            "Scrape a public URL and return clean markdown, HTML, links, or other formats. "
            "Handles both static pages and JS-rendered SPAs with SSRF protection."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The public HTTP(S) URL to scrape"},
                "formats": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Output formats: markdown, html, rawHtml, links, screenshot, "
                        "metadata, text, emails, phones"
                    ),
                    "default": ["markdown"],
                },
                "only_main_content": {
                    "type": "boolean",
                    "description": "Strip nav, footer, and sidebar to keep main content only",
                    "default": False,
                },
                "wait_for": {
                    "type": "integer",
                    "description": "Wait for JS rendering before scraping (ms)",
                    "default": 0,
                },
                "include_tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only include these HTML tags",
                },
                "exclude_tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Exclude these HTML tags",
                },
                "screenshot": {
                    "type": "boolean",
                    "description": "Take a screenshot",
                    "default": False,
                },
                "query": {
                    "type": "string",
                    "description": "Ask a question about the page content (requires LLM)",
                },
                "impersonate": {
                    "type": "string",
                    "description": (
                        "Browser to impersonate for TLS fingerprinting "
                        "(chrome, safari, firefox). Use 'none' to disable."
                    ),
                },
            },
            "required": ["url"],
        },
    ),
    _make_tool(
        name="search",
        description=(
            "Search the web and return relevant results. Optionally scrape full page content "
            "from each result."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "limit": {"type": "integer", "description": "Max results", "default": 10},
                "scrape": {
                    "type": "boolean",
                    "description": "Also scrape full page content for each result",
                    "default": False,
                },
                "scrape_formats": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Formats when scraping",
                    "default": ["markdown"],
                },
                "sources": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Source types: web, images, news",
                },
                "tbs": {
                    "type": "string",
                    "description": "Time filter: qdr:h, qdr:d, qdr:w, qdr:m, qdr:y",
                },
            },
            "required": ["query"],
        },
    ),
    _make_tool(
        name="map",
        description=(
            "Discover all URLs on a website via sitemaps and link extraction. "
            "Use search to filter URLs within a site."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Base URL to map"},
                "search": {"type": "string", "description": "Filter URLs by search query"},
                "limit": {"type": "integer", "description": "Max URLs to return", "default": 100},
                "include_subdomains": {
                    "type": "boolean",
                    "description": "Include subdomain URLs",
                    "default": False,
                },
            },
            "required": ["url"],
        },
    ),
    _make_tool(
        name="crawl",
        description=(
            "Crawl a website following links up to a depth and limit. Returns content "
            "from all crawled pages."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Starting URL to crawl"},
                "limit": {"type": "integer", "description": "Max pages to crawl", "default": 50},
                "max_depth": {"type": "integer", "description": "Max link depth", "default": 3},
                "include_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only crawl URLs matching these paths",
                },
                "exclude_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Skip URLs matching these paths",
                },
                "max_concurrency": {
                    "type": "integer",
                    "description": "Max parallel workers",
                    "default": 10,
                },
                "only_main_content": {
                    "type": "boolean",
                    "description": "Main content only",
                    "default": False,
                },
            },
            "required": ["url"],
        },
    ),
    _make_tool(
        name="batch_scrape",
        description="Scrape multiple public URLs in parallel with concurrency control.",
        input_schema={
            "type": "object",
            "properties": {
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "URLs to scrape",
                },
                "formats": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Output formats",
                    "default": ["markdown"],
                },
                "only_main_content": {
                    "type": "boolean",
                    "description": "Main content only",
                    "default": False,
                },
            },
            "required": ["urls"],
        },
    ),
    _make_tool(
        name="browse",
        description=(
            "Open a page in a browser and interact with it using natural language. "
            "Supports clicking, filling forms, navigating, and extracting data."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to open"},
                "prompt": {
                    "type": "string",
                    "description": "Natural language instruction",
                },
                "timeout": {"type": "integer", "description": "Timeout in seconds", "default": 30},
            },
            "required": ["url", "prompt"],
        },
    ),
    _make_tool(
        name="extract",
        description=(
            "AI-powered autonomous extraction. Navigates pages and extracts "
            "structured data using an LLM and optional JSON schema."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "What to extract"},
                "urls": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Starting URLs (if omitted, searches the web)",
                },
                "schema": {
                    "type": "object",
                    "description": "JSON schema for structured output",
                },
                "max_pages": {"type": "integer", "description": "Max pages to process", "default": 10},
            },
            "required": ["prompt"],
        },
    ),
    _make_tool(
        name="download",
        description=(
            "Download a public site section as local files by mapping and scraping pages."
        ),
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "URL to download"},
                "output_dir": {
                    "type": "string",
                    "description": "Output directory",
                    "default": ".localcrawl/download",
                },
                "limit": {"type": "integer", "description": "Max pages", "default": 20},
                "search": {"type": "string", "description": "Filter URLs by query"},
                "include_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Only download matching paths",
                },
                "exclude_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Skip matching paths",
                },
                "only_main_content": {
                    "type": "boolean",
                    "description": "Main content only",
                    "default": False,
                },
            },
            "required": ["url"],
        },
    ),
    _make_tool(
        name="search_health",
        description=(
            "Check the health status and remaining token-bucket headroom of all "
            "search backends."
        ),
        input_schema={
            "type": "object",
            "properties": {},
        },
    ),
]


# Global instances
_scraper: Scraper | None = None
_searcher: Searcher | None = None
_search_router: SearchRouter | None = None
_mapper: Mapper | None = None
_crawler: Crawler | None = None
_browser: Browser | None = None
_batch: BatchProcessor | None = None
_agent: Agent | None = None
_downloader: Downloader | None = None


def _get_scraper() -> Scraper:
    global _scraper
    if _scraper is None:
        _scraper = Scraper()
    return _scraper


def _get_searcher() -> Searcher:
    global _searcher
    if _searcher is None:
        _searcher = Searcher()
    return _searcher


def _get_search_router() -> SearchRouter:
    global _search_router
    if _search_router is None:
        _search_router = SearchRouter()
    return _search_router


def _get_mapper() -> Mapper:
    global _mapper
    if _mapper is None:
        _mapper = Mapper()
    return _mapper


def _get_crawler() -> Crawler:
    global _crawler
    if _crawler is None:
        _crawler = Crawler()
    return _crawler


def _get_browser() -> Browser:
    global _browser
    if _browser is None:
        _browser = Browser()
    return _browser


def _get_batch() -> BatchProcessor:
    global _batch
    if _batch is None:
        _batch = BatchProcessor()
    return _batch


def _get_agent() -> Agent:
    global _agent
    if _agent is None:
        _agent = Agent()
    return _agent


def _get_downloader() -> Downloader:
    global _downloader
    if _downloader is None:
        _downloader = Downloader()
    return _downloader


def _json_content(payload: Any) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False, indent=2))]


async def _handle_tool_call(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    """Handle an MCP tool call with SSRF URL enforcement."""
    try:
        if name == "scrape":
            url = validate_url(arguments["url"])
            scraper = _get_scraper()
            imp_arg = arguments.get("impersonate")
            imp_opt: str | bool | None = None
            if isinstance(imp_arg, str) and imp_arg.lower() == "none":
                imp_opt = False
            elif imp_arg:
                imp_opt = imp_arg

            scrape_opts = ScrapeOptions(
                formats=arguments.get("formats", ["markdown"]),
                only_main_content=arguments.get("only_main_content", False),
                wait_for=arguments.get("wait_for", 0),
                include_tags=arguments.get("include_tags", []),
                exclude_tags=arguments.get("exclude_tags", []),
                screenshot=arguments.get("screenshot", False),
                query=arguments.get("query"),
                impersonate=imp_opt,
            )
            scrape_result = await scraper.scrape(url, scrape_opts)
            return _json_content(scrape_result.to_dict())

        if name == "search":
            router = _get_search_router()
            results = await router.search(
                query=arguments["query"],
                limit=arguments.get("limit", 10),
                scrape=arguments.get("scrape", False),
                scrape_formats=arguments.get("scrape_formats", ["markdown"]),
                sources=arguments.get("sources"),
                tbs=arguments.get("tbs"),
            )
            data = {"results": [r.to_dict() for r in results], "count": len(results)}
            return _json_content(data)

        if name == "map":
            url = validate_url(arguments["url"])
            mapper = _get_mapper()
            map_result = await mapper.map(
                url=url,
                search=arguments.get("search"),
                limit=arguments.get("limit", 100),
                include_subdomains=arguments.get("include_subdomains", False),
            )
            return _json_content(map_result.to_dict())

        if name == "crawl":
            url = validate_url(arguments["url"])
            crawler = _get_crawler()
            crawl_opts = CrawlOptions(
                limit=arguments.get("limit", 50),
                max_depth=arguments.get("max_depth", 3),
                include_paths=arguments.get("include_paths", []),
                exclude_paths=arguments.get("exclude_paths", []),
                max_concurrency=arguments.get("max_concurrency", 10),
                scrape_options=ScrapeOptions(
                    only_main_content=arguments.get("only_main_content", False),
                ),
            )
            crawl_job = await crawler.crawl(url, crawl_opts, wait=True)
            return _json_content(crawl_job.to_dict())

        if name == "batch_scrape":
            urls = validate_urls(arguments["urls"])
            batch = _get_batch()
            batch_opts = ScrapeOptions(
                formats=arguments.get("formats", ["markdown"]),
                only_main_content=arguments.get("only_main_content", False),
            )
            batch_job = await batch.batch_scrape(urls, batch_opts, wait=True)
            return _json_content(batch_job.to_dict())

        if name == "browse":
            url = validate_url(arguments["url"])
            browser = _get_browser()
            session = await browser.open(url)
            browse_result = await browser.interact(
                session.id,
                prompt=arguments.get("prompt"),
                timeout=arguments.get("timeout", 30),
            )
            await browser.close_session(session.id)
            return _json_content(browse_result)

        if name == "extract":
            raw_urls = arguments.get("urls")
            validated_urls = validate_urls(raw_urls) if raw_urls else None
            agent = _get_agent()
            extract_job = await agent.extract(
                prompt=arguments["prompt"],
                urls=validated_urls,
                schema=arguments.get("schema"),
                wait=True,
                max_pages=arguments.get("max_pages", 10),
            )
            return _json_content(extract_job.to_dict())

        if name == "download":
            url = validate_url(arguments["url"])
            downloader = _get_downloader()
            download_result = await downloader.download(
                url=url,
                output_dir=arguments.get("output_dir", ".localcrawl/download"),
                limit=arguments.get("limit", 20),
                search=arguments.get("search"),
                include_paths=arguments.get("include_paths", []),
                exclude_paths=arguments.get("exclude_paths", []),
                scrape_options=ScrapeOptions(
                    only_main_content=arguments.get("only_main_content", False),
                ),
            )
            return _json_content(download_result.to_dict())

        if name == "search_health":
            router = _get_search_router()
            return _json_content(router.health_status())

        return _json_content({"success": False, "error": f"Unknown tool: {name}"})
    except SSRFBlockedError as exc:
        return _json_content({"success": False, "error": str(exc), "blocked": True})


def create_server() -> Server:
    """Create and configure the MCP server (compatible with mcp 1.x and 2.x)."""
    if hasattr(Server, "list_tools"):
        server: Any = Server("localcrawl")

        @server.list_tools()
        async def list_tools() -> list[Tool]:
            return TOOLS

        @server.call_tool()
        async def call_tool(name: str, arguments: dict[str, Any]) -> Sequence[TextContent]:
            try:
                return await _handle_tool_call(name, arguments)
            except Exception as exc:
                return _json_content({"success": False, "error": str(exc)})

        return cast(Server, server)

    async def _on_list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
        return ListToolsResult(tools=TOOLS)

    async def _on_call_tool(_ctx: Any, params: Any) -> CallToolResult:
        try:
            content = await _handle_tool_call(params.name, params.arguments or {})
            return CallToolResult(content=cast(Any, list(content)))
        except Exception as exc:
            return CallToolResult(
                content=cast(Any, _json_content({"success": False, "error": str(exc)})),
                is_error=True,
            )

    return Server(
        "localcrawl",
        on_list_tools=_on_list_tools,
        on_call_tool=_on_call_tool,
    )


async def run_mcp_server() -> None:
    """Run the MCP server over stdio."""
    server = create_server()
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(run_mcp_server())
