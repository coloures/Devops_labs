"""Тесты разбора HTML (без сети)."""

from service.common.scraper import parse_html

SAMPLE = """
<!doctype html>
<html>
  <head>
    <title>Example Domain</title>
    <meta name="description" content="A tiny example page">
  </head>
  <body>
    <h1>Hello</h1>
    <a href="/about">About</a>
    <a href="https://example.com/contact">Contact</a>
    <div class="quote">
      <span class="text">To be or not to be</span>
      <small class="author">Shakespeare</small>
      <a class="tag">life</a>
    </div>
  </body>
</html>
"""


def test_parse_html_extracts_core_fields():
    result = parse_html(SAMPLE, "https://example.com/")

    assert result["title"] == "Example Domain"
    assert result["description"] == "A tiny example page"
    assert "Hello" in result["headings"]
    assert result["status_code"] == 200


def test_parse_html_resolves_relative_links():
    result = parse_html(SAMPLE, "https://example.com/")
    hrefs = {link["href"] for link in result["links"]}

    assert "https://example.com/about" in hrefs
    assert "https://example.com/contact" in hrefs


def test_parse_html_extracts_quotes_when_present():
    result = parse_html(SAMPLE, "https://example.com/")

    assert result["quotes_count"] == 1
    assert result["quotes"][0]["author"] == "Shakespeare"
    assert result["quotes"][0]["tags"] == ["life"]


def test_parse_html_without_quotes_has_no_quote_key():
    result = parse_html("<html><head><title>x</title></head><body>hi</body></html>", "https://x/")

    assert "quotes" not in result
    assert result["text_length"] > 0


def test_next_page_href_finds_link():
    from service.common.scraper import _next_page_href

    assert _next_page_href('<li class="next"><a href="/page/2/">Next</a></li>') == "/page/2/"
    assert _next_page_href('<a rel="next" href="/page/3/">далее</a>') == "/page/3/"


def test_next_page_href_returns_none_without_link():
    from service.common.scraper import _next_page_href

    assert _next_page_href("<html><body>no pagination here</body></html>") is None
