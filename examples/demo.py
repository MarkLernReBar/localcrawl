#!/usr/bin/env python3
"""Offline LocalCrawl demonstration with zero external network calls.

Demonstrates:
1. HTML scrape-to-Markdown conversion with link and metadata extraction.
2. Sitemap URL mapping with automatic SSRF filtering of private entries.
3. Mechanical SSRF refusal on cloud metadata endpoint 169.254.169.254.
4. Firecrawl-compatible JSON API response formatting via FastAPI TestClient.
"""

from __future__ import annotations

import asyncio
import json

import httpx
from fastapi.testclient import TestClient

import localcrawl.api.server as api_server
from localcrawl.config import ScrapeOptions
from localcrawl.core.mapper import Mapper
from localcrawl.core.scraper import Scraper
from localcrawl.core.url_safety import (
    SSRFBlockedError,
    ssrf_httpx_request_hook,
    validate_url,
)

DEMO_HTML = """<!doctype html>
<html lang="en">
<head>
  <title>Acme Runtime Documentation</title>
  <meta name="description" content="Self-hosted documentation fixture for LocalCrawl.">
</head>
<body>
  <nav class="nav-bar"><a href="/login">Sign in</a></nav>
  <main>
    <article>
      <h1>Runtime Overview</h1>
      <p>LocalCrawl converts HTML documents into clean markdown for AI agents,
      strips navigation chrome when only_main_content is enabled, and blocks
      private network targets before opening any socket.</p>
      <h2>Links</h2>
      <ul>
        <li><a href="/docs/quickstart">Quickstart guide</a></li>
        <li><a href="/docs/security">SSRF policy</a></li>
      </ul>
    </article>
  </main>
  <footer class="footer">Footer links</footer>
</body>
</html>
"""

DEMO_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>https://docs.example.com/docs/quickstart</loc></url>
  <url><loc>https://docs.example.com/docs/security</loc></url>
  <url><loc>http://169.254.169.254/latest/meta-data/</loc></url>
</urlset>
"""


async def _run_demo() -> None:
    # 1. Offline HTML scrape-to-Markdown
    def scrape_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=DEMO_HTML)

    scraper = Scraper()
    scraper._client = httpx.AsyncClient(
        transport=httpx.MockTransport(scrape_handler),
        follow_redirects=True,
        event_hooks={"request": [ssrf_httpx_request_hook]},
    )

    scrape_result = await scraper.scrape(
        "https://docs.example.com/overview",
        ScrapeOptions(
            formats=["markdown", "links", "metadata"],
            only_main_content=True,
            impersonate=False,
        ),
    )
    print("1. Offline scrape-to-Markdown:")
    print(f"   title: {scrape_result.title}")
    print(f"   links: {scrape_result.links}")
    print(f"   markdown preview: {(scrape_result.markdown or '').splitlines()[0]}")

    # 2. Offline sitemap mapping with SSRF filtering
    def map_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, text=DEMO_SITEMAP)
        return httpx.Response(404, text="not found")

    real_async_client = httpx.AsyncClient
    httpx.AsyncClient = lambda *a, **kw: real_async_client(  # type: ignore[misc,assignment]
        *a, transport=httpx.MockTransport(map_handler), **kw
    )
    try:
        mapper = Mapper()
        map_result = await mapper.map(
            "https://docs.example.com",
            search="docs",
            sitemap="only",
        )
    finally:
        httpx.AsyncClient = real_async_client  # type: ignore[misc]

    print("\n2. Offline sitemap mapping (unsafe entries dropped):")
    print(f"   discovered ({map_result.count}): {map_result.urls}")

    # 3. Mechanical SSRF refusal on AWS/GCP IMDS metadata IP
    print("\n3. SSRF guard refusal on cloud metadata endpoint:")
    metadata_url = "http://169.254.169.254/latest/meta-data/iam/security-credentials/"
    try:
        validate_url(metadata_url)
    except SSRFBlockedError as exc:
        print(f"   guard raised SSRFBlockedError: {exc}")

    # 4. Firecrawl-compatible API payload formatting + HTTP 400 on SSRF
    api_server._scraper = scraper
    client = TestClient(api_server.app)

    ok_resp = client.post(
        "/v1/scrape",
        json={
            "url": "https://docs.example.com/overview",
            "formats": ["markdown", "links"],
            "only_main_content": True,
            "impersonate": False,
        },
    )
    blocked_resp = client.post("/v1/scrape", json={"url": metadata_url})

    api_payload = ok_resp.json()
    summary = {
        "status_code": ok_resp.status_code,
        "success": api_payload["success"],
        "url": api_payload["data"]["url"],
        "title": api_payload["data"]["title"],
        "links_count": len(api_payload["data"]["links"]),
        "ssrf_status_code": blocked_resp.status_code,
        "ssrf_payload": blocked_resp.json(),
    }
    print("\n4. Firecrawl-compatible /v1/scrape API payloads:")
    print(json.dumps(summary, indent=2))

    await scraper.close()


if __name__ == "__main__":
    asyncio.run(_run_demo())
