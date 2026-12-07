"""FastAPI REST API server with Firecrawl-compatible endpoints and SSRF protection."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..config import CrawlOptions, ScrapeOptions, get_settings
from ..core.agent import Agent
from ..core.batch import BatchProcessor
from ..core.browser import Browser
from ..core.crawler import Crawler
from ..core.downloader import Downloader
from ..core.mapper import Mapper
from ..core.scraper import Scraper
from ..core.searcher import Searcher, SearchRouter
from ..core.url_safety import SSRFBlockedError, validate_url, validate_urls

# Global instances (lazily initialized)
_scraper: Scraper | None = None
_searcher: Searcher | None = None
_mapper: Mapper | None = None
_crawler: Crawler | None = None
_browser: Browser | None = None
_batch: BatchProcessor | None = None
_agent: Agent | None = None
_downloader: Downloader | None = None
_search_router: SearchRouter | None = None


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage server startup and graceful shutdown."""
    yield
    if _scraper:
        await _scraper.close()
    if _browser:
        await _browser.close()
    if _agent:
        await _agent.close()
    if _batch:
        await _batch.close()


app = FastAPI(
    title="LocalCrawl API",
    description=(
        "Self-hosted, SSRF-hardened drop-in Firecrawl-compatible API "
        "for web search, scrape, map, and crawl."
    ),
    version=__version__,
    lifespan=_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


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


def _check_auth(authorization: str | None) -> None:
    """Check bearer API key auth if configured."""
    settings = get_settings()
    if settings.api_key:
        if not authorization:
            raise HTTPException(status_code=401, detail="Missing authorization header")
        token = authorization.replace("Bearer ", "")
        if token != settings.api_key:
            raise HTTPException(status_code=401, detail="Invalid API key")


def _ssrf_response(exc: SSRFBlockedError) -> JSONResponse:
    """Return a consistent HTTP 400 payload when SSRF protection rejects a URL."""
    return JSONResponse(
        status_code=400,
        content={"success": False, "error": str(exc), "blocked": True},
    )


# ============ Request/Response Models ============


class ScrapeRequest(BaseModel):
    url: str
    formats: list[str] = Field(default_factory=lambda: ["markdown"])
    only_main_content: bool = False
    wait_for: int = 0
    include_tags: list[str] = Field(default_factory=list)
    exclude_tags: list[str] = Field(default_factory=list)
    timeout: int = 30
    headers: dict[str, str] = Field(default_factory=dict)
    screenshot: bool = False
    full_page_screenshot: bool = False
    country: str | None = None
    languages: list[str] = Field(default_factory=list)
    query: str | None = None
    impersonate: str | bool | None = None


class SearchRequest(BaseModel):
    query: str
    limit: int = 10
    scrape: bool = False
    scrape_formats: list[str] = Field(default_factory=lambda: ["markdown"])
    sources: list[str] | None = None
    categories: list[str] | None = None
    tbs: str | None = None
    country: str | None = None
    location: str | None = None
    backend: str | None = None


class MapRequest(BaseModel):
    url: str
    search: str | None = None
    limit: int = 100
    sitemap: str = "include"
    include_subdomains: bool = False


class CrawlRequest(BaseModel):
    url: str
    limit: int = 50
    max_depth: int = 3
    include_paths: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(default_factory=list)
    delay: int = 0
    max_concurrency: int = 10
    formats: list[str] = Field(default_factory=lambda: ["markdown"])
    only_main_content: bool = False


class BatchScrapeRequest(BaseModel):
    urls: list[str]
    formats: list[str] = Field(default_factory=lambda: ["markdown"])
    only_main_content: bool = False
    wait_for: int = 0
    timeout: int = 30


class ExtractRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    prompt: str
    urls: list[str] | None = None
    output_schema: dict[str, Any] | None = Field(default=None, alias="schema")
    model: str | None = None
    max_pages: int = 10


class BrowseRequest(BaseModel):
    url: str
    prompt: str | None = None
    code: str | None = None
    language: str = "bash"
    timeout: int = 30


class DownloadRequest(BaseModel):
    url: str
    output_dir: str = ".localcrawl/download"
    limit: int = 20
    search: str | None = None
    include_paths: list[str] = Field(default_factory=list)
    exclude_paths: list[str] = Field(default_factory=list)
    allow_subdomains: bool = False
    formats: list[str] = Field(default_factory=lambda: ["markdown"])
    only_main_content: bool = False
    screenshot: bool = False


# ============ Endpoints ============


@app.get("/")
async def root() -> dict[str, Any]:
    """Root endpoint with API metadata."""
    return {
        "name": "LocalCrawl API",
        "version": __version__,
        "docs": "/docs",
        "endpoints": [
            "/v1/scrape",
            "/v1/search",
            "/v1/search/health",
            "/v1/map",
            "/v1/crawl",
            "/v1/crawl/{id}",
            "/v1/batch/scrape",
            "/v1/batch/scrape/{id}",
            "/v1/extract",
            "/v1/extract/{id}",
            "/v1/browse",
            "/v1/download",
        ],
    }


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check."""
    return {"status": "ok"}


@app.post("/v1/scrape", response_model=None)
async def scrape_endpoint(
    req: ScrapeRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Scrape a single SSRF-validated URL."""
    _check_auth(authorization)
    try:
        validate_url(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    scraper = _get_scraper()
    options = ScrapeOptions(
        formats=req.formats,
        only_main_content=req.only_main_content,
        wait_for=req.wait_for,
        include_tags=req.include_tags,
        exclude_tags=req.exclude_tags,
        timeout=req.timeout,
        headers=req.headers,
        screenshot=req.screenshot,
        full_page_screenshot=req.full_page_screenshot,
        country=req.country,
        languages=req.languages,
        query=req.query,
        impersonate=req.impersonate,
    )

    try:
        result = await scraper.scrape(req.url, options)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    if not result.success:
        return JSONResponse(
            status_code=500,
            content={"success": False, "error": result.error},
        )

    return {"success": True, "data": result.to_dict()}


@app.post("/v1/search")
async def search_endpoint(
    req: SearchRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """Web search with multi-backend headroom routing and optional scraping."""
    _check_auth(authorization)

    if req.backend:
        searcher = Searcher(backend=req.backend)
        results = await searcher.search(
            query=req.query,
            limit=req.limit,
            scrape=req.scrape,
            scrape_formats=req.scrape_formats,
            sources=req.sources,
            categories=req.categories,
            tbs=req.tbs,
            country=req.country,
            location=req.location,
        )
    else:
        router = _get_search_router()
        results = await router.search(
            query=req.query,
            limit=req.limit,
            scrape=req.scrape,
            scrape_formats=req.scrape_formats,
            sources=req.sources,
            categories=req.categories,
            tbs=req.tbs,
            country=req.country,
            location=req.location,
        )

    return {
        "success": True,
        "data": {"web": [r.to_dict() for r in results]},
        "count": len(results),
    }


@app.get("/v1/search/health")
async def search_health_endpoint(
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """Check health status of all search backends."""
    _check_auth(authorization)
    router = _get_search_router()
    return {"success": True, "data": router.health_status()}


@app.post("/v1/map", response_model=None)
async def map_endpoint(
    req: MapRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Discover URLs on a validated public website."""
    _check_auth(authorization)
    try:
        validate_url(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    mapper = _get_mapper()
    try:
        result = await mapper.map(
            url=req.url,
            search=req.search,
            limit=req.limit,
            sitemap=req.sitemap,
            include_subdomains=req.include_subdomains,
        )
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    return {"success": True, "data": result.to_dict()}


@app.post("/v1/crawl", response_model=None)
async def crawl_endpoint(
    req: CrawlRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Start an asynchronous crawl job for a validated public URL."""
    _check_auth(authorization)
    try:
        validate_url(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    crawler = _get_crawler()
    options = CrawlOptions(
        limit=req.limit,
        max_depth=req.max_depth,
        include_paths=req.include_paths,
        exclude_paths=req.exclude_paths,
        delay=req.delay,
        max_concurrency=req.max_concurrency,
        scrape_options=ScrapeOptions(
            formats=req.formats,
            only_main_content=req.only_main_content,
        ),
    )

    try:
        job = await crawler.crawl(req.url, options, wait=False)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    return {"success": True, "id": job.id, "url": job.url, "status": job.status.value}


@app.get("/v1/crawl/{job_id}")
async def crawl_status_endpoint(
    job_id: str,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """Check crawl job status."""
    _check_auth(authorization)

    crawler = _get_crawler()
    job = crawler.get_job(job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status.value in ("completed", "failed"):
        return {"success": True, "data": job.to_dict()}
    return {"success": True, "data": job.status_dict()}


@app.post("/v1/batch/scrape", response_model=None)
async def batch_scrape_endpoint(
    req: BatchScrapeRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Start a batch scrape job after validating every URL."""
    _check_auth(authorization)
    try:
        validate_urls(req.urls)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    batch = _get_batch()
    options = ScrapeOptions(
        formats=req.formats,
        only_main_content=req.only_main_content,
        wait_for=req.wait_for,
        timeout=req.timeout,
    )

    job = await batch.batch_scrape(req.urls, options, wait=False)

    return {"success": True, "id": job.id, "total": job.total, "status": job.status}


@app.get("/v1/batch/scrape/{job_id}")
async def batch_status_endpoint(
    job_id: str,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """Check batch scrape job status."""
    _check_auth(authorization)

    batch = _get_batch()
    job = batch.get_job(job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    if job.status in ("completed", "failed"):
        return {"success": True, "data": job.to_dict()}
    return {"success": True, "data": job.status_dict()}


@app.post("/v1/extract", response_model=None)
async def extract_endpoint(
    req: ExtractRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Start an agent extraction job after validating any provided URLs."""
    _check_auth(authorization)
    if req.urls:
        try:
            validate_urls(req.urls)
        except SSRFBlockedError as exc:
            return _ssrf_response(exc)

    agent = _get_agent()
    job = await agent.extract(
        prompt=req.prompt,
        urls=req.urls,
        schema=req.output_schema,
        wait=False,
        max_pages=req.max_pages,
    )

    return {"success": True, "id": job.id, "status": job.status}


@app.get("/v1/extract/{job_id}")
async def extract_status_endpoint(
    job_id: str,
    authorization: str | None = Header(None),
) -> dict[str, Any]:
    """Check extraction job status."""
    _check_auth(authorization)

    agent = _get_agent()
    job = agent.get_job(job_id)

    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    return {"success": True, "data": job.to_dict()}


@app.post("/v1/browse", response_model=None)
async def browse_endpoint(
    req: BrowseRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Open a validated public page in a browser and interact with it."""
    _check_auth(authorization)
    try:
        validate_url(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    browser = _get_browser()
    try:
        session = await browser.open(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    result: dict[str, Any] = {"success": True, "session_id": session.id, "url": req.url}

    if req.prompt or req.code:
        interact_result = await browser.interact(
            session.id,
            prompt=req.prompt,
            code=req.code,
            language=req.language,
            timeout=req.timeout,
        )
        result["interaction"] = interact_result

    return result


@app.post("/v1/download", response_model=None)
async def download_endpoint(
    req: DownloadRequest,
    authorization: str | None = Header(None),
) -> dict[str, Any] | JSONResponse:
    """Download a validated public site section as local files."""
    _check_auth(authorization)
    try:
        validate_url(req.url)
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    downloader = _get_downloader()
    try:
        result = await downloader.download(
            url=req.url,
            output_dir=req.output_dir,
            limit=req.limit,
            search=req.search,
            include_paths=req.include_paths,
            exclude_paths=req.exclude_paths,
            allow_subdomains=req.allow_subdomains,
            scrape_options=ScrapeOptions(
                formats=req.formats,
                only_main_content=req.only_main_content,
                screenshot=req.screenshot,
            ),
        )
    except SSRFBlockedError as exc:
        return _ssrf_response(exc)

    return {"success": True, "data": result.to_dict()}


if __name__ == "__main__":
    import uvicorn

    _settings = get_settings()
    uvicorn.run(
        "localcrawl.api.server:app",
        host=_settings.host,
        port=_settings.port,
    )
