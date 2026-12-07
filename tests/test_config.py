"""Tests for config module."""

from localcrawl.config import CrawlOptions, ScrapeOptions, get_settings, reload_settings


class TestSettings:
    def test_default_settings(self):
        settings = reload_settings()
        assert settings.host == "0.0.0.0"
        assert settings.port == 8000
        assert settings.max_concurrency == 10
        assert settings.search_backend == "duckduckgo"

    def test_cached_settings(self):
        s1 = get_settings()
        s2 = get_settings()
        assert s1 is s2


class TestScrapeOptions:
    def test_defaults(self):
        opts = ScrapeOptions()
        assert opts.formats == ["markdown"]
        assert opts.only_main_content is False
        assert opts.wait_for == 0

    def test_custom(self):
        opts = ScrapeOptions(
            formats=["markdown", "html"],
            only_main_content=True,
            wait_for=2000,
        )
        assert opts.formats == ["markdown", "html"]
        assert opts.only_main_content is True
        assert opts.wait_for == 2000


class TestCrawlOptions:
    def test_defaults(self):
        opts = CrawlOptions()
        assert opts.limit == 50
        assert opts.max_depth == 3
        assert opts.delay == 0

    def test_custom(self):
        opts = CrawlOptions(
            limit=100,
            max_depth=5,
            include_paths=["/docs"],
            exclude_paths=["/blog"],
        )
        assert opts.limit == 100
        assert opts.max_depth == 5
        assert opts.include_paths == ["/docs"]
        assert opts.exclude_paths == ["/blog"]
