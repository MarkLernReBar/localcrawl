"""HTML to Markdown conversion utilities."""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup
from markdownify import markdownify as md_convert


def _attr_str(value: Any) -> str | None:
    """Normalize a BeautifulSoup attribute value to a plain string."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return " ".join(str(v) for v in value)
    return None


def html_to_markdown(
    html: str,
    only_main_content: bool = False,
    include_tags: list[str] | None = None,
    exclude_tags: list[str] | None = None,
) -> str:
    """Convert HTML to clean, LLM-optimized markdown."""
    soup = BeautifulSoup(html, "lxml")

    for tag in soup.find_all(["script", "style", "noscript", "iframe", "svg"]):
        tag.decompose()

    if only_main_content:
        soup = _extract_main_content(soup)

    if exclude_tags:
        for tag_name in exclude_tags:
            for tag in soup.find_all(tag_name):
                tag.decompose()

    if include_tags:
        for tag in soup.find_all(True):
            if tag.name not in include_tags:
                tag.unwrap()

    markdown = md_convert(
        str(soup),
        heading_style="ATX",
        bullets="-",
        code_language="",
        strip=["img"],
    )

    return _clean_markdown(markdown)


def _extract_main_content(soup: BeautifulSoup) -> BeautifulSoup:
    """Extract the main content area, removing navigation, footer, and sidebar."""
    selectors: list[tuple[str, dict[str, Any]]] = [
        ("main", {}),
        ("article", {}),
        ("div", {"id": re.compile(r"main|content|article", re.I)}),
        ("div", {"class": re.compile(r"main|content|article|post", re.I)}),
        ("div", {"role": "main"}),
    ]

    for tag_name, attrs in selectors:
        element = soup.find(tag_name, attrs=attrs)
        if element and len(element.get_text(strip=True)) > 200:
            new_soup = BeautifulSoup("<html><body></body></html>", "lxml")
            if new_soup.body is not None:
                new_soup.body.append(element)
            return new_soup

    for tag in soup.find_all(
        ["nav", "footer", "header", "aside", "form"],
        attrs={"class": re.compile(r"sidebar|menu|nav|footer|header|cookie|banner", re.I)},
    ):
        tag.decompose()

    noise_pattern = re.compile(
        r"sidebar|menu|nav-bar|footer|cookie|banner|popup|modal|social|share|comment",
        re.I,
    )
    for tag in soup.find_all(class_=noise_pattern):
        tag.decompose()
    for tag in soup.find_all(id=noise_pattern):
        tag.decompose()

    return soup


def _clean_markdown(markdown: str) -> str:
    """Clean up excessive whitespace and formatting artifacts."""
    markdown = re.sub(r"\n{3,}", "\n\n", markdown)
    markdown = "\n".join(line.rstrip() for line in markdown.split("\n"))
    return markdown.strip()


def extract_title(html: str) -> str | None:
    """Extract the page title from HTML."""
    soup = BeautifulSoup(html, "lxml")
    if soup.title:
        return soup.title.string.strip() if soup.title.string else None

    h1 = soup.find("h1")
    if h1:
        return h1.get_text(strip=True)

    og_title = soup.find("meta", property="og:title")
    if og_title:
        return _attr_str(og_title.get("content"))

    return None


def extract_metadata(html: str, url: str = "") -> dict[str, str | None]:
    """Extract page metadata from HTML."""
    soup = BeautifulSoup(html, "lxml")
    meta: dict[str, str | None] = {
        "title": None,
        "description": None,
        "keywords": None,
        "author": None,
        "og:title": None,
        "og:description": None,
        "og:image": None,
        "og:url": None,
        "og:type": None,
        "twitter:card": None,
        "twitter:title": None,
        "twitter:description": None,
        "twitter:image": None,
        "language": None,
        "url": url,
    }

    if soup.title and soup.title.string:
        meta["title"] = soup.title.string.strip()

    for meta_tag in soup.find_all("meta"):
        name = (_attr_str(meta_tag.get("name")) or "").lower()
        prop = (_attr_str(meta_tag.get("property")) or "").lower()
        content = _attr_str(meta_tag.get("content"))

        if content:
            if name == "description":
                meta["description"] = content
            elif name == "keywords":
                meta["keywords"] = content
            elif name == "author":
                meta["author"] = content
            elif name == "language" or prop == "og:locale":
                meta["language"] = content
            elif prop:
                meta[prop] = content
            elif name.startswith("twitter:"):
                meta[name] = content

    if not meta["language"] and soup.html:
        lang = _attr_str(soup.html.get("lang"))
        if lang:
            meta["language"] = lang

    return meta
