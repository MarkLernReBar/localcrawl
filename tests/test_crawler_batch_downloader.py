"""Offline tests for Crawler, BatchProcessor, and Downloader with SSRF guards."""

from __future__ import annotations

from pathlib import Path

import pytest

import localcrawl.core.crawler as crawler_mod
from localcrawl.config import CrawlOptions, ScrapeOptions
from localcrawl.core.batch import BatchProcessor
from localcrawl.core.crawler import Crawler, CrawlStatus
from localcrawl.core.downloader import Downloader
from localcrawl.core.mapper import MapResult
from localcrawl.core.scraper import ScrapeResult
from localcrawl.core.url_safety import SSRFBlockedError


class _FakeCrawlScraper:
    def __init__(self, max_concurrency: int | None = None) -> None:
        self.max_concurrency = max_concurrency
        self.pages = {
            "https://example.com/": (
                "<html><body><h1>Home</h1>"
                '<a href="/docs/start">Start</a>'
                '<a href="/blog/news">News</a>'
                '<a href="http://169.254.169.254/latest/meta-data/">IMDS</a>'
                "</body></html>"
            ),
            "https://example.com/docs/start": (
                "<html><body><h1>Start</h1>"
                '<a href="/docs/api">API</a>'
                "</body></html>"
            ),
            "https://example.com/docs/api": "<html><body><h1>API</h1></body></html>",
            "https://example.com/blog/news": "<html><body><h1>News</h1></body></html>",
        }

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> ScrapeResult:
        html = self.pages.get(url, "<html><body>Missing</body></html>")
        return ScrapeResult(
            url=url,
            success=True,
            markdown=f"Markdown for {url}",
            raw_html=html,
            status_code=200,
        )

    async def close(self) -> None:
        return None


class TestCrawlerOffline:
    @pytest.mark.asyncio
    async def test_crawl_bfs_respects_path_filters_and_skips_unsafe_links(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(crawler_mod, "Scraper", _FakeCrawlScraper)

        crawler = Crawler()
        job = await crawler.crawl(
            "https://example.com/",
            CrawlOptions(
                limit=10,
                max_depth=2,
                exclude_paths=["/blog"],
                max_concurrency=2,
            ),
            wait=True,
        )

        assert job.status == CrawlStatus.COMPLETED
        crawled_urls = {r.url for r in job.results}
        assert "https://example.com/" in crawled_urls
        assert "https://example.com/docs/start" in crawled_urls
        assert "https://example.com/docs/api" in crawled_urls
        assert "https://example.com/blog/news" not in crawled_urls
        assert all("169.254.169.254" not in u for u in crawled_urls)
        assert crawler.get_job(job.id) is job

    @pytest.mark.asyncio
    async def test_crawl_blocks_private_seed_url(self) -> None:
        crawler = Crawler()
        with pytest.raises(SSRFBlockedError):
            await crawler.crawl("http://10.0.0.1/internal", wait=True)


class TestBatchProcessorOffline:
    @pytest.mark.asyncio
    async def test_batch_scrape_concurrency_and_error_isolation(self) -> None:
        processor = BatchProcessor(max_concurrency=3)

        async def fake_scrape_batch(
            urls: list[str], options: ScrapeOptions | None = None
        ) -> list[ScrapeResult]:
            out: list[ScrapeResult] = []
            for u in urls:
                if "bad" in u:
                    out.append(ScrapeResult(url=u, success=False, error="HTTP 502"))
                else:
                    out.append(
                        ScrapeResult(url=u, success=True, markdown=f"# {u}", status_code=200)
                    )
            return out

        processor.scraper.scrape_batch = fake_scrape_batch  # type: ignore[method-assign]
        job = await processor.batch_scrape(
            ["https://example.com/a", "https://example.com/bad", "https://example.com/b"],
            wait=True,
        )
        await processor.close()

        assert job.status == "completed"
        assert job.total == 3
        assert job.completed == 2
        assert len(job.results) == 3
        assert job.to_dict()["completed"] == 2
        assert processor.get_job(job.id) is job


class TestDownloaderOffline:
    @pytest.mark.asyncio
    async def test_download_writes_files_and_prevents_traversal(
        self, tmp_path: Path
    ) -> None:
        downloader = Downloader()

        async def fake_map(url: str, **_kwargs) -> MapResult:
            return MapResult(
                base_url="https://example.com/",
                urls=[
                    "https://example.com/docs/intro",
                    "https://example.com/../../etc/passwd",
                ],
                count=2,
            )

        async def fake_scrape(
            url: str, options: ScrapeOptions | None = None
        ) -> ScrapeResult:
            return ScrapeResult(
                url=url,
                success=True,
                markdown=f"# Content for {url}",
                links=["https://example.com/docs/intro"],
            )

        downloader.mapper.map = fake_map  # type: ignore[method-assign]
        downloader.scraper.scrape = fake_scrape  # type: ignore[method-assign]

        result = await downloader.download(
            "https://example.com/docs/intro",
            output_dir=str(tmp_path),
            limit=5,
            scrape_options=ScrapeOptions(formats=["markdown", "links"]),
        )

        assert result.total_pages >= 1
        assert result.errors == []
        for entry in result.files:
            written = Path(entry["file"]).resolve()
            assert tmp_path.resolve() in written.parents
            assert written.exists()

    @pytest.mark.asyncio
    async def test_download_blocks_private_url(self, tmp_path: Path) -> None:
        downloader = Downloader()
        with pytest.raises(SSRFBlockedError):
            await downloader.download(
                "http://169.254.169.254/latest/meta-data/",
                output_dir=str(tmp_path),
            )
