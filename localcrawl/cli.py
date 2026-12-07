"""LocalCrawl CLI built with Typer."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.progress import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from . import __version__
from .config import CrawlOptions, ScrapeOptions, get_settings
from .core.url_safety import SSRFBlockedError

app = typer.Typer(
    name="localcrawl",
    help="Local, agent-native web search, scrape, crawl, and browse tool.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)
console = Console()


def _run_async(coro: Any) -> Any:
    """Run an async coroutine synchronously."""
    try:
        return asyncio.run(coro)
    except SSRFBlockedError as exc:
        console.print(f"[red]Blocked:[/red] {exc}")
        raise typer.Exit(1) from exc


def _output_result(data: Any, output_path: str | None = None, json_mode: bool = False) -> None:
    """Output result to console or file."""
    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)

        if isinstance(data, (dict, list)):
            path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        else:
            path.write_text(str(data), encoding="utf-8")
        console.print(f"[green]Saved to[/green] {output_path}")
    else:
        if json_mode and isinstance(data, (dict, list)):
            console.print_json(json.dumps(data, ensure_ascii=False))
        elif isinstance(data, str):
            console.print(data)
        else:
            console.print(data)


@app.command()
def version():
    """Show version information."""
    console.print(f"LocalCrawl v{__version__}")


@app.command()
def status():
    """Show current configuration and status."""
    settings = get_settings()
    table = Table(title="LocalCrawl Status")
    table.add_column("Setting", style="cyan")
    table.add_column("Value", style="green")

    table.add_row("Version", __version__)
    table.add_row("Host", settings.host)
    table.add_row("Port", str(settings.port))
    table.add_row("Max Concurrency", str(settings.max_concurrency))
    table.add_row("Timeout", f"{settings.timeout}s")
    table.add_row("Search Backend", settings.search_backend)
    table.add_row("Impersonate", settings.impersonate or "disabled")
    table.add_row("Proxy", settings.proxy_url or "disabled")
    table.add_row("Search Proxy", settings.search_proxy_url or "disabled")
    table.add_row("Search Rate Limit", f"{settings.search_max_concurrent} concurrent / {settings.search_min_delay}s delay")
    table.add_row("Search Cache TTL", f"{settings.search_cache_ttl}s")
    table.add_row("Search Fallbacks", settings.search_fallbacks or "disabled")
    table.add_row("LLM Provider", settings.llm_provider)
    table.add_row("LLM Model", settings.llm_model)
    table.add_row("LLM API Key", "✓ Set" if settings.llm_api_key else "✗ Not set")
    table.add_row("Browser Headless", str(settings.browser_headless))

    console.print(table)


@app.command()
def scrape(
    urls: list[str] = typer.Argument(..., help="URL(s) to scrape"),
    format: str = typer.Option("markdown", "-f", "--format", help="Output formats (comma-separated)"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    only_main_content: bool = typer.Option(False, "--only-main-content", help="Strip nav/footer"),
    wait_for: int = typer.Option(0, "--wait-for", help="Wait for JS rendering (ms)"),
    include_tags: str = typer.Option("", "--include-tags", help="Only include these HTML tags"),
    exclude_tags: str = typer.Option("", "--exclude-tags", help="Exclude these HTML tags"),
    screenshot: bool = typer.Option(False, "--screenshot", help="Take screenshot"),
    full_page_screenshot: bool = typer.Option(False, "--full-page-screenshot", help="Full page screenshot"),
    query: str | None = typer.Option(None, "-Q", "--query", help="Ask a question about the page"),
    json_mode: bool = typer.Option(False, "--json", help="Output as JSON"),
    headers: bool = typer.Option(False, "-H", help="Include HTTP headers"),
    impersonate: str = typer.Option(
        "",
        "--impersonate",
        help="Browser to impersonate (chrome, safari, firefox). Use 'none' to disable.",
    ),
):
    """Scrape one or more URLs. Returns clean, LLM-optimized markdown."""
    from .core.scraper import Scraper

    formats = [f.strip() for f in format.split(",") if f.strip()]
    imp_opt: str | bool | None = None
    if impersonate.lower() == "none":
        imp_opt = False
    elif impersonate:
        imp_opt = impersonate

    options = ScrapeOptions(
        formats=formats,
        only_main_content=only_main_content,
        wait_for=wait_for,
        include_tags=[t.strip() for t in include_tags.split(",") if t.strip()],
        exclude_tags=[t.strip() for t in exclude_tags.split(",") if t.strip()],
        screenshot=screenshot or full_page_screenshot,
        full_page_screenshot=full_page_screenshot,
        query=query,
        impersonate=imp_opt,
    )

    async def _run():
        scraper = Scraper()
        try:
            if len(urls) == 1:
                result = await scraper.scrape(urls[0], options)
                if not result.success:
                    console.print(f"[red]Error:[/red] {result.error}")
                    raise typer.Exit(1)

                if output:
                    if len(formats) > 1 or json_mode:
                        _output_result(result.to_dict(), output, json_mode=True)
                    else:
                        content = result.get_format(formats[0]) or result.markdown or ""
                        _output_result(content, output)
                else:
                    if json_mode or len(formats) > 1:
                        console.print_json(json.dumps(result.to_dict(), ensure_ascii=False))
                    else:
                        content = result.get_format(formats[0]) or result.markdown or ""
                        console.print(content)
            else:
                results = await scraper.scrape_batch(urls, options)
                if output:
                    _output_result([r.to_dict() for r in results], output, json_mode=True)
                else:
                    for result in results:
                        if result.success:
                            console.print(f"\n[bold cyan]{result.url}[/bold cyan]")
                            console.print(result.markdown or "")
                        else:
                            console.print(f"\n[red]{result.url}: {result.error}[/red]")
        finally:
            await scraper.close()

    _run_async(_run())


@app.command()
def search(
    query: str = typer.Argument(..., help="Search query"),
    limit: int = typer.Option(10, "--limit", help="Max number of results"),
    scrape: bool = typer.Option(False, "--scrape", help="Also scrape full page content"),
    scrape_formats: str = typer.Option("markdown", "--scrape-formats", help="Scrape formats"),
    sources: str = typer.Option("", "--sources", help="Source types (web,images,news)"),
    tbs: str | None = typer.Option(None, "--tbs", help="Time filter (qdr:h|d|w|m|y)"),
    country: str | None = typer.Option(None, "--country", help="Country code"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    json_mode: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Web search with optional content scraping."""
    from .core.searcher import Searcher

    source_list = [s.strip() for s in sources.split(",") if s.strip()] or None
    scrape_fmt_list = [f.strip() for f in scrape_formats.split(",") if f.strip()]

    async def _run():
        searcher = Searcher()
        results = await searcher.search(
            query=query,
            limit=limit,
            scrape=scrape,
            scrape_formats=scrape_fmt_list,
            sources=source_list,
            tbs=tbs,
            country=country,
        )

        data = {
            "query": query,
            "data": {"web": [r.to_dict() for r in results]},
            "count": len(results),
        }

        if output:
            _output_result(data, output, json_mode=True)
        elif json_mode:
            console.print_json(json.dumps(data, ensure_ascii=False))
        else:
            for i, result in enumerate(results, 1):
                console.print(f"\n[bold cyan]{i}. {result.title}[/bold cyan]")
                console.print(f"  [blue]{result.url}[/blue]")
                if result.snippet:
                    console.print(f"  {result.snippet}")
                if result.content:
                    console.print("\n  [dim]Content preview:[/dim]")
                    console.print(f"  {result.content[:200]}...")

    _run_async(_run())


