"""Content extractors for emails, phone numbers, links, and images."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+?(\d{1,3}))?[-. (]*(\d{3})[-. )]*(\d{3})[-. ]*(\d{4})")


def extract_emails(text: str) -> list[str]:
    """Extract email addresses from text."""
    return list(dict.fromkeys(EMAIL_RE.findall(text)))


def extract_phones(text: str) -> list[str]:
    """Extract phone numbers from text."""
    matches = PHONE_RE.findall(text)
    phones = []
    for match in matches:
        full = "".join(match)
        if len(full) >= 10:
            phones.append(full)
    return list(dict.fromkeys(phones))


def extract_links(html: str, base_url: str = "") -> list[str]:
    """Extract all unique links from HTML, resolved against base_url."""
    soup = BeautifulSoup(html, "lxml")
    links: set[str] = set()

    for a_tag in soup.find_all("a", href=True):
        raw_href = a_tag.get("href")
        if not isinstance(raw_href, str):
            continue
        href = raw_href.strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue

        if base_url:
            href = urljoin(base_url, href)

        links.add(href)

    return sorted(links)


def extract_internal_links(html: str, base_url: str) -> list[str]:
    """Extract links that point to the same domain as base_url."""
    all_links = extract_links(html, base_url)
    base_domain = urlparse(base_url).netloc.lower()

    internal = []
    for link in all_links:
        link_domain = urlparse(link).netloc.lower()
        if link_domain == base_domain or link_domain == f"www.{base_domain}":
            internal.append(link)

    return internal


def extract_images(html: str, base_url: str = "") -> list[str]:
    """Extract all image URLs from HTML."""
    soup = BeautifulSoup(html, "lxml")
    images: set[str] = set()

    for img_tag in soup.find_all("img"):
        raw_src = img_tag.get("src") or img_tag.get("data-src")
        if isinstance(raw_src, str) and raw_src:
            src = urljoin(base_url, raw_src) if base_url else raw_src
            images.add(src)

    return sorted(images)


def extract_all_text(html: str) -> str:
    """Extract all visible text from HTML."""
    soup = BeautifulSoup(html, "lxml")

    for tag in soup.find_all(["script", "style", "noscript"]):
        tag.decompose()

    return soup.get_text(separator="\n", strip=True)
