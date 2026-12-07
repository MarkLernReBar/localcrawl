"""Offline tests for the Mapper module and sitemap SSRF filtering."""

from __future__ import annotations

import httpx
import pytest

from localcrawl.core.mapper import Mapper
from localcrawl.core.url_safety import SSRFBlockedError

ROBOTS_TXT = """
User-agent: *
Sitemap: https://example.com/sitemap.xml
Sitemap: http://169.254.169.254/latest/meta-data/
"""

SITEMAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://example.com/docs/intro</loc></url>
  <url><loc>https://example.com/docs/auth</loc></url>
  <url><loc>https://example.com/blog/release</loc></url>
  <url><loc>http://127.0.0.1/admin</loc></url>
</urlset>
"""


class TestMapperOffline:
    @pytest.mark.asyncio
    async def test_map_discovers_sitemap_urls_and_filters_unsafe(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requested: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requested.append(str(request.url))
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text=ROBOTS_TXT)
            if request.url.path == "/sitemap.xml":
                return httpx.Response(200, text=SITEMAP_XML)
            return httpx.Response(404, text="not found")

        real_async_client = httpx.AsyncClient

        def fake_async_client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_async_client(*args, **kwargs)

        monkeypatch.setattr(httpx, "AsyncClient", fake_async_client)

        mapper = Mapper()
        result = await mapper.map(
            "https://example.com",
            search="docs",
            limit=10,
            sitemap="only",
        )

        assert result.base_url == "https://example.com/"
        assert result.urls == [
            "https://example.com/docs/auth",
            "https://example.com/docs/intro",
        ]
        assert result.count == 2
        assert all("169.254.169.254" not in u for u in requested)
        assert all("127.0.0.1" not in u for u in result.urls)

    @pytest.mark.asyncio
    async def test_map_blocks_private_base_urls(self) -> None:
        mapper = Mapper()
        with pytest.raises(SSRFBlockedError):
            await mapper.map("http://127.0.0.1:8000/")
        with pytest.raises(SSRFBlockedError):
            await mapper.map("http://metadata.google.internal/")
