"""LocalCrawl configuration and settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from env / .env file."""

    model_config = SettingsConfigDict(
        env_prefix="LOCALCRAWL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Server
    host: str = "0.0.0.0"
    port: int = 8000

    # Scraping
    max_concurrency: int = 10
    timeout: int = 30
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/125.0.0.0 Safari/537.36"
    )
    # curl-cffi browser impersonation target (e.g. "chrome", "safari", "firefox")
    # Set to None to disable impersonation and use plain httpx
    impersonate: str | None = "chrome"

    # Proxy for scraping (e.g. Cloudflare Worker URL to bypass IP blocking)
    # When set, blocked requests (403/429) are retried through this proxy
    proxy_url: str | None = None

    # Proxy for search (e.g. Cloudflare Worker URL for DuckDuckGo)
    # When set, all search requests route through this proxy
    search_proxy_url: str | None = None

    # Search
    search_backend: str = "duckduckgo"
    search_api_key: str | None = None

    # Search rate limiting (prevents DDG rate limit / CAPTCHA)
    search_max_concurrent: int = 3
    search_min_delay: float = 2.0  # seconds between searches

    # Search result caching
    search_cache_ttl: int = 3600  # seconds (1 hour default)

    # Proxy rotation for DDG (comma-separated list of proxy URLs)
    # When set, searches round-robin through these proxies
    search_proxy_urls: str | None = None

    # Fallback search engines (free HTML scraping, no API key needed)
    # Comma-separated list of engines to try when primary fails
    # Options: bing, yahoo, searxng
    search_fallbacks: str = "bing,yahoo"

    # Per-backend search budgets (requests/minute) for headroom routing.
    # The router spends a token per upstream attempt and sends each query
    # to the healthy backend with the most remaining budget, spreading load
    # BEFORE any backend trips a rate limit. Conservative by design.
    search_budget_duckduckgo: float = 20.0
    search_budget_bing: float = 12.0
    search_budget_yahoo: float = 12.0
    # DDG HTML fetched through the CF Worker proxy egresses from
    # Cloudflare's IP pool — an upstream quota pool independent of the
    # direct DDGS-library lane, with the same result quality.
    search_budget_duckduckgo_proxy: float = 15.0

    # LLM (for agent module)
    llm_provider: str = "openai"
    llm_api_key: str | None = None
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str | None = None

    # API auth
    api_key: str | None = None

    # Browser
    browser_headless: bool = True
    browser_timeout: int = 30

    # Output
    output_dir: str = ".localcrawl"


_settings: Settings | None = None


def get_settings() -> Settings:
    """Get cached settings instance."""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reload_settings() -> Settings:
    """Force reload settings from environment."""
    global _settings
    _settings = Settings()
    return _settings


@dataclass
class ScrapeOptions:
    """Options for a scrape operation."""

    formats: list[str] = field(default_factory=lambda: ["markdown"])
    only_main_content: bool = False
    wait_for: int = 0
    include_tags: list[str] = field(default_factory=list)
    exclude_tags: list[str] = field(default_factory=list)
    timeout: int = 30
    headers: dict[str, str] = field(default_factory=dict)
    screenshot: bool = False
    full_page_screenshot: bool = False
    country: str | None = None
    languages: list[str] = field(default_factory=list)
    max_age: int | None = None
    query: str | None = None
    # curl-cffi impersonation target (overrides global setting).
    # e.g. "chrome", "safari", "firefox", "chrome_android", "safari_ios"
    # Set to False to disable impersonation for this request.
    impersonate: str | bool | None = None


@dataclass
class CrawlOptions:
    """Options for a crawl operation."""

    limit: int = 50
    max_depth: int = 3
    include_paths: list[str] = field(default_factory=list)
    exclude_paths: list[str] = field(default_factory=list)
    delay: int = 0
    max_concurrency: int = 10
    scrape_options: ScrapeOptions = field(default_factory=ScrapeOptions)


def ensure_output_dir(path: str | None = None) -> Path:
    """Ensure the output directory exists and return its path."""
    settings = get_settings()
    out = Path(path) if path else Path(settings.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    return out
