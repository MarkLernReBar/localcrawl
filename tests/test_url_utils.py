"""Tests for URL utilities."""

from localcrawl.utils.url_utils import (
    is_same_domain,
    is_valid_url,
    matches_path,
    normalize_url,
    resolve_url,
    should_include,
    url_to_filename,
)


class TestNormalizeUrl:
    def test_removes_fragment(self):
        assert normalize_url("https://example.com/page#section") == "https://example.com/page"

    def test_normalizes_path(self):
        assert normalize_url("https://example.com//page") == "https://example.com/page"

    def test_empty_path_becomes_root(self):
        assert normalize_url("https://example.com") == "https://example.com/"

    def test_preserves_query(self):
        result = normalize_url("https://example.com/page?a=1&b=2")
        assert "a=1" in result and "b=2" in result


class TestIsSameDomain:
    def test_same_domain(self):
        assert is_same_domain("https://example.com/page", "https://example.com/")

    def test_subdomain(self):
        assert is_same_domain("https://sub.example.com/page", "https://example.com/")

    def test_different_domain(self):
        assert not is_same_domain("https://other.com/page", "https://example.com/")


class TestIsValidUrl:
    def test_valid_http(self):
        assert is_valid_url("http://example.com")

    def test_valid_https(self):
        assert is_valid_url("https://example.com")

    def test_invalid_scheme(self):
        assert not is_valid_url("ftp://example.com")

    def test_invalid_url(self):
        assert not is_valid_url("not a url")


class TestMatchesPath:
    def test_matches(self):
        assert matches_path("https://example.com/docs/page", ["/docs"])

    def test_no_match(self):
        assert not matches_path("https://example.com/blog/page", ["/docs"])

    def test_empty_patterns(self):
        assert not matches_path("https://example.com/docs", [])


class TestShouldInclude:
    def test_no_filters(self):
        assert should_include("https://example.com/any", [], [])

    def test_include_match(self):
        assert should_include("https://example.com/docs/page", ["/docs"], [])

    def test_include_no_match(self):
        assert not should_include("https://example.com/blog", ["/docs"], [])

    def test_exclude_match(self):
        assert not should_include("https://example.com/blog/page", [], ["/blog"])

    def test_exclude_overrides_include(self):
        assert not should_include("https://example.com/docs/blog", ["/docs"], ["/blog"])


class TestUrlToFilename:
    def test_basic(self):
        name = url_to_filename("https://example.com/page")
        assert name == "example.com-page.md"

    def test_nested_path(self):
        name = url_to_filename("https://example.com/docs/intro")
        assert "example.com" in name
        assert "docs" in name
        assert "intro" in name


class TestResolveUrl:
    def test_absolute(self):
        assert resolve_url("https://other.com/page", "https://example.com") == "https://other.com/page"

    def test_relative(self):
        assert resolve_url("/page", "https://example.com") == "https://example.com/page"

    def test_relative_with_path(self):
        assert resolve_url("sub", "https://example.com/docs/") == "https://example.com/docs/sub"