@app.command()
def map(
    url: str = typer.Argument(..., help="URL to map"),
    search: str | None = typer.Option(None, "--search", help="Filter URLs by search query"),
    limit: int = typer.Option(100, "--limit", help="Max URLs to return"),
    sitemap: str = typer.Option("include", "--sitemap", help="Sitemap strategy: include|skip|only"),
    include_subdomains: bool = typer.Option(False, "--include-subdomains", help="Include subdomains"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    json_mode: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Discover URLs on a website."""
    from .core.mapper import Mapper

    async def _run():
        mapper = Mapper()
        result = await mapper.map(
            url=url,
            search=search,
            limit=limit,
            sitemap=sitemap,
            include_subdomains=include_subdomains,
        )

        if output:
            if json_mode:
                _output_result(result.to_dict(), output, json_mode=True)
            else:
                _output_result("\n".join(result.urls), output)
        elif json_mode:
            console.print_json(json.dumps(result.to_dict(), ensure_ascii=False))
        else:
            for u in result.urls:
                console.print(u)
            console.print(f"\n[green]Found {result.count} URLs[/green]")

    _run_async(_run())


@app.command()
def crawl(
    url_or_job_id: str = typer.Argument(..., help="URL to crawl or job ID to check"),
    limit: int = typer.Option(50, "--limit", help="Max pages to crawl"),
    max_depth: int = typer.Option(3, "--max-depth", help="Max link depth"),
    include_paths: str = typer.Option("", "--include-paths", help="Only crawl matching paths"),
    exclude_paths: str = typer.Option("", "--exclude-paths", help="Skip matching paths"),
    delay: int = typer.Option(0, "--delay", help="Delay between requests (ms)"),
    max_concurrency: int = typer.Option(10, "--max-concurrency", help="Max parallel workers"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for completion"),
    progress: bool = typer.Option(False, "--progress", help="Show progress"),
    format: str = typer.Option("markdown", "-f", "--format", help="Scrape formats"),
    only_main_content: bool = typer.Option(False, "--only-main-content", help="Main content only"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    pretty: bool = typer.Option(False, "--pretty", help="Pretty print JSON"),
):
    """Bulk extract content from a website."""
    from .core.crawler import Crawler

    # Check if argument is a job ID (UUID format)
    is_job_id = len(url_or_job_id) == 36 and url_or_job_id.count("-") == 4

    crawler = Crawler()

    if is_job_id:
        # Check job status
        job = crawler.get_job(url_or_job_id)
        if job:
            data = job.to_dict() if job.status.value in ("completed", "failed") else job.status_dict()
            if pretty:
                console.print_json(json.dumps(data, ensure_ascii=False))
            else:
                _output_result(data, output, json_mode=True)
        else:
            console.print(f"[red]Job not found: {url_or_job_id}[/red]")
            raise typer.Exit(1)
        return

    formats = [f.strip() for f in format.split(",") if f.strip()]
    options = CrawlOptions(
        limit=limit,
        max_depth=max_depth,
        include_paths=[p.strip() for p in include_paths.split(",") if p.strip()],
        exclude_paths=[p.strip() for p in exclude_paths.split(",") if p.strip()],
        delay=delay,
        max_concurrency=max_concurrency,
        scrape_options=ScrapeOptions(formats=formats, only_main_content=only_main_content),
    )

    async def _run():
        if progress and wait:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                console=console,
            ) as prog:
                task = prog.add_task("Crawling...", total=limit)

                job = await crawler.crawl(url_or_job_id, options, wait=False)

                while job.status.value in ("pending", "active"):
                    prog.update(task, completed=len(job.results), description=f"Crawled {len(job.results)}/{job.total_pages or limit} pages")
                    await asyncio.sleep(0.5)

                prog.update(task, completed=len(job.results))

                if job.status.value == "failed":
                    console.print(f"[red]Error:[/red] {job.error}")
                    raise typer.Exit(1)

                data = job.to_dict()
                if output:
                    _output_result(data, output, json_mode=True)
                elif pretty:
                    console.print_json(json.dumps(data, ensure_ascii=False))
                else:
                    console.print(f"[green]Crawled {len(job.results)} pages in {job.elapsed_ms}ms[/green]")
                    for r in job.results:
                        status = "[green]✓[/green]" if r.success else "[red]✗[/red]"
                        console.print(f"  {status} {r.url}")
        else:
            job = await crawler.crawl(url_or_job_id, options, wait=wait)

            if not wait:
                console.print(f"[green]Crawl started[/green] Job ID: {job.id}")
                console.print(f"Check status with: localcrawl crawl {job.id}")
                return

            data = job.to_dict()
            if output:
                _output_result(data, output, json_mode=True)
            elif pretty:
                console.print_json(json.dumps(data, ensure_ascii=False))
            else:
                console.print(f"[green]Crawled {len(job.results)} pages in {job.elapsed_ms}ms[/green]")
                for r in job.results:
                    status = "[green]✓[/green]" if r.success else "[red]✗[/red]"
                    console.print(f"  {status} {r.url}")

    _run_async(_run())


@app.command()
def batch(
    urls: list[str] = typer.Argument(..., help="URLs to scrape in batch"),
    format: str = typer.Option("markdown", "-f", "--format", help="Output formats"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    only_main_content: bool = typer.Option(False, "--only-main-content", help="Main content only"),
    json_mode: bool = typer.Option(False, "--json", help="Output as JSON"),
):
    """Batch scrape multiple URLs in parallel."""
    from .core.batch import BatchProcessor

    formats = [f.strip() for f in format.split(",") if f.strip()]
    options = ScrapeOptions(formats=formats, only_main_content=only_main_content)

    async def _run():
        processor = BatchProcessor()
        try:
            job = await processor.batch_scrape(urls, options, wait=True)
            data = job.to_dict()
            if output:
                _output_result(data, output, json_mode=True)
            elif json_mode:
                console.print_json(json.dumps(data, ensure_ascii=False))
            else:
                console.print(f"[green]Batch complete: {job.completed}/{job.total} succeeded[/green]")
                for r in job.results:
                    status = "[green]✓[/green]" if r.success else "[red]✗[/red]"
                    console.print(f"  {status} {r.url}")
        finally:
            await processor.close()

    _run_async(_run())


@app.command()
def browse(
    url: str = typer.Argument(..., help="URL to open in browser"),
    prompt: str | None = typer.Option(None, "--prompt", help="Natural language instruction"),
    code: str | None = typer.Option(None, "--code", help="Code to execute"),
    language: str = typer.Option("bash", "--language", help="Code language"),
    timeout: int = typer.Option(30, "--timeout", help="Timeout in seconds"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
):
    """Open a page in a browser and interact with it."""
    from .core.browser import Browser

    async def _run():
        browser = Browser()
        try:
            session = await browser.open(url)
            console.print(f"[green]Browser session opened[/green] ID: {session.id}")

            if prompt or code:
                result = await browser.interact(
                    session.id,
                    prompt=prompt,
                    code=code,
                    language=language,
                    timeout=timeout,
                )
                if output:
                    _output_result(result, output, json_mode=True)
                else:
                    console.print_json(json.dumps(result, ensure_ascii=False))
            else:
                # Just extract the page content
                page = session.page
                html = await page.content()
                from .utils.html_to_md import html_to_markdown
                markdown = html_to_markdown(html, only_main_content=True)
                if output:
                    _output_result(markdown, output)
                else:
                    console.print(markdown)
        finally:
            await browser.close()

    _run_async(_run())


@app.command()
def agent(
    prompt: str = typer.Argument(..., help="What to extract"),
    urls: str = typer.Option("", "--urls", help="Starting URLs (comma-separated)"),
    schema: str | None = typer.Option(None, "--schema", help="JSON schema for output"),
    schema_file: str | None = typer.Option(None, "--schema-file", help="Path to JSON schema file"),
    model: str | None = typer.Option(None, "--model", help="LLM model to use"),
    wait: bool = typer.Option(True, "--wait/--no-wait", help="Wait for completion"),
    output: str | None = typer.Option(None, "-o", "--output", help="Output file path"),
    pretty: bool = typer.Option(False, "--pretty", help="Pretty print JSON"),
):
    """AI-powered autonomous extraction."""
    from .core.agent import Agent

    schema_dict = None
    if schema_file:
        schema_dict = json.loads(Path(schema_file).read_text())
    elif schema:
        schema_dict = json.loads(schema)

    url_list = [u.strip() for u in urls.split(",") if u.strip()] or None

    async def _run():
        ag = Agent()
        try:
            job = await ag.extract(
                prompt=prompt,
                urls=url_list,
                schema=schema_dict,
                wait=wait,
            )

            if not wait:
                console.print(f"[green]Agent job started[/green] ID: {job.id}")
                return

            data = job.to_dict()
            if output:
                _output_result(data, output, json_mode=True)
            elif pretty:
                console.print_json(json.dumps(data, ensure_ascii=False))
            else:
                if job.status == "completed":
                    console.print_json(json.dumps(job.result, ensure_ascii=False))
                else:
                    console.print(f"[red]Error:[/red] {job.error}")
        finally:
            await ag.close()

    _run_async(_run())


@app.command()
def download(
    url: str = typer.Argument(..., help="URL to download"),
    output_dir: str = typer.Option(".localcrawl/download", "-o", "--output", help="Output directory"),
    limit: int = typer.Option(20, "--limit", help="Max pages to download"),
    search: str | None = typer.Option(None, "--search", help="Filter URLs by query"),
    include_paths: str = typer.Option("", "--include-paths", help="Only download matching paths"),
    exclude_paths: str = typer.Option("", "--exclude-paths", help="Skip matching paths"),
    allow_subdomains: bool = typer.Option(False, "--allow-subdomains", help="Include subdomains"),
    format: str = typer.Option("markdown", "-f", "--format", help="Output formats"),
    only_main_content: bool = typer.Option(False, "--only-main-content", help="Main content only"),
    screenshot: bool = typer.Option(False, "--screenshot", help="Include screenshots"),
    yes: bool = typer.Option(False, "-y", help="Skip confirmation"),
):
    """Download an entire site section as local files."""
    from .core.downloader import Downloader

    formats = [f.strip() for f in format.split(",") if f.strip()]
    if screenshot:
        formats.append("screenshot")

    include_list = [p.strip() for p in include_paths.split(",") if p.strip()]
    exclude_list = [p.strip() for p in exclude_paths.split(",") if p.strip()]

    if not yes:
        console.print(f"[yellow]About to download up to {limit} pages from {url}[/yellow]")
        confirm = typer.confirm("Proceed?")
        if not confirm:
            raise typer.Exit()

    async def _run():
        downloader = Downloader()
        result = await downloader.download(
            url=url,
            output_dir=output_dir,
            limit=limit,
            search=search,
            include_paths=include_list,
            exclude_paths=exclude_list,
            allow_subdomains=allow_subdomains,
            scrape_options=ScrapeOptions(
                formats=formats,
                only_main_content=only_main_content,
                screenshot=screenshot,
            ),
        )

        console.print(f"\n[green]Downloaded {result.total_pages} pages[/green]")
        for f in result.files:
            console.print(f"  {f['url']} → {f['file']}")
        if result.errors:
            console.print(f"\n[red]{len(result.errors)} errors:[/red]")
            for e in result.errors:
                console.print(f"  {e}")

    _run_async(_run())


@app.command()
def serve(
    host: str | None = typer.Option(None, "--host", help="Server host"),
    port: int | None = typer.Option(None, "--port", help="Server port"),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload"),
):
    """Start the REST API server (Firecrawl-compatible)."""
    import uvicorn

    settings = get_settings()
    host = host or settings.host
    port = port or settings.port

    console.print(f"[green]Starting LocalCrawl API server[/green] at http://{host}:{port}")
    console.print("[dim]Firecrawl-compatible endpoints at /v1/*[/dim]")

    uvicorn.run(
        "localcrawl.api.server:app",
        host=host,
        port=port,
        reload=reload,
    )


@app.command()
def mcp():
    """Start the MCP server for agent integration."""
    console.print("[green]Starting LocalCrawl MCP server[/green]")
    from .mcp.server import run_mcp_server
    _run_async(run_mcp_server())


if __name__ == "__main__":
    app()
