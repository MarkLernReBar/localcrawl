"""URL utilities for normalization, filtering, and matching."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse


def normalize_url(url: str, base: str | None = None) -> str:
    """Normalize a URL by removing fragments and normalizing trailing slashes."""
    if base:
        url = urljoin(base, url)

    parsed = urlparse(url)

    # Remove fragment
    parsed = parsed._replace(fragment="")

    # Normalize path - remove duplicate slashes, ensure leading slash
    path = re.sub(r"/{2,}", "/", parsed.path)
    if not path:
        path = "/"
    parsed = parsed._replace(path=path)

    # Sort query params for consistent comparison
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=True)
        sorted_params = sorted(params.items())
        query = urlencode(sorted_params, doseq=True)
        parsed = parsed._replace(query=query)

    return urlunparse(parsed)


def is_same_domain(url: str, base: str) -> bool:
    """Check if url is on the same domain as base."""
    url_host = urlparse(url).netloc.lower()
    base_host = urlparse(base).netloc.lower()
    return url_host == base_host or url_host.endswith(f".{base_host}")


def is_same_subdomain(url: str, base: str, include_subdomains: bool = False) -> bool:
    """Check if url is on the same domain or a subdomain of base."""
    if not include_subdomains:
        return is_same_domain(url, base)

    url_host = urlparse(url).netloc.lower()
    base_host = urlparse(base).netloc.lower()
    return url_host == base_host or url_host.endswith(f".{base_host}")


def matches_path(url: str, patterns: list[str]) -> bool:
    """Check if URL path matches any of the given patterns (substring match)."""
    if not patterns:
        return False
    path = urlparse(url).path
    return any(p in path for p in patterns)


def should_include(url: str, include_paths: list[str], exclude_paths: list[str]) -> bool:
    """Determine if a URL should be included based on path filters."""
    if exclude_paths and matches_path(url, exclude_paths):
        return False
    if include_paths and not matches_path(url, include_paths):
        return False
    return True


def is_valid_url(url: str) -> bool:
    """Check if a URL is valid and has an http(s) scheme."""
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


def get_domain(url: str) -> str:
    """Extract the domain (netloc) from a URL."""
    return urlparse(url).netloc.lower()


def get_path(url: str) -> str:
    """Extract the path from a URL."""
    return urlparse(url).path


def url_to_filename(url: str, ext: str = "md") -> str:
    """Convert a URL to a safe filename."""
    parsed = urlparse(url)
    domain = parsed.netloc.replace("www.", "")
    path = parsed.path.strip("/").replace("/", "-")
    if not path:
        path = "index"
    # Remove or replace unsafe characters
    safe = re.sub(r"[^\w\-.]", "-", f"{domain}-{path}")
    return f"{safe}.{ext}"


def resolve_url(url: str, base: str) -> str:
    """Resolve a relative URL against a base URL."""
    return urljoin(base, url)
