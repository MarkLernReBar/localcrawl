"""Tests for extractors (emails, phones, links)."""

from localcrawl.utils.extractors import (
    extract_emails,
    extract_images,
    extract_internal_links,
    extract_links,
    extract_phones,
)


class TestExtractEmails:
    def test_basic_email(self):
        emails = extract_emails("Contact us at test@example.com")
        assert "test@example.com" in emails

    def test_multiple_emails(self):
        emails = extract_emails("test@example.com and other@test.org")
        assert "test@example.com" in emails
        assert "other@test.org" in emails

    def test_deduplication(self):
        emails = extract_emails("test@example.com test@example.com")
        assert len(emails) == 1

    def test_no_emails(self):
        emails = extract_emails("No emails here")
        assert len(emails) == 0


class TestExtractPhones:
    def test_basic_phone(self):
        phones = extract_phones("Call us at 555-123-4567")
        assert len(phones) > 0

    def test_international(self):
        phones = extract_phones("Call +1-555-123-4567")
        assert len(phones) > 0


class TestExtractLinks:
    def test_basic_links(self):
        html = '<a href="https://example.com">Example</a>'
        links = extract_links(html)
        assert "https://example.com" in links

    def test_relative_links(self):
        html = '<a href="/page">Page</a>'
        links = extract_links(html, "https://example.com")
        assert "https://example.com/page" in links

    def test_skip_anchor_links(self):
        html = '<a href="#section">Section</a>'
        links = extract_links(html)
        assert len(links) == 0

    def test_skip_javascript(self):
        html = '<a href="javascript:void(0)">Click</a>'
        links = extract_links(html)
        assert len(links) == 0

    def test_skip_mailto(self):
        html = '<a href="mailto:test@example.com">Email</a>'
        links = extract_links(html)
        assert len(links) == 0


class TestExtractInternalLinks:
    def test_internal_only(self):
        html = '<a href="https://example.com/page">Internal</a><a href="https://other.com">External</a>'
        links = extract_internal_links(html, "https://example.com")
        assert "https://example.com/page" in links
        assert "https://other.com" not in links


class TestExtractImages:
    def test_basic_images(self):
        html = '<img src="https://example.com/img.png">'
        images = extract_images(html)
        assert "https://example.com/img.png" in images

    def test_data_src(self):
        html = '<img data-src="https://example.com/lazy.png">'
        images = extract_images(html)
        assert "https://example.com/lazy.png" in images
