"""Web search module with smart multi-backend routing.

Includes a SearchRouter that distributes queries across free backends
(Bing, Yahoo, DuckDuckGo) with health tracking, cooldown management,
and round-robin load balancing to avoid rate limiting under parallel load.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import random
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from ..config import ScrapeOptions, get_settings


def _href_str(value: Any) -> str:
    """Normalize a BeautifulSoup href attribute value to a string."""
    if isinstance(value, str):
        return value
    if isinstance(value, list) and value:
        return str(value[0])
    return ""


@dataclass
class SearchResult:
    """A single search result."""

    title: str
    url: str
    snippet: str = ""
    content: str | None = None  # Scraped markdown content
    score: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
            "content": self.content,
            "score": self.score,
            "metadata": self.metadata,
        }


# Words that are too generic to count toward search relevance.
_QUERY_STOPWORDS = {
    "the",
    "a",
    "an",
    "and",
    "or",
    "for",
    "to",
    "of",
    "in",
    "on",
    "with",
    "vs",
    "via",
    "from",
    "into",
    "about",
    "how",
    "what",
    "when",
    "where",
    "who",
    "why",
    "best",
    "top",
    "new",
    "latest",
    "using",
    "use",
    "team",
    "company",
    "official",
    "site",
    "http",
    "https",
    "www",
    "com",
}


def unwrap_bing_redirect(url: str) -> str:
    """Unwrap Bing ``/ck/a`` redirect links to the real destination URL."""
    if not url or "bing.com/ck/a" not in url:
        return url
    try:
        qs = parse_qs(urlparse(url).query)
    except Exception:
        qs = {}
    raw = ""
    for key in ("u", "r", "url"):
        vals = qs.get(key) or []
        if vals:
            raw = vals[0]
            break
    if not raw:
        m = re.search(r"[?&]u=(a1)?([A-Za-z0-9_\-]+)", url)
        if m:
            raw = ("a1" if m.group(1) else "") + m.group(2)
    if not raw:
        return url
    if raw.startswith("a1"):
        raw = raw[2:]
    if raw.startswith("http"):
        return unquote(raw)
    pad = "=" * (-len(raw) % 4)
    for candidate in (raw, raw.replace("-", "+").replace("_", "/")):
        try:
            decoded = base64.b64decode(candidate + pad).decode("utf-8", "ignore")
        except Exception:
            continue
        if decoded.startswith("http"):
            return decoded
        # Some payloads are utf-8 bytes of a URL with junk prefix
        idx = decoded.find("http")
        if idx >= 0 and "://" in decoded[idx : idx + 12]:
            return decoded[idx:].split("\x00", 1)[0]
    return url


def normalize_serp_display_url(url: str) -> str:
    """Convert Bing/Yahoo breadcrumb display URLs (… › path) into real URLs."""
    if not url:
        return url
    if " › " in url or "»" in url:
        cleaned = url.replace(" › ", "/").replace("»", "/").replace(" ", "")
        # Collapse accidental double slashes in path (keep scheme)
        if "://" in cleaned:
            scheme, rest = cleaned.split("://", 1)
            while "//" in rest:
                rest = rest.replace("//", "/")
            cleaned = f"{scheme}://{rest}"
        return cleaned
    return url


def extract_query_signals(query: str) -> tuple[list[str], list[str]]:
    """Return (quoted_phrases, significant_tokens) for relevance checks."""
    phrases = [p.strip() for p in re.findall(r'"([^"]+)"', query or "") if p.strip()]
    remainder = re.sub(r'"[^"]+"', " ", query or "")
    tokens = [
        t.lower()
        for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{1,}", remainder)
        if t.lower() not in _QUERY_STOPWORDS and len(t) > 2
    ]
    # Also add phrase words as tokens for partial credit
    for phrase in phrases:
        for t in re.findall(r"[a-zA-Z0-9][a-zA-Z0-9.+-]{1,}", phrase):
            tl = t.lower()
            if tl not in _QUERY_STOPWORDS and len(tl) > 2 and tl not in tokens:
                tokens.append(tl)
    return phrases, tokens


def _whole_token_in(token: str, blob: str) -> bool:
    """Match token on word boundaries so 'sentinel' ≠ 'keenesentinel.com'."""
    return re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", blob) is not None


def score_result_relevance(result: SearchResult, phrases: list[str], tokens: list[str]) -> float:
    title = (result.title or "").lower()
    snippet = (result.snippet or "").lower()
    url = (result.url or "").lower()
    blob = f"{title} {snippet} {url}"
    score = 0.0
    for phrase in phrases:
        pl = phrase.lower()
        if pl in blob:
            score += 3.0
            continue
        words = [w for w in re.findall(r"[a-zA-Z0-9]+", pl) if len(w) > 2]
        if words:
            score += 1.5 * (sum(1 for w in words if _whole_token_in(w, blob)) / len(words))
    for token in tokens:
        if _whole_token_in(token, title):
            score += 1.25  # title hits weigh more
        elif _whole_token_in(token, snippet):
            score += 1.0
        elif _whole_token_in(token, url):
            score += 0.35  # weak: domain substring matches are noisy
    return score


def filter_relevant_results(query: str, results: list[SearchResult]) -> list[SearchResult]:
    """Drop individual off-topic hits; keep only results that match the query."""
    if not results:
        return []
    phrases, tokens = extract_query_signals(query)
    if not phrases and not tokens:
        return list(results)

    # Per-result floor: single-token queries need the token; multi-term need more.
    if phrases:
        floor = 1.5
    elif len(tokens) <= 1:
        floor = 1.0
    else:
        floor = 1.5

    kept: list[SearchResult] = []
    for result in results:
        score = score_result_relevance(result, phrases, tokens)
        if score >= floor:
            result.score = score
            kept.append(result)
    return kept


def results_are_relevant(query: str, results: list[SearchResult]) -> bool:
    """Reject bot-degraded SERPs that only match the first query token.

    Datacenter Bing often ignores quoted phrases / later terms and returns
    dictionary / city pages for the first word. Those must not win routing.
    """
    kept = filter_relevant_results(query, results)
    if not kept:
        return False
    phrases, tokens = extract_query_signals(query)
    scores = [score_result_relevance(r, phrases, tokens) for r in kept]
    best = max(scores)
    mean = sum(scores) / len(scores)

    if phrases:
        phrase_hit = any(score_result_relevance(r, phrases, []) >= 1.0 for r in kept)
        if not phrase_hit:
            return False

    if not phrases and len(tokens) <= 1:
        return best >= 1.0

    return best >= 2.0 or mean >= 1.25


class _SearchRateLimiter:
    """Global rate limiter for search requests.

    Limits concurrent searches and enforces a minimum delay between
    requests to the same backend, preventing rate limit / CAPTCHA triggers.
    """

    def __init__(self, max_concurrent: int, min_delay: float):
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._min_delay = min_delay
        self._last_request_time: float = 0
        self._lock = asyncio.Lock()

    async def acquire(self):
        await self._semaphore.acquire()
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request_time
            if elapsed < self._min_delay:
                await asyncio.sleep(self._min_delay - elapsed)
            self._last_request_time = time.monotonic()

    def release(self):
        self._semaphore.release()


class _SearchCache:
    """TTL-based cache for search results.

    Caches results by query hash to avoid redundant API calls when
    multiple agents issue overlapping queries.
    """

    def __init__(self, ttl: int):
        self._ttl = ttl
        self._cache: dict[str, tuple[float, list[SearchResult]]] = {}
        self._lock = asyncio.Lock()

    def _key(self, query: str, limit: int, backend: str) -> str:
        raw = f"{backend}:{query}:{limit}"
        return hashlib.sha256(raw.encode()).hexdigest()

    async def get(self, query: str, limit: int, backend: str) -> list[SearchResult] | None:
        key = self._key(query, limit, backend)
        async with self._lock:
            entry = self._cache.get(key)
            if entry:
                ts, results = entry
                if time.time() - ts < self._ttl:
                    return results
                else:
                    del self._cache[key]
            return None

    async def set(self, query: str, limit: int, backend: str, results: list[SearchResult]):
        key = self._key(query, limit, backend)
        async with self._lock:
            self._cache[key] = (time.time(), results)

    async def clear(self):
        async with self._lock:
            self._cache.clear()


# Module-level singletons (initialized lazily)
_rate_limiter: _SearchRateLimiter | None = None
_cache: _SearchCache | None = None
_proxy_index: int = 0


def _get_rate_limiter() -> _SearchRateLimiter:
    global _rate_limiter
    if _rate_limiter is None:
        settings = get_settings()
        _rate_limiter = _SearchRateLimiter(
            max_concurrent=settings.search_max_concurrent,
            min_delay=settings.search_min_delay,
        )
    return _rate_limiter


def _get_cache() -> _SearchCache:
    global _cache
    if _cache is None:
        settings = get_settings()
        _cache = _SearchCache(ttl=settings.search_cache_ttl)
    return _cache


def _get_proxy_urls() -> list[str]:
    """Get list of proxy URLs for rotation."""
    settings = get_settings()
    urls: list[str] = []
    if settings.search_proxy_urls:
        urls.extend([u.strip() for u in settings.search_proxy_urls.split(",") if u.strip()])
    if settings.search_proxy_url:
        if settings.search_proxy_url not in urls:
            urls.append(settings.search_proxy_url)
    return urls


def _next_proxy_url() -> str | None:
    """Round-robin select the next proxy URL."""
    global _proxy_index
    urls = _get_proxy_urls()
    if not urls:
        return None
    url = urls[_proxy_index % len(urls)]
    _proxy_index += 1
    return url


# ---------------------------------------------------------------------------
# Smart Search Router — distributes queries across backends with health tracking
# ---------------------------------------------------------------------------

# Backends that can be used for round-robin distribution (all free, no API keys).
# Prefer DuckDuckGo first: from AWS IPs, Bing HTML often returns bot-degraded
# first-token SERPs that look "successful" but are useless.
# duckduckgo_proxy = DDG HTML via the CF Worker (independent egress IP pool,
# hence an independent upstream quota) — only routed when a proxy is configured.
_ROBIN_BACKENDS = ["duckduckgo", "duckduckgo_proxy", "bing", "yahoo"]

# How long to cool down a backend after a failure (seconds)
_COOLDOWN_DURATION = 30.0

# How many consecutive successes to reset the failure count
_SUCCESS_RESET_THRESHOLD = 3

# Per-backend search timeouts (DDG library is slower than Bing HTML)
_BACKEND_TIMEOUTS = {
    "duckduckgo": 20.0,
    "duckduckgo_proxy": 15.0,
    "bing": 8.0,
    "yahoo": 10.0,
}


@dataclass
class _BackendHealth:
    """Track health of a search backend for smart routing."""
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    cooldown_until: float = 0.0  # monotonic timestamp
    last_used: float = 0.0
    avg_latency: float = 0.0
    total_requests: int = 0
    # Token bucket: per-minute upstream budget for headroom routing.
    budget_per_min: float = 12.0
    tokens: float = -1.0  # -1 → fill to capacity on first refill
    last_refill: float = 0.0

    @property
    def is_healthy(self) -> bool:
        """True if backend is not in cooldown."""
        return time.monotonic() >= self.cooldown_until

    def refill(self) -> None:
        """Continuously refill the bucket toward budget_per_min."""
        now = time.monotonic()
        if self.tokens < 0:
            self.tokens = self.budget_per_min
        elif self.last_refill:
            self.tokens = min(
                self.budget_per_min,
                self.tokens
                + (now - self.last_refill) * self.budget_per_min / 60.0,
            )
        self.last_refill = now

    def spend_token(self) -> None:
        """Spend one token — the upstream saw a request, success or not."""
        self.refill()
        self.tokens = max(0.0, self.tokens - 1.0)

    def mark_success(self, latency: float):
        self.consecutive_failures = 0
        self.consecutive_successes += 1
        self.total_requests += 1
        # Rolling average latency
        if self.avg_latency == 0:
            self.avg_latency = latency
        else:
            self.avg_latency = self.avg_latency * 0.7 + latency * 0.3
        # Reset after enough successes
        if self.consecutive_successes >= _SUCCESS_RESET_THRESHOLD:
            self.cooldown_until = 0.0

    def mark_failure(self):
        self.consecutive_failures += 1
        self.consecutive_successes = 0
        # Exponential cooldown: 30s, 60s, 120s...
        cooldown = _COOLDOWN_DURATION * (2 ** min(self.consecutive_failures - 1, 4))
        self.cooldown_until = time.monotonic() + cooldown


class SearchRouter:
    """Smart search router that distributes queries across multiple backends.

    Strategies:
    - Round-robin: distribute queries across healthy backends to spread load
    - Health tracking: backends that fail get an exponential cooldown
    - Latency-aware: prefer faster backends (Bing ~0.3s vs DDG ~20s)
    - Failover: if the chosen backend returns nothing, try the next healthy one
    - Parallel fan-out: for high-priority queries, race 2 backends and take the first

    All backends are free (no API keys required).
    """

    def __init__(self, backends: list[str] | None = None):
        settings = get_settings()
        backend_list = list(backends or _ROBIN_BACKENDS)
        if not _get_proxy_urls():
            backend_list = [b for b in backend_list if b != "duckduckgo_proxy"]
        self._backends = backend_list
        budgets = {
            "duckduckgo": settings.search_budget_duckduckgo,
            "duckduckgo_proxy": settings.search_budget_duckduckgo_proxy,
            "bing": settings.search_budget_bing,
            "yahoo": settings.search_budget_yahoo,
        }
        self._health: dict[str, _BackendHealth] = {
            b: _BackendHealth(budget_per_min=budgets.get(b, 12.0))
            for b in self._backends
        }
        self._robin_index = 0
        self._lock = asyncio.Lock()

    def _pick_round_robin(self) -> str | None:
        """Pick the next healthy backend via round-robin."""
        healthy = [b for b in self._backends if self._health[b].is_healthy]
        if not healthy:
            # All backends in cooldown — pick the one with the soonest cooldown
            soonest = min(self._backends, key=lambda b: self._health[b].cooldown_until)
            # Force it back if cooldown has nearly expired
            self._health[soonest].cooldown_until = 0.0
            return soonest

        # Round-robin among healthy backends, but prefer lower latency
        # Sort by avg_latency (0 = unknown, treat as moderate)
        healthy.sort(key=lambda b: self._health[b].avg_latency or 5.0)

        # Pick from top 2 fastest healthy backends round-robin
        top = healthy[:2] if len(healthy) > 1 else healthy
        chosen = top[self._robin_index % len(top)]
        self._robin_index += 1
        return chosen

    async def search(
        self,
        query: str,
        limit: int = 10,
        scrape: bool = False,
        scrape_formats: list[str] | None = None,
        sources: list[str] | None = None,
        categories: list[str] | None = None,
        tbs: str | None = None,
        country: str | None = None,
        location: str | None = None,
    ) -> list[SearchResult]:
        """Search using smart multi-backend routing."""
        # Check cache first
        cache = _get_cache()
        cached = await cache.get(query, limit, "router")
        if cached is not None:
            return cached

        # Build ordered list of healthy backends (fastest first)
        healthy = [b for b in self._backends if self._health[b].is_healthy]
        if not healthy:
            # All in cooldown — force the soonest
            healthy = [min(self._backends, key=lambda b: self._health[b].cooldown_until)]
            self._health[healthy[0]].cooldown_until = 0.0

        # Headroom routing: spread load across ALL healthy backends BEFORE
        # any of them trips a rate limit. Order by remaining per-minute
        # budget (jitter de-synchronizes concurrent requests); latency only
        # breaks ties. A backend with an empty bucket still serves as the
        # last-resort failover, after every backend that has budget left.
        for h in self._health.values():
            h.refill()
        healthy.sort(
            key=lambda b: (
                -(self._health[b].tokens + random.uniform(0.0, 0.75)),
                self._health[b].avg_latency
                if self._health[b].avg_latency
                else 5.0,
            )
        )

        results: list[SearchResult] = []

        for backend in healthy:
            self._health[backend].spend_token()
            searcher = Searcher(backend=backend)
            t0 = time.monotonic()
            timeout = _BACKEND_TIMEOUTS.get(backend, 10.0)
            try:
                res = await asyncio.wait_for(
                    searcher.search(
                        query=query, limit=limit, scrape=False,
                        scrape_formats=scrape_formats, sources=sources,
                        categories=categories, tbs=tbs, country=country,
                        location=location,
                    ),
                    timeout=timeout,
                )
                latency = time.monotonic() - t0
                # Reject bot-degraded SERPs (e.g. Bing first-token garbage).
                # Soft-skip without cooldown — empty/irrelevant is usually
                # rate-limit or AWS-IP Bing junk, not a dead backend.
                kept = filter_relevant_results(query, res or [])
                if not kept or not results_are_relevant(query, kept):
                    continue
                self._health[backend].mark_success(latency)
                results = kept
                break
            except TimeoutError:
                # Timeouts are transient; short soft cooldown only
                h = self._health[backend]
                h.cooldown_until = max(h.cooldown_until, time.monotonic() + 5.0)
            except Exception:
                self._health[backend].mark_failure()
            finally:
                self._health[backend].last_used = time.monotonic()

        # Cache only relevant results (never cache jellyfish / first-token junk)
        if results:
            await cache.set(query, limit, "router", results)

        # Scrape content if requested
        if scrape and results:
            from .scraper import Scraper

            scraper = Scraper()
            try:
                formats = scrape_formats or ["markdown"]
                options = ScrapeOptions(formats=formats, only_main_content=True)
                urls = [r.url for r in results]
                scraped = await scraper.scrape_batch(urls, options)
                for result, scrape_result in zip(results, scraped, strict=True):
                    if scrape_result.success:
                        result.content = scrape_result.markdown
                        if scrape_result.title and not result.title:
                            result.title = scrape_result.title
                        result.metadata["scraped"] = True
            finally:
                await scraper.close()

        return results

    def health_status(self) -> dict[str, dict[str, Any]]:
        """Return health status of all backends (for debugging/monitoring)."""
        now = time.monotonic()
        for h in self._health.values():
            h.refill()
        return {
            b: {
                "healthy": h.is_healthy,
                "consecutive_failures": h.consecutive_failures,
                "consecutive_successes": h.consecutive_successes,
                "cooldown_remaining": max(0, h.cooldown_until - now),
                "avg_latency": round(h.avg_latency, 2) if h.avg_latency else 0,
                "total_requests": h.total_requests,
                "budget_per_min": h.budget_per_min,
                "tokens_remaining": round(h.tokens, 1),
            }
            for b, h in self._health.items()
        }


class Searcher:
    """Web search with pluggable backends.

    Features:
    - Rate limiting (max concurrent + min delay between requests)
    - Result caching with TTL (avoids redundant queries)
    - Exponential backoff with jitter (handles rate limit responses)
    - Proxy rotation for DDG (distributes load across IPs)
    - Multi-backend failover: DDG -> Bing -> Yahoo (all free, no API keys)
    """

    def __init__(self, backend: str | None = None):
        settings = get_settings()
        self.backend = backend or settings.search_backend
        self.api_key = settings.search_api_key
        self.search_proxy_url = settings.search_proxy_url

    async def search(
        self,
        query: str,
        limit: int = 10,
        scrape: bool = False,
        scrape_formats: list[str] | None = None,
        sources: list[str] | None = None,
        categories: list[str] | None = None,
        tbs: str | None = None,
        country: str | None = None,
        location: str | None = None,
    ) -> list[SearchResult]:
        """Search the web.

        Args:
            query: Search query
            limit: Max number of results
            scrape: Also scrape full page content for each result
            scrape_formats: Formats when scraping (default: markdown)
            sources: Source types (web, images, news)
            categories: Filter by category (github, research, pdf)
            tbs: Time-based filter (qdr:h, qdr:d, qdr:w, qdr:m, qdr:y)
            country: Country code
            location: Location for results

        Returns:
            List of SearchResult objects
        """
        # Check cache first
        cache = _get_cache()
        cached = await cache.get(query, limit, self.backend)
        if cached is not None:
            return cached

        # Try primary backend with rate limiting
        results = await self._search_with_rate_limit(
            query, limit, sources=sources, categories=categories,
            tbs=tbs, country=country, location=location,
        )

        results = filter_relevant_results(query, results or [])

        # Multi-backend failover: empty OR bot-degraded / irrelevant SERP
        if not results or not results_are_relevant(query, results):
            results = await self._failover_search(
                query, limit, sources=sources, tbs=tbs, country=country,
            )
            results = filter_relevant_results(query, results or [])

        # Cache only relevant results
        if results and results_are_relevant(query, results):
            await cache.set(query, limit, self.backend, results)
        else:
            results = []

        # Scrape content if requested
        if scrape and results:
            from .scraper import Scraper

            scraper = Scraper()
            try:
                formats = scrape_formats or ["markdown"]
                options = ScrapeOptions(formats=formats, only_main_content=True)

                urls = [r.url for r in results]
                scraped = await scraper.scrape_batch(urls, options)

                for result, scrape_result in zip(results, scraped, strict=True):
                    if scrape_result.success:
                        result.content = scrape_result.markdown
                        if scrape_result.title and not result.title:
                            result.title = scrape_result.title
                        result.metadata["scraped"] = True
            finally:
                await scraper.close()

        return results

    async def _search_with_rate_limit(
        self,
        query: str,
        limit: int,
        sources: list[str] | None = None,
        categories: list[str] | None = None,
        tbs: str | None = None,
        country: str | None = None,
        location: str | None = None,
    ) -> list[SearchResult]:
        """Execute search with rate limiting and exponential backoff.

        Rate limiting only applies to DDG (which rate limits / CAPTCHAs).
        Bing and Yahoo HTML scraping don't need rate limiting.
        """
        # Only DDG needs rate limiting — Bing/Yahoo are fine without it
        needs_rate_limit = self.backend in ("duckduckgo",)
        limiter = _get_rate_limiter() if needs_rate_limit else None

        max_retries = 2
        base_delay = 1.5

        for attempt in range(max_retries):
            if limiter:
                await limiter.acquire()
            try:
                if self.backend == "duckduckgo":
                    results = await self._search_duckduckgo(
                        query, limit, sources=sources, tbs=tbs
                    )
                elif self.backend == "duckduckgo_proxy":
                    results = await self._search_duckduckgo_proxy_backend(
                        query, limit, sources=sources
                    )
                elif self.backend == "searxng":
                    results = await self._search_searxng(query, limit, categories=categories)
                elif self.backend == "google":
                    results = await self._search_google(query, limit, country=country, tbs=tbs)
                elif self.backend == "bing":
                    results = await self._search_bing(query, limit, country=country)
                elif self.backend == "yahoo":
                    results = await self._search_yahoo(query, limit, country=country)
                else:
                    results = await self._search_duckduckgo(query, limit)

                # If we got results, we're good
                if results:
                    return results

                # Empty results might indicate rate limiting — try backoff
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 1)
                    await asyncio.sleep(delay)
                    continue

                return results

            except Exception:
                # On exception, try backoff if we have retries left
                if attempt < max_retries - 1:
                    delay = base_delay * (2 ** attempt) + random.uniform(0, 1)
                    await asyncio.sleep(delay)
                    continue
                raise
            finally:
                if limiter:
                    limiter.release()

        return []

    async def _failover_search(
        self,
        query: str,
        limit: int,
        sources: list[str] | None = None,
        tbs: str | None = None,
        country: str | None = None,
    ) -> list[SearchResult]:
        """Try alternative free backends when primary returns nothing.

        Failover chain: DDG -> Bing -> Yahoo (all free HTML scraping).
        Order is determined by the search_fallbacks config setting.
        """
        settings = get_settings()
        fallbacks = [
            e.strip().lower()
            for e in (settings.search_fallbacks or "bing,yahoo").split(",")
            if e.strip()
        ]

        for engine in fallbacks:
            if engine == self.backend:
                continue  # Already tried as primary
            try:
                if engine == "bing":
                    results = await self._search_bing(query, limit, country=country)
                elif engine == "yahoo":
                    results = await self._search_yahoo(query, limit, country=country)
                elif engine == "duckduckgo":
                    results = await self._search_duckduckgo(
                        query, limit, sources=sources, tbs=tbs
                    )
                elif engine == "searxng":
                    results = await self._search_searxng(query, limit)
                else:
                    continue

                kept = filter_relevant_results(query, results or [])
                if kept and results_are_relevant(query, kept):
                    return kept
            except Exception:
                continue

        return []

    async def _search_duckduckgo(
        self,
        query: str,
        limit: int,
        sources: list[str] | None = None,
        tbs: str | None = None,
    ) -> list[SearchResult]:
        """Search using DuckDuckGo (free, no API key needed).

        Uses proxy rotation when available, with fallback to DDGS library.
        """
        # Prefer DDGS library first (reliable from AWS). CF Worker HTML proxy
        # often returns captcha/empty for DDG/Bing and used to short-circuit
        # the working library path.
        ddgs_cls: Any
        try:
            from ddgs import DDGS as _ddgs_cls

            ddgs_cls = _ddgs_cls
        except ImportError:
            from duckduckgo_search import DDGS as _ddgs_fallback

            ddgs_cls = _ddgs_fallback

        # Run in executor since DDGS is synchronous
        loop = asyncio.get_event_loop()

        def _do_search() -> list[SearchResult]:
            results: list[SearchResult] = []
            last_err: Exception | None = None
            for attempt in range(3):
                try:
                    ddgs = ddgs_cls()
                    # Determine search type
                    if sources and "news" in sources:
                        try:
                            search_results = list(
                                ddgs.news(query, region="us-en", max_results=limit)
                            )
                        except TypeError:
                            search_results = list(ddgs.news(query, max_results=limit))
                        for r in search_results:
                            results.append(
                                SearchResult(
                                    title=r.get("title", ""),
                                    url=r.get("url", r.get("link", "")),
                                    snippet=r.get("body", r.get("snippet", "")),
                                    metadata={
                                        "source": r.get("source", ""),
                                        "date": r.get("date", ""),
                                        "image": r.get("image", ""),
                                    },
                                )
                            )
                    else:
                        try:
                            search_results = list(
                                ddgs.text(query, region="us-en", max_results=limit)
                            )
                        except TypeError:
                            search_results = list(ddgs.text(query, max_results=limit))
                        for r in search_results:
                            results.append(
                                SearchResult(
                                    title=r.get("title", ""),
                                    url=r.get("href", r.get("link", "")),
                                    snippet=r.get("body", r.get("snippet", "")),
                                    metadata={
                                        "source": "duckduckgo",
                                    },
                                )
                            )
                    if results:
                        return results
                except Exception as exc:  # noqa: BLE001
                    last_err = exc
                    time.sleep(1.5 * (attempt + 1))
                    results = []
            if last_err and not results:
                raise last_err
            return results

        lib_results = filter_relevant_results(
            query, await loop.run_in_executor(None, _do_search)
        )
        if lib_results and results_are_relevant(query, lib_results):
            return lib_results

        # Fallback: HTML via CF Worker proxy (only if relevant)
        proxy_urls = _get_proxy_urls()
        if proxy_urls:
            for _ in range(len(proxy_urls)):
                proxy_url = _next_proxy_url()
                try:
                    results = filter_relevant_results(
                        query,
                        await self._search_duckduckgo_via_proxy(
                            query, limit, sources, proxy_url=proxy_url
                        ),
                    )
                    if results and results_are_relevant(query, results):
                        return results
                except Exception:
                    continue

        return lib_results or []

    async def _search_duckduckgo_proxy_backend(
        self,
        query: str,
        limit: int,
        sources: list[str] | None = None,
    ) -> list[SearchResult]:
        """DDG HTML via CF Worker proxy as a first-class routed backend.

        The worker egresses from Cloudflare's IP pool, so this lane draws on
        an upstream quota independent of the direct DDGS-library lane while
        returning the same-quality SERPs (measured 2026-08: full result
        pages, no captcha — unlike Bing/Yahoo through the same worker).
        """
        proxy_urls = _get_proxy_urls()
        if not proxy_urls:
            return []
        for _ in range(len(proxy_urls)):
            proxy_url = _next_proxy_url()
            try:
                results = await self._search_duckduckgo_via_proxy(
                    query, limit, sources, proxy_url=proxy_url
                )
                if results:
                    return results
            except Exception:
                continue
        return []

    async def _search_duckduckgo_via_proxy(
        self,
        query: str,
        limit: int,
        sources: list[str] | None = None,
        proxy_url: str | None = None,
    ) -> list[SearchResult]:
        """Search DuckDuckGo through a CF Worker-style HTTP proxy.

        The proxy fetches DuckDuckGo's HTML search page and we parse the
        results. This bypasses IP blocking by routing through the proxy's IP.
        """
        from urllib.parse import quote, urlencode

        import httpx
        from bs4 import BeautifulSoup

        proxy_url = proxy_url or self.search_proxy_url
        if not proxy_url:
            raise ValueError("No proxy URL available")

        # Build DuckDuckGo HTML search URL
        params = urlencode({"q": query, "kl": "us-en"})
        ddg_url = f"https://html.duckduckgo.com/html/?{params}"

        # Route through the proxy
        proxy_target = f"{proxy_url}?url={quote(ddg_url, safe='')}"
        settings = get_settings()

        async with httpx.AsyncClient(timeout=settings.timeout) as client:
            resp = await client.get(
                proxy_target,
                headers={
                    "User-Agent": settings.user_agent,
                    "Accept": "text/html,application/xhtml+xml",
                },
            )
            resp.raise_for_status()

        # Parse HTML results
        soup = BeautifulSoup(resp.text, "html.parser")
        results = []
        for item in soup.select(".result"):
            title_el = item.select_one(".result__title a, .result__a")
            snippet_el = item.select_one(".result__snippet")
            if title_el:
                href = _href_str(title_el.get("href"))
                # DDG wraps URLs in a redirect
                if "uddg=" in href:
                    parsed = parse_qs(href.split("?", 1)[1] if "?" in href else "")
                    href = parsed.get("uddg", [href])[0]
                results.append(
                    SearchResult(
                        title=title_el.get_text(strip=True),
                        url=href,
                        snippet=snippet_el.get_text(strip=True) if snippet_el else "",
                        metadata={"source": "duckduckgo"},
                    )
                )
                if len(results) >= limit:
                    break

        return results

    async def _search_searxng(
        self,
        query: str,
        limit: int,
        categories: list[str] | None = None,
    ) -> list[SearchResult]:
        """Search using a SearXNG instance."""
        import httpx

        settings = get_settings()
        base_url = settings.search_api_key or "http://localhost:8080"

        async with httpx.AsyncClient(timeout=settings.timeout) as client:
            params: dict[str, str | int] = {
                "q": query,
                "format": "json",
                "pageno": 1,
            }
            if categories:
                params["categories"] = ",".join(categories)

            resp = await client.get(f"{base_url}/search", params=params)
            resp.raise_for_status()
            data = resp.json()

            results = []
            for r in data.get("results", [])[:limit]:
                results.append(
                    SearchResult(
                        title=r.get("title", ""),
                        url=r.get("url", ""),
                        snippet=r.get("content", ""),
                        score=r.get("score"),
                        metadata={
                            "engine": r.get("engine", ""),
                            "source": "searxng",
                        },
                    )
                )
            return results

    async def _search_google(
        self,
        query: str,
        limit: int,
        country: str | None = None,
        tbs: str | None = None,
    ) -> list[SearchResult]:
        """Search using Google Custom Search API (requires API key)."""
        import httpx

        if not self.api_key:
            raise ValueError("Google search requires LOCALCRAWL_SEARCH_API_KEY")

        parts = self.api_key.split(":", 1)
        if len(parts) == 2:
            cx: str | None = parts[0]
            api_key = parts[1]
        else:
            api_key = parts[0]
            cx = None

        settings = get_settings()
        params: dict[str, str | int] = {
            "key": api_key,
            "q": query,
            "num": min(limit, 10),
        }
        if cx:
            params["cx"] = cx
        if country:
            params["gl"] = country
        if tbs:
            params["tbs"] = tbs

        async with httpx.AsyncClient(timeout=settings.timeout) as client:
            resp = await client.get(
                "https://www.googleapis.com/customsearch/v1", params=params
            )
            resp.raise_for_status()
            data = resp.json()

            results = []
            for item in data.get("items", [])[:limit]:
                results.append(
                    SearchResult(
                        title=item.get("title", ""),
                        url=item.get("link", ""),
                        snippet=item.get("snippet", ""),
                        metadata={
                            "displayLink": item.get("displayLink", ""),
                            "source": "google",
                        },
                    )
                )
            return results

    async def _search_bing(
        self,
        query: str,
        limit: int,
        country: str | None = None,
    ) -> list[SearchResult]:
        """Search using Bing HTML scraping (free, no API key needed)."""
        from urllib.parse import urlencode

        from bs4 import BeautifulSoup

        settings = get_settings()

        params = urlencode(
            {
                "q": query,
                "count": min(limit, 50),
                "setlang": "en-US",
                "cc": "US",
                "mkt": "en-US",
            }
        )
        bing_url = f"https://www.bing.com/search?{params}"

        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": "_EDGE_S=mkt=en-us&ui=en-us; _EDGE_V=1; MUIDB=0",
        }

        try:
            if settings.impersonate:
                from curl_cffi.requests import AsyncSession

                async with AsyncSession(impersonate=settings.impersonate) as session:
                    resp = await session.get(bing_url, headers=headers, timeout=settings.timeout)
                    html = str(resp.text)
                    status = int(resp.status_code)
            else:
                import httpx

                async with httpx.AsyncClient(
                    timeout=settings.timeout, follow_redirects=True
                ) as client:
                    resp_httpx = await client.get(bing_url, headers=headers)
                    html = resp_httpx.text
                    status = resp_httpx.status_code

            if status != 200 or not html:
                return []

            soup = BeautifulSoup(html, "html.parser")
            results = []

            for item in soup.select("li.b_algo"):
                title_el = item.select_one("h2 a")
                if not title_el:
                    continue
                url = _href_str(title_el.get("href"))
                title = title_el.get_text(strip=True)

                if "bing.com/ck/a" in url:
                    real_url = unwrap_bing_redirect(url)
                    if real_url == url:
                        cite_el = item.select_one("cite")
                        if cite_el:
                            cite_text = cite_el.get_text(" ", strip=True)
                            if cite_text.startswith("http"):
                                real_url = normalize_serp_display_url(cite_text)
                    url = real_url
                else:
                    url = normalize_serp_display_url(url)

                snippet_el = item.select_one(".b_caption p, p")
                snippet = snippet_el.get_text(strip=True) if snippet_el else ""

                if url and title and url.startswith("http"):
                    results.append(
                        SearchResult(
                            title=title,
                            url=url,
                            snippet=snippet,
                            metadata={"source": "bing"},
                        )
                    )
                    if len(results) >= limit:
                        break

            return results

        except Exception:
            return []

    async def _search_yahoo(
        self,
        query: str,
        limit: int,
        country: str | None = None,
    ) -> list[SearchResult]:
        """Search using Yahoo HTML scraping (free, no API key needed)."""
        from urllib.parse import urlencode

        from bs4 import BeautifulSoup

        settings = get_settings()

        params = urlencode(
            {
                "p": query,
                "n": min(limit, 50),
                "ei": "UTF-8",
                "fl": "1",
                "vl": "lang_en",
                "fr": "yfp-t-901",
            }
        )
        yahoo_url = f"https://search.yahoo.com/search?{params}"

        headers = {
            "User-Agent": settings.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": "sB=v=1&b=US&l=en-US&p=1",
        }

        try:
            if settings.impersonate:
                from curl_cffi.requests import AsyncSession

                async with AsyncSession(impersonate=settings.impersonate) as session:
                    resp = await session.get(yahoo_url, headers=headers, timeout=settings.timeout)
                    html = str(resp.text)
                    status = int(resp.status_code)
            else:
                import httpx

                async with httpx.AsyncClient(
                    timeout=settings.timeout, follow_redirects=True
                ) as client:
                    resp_httpx = await client.get(yahoo_url, headers=headers)
                    html = resp_httpx.text
                    status = resp_httpx.status_code

            if status != 200 or not html:
                return []

            soup = BeautifulSoup(html, "html.parser")
            results = []

            result_items: list[Any] = list(soup.select("div.algo") or soup.select("div.dd"))
            if not result_items:
                result_items = list(
                    soup.select("ol#web > li") or soup.select("#web > ol > li")
                )
            if not result_items:
                result_items = [
                    li
                    for li in soup.select("li")
                    if li.select_one("h3 a") or li.select_one("h2 a")
                ]

            for item in result_items:
                title_el = (
                    item.select_one("h3 a")
                    or item.select_one("h2 a")
                    or item.select_one(".title a")
                    or item.select_one("a.ac-algo")
                    or item.select_one("a.td-u")
                )
                if not title_el:
                    continue

                url = _href_str(title_el.get("href"))
                title = title_el.get_text(strip=True)

                if "/RU=" in url:
                    try:
                        ru_part = url.split("/RU=")[1]
                        url = unquote(ru_part.split("/RK=")[0])
                    except Exception:
                        pass
                elif url.startswith("//"):
                    url = "https:" + url
                elif url.startswith("/"):
                    url = "https://search.yahoo.com" + url

                if any(
                    skip in url
                    for skip in [
                        "video.search.yahoo",
                        "image.search.yahoo",
                        "news.search.yahoo",
                        "search.yahoo.com/search",
                    ]
                ):
                    continue

                snippet_el = (
                    item.select_one(".compText")
                    or item.select_one(".abstr")
                    or item.select_one("p.fz-")
                    or item.select_one("p")
                )
                snippet = snippet_el.get_text(strip=True) if snippet_el else ""

                if url and title and url.startswith("http"):
                    results.append(
                        SearchResult(
                            title=title,
                            url=url,
                            snippet=snippet,
                            metadata={"source": "yahoo"},
                        )
                    )
                    if len(results) >= limit:
                        break

            return results

        except Exception:
            return []
