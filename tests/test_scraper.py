"""Offline tests for the Scraper module and SSRF redirect protection."""

from __future__ import annotations

import httpx
import pytest

from localcrawl.config import ScrapeOptions
from localcrawl.core.scraper import Scraper, ScrapeResult
from localcrawl.core.url_safety import SSRFBlockedError, ssrf_httpx_request_hook

SAMPLE_HTML = """
<html lang="en">
<head>
  <title>LocalCrawl Docs</title>
  <meta name="description" content="Self-hosted Firecrawl-compatible API">
</head>
<body>
  <nav class="nav-bar"><a href="/nav">Menu</a></nav>
  <main>
    <article>
      <h1>Getting Started</h1>
      <p>LocalCrawl converts HTML pages into clean markdown for AI agents and pipelines.
      It supports static scraping, site mapping, crawling, and parallel batch extraction
      with strict SSRF URL validation enabled by default across all outbound fetches.</p>
      <p>Contact docs@example.com or call 555-234-5678.</p>
      <a href="/guide">Read the guide</a>
      <a href="https://example.org/spec">Spec</a>
    </article>
  </main>
  <footer class="footer">Copyright</footer>
</body>
</html>
"""


class TestScrapeResult:
    def test_to_dict_excludes_none(self) -> None:
        result = ScrapeResult(url="https://example.com", markdown="content")
        data = result.to_dict()
        assert data["url"] == "https://example.com"
        assert data["markdown"] == "content"
        assert "html" not in data

    def test_get_format(self) -> None:
        result = ScrapeResult(url="https://example.com", markdown="md", links=["a"])
        assert result.get_format("markdown") == "md"
        assert result.get_format("links") == ["a"]
        assert result.get_format("html") is None


class TestScraperOffline:
    @pytest.mark.asyncio
    async def test_scrape_static_page_all_formats(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=SAMPLE_HTML)

        scraper = Scraper()
        scraper._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
            event_hooks={"request": [ssrf_httpx_request_hook]},
        )

        result = await scraper.scrape(
            "https://example.com/docs",
            ScrapeOptions(
                formats=["markdown", "links", "metadata", "emails", "phones", "text"],
                only_main_content=True,
                impersonate=False,
            ),
        )
        await scraper.close()

        assert result.success is True
        assert result.status_code == 200
        assert result.title == "LocalCrawl Docs"
        assert "# Getting Started" in (result.markdown or "")
        assert "Copyright" not in (result.markdown or "")
        assert "https://example.com/guide" in result.links
        assert "docs@example.com" in result.emails
        assert "5552345678" in result.phones
        assert result.metadata["description"] == "Self-hosted Firecrawl-compatible API"
        assert "Getting Started" in (result.text or "")

    @pytest.mark.asyncio
    async def test_scrape_blocks_direct_ssrf_without_network(self) -> None:
        scraper = Scraper()
        with pytest.raises(SSRFBlockedError):
            await scraper.scrape("http://169.254.169.254/latest/meta-data/")
        with pytest.raises(SSRFBlockedError):
            await scraper.scrape("http://127.0.0.1:8000/health")
        await scraper.close()

    @pytest.mark.asyncio
    async def test_scrape_blocks_redirect_to_metadata_endpoint(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if str(request.url) == "https://example.com/redirect":
                return httpx.Response(
                    302,
                    headers={"Location": "http://169.254.169.254/latest/meta-data/"},
                )
            pytest.fail(f"Unsafe redirect target should never be requested: {request.url}")

        scraper = Scraper()
        scraper._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
            event_hooks={"request": [ssrf_httpx_request_hook]},
        )

        with pytest.raises(SSRFBlockedError) as exc_info:
            await scraper.scrape(
                "https://example.com/redirect",
                ScrapeOptions(impersonate=False),
            )
        await scraper.close()
        assert "169.254.169.254" in exc_info.value.url

    @pytest.mark.asyncio
    async def test_scrape_batch_isolates_failures_and_ssrf_blocks(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/ok":
                return httpx.Response(200, text=SAMPLE_HTML)
            return httpx.Response(500, text="server error")

        scraper = Scraper(max_concurrency=2)
        scraper._client = httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            follow_redirects=True,
            event_hooks={"request": [ssrf_httpx_request_hook]},
        )

        results = await scraper.scrape_batch(
            [
                "https://example.com/ok",
                "http://169.254.169.254/latest/meta-data/",
            ],
            ScrapeOptions(formats=["markdown"], impersonate=False),
        )
        await scraper.close()

        assert len(results) == 2
        assert results[0].success is True
        assert "# Getting Started" in (results[0].markdown or "")
        assert results[1].success is False
        assert "Blocked URL" in (results[1].error or "")

    def test_looks_like_challenge_detection(self) -> None:
        assert Scraper._looks_like_challenge("") is True
        assert Scraper._looks_like_challenge("<html>Just a moment... cf-turnstile</html>") is True
        assert Scraper._looks_like_challenge(SAMPLE_HTML) is False

    @pytest.mark.asyncio
    async def test_curl_cffi_blocks_redirect_to_loopback(self) -> None:
        class _FakeResp:
            status_code = 302
            headers = {"Location": "http://127.0.0.1:8080/internal"}
            text = ""

            def raise_for_status(self) -> None:
                return None

        class _FakeCurlSession:
            def __init__(self) -> None:
                self.seen_urls: list[str] = []

            async def get(self, url: str, **_kwargs):
                self.seen_urls.append(url)
                return _FakeResp()

            async def close(self) -> None:
                return None

        scraper = Scraper()
        fake_session = _FakeCurlSession()
        scraper._curl_session = fake_session

        with pytest.raises(SSRFBlockedError) as exc_info:
            await scraper._fetch_curl_cffi(
                "https://example.com/start",
                ScrapeOptions(),
                "chrome",
            )

        assert fake_session.seen_urls == ["https://example.com/start"]
        assert "127.0.0.1" in exc_info.value.url
