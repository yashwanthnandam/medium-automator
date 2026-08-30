"""URL import: HTML extraction and the Markdown it hands to the parser."""

from __future__ import annotations

from pathlib import Path

from publisher.markdown_parser import parse_article
from publisher.url_importer import extract_main_content, html_to_markdown, import_from_url


_PAGE = """
<html><head><title>An Imported Post</title></head><body>
<nav>site nav</nav>
<article>
  <h2>First Real Section</h2>
  <p>Some body text with a <a href="/relative">relative link</a>. This fixture has to
  carry more than _MIN_TEXT_LENGTH_FOR_STATIC_FETCH characters of visible text, or the
  importer decides the page is JS-rendered and re-fetches it with a real browser.</p>
  <h2>Second Section</h2>
  <p>More text, again long enough that the static-fetch path is the one under test here
  rather than the browser-rendering fallback beside it.</p>
</article>
<footer>site footer</footer>
</body></html>
"""


def test_extract_main_content_prefers_article_and_strips_chrome():
    content = extract_main_content(_PAGE)
    text = content.get_text()
    assert "First Real Section" in text
    assert "site nav" not in text
    assert "site footer" not in text


def test_relative_links_are_made_absolute(tmp_path: Path):
    content = extract_main_content(_PAGE)
    markdown = html_to_markdown(content, tmp_path, base_url="https://example.com/posts/x")
    assert "https://example.com/relative" in markdown


def test_imported_article_keeps_its_first_heading(tmp_path: Path, monkeypatch):
    """A redundant leading '# title' made the parser consume the next heading as a
    subtitle, losing the imported article's first real section."""
    monkeypatch.setattr("publisher.url_importer.fetch_html", lambda url, timeout=15.0: _PAGE)

    path = import_from_url("https://example.com/posts/x", tmp_path)
    article = parse_article(path)

    assert article.title == "An Imported Post"
    assert article.subtitle is None
    assert article.canonical_url == "https://example.com/posts/x"
    headings = ["".join(r.text for r in b.runs) for b in article.blocks if b.type.value == "heading"]
    assert headings == ["First Real Section", "Second Section"]


def test_in_article_header_survives_chrome_stripping():
    """Chrome is stripped after the container is chosen: stripping <header> across the
    whole document first also removed the post's own title/byline header."""
    page = """
    <html><body>
    <header>site banner</header>
    <article>
      <header><h2>The Post Title</h2></header>
      <p>Body text that is long enough to look like real article content rather than
      an empty shell, so the extraction heuristic has something to choose.</p>
    </article>
    <footer>site footer</footer>
    </body></html>
    """
    text = extract_main_content(page).get_text()
    assert "The Post Title" in text
    assert "site banner" not in text
    assert "site footer" not in text
