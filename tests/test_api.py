"""Offline tests for the Firecrawl-compatible FastAPI server and SSRF guards."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import localcrawl.api.server as api_server
from localcrawl.config import CrawlOptions, ScrapeOptions, reload_settings
from localcrawl.core.batch import BatchJob
from localcrawl.core.crawler import CrawlJob, CrawlStatus
from localcrawl.core.mapper import MapResult
from localcrawl.core.scraper import ScrapeResult
from localcrawl.core.searcher import SearchResult


class _StubScraper:
    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> ScrapeResult:
        return ScrapeResult(
            url=url,
            success=True,
            markdown="# Example Domain\n\nOffline scraped body.",
            links=["https://example.com/docs"],
            title="Example Domain",
            status_code=200,
        )

    async def close(self) -> None:
        return None


class _StubRouter:
    async def search(self, query: str, limit: int = 10, **_kwargs) -> list[SearchResult]:
        return [
            SearchResult(
                title=f"Result for {query}",
                url="https://example.com/search-hit",
                snippet="Offline search fixture snippet.",
                score=2.5,
                metadata={"source": "duckduckgo"},
            )
        ][:limit]

    def health_status(self) -> dict[str, dict[str, object]]:
        return {
            "duckduckgo": {
                "healthy": True,
                "consecutive_failures": 0,
                "consecutive_successes": 3,
                "cooldown_remaining": 0,
                "avg_latency": 0.4,
                "total_requests": 3,
                "budget_per_min": 20.0,
                "tokens_remaining": 17.0,
            }
        }


class _StubMapper:
    async def map(self, url: str, **_kwargs) -> MapResult:
        return MapResult(
            base_url=url.rstrip("/") + "/",
            urls=["https://example.com/", "https://example.com/docs"],
            count=2,
        )


class _StubCrawler:
    def __init__(self) -> None:
        self._jobs: dict[str, CrawlJob] = {}

    async def crawl(
        self, url: str, options: CrawlOptions | None = None, wait: bool = True
    ) -> CrawlJob:
        job = CrawlJob(
            id="crawl-job-1",
            url=url,
            options=options or CrawlOptions(),
            status=CrawlStatus.COMPLETED,
            results=[
                ScrapeResult(url=url, success=True, markdown="# Crawled", status_code=200)
            ],
            total_pages=1,
            started_at=1.0,
            completed_at=1.1,
        )
        self._jobs[job.id] = job
        return job

    def get_job(self, job_id: str) -> CrawlJob | None:
        return self._jobs.get(job_id)


class _StubBatch:
    def __init__(self) -> None:
        self._jobs: dict[str, BatchJob] = {}

    async def batch_scrape(
        self, urls: list[str], options: ScrapeOptions | None = None, wait: bool = True
    ) -> BatchJob:
        job = BatchJob(
            id="batch-job-1",
            urls=urls,
            options=options or ScrapeOptions(),
            status="completed",
            results=[
                ScrapeResult(url=u, success=True, markdown=f"# Page {u}", status_code=200)
                for u in urls
            ],
            completed=len(urls),
            total=len(urls),
            started_at=1.0,
            completed_at=1.2,
        )
        self._jobs[job.id] = job
        return job

    def get_job(self, job_id: str) -> BatchJob | None:
        return self._jobs.get(job_id)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.delenv("LOCALCRAWL_API_KEY", raising=False)
    reload_settings()
    stub_crawler = _StubCrawler()
    stub_batch = _StubBatch()
    monkeypatch.setattr(api_server, "_get_scraper", lambda: _StubScraper())
    monkeypatch.setattr(api_server, "_get_search_router", lambda: _StubRouter())
    monkeypatch.setattr(api_server, "_get_mapper", lambda: _StubMapper())
    monkeypatch.setattr(api_server, "_get_crawler", lambda: stub_crawler)
    monkeypatch.setattr(api_server, "_get_batch", lambda: stub_batch)
    return TestClient(api_server.app)


class TestAPI:
    def test_root_and_health(self, client: TestClient) -> None:
        root_resp = client.get("/")
        assert root_resp.status_code == 200
        root_data = root_resp.json()
        assert root_data["name"] == "LocalCrawl API"
        assert "/v1/scrape" in root_data["endpoints"]

        health_resp = client.get("/health")
        assert health_resp.status_code == 200
        assert health_resp.json() == {"status": "ok"}

    def test_api_key_authentication(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("LOCALCRAWL_API_KEY", "test-secret-token")
        reload_settings()
        try:
            missing = client.post("/v1/scrape", json={"url": "https://example.com"})
            assert missing.status_code == 401

            wrong = client.post(
                "/v1/scrape",
                json={"url": "https://example.com"},
                headers={"Authorization": "Bearer wrong-token"},
            )
            assert wrong.status_code == 401

            valid = client.post(
                "/v1/scrape",
                json={"url": "https://example.com"},
                headers={"Authorization": "Bearer test-secret-token"},
            )
            assert valid.status_code == 200
            assert valid.json()["success"] is True
        finally:
            monkeypatch.delenv("LOCALCRAWL_API_KEY", raising=False)
            reload_settings()

    def test_scrape_endpoint_payload_schema(self, client: TestClient) -> None:
        resp = client.post(
            "/v1/scrape",
            json={"url": "https://example.com", "formats": ["markdown", "links"]},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["success"] is True
        assert payload["data"]["url"] == "https://example.com"
        assert "# Example Domain" in payload["data"]["markdown"]
        assert payload["data"]["links"] == ["https://example.com/docs"]

    def test_search_and_search_health_endpoints(self, client: TestClient) -> None:
        resp = client.post("/v1/search", json={"query": "python asyncio", "limit": 3})
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["success"] is True
        assert payload["count"] == 1
        assert payload["data"]["web"][0]["url"] == "https://example.com/search-hit"

        health_resp = client.get("/v1/search/health")
        assert health_resp.status_code == 200
        assert health_resp.json()["data"]["duckduckgo"]["healthy"] is True

    def test_map_endpoint_payload(self, client: TestClient) -> None:
        resp = client.post("/v1/map", json={"url": "https://example.com", "limit": 5})
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["success"] is True
        assert payload["data"]["count"] == 2
        assert "https://example.com/docs" in payload["data"]["urls"]

    def test_crawl_and_status_endpoints(self, client: TestClient) -> None:
        start_resp = client.post(
            "/v1/crawl",
            json={"url": "https://example.com", "limit": 5, "max_depth": 2},
        )
        assert start_resp.status_code == 200
        job_id = start_resp.json()["id"]

        status_resp = client.get(f"/v1/crawl/{job_id}")
        assert status_resp.status_code == 200
        assert status_resp.json()["data"]["status"] == "completed"

        missing = client.get("/v1/crawl/nonexistent")
        assert missing.status_code == 404

    def test_batch_scrape_and_status_endpoints(self, client: TestClient) -> None:
        resp = client.post(
            "/v1/batch/scrape",
            json={
                "urls": ["https://example.com/a", "https://example.com/b"],
                "formats": ["markdown"],
            },
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["success"] is True
        assert payload["total"] == 2

        status_resp = client.get(f"/v1/batch/scrape/{payload['id']}")
        assert status_resp.status_code == 200
        assert status_resp.json()["data"]["completed"] == 2

    @pytest.mark.parametrize(
        ("path", "body"),
        [
            ("/v1/scrape", {"url": "http://169.254.169.254/latest/meta-data/"}),
            ("/v1/scrape", {"url": "http://127.0.0.1:8000/health"}),
            ("/v1/scrape", {"url": "file:///etc/passwd"}),
            ("/v1/map", {"url": "http://localhost:8080"}),
            ("/v1/crawl", {"url": "http://10.0.0.1/internal"}),
            (
                "/v1/batch/scrape",
                {"urls": ["https://example.com", "http://192.168.1.1/admin"]},
            ),
            (
                "/v1/extract",
                {
                    "prompt": "get secrets",
                    "urls": ["http://metadata.google.internal/computeMetadata/v1/"],
                    "schema": {"type": "object"},
                },
            ),
            ("/v1/browse", {"url": "http://[::1]:9222/json"}),
            ("/v1/download", {"url": "http://172.16.0.10/files"}),
        ],
    )
    def test_all_endpoints_reject_ssrf_targets_with_400(
        self, client: TestClient, path: str, body: dict[str, object]
    ) -> None:
        resp = client.post(path, json=body)
        assert resp.status_code == 400
        payload = resp.json()
        assert payload["success"] is False
        assert payload["blocked"] is True
        assert "Blocked URL" in payload["error"]
