"""Crawler module for BFS crawling with concurrency, path filtering, and SSRF guards."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..config import CrawlOptions, get_settings
from ..utils.url_utils import is_same_domain, normalize_url, should_include
from .scraper import Scraper, ScrapeResult
from .url_safety import is_safe_url, validate_url


class CrawlStatus(StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class CrawlJob:
    """A crawl job with status tracking."""

    id: str
    url: str
    options: CrawlOptions
    status: CrawlStatus = CrawlStatus.PENDING
    results: list[ScrapeResult] = field(default_factory=list)
    visited: set[str] = field(default_factory=set)
    queued: set[str] = field(default_factory=set)
    total_pages: int = 0
    started_at: float = 0
    completed_at: float = 0
    error: str | None = None

    @property
    def elapsed_ms(self) -> int:
        if self.completed_at:
            return int((self.completed_at - self.started_at) * 1000)
        return int((time.time() - self.started_at) * 1000)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "status": self.status.value,
            "total": self.total_pages,
            "completed": len(self.results),
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "results": [r.to_dict() for r in self.results],
            "pages": [r.to_dict() for r in self.results],
        }

    def status_dict(self) -> dict[str, Any]:
        """Lightweight status without full results."""
        return {
            "id": self.id,
            "url": self.url,
            "status": self.status.value,
            "total": self.total_pages,
            "completed": len(self.results),
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }

    @staticmethod
    def _ensure_raw_html_formats(options: CrawlOptions) -> CrawlOptions:
        """Ensure scrape options include rawHtml for link extraction."""
        formats = options.scrape_options.formats or ["markdown"]
        if "rawHtml" not in formats:
            formats = [*formats, "rawHtml"]
        options.scrape_options = replace(options.scrape_options, formats=formats)
        return options


class Crawler:
    """BFS web crawler with concurrency control and SSRF URL enforcement."""

    def __init__(self) -> None:
        settings = get_settings()
        self.timeout = settings.timeout
        self.user_agent = settings.user_agent
        self._jobs: dict[str, CrawlJob] = {}

    async def crawl(
        self,
        url: str,
        options: CrawlOptions | None = None,
        wait: bool = True,
    ) -> CrawlJob:
        """Start a crawl job after validating the seed URL."""
        validate_url(url)

        if options is None:
            options = CrawlOptions()

        normalized = normalize_url(url)
        validate_url(normalized)

        job = CrawlJob(
            id=str(uuid.uuid4()),
            url=normalized,
            options=options,
        )
        self._jobs[job.id] = job

        if wait:
            await self._run_crawl(job)
        else:
            asyncio.create_task(self._run_crawl(job))

        return job

    def get_job(self, job_id: str) -> CrawlJob | None:
        """Get a crawl job by ID."""
        return self._jobs.get(job_id)

    def list_jobs(self) -> list[CrawlJob]:
        """List all crawl jobs."""
        return list(self._jobs.values())

    async def _run_crawl(self, job: CrawlJob) -> None:
        """Execute the BFS crawl."""
        job.status = CrawlStatus.ACTIVE
        job.started_at = time.time()

        CrawlJob._ensure_raw_html_formats(job.options)

        try:
            scraper = Scraper(max_concurrency=job.options.max_concurrency)
            base_domain = urlparse(job.url).netloc

            queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
            await queue.put((job.url, 0))
            job.queued.add(job.url)

            semaphore = asyncio.Semaphore(job.options.max_concurrency)

            async def process_url(target_url: str, depth: int) -> None:
                async with semaphore:
                    if target_url in job.visited:
                        return
                    if len(job.visited) >= job.options.limit:
                        return
                    if depth > job.options.max_depth:
                        return
                    if not is_safe_url(target_url):
                        return
                    if not should_include(
                        target_url, job.options.include_paths, job.options.exclude_paths
                    ):
                        return

                    job.visited.add(target_url)

                    result = await scraper.scrape(target_url, job.options.scrape_options)
                    job.results.append(result)
                    job.total_pages = len(job.visited)

                    if result.success and result.raw_html and depth < job.options.max_depth:
                        links = self._extract_internal_links(
                            result.raw_html, target_url, base_domain
                        )
                        for link in links:
                            normalized = normalize_url(link)
                            if (
                                normalized not in job.visited
                                and normalized not in job.queued
                                and is_safe_url(normalized)
                                and should_include(
                                    normalized,
                                    job.options.include_paths,
                                    job.options.exclude_paths,
                                )
                            ):
                                job.queued.add(normalized)
                                await queue.put((normalized, depth + 1))

                    if job.options.delay > 0:
                        await asyncio.sleep(job.options.delay / 1000)

            active_tasks: set[asyncio.Task[None]] = set()

            while True:
                if len(job.visited) >= job.options.limit:
                    break

                try:
                    next_url, depth = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    if not active_tasks:
                        break
                    _, active_tasks = await asyncio.wait(
                        active_tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    continue

                task = asyncio.create_task(process_url(next_url, depth))
                active_tasks.add(task)
                task.add_done_callback(active_tasks.discard)

                while len(active_tasks) >= job.options.max_concurrency:
                    _, active_tasks = await asyncio.wait(
                        active_tasks, return_when=asyncio.FIRST_COMPLETED
                    )

            if active_tasks:
                await asyncio.wait(active_tasks)

            await scraper.close()
            job.status = CrawlStatus.COMPLETED
            job.completed_at = time.time()

        except Exception as exc:
            job.status = CrawlStatus.FAILED
            job.error = str(exc)
            job.completed_at = time.time()

    def _extract_internal_links(
        self, html: str, base_url: str, base_domain: str
    ) -> list[str]:
        """Extract SSRF-safe internal links from HTML."""
        soup = BeautifulSoup(html, "lxml")
        links: set[str] = set()

        for a_tag in soup.find_all("a", href=True):
            raw_href = a_tag.get("href")
            if not isinstance(raw_href, str):
                continue
            href = raw_href.strip()
            if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                continue

            resolved = urljoin(base_url, href)
            if is_safe_url(resolved) and is_same_domain(resolved, f"https://{base_domain}"):
                links.add(resolved)

        return list(links)
