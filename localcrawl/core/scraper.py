"""Core scraper module for static and JS-rendered scraping with SSRF guards."""

from __future__ import annotations

import asyncio
import base64
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from tenacity import (
    retry,
    retry_if_not_exception_type,
    stop_after_attempt,
    wait_exponential,
)

try:
    from curl_cffi import AsyncSession as CurlCffiSession

    _HAS_CURL_CFFI = True
except ImportError:
    CurlCffiSession = None  # type: ignore[assignment,misc]
    _HAS_CURL_CFFI = False

from ..config import ScrapeOptions, get_settings
from ..utils.extractors import (
    extract_all_text,
    extract_emails,
    extract_links,
    extract_phones,
)
from ..utils.html_to_md import (
    extract_metadata,
    extract_title,
    html_to_markdown,
)
from .url_safety import SSRFBlockedError, ssrf_httpx_request_hook, validate_url

_MAX_REDIRECTS = 10


@dataclass
class ScrapeResult:
    """Result of a scrape operation."""

    url: str
    success: bool = True
    markdown: str | None = None
    html: str | None = None
    raw_html: str | None = None
    links: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    description: str | None = None
    screenshot: str | None = None  # base64-encoded
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)
    text: str | None = None
    query_answer: str | None = None
    error: str | None = None
    status_code: int | None = None
    elapsed_ms: int = 0
    rendered: bool = False  # True if JS rendering was used

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary, excluding None values."""
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def get_format(self, fmt: str) -> Any:
        """Get a specific format's data."""
        mapping: dict[str, Any] = {
            "markdown": self.markdown,
            "html": self.html,
            "rawHtml": self.raw_html,
            "links": self.links,
            "screenshot": self.screenshot,
            "metadata": self.metadata,
            "extract": self.query_answer,
            "text": self.text,
            "emails": self.emails,
            "phones": self.phones,
        }
        return mapping.get(fmt)


