"""Batch module — parallel processing of multiple URLs."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from ..config import ScrapeOptions, get_settings
from .scraper import Scraper, ScrapeResult


@dataclass
class BatchJob:
    """A batch scrape job."""

    id: str
    urls: list[str]
    options: ScrapeOptions
    status: str = "pending"
    results: list[ScrapeResult] = field(default_factory=list)
    completed: int = 0
    total: int = 0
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
            "status": self.status,
            "completed": self.completed,
            "total": self.total,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "results": [r.to_dict() for r in self.results],
        }

    def status_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "completed": self.completed,
            "total": self.total,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
        }


class BatchProcessor:
    """Process multiple URLs in parallel batches."""

    def __init__(self, max_concurrency: int | None = None) -> None:
        settings = get_settings()
        self.max_concurrency = max_concurrency or settings.max_concurrency
        self.scraper = Scraper(max_concurrency=self.max_concurrency)
        self._jobs: dict[str, BatchJob] = {}

    async def batch_scrape(
        self,
        urls: list[str],
        options: ScrapeOptions | None = None,
        wait: bool = True,
    ) -> BatchJob:
        """Scrape multiple URLs in parallel.

        Args:
            urls: List of URLs to scrape
            options: Scrape options
            wait: If True, wait for completion

        Returns:
            BatchJob with results
        """
        if options is None:
            options = ScrapeOptions()

        job = BatchJob(
            id=str(uuid.uuid4()),
            urls=urls,
            options=options,
            total=len(urls),
        )
        self._jobs[job.id] = job

        if wait:
            await self._run_batch(job)
        else:
            asyncio.create_task(self._run_batch(job))

        return job

    async def _run_batch(self, job: BatchJob) -> None:
        """Execute the batch scrape."""
        job.status = "active"
        job.started_at = time.time()

        try:
            results = await self.scraper.scrape_batch(job.urls, job.options)
            job.results = results
            job.completed = sum(1 for r in results if r.success)
            job.status = "completed"
            job.completed_at = time.time()
        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.completed_at = time.time()

    def get_job(self, job_id: str) -> BatchJob | None:
        return self._jobs.get(job_id)

    def list_jobs(self) -> list[BatchJob]:
        return list(self._jobs.values())

    async def close(self) -> None:
        await self.scraper.close()
