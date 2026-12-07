"""Offline tests for the Typer CLI and MCP server tool schemas and handlers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

import localcrawl.core.mapper as mapper_mod
import localcrawl.core.scraper as scraper_mod
import localcrawl.mcp.server as mcp_server
from localcrawl import __version__
from localcrawl.cli import app as cli_app
from localcrawl.config import ScrapeOptions
from localcrawl.core.batch import BatchJob
from localcrawl.core.crawler import CrawlJob, CrawlStatus
from localcrawl.core.mapper import MapResult
from localcrawl.core.scraper import ScrapeResult
from localcrawl.core.searcher import SearchResult

runner = CliRunner()


class TestCLIOffline:
    def test_version_and_status_commands(self) -> None:
        ver = runner.invoke(cli_app, ["version"])
        assert ver.exit_code == 0
        assert __version__ in ver.stdout

        st = runner.invoke(cli_app, ["status"])
        assert st.exit_code == 0
        assert "LocalCrawl Status" in st.stdout
        assert "Search Backend" in st.stdout

    def test_cli_scrape_json_and_file_output(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        class _FakeScraper:
            async def scrape(
                self, url: str, options: ScrapeOptions | None = None
            ) -> ScrapeResult:
                return ScrapeResult(
                    url=url,
                    success=True,
                    markdown="# CLI Scraped\n\nBody text.",
                    title="CLI Scraped",
                    status_code=200,
                )

            async def close(self) -> None:
                return None

        monkeypatch.setattr(scraper_mod, "Scraper", _FakeScraper)

        out_file = tmp_path / "page.md"
        res = runner.invoke(
            cli_app,
            ["scrape", "https://example.com", "-o", str(out_file)],
        )
        assert res.exit_code == 0
        assert "# CLI Scraped" in out_file.read_text(encoding="utf-8")

    def test_cli_scrape_rejects_ssrf_target_with_exit_code_1(self) -> None:
        res = runner.invoke(
            cli_app,
            ["scrape", "http://169.254.169.254/latest/meta-data/"],
        )
        assert res.exit_code == 1
        assert "Blocked" in res.stdout

    def test_cli_map_json_output(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class _FakeMapper:
            async def map(self, url: str, **_kwargs) -> MapResult:
                return MapResult(
                    base_url="https://example.com/",
                    urls=["https://example.com/", "https://example.com/docs"],
                    count=2,
                )

        monkeypatch.setattr(mapper_mod, "Mapper", _FakeMapper)
        res = runner.invoke(cli_app, ["map", "https://example.com", "--json"])
        assert res.exit_code == 0
        assert "https://example.com/docs" in res.stdout


class TestMCPServerOffline:
    def test_tool_schemas_are_complete_and_valid(self) -> None:
        server = mcp_server.create_server()
        assert server is not None

        names = {tool.name for tool in mcp_server.TOOLS}
        assert names == {
            "scrape",
            "search",
            "map",
            "crawl",
            "batch_scrape",
            "browse",
            "extract",
            "download",
            "search_health",
        }
        for tool in mcp_server.TOOLS:
            dumped = tool.model_dump(by_alias=True)
            assert dumped["description"]
            schema = dumped["inputSchema"]
            assert schema["type"] == "object"
            assert "properties" in schema

    @pytest.mark.asyncio
    async def test_mcp_handlers_return_json_payloads(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class _StubScraper:
            async def scrape(
                self, url: str, options: ScrapeOptions | None = None
            ) -> ScrapeResult:
                return ScrapeResult(
                    url=url, success=True, markdown="# MCP Page", status_code=200
                )

        class _StubMapper:
            async def map(self, url: str, **_kwargs) -> MapResult:
                return MapResult(base_url=url, urls=[f"{url}/docs"], count=1)

        class _StubRouter:
            async def search(self, query: str, **_kwargs) -> list[SearchResult]:
                return [
                    SearchResult(
                        title=query, url="https://example.com/r", snippet="hit"
                    )
                ]

            def health_status(self) -> dict[str, dict[str, object]]:
                return {"duckduckgo": {"healthy": True}}

        class _StubBatch:
            async def batch_scrape(
                self, urls: list[str], options: ScrapeOptions | None = None, wait: bool = True
            ) -> BatchJob:
                return BatchJob(
                    id="b1",
                    urls=urls,
                    options=options or ScrapeOptions(),
                    status="completed",
                    results=[ScrapeResult(url=u, success=True, markdown="# ok") for u in urls],
                    completed=len(urls),
                    total=len(urls),
                )

        class _StubCrawler:
            async def crawl(self, url: str, options, wait: bool = True) -> CrawlJob:
                return CrawlJob(
                    id="c1",
                    url=url,
                    options=options,
                    status=CrawlStatus.COMPLETED,
                    results=[ScrapeResult(url=url, success=True, markdown="# root")],
                    total_pages=1,
                )

        monkeypatch.setattr(mcp_server, "_get_scraper", lambda: _StubScraper())
        monkeypatch.setattr(mcp_server, "_get_mapper", lambda: _StubMapper())
        monkeypatch.setattr(mcp_server, "_get_search_router", lambda: _StubRouter())
        monkeypatch.setattr(mcp_server, "_get_batch", lambda: _StubBatch())
        monkeypatch.setattr(mcp_server, "_get_crawler", lambda: _StubCrawler())

        scrape_out = await mcp_server._handle_tool_call(
            "scrape", {"url": "https://example.com", "formats": ["markdown"]}
        )
        assert json.loads(scrape_out[0].text)["markdown"] == "# MCP Page"

        map_out = await mcp_server._handle_tool_call("map", {"url": "https://example.com"})
        assert json.loads(map_out[0].text)["count"] == 1

        search_out = await mcp_server._handle_tool_call("search", {"query": "python"})
        assert json.loads(search_out[0].text)["count"] == 1

        health_out = await mcp_server._handle_tool_call("search_health", {})
        assert json.loads(health_out[0].text)["duckduckgo"]["healthy"] is True

        batch_out = await mcp_server._handle_tool_call(
            "batch_scrape", {"urls": ["https://example.com/1", "https://example.com/2"]}
        )
        assert json.loads(batch_out[0].text)["completed"] == 2

        crawl_out = await mcp_server._handle_tool_call("crawl", {"url": "https://example.com"})
        assert json.loads(crawl_out[0].text)["status"] == "completed"

        unknown_out = await mcp_server._handle_tool_call("does_not_exist", {})
        assert json.loads(unknown_out[0].text)["success"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("tool_name", "args"),
        [
            ("scrape", {"url": "http://169.254.169.254/latest/meta-data/"}),
            ("map", {"url": "http://localhost:8000"}),
            ("crawl", {"url": "http://127.0.0.1/"}),
            ("batch_scrape", {"urls": ["https://example.com", "http://10.0.0.1/"]}),
            ("browse", {"url": "http://[::1]/", "prompt": "read page"}),
            ("extract", {"prompt": "keys", "urls": ["http://metadata.google.internal/"]}),
            ("download", {"url": "file:///etc/passwd"}),
        ],
    )
    async def test_mcp_tools_block_ssrf_targets(
        self, tool_name: str, args: dict[str, object]
    ) -> None:
        response = await mcp_server._handle_tool_call(tool_name, args)
        payload = json.loads(response[0].text)
        assert payload["success"] is False
        assert payload["blocked"] is True
        assert "Blocked URL" in payload["error"]


class TestSDKOffline:
    @pytest.mark.asyncio
    async def test_sdk_exports_and_async_scrape_sends_bearer_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx

        from localcrawl.sdk import AsyncLocalCrawl, LocalCrawl

        captured: dict[str, object] = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["auth"] = request.headers.get("Authorization")
            return httpx.Response(
                200,
                json={"success": True, "data": {"url": "https://example.com", "markdown": "# Hi"}},
            )

        real_async_client = httpx.AsyncClient
        monkeypatch.setattr(
            httpx,
            "AsyncClient",
            lambda *a, **kw: real_async_client(
                *a, transport=httpx.MockTransport(handler), **kw
            ),
        )

        assert LocalCrawl is not None
        sdk = AsyncLocalCrawl(base_url="http://localhost:8000", api_key="sdk-token")
        resp = await sdk.scrape("https://example.com", formats=["markdown"])
        assert resp["success"] is True
        assert captured["url"] == "http://localhost:8000/v1/scrape"
        assert captured["auth"] == "Bearer sdk-token"