class Scraper:
    """Web scraper supporting static and JS-rendered pages.

    Uses curl-cffi for static fetches with browser TLS fingerprint
    impersonation when available, falling back to httpx. Every target URL
    and redirect hop passes through validate_url to prevent SSRF.
    """

    def __init__(self, max_concurrency: int | None = None) -> None:
        settings = get_settings()
        self.max_concurrency = max_concurrency or settings.max_concurrency
        self.timeout = settings.timeout
        self.user_agent = settings.user_agent
        self.impersonate = settings.impersonate
        self.proxy_url = settings.proxy_url
        self._semaphore = asyncio.Semaphore(self.max_concurrency)
        self._client: httpx.AsyncClient | None = None
        self._curl_session: Any = None
        self._browser: Any = None
        self._playwright: Any = None
        self._browser_lock = asyncio.Lock()

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                follow_redirects=True,
                headers={"User-Agent": self.user_agent},
                event_hooks={"request": [ssrf_httpx_request_hook]},
            )
        return self._client

    async def _get_curl_session(self) -> Any:
        """Get or create a curl-cffi AsyncSession for impersonated requests."""
        if self._curl_session is None:
            if CurlCffiSession is None:
                raise RuntimeError("curl-cffi is not installed")
            self._curl_session = CurlCffiSession()
        return self._curl_session

    def _resolve_impersonate(self, options: ScrapeOptions) -> str | None:
        """Resolve the impersonation target for a request."""
        if options.impersonate is False:
            return None
        if isinstance(options.impersonate, str):
            return options.impersonate
        if self.impersonate:
            return self.impersonate
        return None

    async def _get_browser(self) -> Any:
        """Get or create a Playwright browser instance."""
        if self._browser is None:
            async with self._browser_lock:
                if self._browser is None:
                    from playwright.async_api import async_playwright

                    settings = get_settings()
                    self._playwright = await async_playwright().start()
                    self._browser = await self._playwright.chromium.launch(
                        headless=settings.browser_headless,
                        args=[
                            "--no-sandbox",
                            "--disable-setuid-sandbox",
                            "--disable-blink-features=AutomationControlled",
                            "--disable-features=IsolateOrigins,site-per-process",
                            "--disable-infobars",
                            "--window-position=0,0",
                            "--ignore-certificate-errors",
                            "--ignore-certificate-errors-spki-list",
                        ],
                    )
        return self._browser

    async def close(self) -> None:
        """Clean up resources."""
        if self._client:
            await self._client.aclose()
            self._client = None
        if self._curl_session:
            await self._curl_session.close()
            self._curl_session = None
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(min=1, max=5),
        retry=retry_if_not_exception_type(SSRFBlockedError),
        reraise=True,
    )
    async def _fetch_static(self, url: str, options: ScrapeOptions) -> tuple[str, int]:
        """Fetch a page statically after SSRF validation."""
        validate_url(url)
        impersonate = self._resolve_impersonate(options)

        try:
            if _HAS_CURL_CFFI and impersonate:
                return await self._fetch_curl_cffi(url, options, impersonate)
            return await self._fetch_httpx(url, options)
        except SSRFBlockedError:
            raise
        except Exception as exc:
            if self.proxy_url and self._is_blocked(exc):
                return await self._fetch_via_proxy(url, options)
            raise

    async def _fetch_curl_cffi(
        self, url: str, options: ScrapeOptions, impersonate: str
    ) -> tuple[str, int]:
        """Fetch using curl-cffi with hop-by-hop SSRF redirect validation."""
        session = await self._get_curl_session()
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": (
                ",".join(options.languages) if options.languages else "en-US,en;q=0.9"
            ),
            **options.headers,
        }
        current_url = validate_url(url)
        for _ in range(_MAX_REDIRECTS + 1):
            resp = await session.get(
                current_url,
                headers=headers,
                impersonate=impersonate,
                timeout=self.timeout,
                allow_redirects=False,
            )
            if 300 <= resp.status_code < 400:
                location = resp.headers.get("location") or resp.headers.get("Location")
                if not location:
                    break
                next_url = urljoin(current_url, str(location))
                current_url = validate_url(next_url)
                continue
            resp.raise_for_status()
            return str(resp.text), int(resp.status_code)
        raise RuntimeError(f"Exceeded maximum redirects ({_MAX_REDIRECTS}) for {url}")

    async def _fetch_httpx(self, url: str, options: ScrapeOptions) -> tuple[str, int]:
        """Fetch using httpx with SSRF request hook on all redirects."""
        validate_url(url)
        client = await self._get_client()
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": (
                ",".join(options.languages) if options.languages else "en-US,en;q=0.9"
            ),
            **options.headers,
        }
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        return resp.text, resp.status_code

    @staticmethod
    def _is_blocked(exc: Exception) -> bool:
        """Check if an exception indicates IP/anti-bot blocking."""
        exc_str = str(exc).lower()
        if any(code in exc_str for code in ("403", "429", "503")):
            return True
        status = getattr(exc, "status_code", None)
        return status in (403, 429, 503)

    @staticmethod
    def _looks_like_challenge(html: str) -> bool:
        """Detect JS challenge / anti-bot pages with short or empty content."""
        if not html:
            return True
        stripped = html.strip()
        lower = stripped.lower()

        challenge_markers = [
            "cf-browser-verification",
            "cf_chl",
            "jsd-bv.min.js",
            "just a moment",
            "checking your browser",
            "dd-label",
            "px-captcha",
            "captcha-delivery.com",
            "cf-turnstile",
            "hcaptcha.com",
            "challenges.cloudflare.com",
            "cf-challenge-running",
            "/cdn-cgi/challenge-platform/",
        ]
        if any(marker in lower for marker in challenge_markers):
            return True

        if len(stripped) < 200:
            if "<p>" not in lower and "<article" not in lower and "<main" not in lower:
                return True

        return len(stripped) < 50

    async def _fetch_via_proxy(self, url: str, options: ScrapeOptions) -> tuple[str, int]:
        """Fetch a validated public URL through a configured proxy URL."""
        validate_url(url)
        if not self.proxy_url:
            raise ValueError("Proxy URL is not configured")
        validate_url(self.proxy_url)

        proxy_target = f"{self.proxy_url}?url={quote(url, safe='')}"
        client = await self._get_client()
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            **options.headers,
        }
        resp = await client.get(proxy_target, headers=headers)
        resp.raise_for_status()
        return resp.text, resp.status_code

    async def _fetch_rendered(
        self, url: str, options: ScrapeOptions
    ) -> tuple[str, int, str | None]:
        """Fetch a validated URL using Playwright (JS-rendered)."""
        validate_url(url)
        browser = await self._get_browser()
        settings = get_settings()

        context = await browser.new_context(
            user_agent=self.user_agent,
            viewport={"width": 1280, "height": 800},
            locale=options.languages[0] if options.languages else "en-US",
            java_script_enabled=True,
        )

        await context.add_init_script(
            """
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
            Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
            window.chrome = { runtime: {} };
        """
        )
        page = await context.new_page()

        async def _route_guard(route: Any) -> None:
            try:
                validate_url(route.request.url)
            except SSRFBlockedError:
                await route.abort("blockedbyclient")
                return
            await route.continue_()

        await page.route("**/*", _route_guard)

        try:
            response = await page.goto(
                url,
                wait_until="networkidle",
                timeout=settings.browser_timeout * 1000,
            )

            status_code = response.status if response else 200

            if options.wait_for:
                await page.wait_for_timeout(options.wait_for)

            try:
                await page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass

            html = await page.content()
            if self._looks_like_challenge(html):
                for _ in range(5):
                    await page.wait_for_timeout(2000)
                    html = await page.content()
                    if not self._looks_like_challenge(html):
                        break

            screenshot_b64 = None
            if options.screenshot:
                if options.full_page_screenshot:
                    screenshot_bytes = await page.screenshot(full_page=True)
                else:
                    screenshot_bytes = await page.screenshot()
                screenshot_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")

            return html, status_code, screenshot_b64
        finally:
            await context.close()

    async def scrape(self, url: str, options: ScrapeOptions | None = None) -> ScrapeResult:
        """Scrape a single URL after enforcing SSRF safety rules."""
        validate_url(url)

        if options is None:
            options = ScrapeOptions()

        start_time = time.time()
        result = ScrapeResult(url=url)

        async with self._semaphore:
            try:
                needs_rendering = (
                    options.wait_for > 0
                    or options.screenshot
                    or options.query is not None
                )

                html_content = ""
                screenshot_b64: str | None = None

                if needs_rendering:
                    html_content, status_code, screenshot_b64 = await self._fetch_rendered(
                        url, options
                    )
                    result.rendered = True
                    result.status_code = status_code
                    if screenshot_b64:
                        result.screenshot = screenshot_b64
                else:
                    try:
                        html_content, status_code = await self._fetch_static(url, options)
                        result.status_code = status_code

                        if self._looks_like_challenge(html_content):
                            raise RuntimeError(
                                f"Short/challenge content ({len(html_content)} chars), "
                                "retrying with Playwright"
                            )
                    except SSRFBlockedError:
                        raise
                    except Exception:
                        html_content, status_code, screenshot_b64 = (
                            await self._fetch_rendered(url, options)
                        )
                        result.rendered = True
                        result.status_code = status_code
                        if screenshot_b64:
                            result.screenshot = screenshot_b64

                result.raw_html = html_content
                formats = options.formats or ["markdown"]

                if "rawHtml" in formats:
                    result.raw_html = html_content

                if "html" in formats or "markdown" in formats or "text" in formats:
                    result.html = html_content

                if "markdown" in formats:
                    result.markdown = html_to_markdown(
                        html_content,
                        only_main_content=options.only_main_content,
                        include_tags=options.include_tags,
                        exclude_tags=options.exclude_tags,
                    )

                if "text" in formats:
                    result.text = extract_all_text(html_content)

                if "links" in formats:
                    result.links = extract_links(html_content, url)

                if "metadata" in formats:
                    result.metadata = extract_metadata(html_content, url)

                if "emails" in formats:
                    result.emails = extract_emails(html_content)

                if "phones" in formats:
                    result.phones = extract_phones(html_content)

                if "screenshot" in formats and not result.screenshot:
                    _, _, screenshot_b64 = await self._fetch_rendered(url, options)
                    if screenshot_b64:
                        result.screenshot = screenshot_b64

                result.title = extract_title(html_content)
                if "metadata" not in formats:
                    meta = extract_metadata(html_content, url)
                    result.description = meta.get("description")
                    result.metadata = {
                        "title": result.title,
                        "description": meta.get("description"),
                        "url": url,
                    }

                if options.query:
                    result.query_answer = await self._answer_query(
                        html_content, options.query, url
                    )

                result.success = True

            except SSRFBlockedError:
                raise
            except Exception as exc:
                result.success = False
                result.error = str(exc)

        result.elapsed_ms = int((time.time() - start_time) * 1000)
        return result

    async def _answer_query(self, html: str, query: str, url: str) -> str:
        """Answer a question about page content using an LLM."""
        markdown = html_to_markdown(html, only_main_content=True)

        if len(markdown) > 8000:
            markdown = markdown[:8000] + "\n[...truncated...]"

        try:
            from ..core.agent import LLMClient

            llm = LLMClient()
            answer = await llm.complete(
                f"Based on the following web page content from {url}, "
                f"answer this question concisely:\n\n{query}\n\n"
                f"Page content:\n{markdown}"
            )
            return answer
        except Exception as exc:
            return f"Unable to answer query: {exc}"

    async def scrape_batch(
        self,
        urls: list[str],
        options: ScrapeOptions | None = None,
    ) -> list[ScrapeResult]:
        """Scrape multiple URLs concurrently."""
        if options is None:
            options = ScrapeOptions()

        tasks = [self.scrape(url, options) for url in urls]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        scraped: list[ScrapeResult] = []
        for url, result in zip(urls, results, strict=True):
            if isinstance(result, BaseException):
                scraped.append(ScrapeResult(url=url, success=False, error=str(result)))
            else:
                scraped.append(result)

        return scraped
