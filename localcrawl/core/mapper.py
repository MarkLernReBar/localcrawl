"""URL discovery module using sitemaps and link extraction with SSRF guards."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from ..config import ScrapeOptions, get_settings
from ..utils.url_utils import is_same_subdomain, normalize_url
from .url_safety import (
    SSRFBlockedError,
    is_safe_url,
    ssrf_httpx_request_hook,
    validate_url,
)


@dataclass
class MapResult:
    """Result of a map operation."""

    base_url: str
    urls: list[str]
    count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "urls": self.urls,
            "count": self.count,
        }


class Mapper:
    """Discover URLs on a website via sitemaps and link extraction."""

    def __init__(self) -> None:
        settings = get_settings()
        self.timeout = settings.timeout
        self.user_agent = settings.user_agent

    async def map(
        self,
        url: str,
        search: str | None = None,
        limit: int = 100,
        sitemap: str = "include",
        include_subdomains: bool = False,
    ) -> MapResult:
        """Discover URLs on a website after enforcing SSRF validation."""
        validate_url(url)
        normalized_base = normalize_url(url)
        validate_url(normalized_base)
        all_urls: set[str] = set()

        if sitemap != "skip":
            sitemap_urls = await self._discover_sitemaps(normalized_base)
            all_urls.update(sitemap_urls)

        if sitemap != "only" or len(all_urls) == 0:
            page_urls = await self._extract_links_from_page(normalized_base)
            all_urls.update(page_urls)

            common_paths = ["/sitemap", "/sitemap.xml", "/sitemap_index.xml"]
            for path in common_paths:
                sitemap_url = urljoin(normalized_base, path)
                sm_urls = await self._parse_sitemap(sitemap_url)
                all_urls.update(sm_urls)

        filtered = [
            u
            for u in all_urls
            if is_safe_url(u) and is_same_subdomain(u, normalized_base, include_subdomains)
        ]

        if search:
            search_lower = search.lower()
            filtered = [u for u in filtered if search_lower in u.lower()]

        filtered = sorted(set(filtered))[:limit]

        return MapResult(
            base_url=normalized_base,
            urls=filtered,
            count=len(filtered),
        )

    async def _discover_sitemaps(self, base_url: str) -> set[str]:
        """Discover sitemaps via robots.txt and common locations."""
        urls: set[str] = set()

        robots_url = urljoin(base_url, "/robots.txt")
        robots_urls = await self._parse_robots_sitemaps(robots_url)
        urls.update(robots_urls)

        common_sitemaps = [
            "/sitemap.xml",
            "/sitemap_index.xml",
            "/sitemap-index.xml",
            "/sitemap1.xml",
        ]
        for path in common_sitemaps:
            sm_url = urljoin(base_url, path)
            sm_urls = await self._parse_sitemap(sm_url)
            urls.update(sm_urls)

        return urls

    async def _parse_robots_sitemaps(self, robots_url: str) -> set[str]:
        """Parse robots.txt for Sitemap: directives, blocking unsafe URLs."""
        urls: set[str] = set()
        if not is_safe_url(robots_url):
            return urls
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
                event_hooks={"request": [ssrf_httpx_request_hook]},
            ) as client:
                resp = await client.get(
                    robots_url, headers={"User-Agent": self.user_agent}
                )
                if resp.status_code == 200:
                    for line in resp.text.split("\n"):
                        stripped = line.strip()
                        if stripped.lower().startswith("sitemap:"):
                            sitemap_url = stripped.split(":", 1)[1].strip()
                            if is_safe_url(sitemap_url):
                                sm_urls = await self._parse_sitemap(sitemap_url)
                                urls.update(sm_urls)
        except (SSRFBlockedError, Exception):
            pass
        return urls

    async def _parse_sitemap(self, sitemap_url: str) -> set[str]:
        """Parse a sitemap XML file, following only SSRF-safe child sitemaps."""
        urls: set[str] = set()
        if not is_safe_url(sitemap_url):
            return urls
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=True,
                event_hooks={"request": [ssrf_httpx_request_hook]},
            ) as client:
                resp = await client.get(
                    sitemap_url, headers={"User-Agent": self.user_agent}
                )
                if resp.status_code != 200:
                    return urls

                soup = BeautifulSoup(resp.content, "xml")

                sitemap_indices = soup.find_all("sitemap")
                if sitemap_indices:
                    tasks = []
                    for sm in sitemap_indices[:50]:
                        loc = sm.find("loc")
                        if loc and loc.text:
                            child_url = loc.text.strip()
                            if is_safe_url(child_url):
                                tasks.append(self._parse_sitemap(child_url))
                    child_results = await asyncio.gather(*tasks, return_exceptions=True)
                    for result in child_results:
                        if isinstance(result, set):
                            urls.update(result)
                else:
                    for url_tag in soup.find_all("url"):
                        loc = url_tag.find("loc")
                        if loc and loc.text:
                            candidate = loc.text.strip()
                            if is_safe_url(candidate):
                                urls.add(candidate)
        except (SSRFBlockedError, Exception):
            pass
        return urls

    async def _extract_links_from_page(self, url: str) -> set[str]:
        """Scrape a validated page and extract SSRF-safe links."""
        urls: set[str] = set()
        if not is_safe_url(url):
            return urls
        try:
            from .scraper import Scraper

            scraper = Scraper()
            options = ScrapeOptions(formats=["rawHtml", "links"])
            result = await scraper.scrape(url, options)
            await scraper.close()

            if not result.success or not result.raw_html:
                return urls

            if result.links:
                for link in result.links:
                    normalized = normalize_url(link)
                    if is_safe_url(normalized):
                        urls.add(normalized)
            else:
                soup = BeautifulSoup(result.raw_html, "lxml")
                for a_tag in soup.find_all("a", href=True):
                    raw_href = a_tag.get("href")
                    if not isinstance(raw_href, str):
                        continue
                    href = raw_href.strip()
                    if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
                        continue

                    resolved = urljoin(url, href)
                    normalized = normalize_url(resolved)
                    if is_safe_url(normalized):
                        urls.add(normalized)
        except (SSRFBlockedError, Exception):
            pass
        return urls
