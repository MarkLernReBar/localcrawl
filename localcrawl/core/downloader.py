"""Download module to save a mapped site section as local files with SSRF guards."""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..config import ScrapeOptions
from ..utils.url_utils import normalize_url, should_include
from .mapper import Mapper
from .scraper import Scraper
from .url_safety import is_safe_url, validate_url


def _safe_segment(segment: str) -> str:
    """Sanitize a URL path segment so it cannot traverse outside output_dir."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", segment)
    if cleaned in ("", ".", ".."):
        return "index"
    return cleaned


@dataclass
class DownloadResult:
    """Result of a download operation."""

    base_url: str
    files: list[dict[str, Any]] = field(default_factory=list)
    total_pages: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "files": self.files,
            "total_pages": self.total_pages,
            "errors": self.errors,
        }


class Downloader:
    """Download an entire site section as local files."""

    def __init__(self) -> None:
        self.mapper = Mapper()
        self.scraper = Scraper()

    async def download(
        self,
        url: str,
        output_dir: str = ".localcrawl/download",
        limit: int = 20,
        search: str | None = None,
        include_paths: list[str] | None = None,
        exclude_paths: list[str] | None = None,
        allow_subdomains: bool = False,
        scrape_options: ScrapeOptions | None = None,
    ) -> DownloadResult:
        """Download pages from a validated public site to local files."""
        validate_url(url)

        if scrape_options is None:
            scrape_options = ScrapeOptions(formats=["markdown"], only_main_content=True)

        result = DownloadResult(base_url=url)

        map_result = await self.mapper.map(
            url,
            search=search,
            limit=limit,
            include_subdomains=allow_subdomains,
        )

        urls = [u for u in map_result.urls if is_safe_url(u)]

        base_normalized = normalize_url(url)
        if is_safe_url(base_normalized) and base_normalized not in urls:
            urls.insert(0, base_normalized)

        if include_paths or exclude_paths:
            urls = [
                u
                for u in urls
                if should_include(u, include_paths or [], exclude_paths or [])
            ]

        urls = urls[:limit]

        out_path = Path(output_dir).resolve()
        out_path.mkdir(parents=True, exist_ok=True)

        for page_url in urls:
            try:
                validate_url(page_url)
                scrape_result = await self.scraper.scrape(page_url, scrape_options)

                if scrape_result.success:
                    parsed = urlparse(page_url)
                    domain = _safe_segment(parsed.netloc.replace("www.", ""))
                    path_parts = [
                        _safe_segment(p) for p in parsed.path.split("/") if p
                    ]

                    if len(path_parts) > 1:
                        subdir = (out_path / domain / Path(*path_parts[:-1])).resolve()
                    else:
                        subdir = (out_path / domain).resolve()

                    if out_path not in subdir.parents and subdir != out_path:
                        result.errors.append(
                            f"{page_url}: resolved output path escapes output_dir"
                        )
                        continue

                    subdir.mkdir(parents=True, exist_ok=True)
                    formats = scrape_options.formats or ["markdown"]
                    leaf = path_parts[-1] if path_parts else "index"

                    for fmt in formats:
                        if fmt == "markdown":
                            filepath = subdir / f"{leaf}.md"
                            content = scrape_result.markdown or ""
                        elif fmt == "html":
                            filepath = subdir / f"{leaf}.html"
                            content = scrape_result.html or ""
                        elif fmt == "links":
                            filepath = subdir / "links.txt"
                            content = "\n".join(scrape_result.links or [])
                        elif fmt == "screenshot":
                            if scrape_result.screenshot:
                                filepath = subdir / "screenshot.png"
                                filepath.write_bytes(
                                    base64.b64decode(scrape_result.screenshot)
                                )
                                result.files.append(
                                    {
                                        "url": page_url,
                                        "file": str(filepath),
                                        "format": "screenshot",
                                    }
                                )
                            continue
                        else:
                            continue

                        filepath.write_text(content, encoding="utf-8")
                        result.files.append(
                            {
                                "url": page_url,
                                "file": str(filepath),
                                "format": fmt,
                            }
                        )

                    result.total_pages += 1
                else:
                    result.errors.append(f"{page_url}: {scrape_result.error}")

            except Exception as exc:
                result.errors.append(f"{page_url}: {exc}")

        await self.scraper.close()
        return result
