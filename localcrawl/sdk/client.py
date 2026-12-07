"""LocalCrawl Python SDK client — synchronous and async interfaces."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from .. import __version__


class LocalCrawl:
    """Synchronous SDK client for LocalCrawl API.

    Works in two modes:
    1. Remote: Connect to a running LocalCrawl API server
    2. Local: Use the core modules directly (no server needed)
    """

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        api_key: str | None = None,
        local: bool = False,
    ) -> None:
        """Initialize the SDK client.

        Args:
            base_url: API server URL (for remote mode)
            api_key: Optional API key for authentication
            local: If True, use core modules directly instead of HTTP
        """
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.local = local
        self._headers = {}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._headers["User-Agent"] = f"LocalCrawl-SDK/{__version__}"

        if local:
            self._async_client = _AsyncLocalCrawlLocal()

    def _run(self, coro):
        """Run an async coroutine."""
        return asyncio.run(coro)

    def scrape(
        self,
        url: str,
        formats: list[str] | None = None,
        only_main_content: bool = False,
        wait_for: int = 0,
        screenshot: bool = False,
        query: str | None = None,
        impersonate: str | bool | None = None,
    ) -> dict:
        """Scrape a URL."""
        return self._run(
            self._async_scrape(
                url, formats, only_main_content, wait_for, screenshot, query, impersonate
            )
        )

    async def _async_scrape(
        self,
        url: str,
        formats: list[str] | None,
        only_main_content: bool,
        wait_for: int,
        screenshot: bool,
        query: str | None,
        impersonate: str | bool | None = None,
    ) -> dict[str, Any]:
        if self.local:
            return await self._async_client.scrape(
                url, formats, only_main_content, wait_for, screenshot, query, impersonate
            )

        payload: dict[str, Any] = {
            "url": url,
            "formats": formats or ["markdown"],
            "only_main_content": only_main_content,
            "wait_for": wait_for,
            "screenshot": screenshot,
        }
        if query:
            payload["query"] = query
        if impersonate is not None:
            payload["impersonate"] = impersonate

        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.base_url}/v1/scrape",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()

    def search(
        self,
        query: str,
        limit: int = 10,
        scrape: bool = False,
        sources: list[str] | None = None,
    ) -> dict:
        """Search the web."""
        return self._run(self._async_search(query, limit, scrape, sources))

    async def _async_search(
        self,
        query: str,
        limit: int,
        scrape: bool,
        sources: list[str] | None,
    ) -> dict[str, Any]:
        if self.local:
            return await self._async_client.search(query, limit, scrape, sources)

        payload: dict[str, Any] = {
            "query": query,
            "limit": limit,
            "scrape": scrape,
        }
        if sources:
            payload["sources"] = sources

        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.base_url}/v1/search",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()

    def map(
        self,
        url: str,
        search: str | None = None,
        limit: int = 100,
        include_subdomains: bool = False,
    ) -> dict:
        """Map a site's URLs."""
        return self._run(self._async_map(url, search, limit, include_subdomains))

    async def _async_map(
        self,
        url: str,
        search: str | None,
        limit: int,
        include_subdomains: bool,
    ) -> dict[str, Any]:
        if self.local:
            return await self._async_client.map(url, search, limit, include_subdomains)

        payload: dict[str, Any] = {
            "url": url,
            "limit": limit,
            "include_subdomains": include_subdomains,
        }
        if search:
            payload["search"] = search

        async with httpx.AsyncClient(timeout=60) as client:
            resp = await client.post(
                f"{self.base_url}/v1/map",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()

    def crawl(
        self,
        url: str,
        limit: int = 50,
        max_depth: int = 3,
        include_paths: list[str] | None = None,
        exclude_paths: list[str] | None = None,
        wait: bool = True,
    ) -> dict:
        """Crawl a website."""
        return self._run(
            self._async_crawl(url, limit, max_depth, include_paths, exclude_paths, wait)
        )

    async def _async_crawl(
        self,
        url: str,
        limit: int,
        max_depth: int,
        include_paths: list[str] | None,
        exclude_paths: list[str] | None,
        wait: bool,
    ) -> dict[str, Any]:
        if self.local:
            return await self._async_client.crawl(
                url, limit, max_depth, include_paths, exclude_paths, wait
            )

        payload: dict[str, Any] = {
            "url": url,
            "limit": limit,
            "max_depth": max_depth,
        }
        if include_paths:
            payload["include_paths"] = include_paths
        if exclude_paths:
            payload["exclude_paths"] = exclude_paths

        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{self.base_url}/v1/crawl",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            data = resp.json()

            if not wait:
                return data

            # Poll for completion
            job_id = data["id"]
            while True:
                await asyncio.sleep(1)
                resp = await client.get(
                    f"{self.base_url}/v1/crawl/{job_id}",
                    headers=self._headers,
                )
                status_data = resp.json()
                if status_data["data"]["status"] in ("completed", "failed"):
                    return status_data

    def batch_scrape(
        self,
        urls: list[str],
        formats: list[str] | None = None,
        only_main_content: bool = False,
    ) -> dict:
        """Batch scrape multiple URLs."""
        return self._run(self._async_batch_scrape(urls, formats, only_main_content))

    async def _async_batch_scrape(self, urls, formats, only_main_content):
        if self.local:
            return await self._async_client.batch_scrape(urls, formats, only_main_content)

        payload = {
            "urls": urls,
            "formats": formats or ["markdown"],
            "only_main_content": only_main_content,
        }

        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{self.base_url}/v1/batch/scrape",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            data = resp.json()

            # Poll for completion
            job_id = data["id"]
            while True:
                await asyncio.sleep(1)
                resp = await client.get(
                    f"{self.base_url}/v1/batch/scrape/{job_id}",
                    headers=self._headers,
                )
                status_data = resp.json()
                if status_data["data"]["status"] in ("completed", "failed"):
                    return status_data

    def extract(
        self,
        prompt: str,
        urls: list[str] | None = None,
        schema: dict | None = None,
    ) -> dict:
        """Extract structured data using the AI agent."""
        return self._run(self._async_extract(prompt, urls, schema))

    async def _async_extract(
        self,
        prompt: str,
        urls: list[str] | None,
        schema: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if self.local:
            return await self._async_client.extract(prompt, urls, schema)

        payload: dict[str, Any] = {"prompt": prompt}
        if urls:
            payload["urls"] = urls
        if schema:
            payload["schema"] = schema

        async with httpx.AsyncClient(timeout=300) as client:
            resp = await client.post(
                f"{self.base_url}/v1/extract",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            data = resp.json()

            # Poll for completion
            job_id = data["id"]
            while True:
                await asyncio.sleep(2)
                resp = await client.get(
                    f"{self.base_url}/v1/extract/{job_id}",
                    headers=self._headers,
                )
                status_data = resp.json()
                if status_data["data"]["status"] in ("completed", "failed"):
                    return status_data

    def browse(
        self,
        url: str,
        prompt: str,
        timeout: int = 30,
    ) -> dict:
        """Browse and interact with a page."""
        return self._run(self._async_browse(url, prompt, timeout))

    async def _async_browse(self, url, prompt, timeout):
        if self.local:
            return await self._async_client.browse(url, prompt, timeout)

        payload = {"url": url, "prompt": prompt, "timeout": timeout}

        async with httpx.AsyncClient(timeout=timeout + 30) as client:
            resp = await client.post(
                f"{self.base_url}/v1/browse",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()

    def download(
        self,
        url: str,
        output_dir: str = ".localcrawl/download",
        limit: int = 20,
    ) -> dict:
        """Download a site section as local files."""
        return self._run(self._async_download(url, output_dir, limit))

    async def _async_download(self, url, output_dir, limit):
        if self.local:
            return await self._async_client.download(url, output_dir, limit)

        payload = {"url": url, "output_dir": output_dir, "limit": limit}

        async with httpx.AsyncClient(timeout=120) as client:
            resp = await client.post(
                f"{self.base_url}/v1/download",
                json=payload,
                headers=self._headers,
            )
            resp.raise_for_status()
            return resp.json()


class AsyncLocalCrawl:
    """Async SDK client for LocalCrawl API."""

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        api_key: str | None = None,
        local: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.local = local
        self._headers = {}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._headers["User-Agent"] = f"LocalCrawl-SDK/{__version__}"

        if local:
            self._local_client = _AsyncLocalCrawlLocal()

    async def scrape(self, url, formats=None, only_main_content=False, wait_for=0, screenshot=False, query=None, impersonate=None):
        if self.local:
            return await self._local_client.scrape(url, formats, only_main_content, wait_for, screenshot, query, impersonate)
        async with httpx.AsyncClient(timeout=60) as client:
            payload = {"url": url, "formats": formats or ["markdown"], "only_main_content": only_main_content, "wait_for": wait_for, "screenshot": screenshot}
            if query:
                payload["query"] = query
            if impersonate is not None:
                payload["impersonate"] = impersonate
            resp = await client.post(f"{self.base_url}/v1/scrape", json=payload, headers=self._headers)
            resp.raise_for_status()
            return resp.json()

    async def search(self, query, limit=10, scrape=False, sources=None):
        if self.local:
            return await self._local_client.search(query, limit, scrape, sources)
        async with httpx.AsyncClient(timeout=60) as client:
            payload = {"query": query, "limit": limit, "scrape": scrape}
            if sources:
                payload["sources"] = sources
            resp = await client.post(f"{self.base_url}/v1/search", json=payload, headers=self._headers)
            resp.raise_for_status()
            return resp.json()

    async def map(self, url, search=None, limit=100, include_subdomains=False):
        if self.local:
            return await self._local_client.map(url, search, limit, include_subdomains)
        async with httpx.AsyncClient(timeout=60) as client:
            payload = {"url": url, "limit": limit, "include_subdomains": include_subdomains}
            if search:
                payload["search"] = search
            resp = await client.post(f"{self.base_url}/v1/map", json=payload, headers=self._headers)
            resp.raise_for_status()
            return resp.json()

    async def crawl(self, url, limit=50, max_depth=3, include_paths=None, exclude_paths=None, wait=True):
        if self.local:
            return await self._local_client.crawl(url, limit, max_depth, include_paths, exclude_paths, wait)
        async with httpx.AsyncClient(timeout=120) as client:
            payload = {"url": url, "limit": limit, "max_depth": max_depth}
            if include_paths:
                payload["include_paths"] = include_paths
            if exclude_paths:
                payload["exclude_paths"] = exclude_paths
            resp = await client.post(f"{self.base_url}/v1/crawl", json=payload, headers=self._headers)
            resp.raise_for_status()
            data = resp.json()
            if not wait:
                return data
            job_id = data["id"]
            while True:
                await asyncio.sleep(1)
                resp = await client.get(f"{self.base_url}/v1/crawl/{job_id}", headers=self._headers)
                status_data = resp.json()
                if status_data["data"]["status"] in ("completed", "failed"):
                    return status_data


class _AsyncLocalCrawlLocal:
    """Local mode — uses core modules directly without a server."""

    def __init__(self):
        from ..core.agent import Agent
        from ..core.batch import BatchProcessor
        from ..core.browser import Browser
        from ..core.crawler import Crawler
        from ..core.downloader import Downloader
        from ..core.mapper import Mapper
        from ..core.scraper import Scraper
        from ..core.searcher import Searcher

        self._scraper = Scraper()
        self._searcher = Searcher()
        self._mapper = Mapper()
        self._crawler = Crawler()
        self._batch = BatchProcessor()
        self._browser = Browser()
        self._agent = Agent()
        self._downloader = Downloader()

    async def scrape(self, url, formats=None, only_main_content=False, wait_for=0, screenshot=False, query=None, impersonate=None):
        from ..config import ScrapeOptions
        options = ScrapeOptions(
            formats=formats or ["markdown"],
            only_main_content=only_main_content,
            wait_for=wait_for,
            screenshot=screenshot,
            query=query,
            impersonate=impersonate,
        )
        result = await self._scraper.scrape(url, options)
        return {"success": result.success, "data": result.to_dict()}

    async def search(self, query, limit=10, scrape=False, sources=None):
        results = await self._searcher.search(query=query, limit=limit, scrape=scrape, sources=sources)
        return {"success": True, "data": {"web": [r.to_dict() for r in results]}, "count": len(results)}

    async def map(self, url, search=None, limit=100, include_subdomains=False):
        result = await self._mapper.map(url=url, search=search, limit=limit, include_subdomains=include_subdomains)
        return {"success": True, "data": result.to_dict()}

    async def crawl(self, url, limit=50, max_depth=3, include_paths=None, exclude_paths=None, wait=True):
        from ..config import CrawlOptions, ScrapeOptions
        options = CrawlOptions(
            limit=limit, max_depth=max_depth,
            include_paths=include_paths or [], exclude_paths=exclude_paths or [],
            scrape_options=ScrapeOptions(),
        )
        job = await self._crawler.crawl(url, options, wait=wait)
        return {"success": True, "data": job.to_dict() if wait else {"id": job.id, "status": job.status.value}}

    async def batch_scrape(self, urls, formats=None, only_main_content=False):
        from ..config import ScrapeOptions
        options = ScrapeOptions(formats=formats or ["markdown"], only_main_content=only_main_content)
        job = await self._batch.batch_scrape(urls, options, wait=True)
        return {"success": True, "data": job.to_dict()}

    async def extract(self, prompt, urls=None, schema=None):
        job = await self._agent.extract(prompt=prompt, urls=urls, schema=schema, wait=True)
        return {"success": True, "data": job.to_dict()}

    async def browse(self, url, prompt, timeout=30):
        session = await self._browser.open(url)
        result = await self._browser.interact(session.id, prompt=prompt, timeout=timeout)
        await self._browser.close_session(session.id)
        return {"success": True, "interaction": result}

    async def download(self, url, output_dir=".localcrawl/download", limit=20):
        from ..config import ScrapeOptions
        result = await self._downloader.download(url=url, output_dir=output_dir, limit=limit, scrape_options=ScrapeOptions())
        return {"success": True, "data": result.to_dict()}
