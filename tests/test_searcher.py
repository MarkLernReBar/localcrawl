"""Offline tests for the Searcher module, caching, and failover."""

from __future__ import annotations

import pytest

import localcrawl.core.searcher as searcher_mod
from localcrawl.core.searcher import Searcher, SearchResult


class TestSearchResult:
    def test_to_dict(self) -> None:
        result = SearchResult(
            title="Python Asyncio",
            url="https://docs.python.org/3/library/asyncio.html",
            snippet="Asyncio reference documentation",
        )
        data = result.to_dict()
        assert data["title"] == "Python Asyncio"
        assert data["url"] == "https://docs.python.org/3/library/asyncio.html"
        assert data["snippet"] == "Asyncio reference documentation"


class TestSearcherOffline:
    @pytest.mark.asyncio
    async def test_search_primary_and_cache_hit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = searcher_mod._get_cache()
        await cache.clear()

        calls = 0

        async def fake_ddg(self, query: str, limit: int, **_kwargs) -> list[SearchResult]:
            nonlocal calls
            calls += 1
            return [
                SearchResult(
                    title="Python Asyncio Guide",
                    url="https://docs.python.org/3/library/asyncio.html",
                    snippet="Write concurrent python asyncio code.",
                    metadata={"source": "duckduckgo"},
                )
            ][:limit]

        monkeypatch.setattr(Searcher, "_search_duckduckgo", fake_ddg)

        searcher = Searcher(backend="duckduckgo")
        first = await searcher.search("python asyncio", limit=3)
        second = await searcher.search("python asyncio", limit=3)

        assert len(first) == 1
        assert first[0].title == "Python Asyncio Guide"
        assert second == first
        assert calls == 1

    @pytest.mark.asyncio
    async def test_search_fails_over_on_irrelevant_primary(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        cache = searcher_mod._get_cache()
        await cache.clear()

        async def bad_primary(self, query: str, limit: int, **_kwargs) -> list[SearchResult]:
            return [
                SearchResult(
                    title="Unrelated Weather Forecast",
                    url="https://weather.example.com",
                    snippet="Sunny skies all week.",
                )
            ]

        async def good_bing(self, query: str, limit: int, **_kwargs) -> list[SearchResult]:
            return [
                SearchResult(
                    title="FastAPI Lifespan Events",
                    url="https://fastapi.tiangolo.com/advanced/events/",
                    snippet="Configure FastAPI lifespan startup and shutdown handlers.",
                )
            ][:limit]

        monkeypatch.setattr(Searcher, "_search_duckduckgo", bad_primary)
        monkeypatch.setattr(Searcher, "_search_bing", good_bing)

        searcher = Searcher(backend="duckduckgo")
        results = await searcher.search("fastapi lifespan", limit=2)

        assert len(results) == 1
        assert results[0].url == "https://fastapi.tiangolo.com/advanced/events/"
