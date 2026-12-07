"""Tests for HTML to markdown conversion."""

from localcrawl.utils.html_to_md import (
    extract_metadata,
    extract_title,
    html_to_markdown,
)


class TestHtmlToMarkdown:
    def test_basic_conversion(self):
        html = "<h1>Title</h1><p>Paragraph text</p>"
        md = html_to_markdown(html)
        assert "# Title" in md
        assert "Paragraph text" in md

    def test_strips_scripts(self):
        html = "<script>alert('xss')</script><p>Content</p>"
        md = html_to_markdown(html)
        assert "alert" not in md
        assert "Content" in md

    def test_strips_styles(self):
        html = "<style>body { color: red; }</style><p>Content</p>"
        md = html_to_markdown(html)
        assert "color" not in md
        assert "Content" in md

    def test_links(self):
        html = '<a href="https://example.com">Link</a>'
        md = html_to_markdown(html)
        assert "https://example.com" in md
        assert "Link" in md

    def test_lists(self):
        html = "<ul><li>Item 1</li><li>Item 2</li></ul>"
        md = html_to_markdown(html)
        assert "Item 1" in md
        assert "Item 2" in md

    def test_only_main_content(self):
        html = """
        <html><body>
        <nav>Navigation</nav>
        <main><article><p>Main content here</p></article></main>
        <footer>Footer</footer>
        </body></html>
        """
        md = html_to_markdown(html, only_main_content=True)
        assert "Main content here" in md

    def test_exclude_tags(self):
        html = "<div>Keep</div><aside>Remove</aside>"
        md = html_to_markdown(html, exclude_tags=["aside"])
        assert "Keep" in md
        assert "Remove" not in md

    def test_code_blocks(self):
        html = "<pre><code>print('hello')</code></pre>"
        md = html_to_markdown(html)
        assert "print" in md


class TestExtractTitle:
    def test_title_tag(self):
        html = "<html><head><title>Page Title</title></head></html>"
        assert extract_title(html) == "Page Title"

    def test_h1_fallback(self):
        html = "<html><body><h1>Heading Title</h1></body></html>"
        assert extract_title(html) == "Heading Title"

    def test_og_title(self):
        html = '<html><head><meta property="og:title" content="OG Title"></head></html>'
        assert extract_title(html) == "OG Title"

    def test_no_title(self):
        html = "<html><body><p>No title</p></body></html>"
        assert extract_title(html) is None


class TestExtractMetadata:
    def test_basic_metadata(self):
        html = """
        <html><head>
        <title>Test Page</title>
        <meta name="description" content="A test page">
        <meta name="keywords" content="test, page">
        <meta property="og:title" content="OG Test">
        </head></html>
        """
        meta = extract_metadata(html, "https://example.com")
        assert meta["title"] == "Test Page"
        assert meta["description"] == "A test page"
        assert meta["keywords"] == "test, page"
        assert meta["og:title"] == "OG Test"
        assert meta["url"] == "https://example.com"

    def test_language_from_html_tag(self):
        html = '<html lang="en"><head><title>Test</title></head></html>'
        meta = extract_metadata(html)
        assert meta["language"] == "en"
