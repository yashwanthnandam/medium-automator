from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from publisher.markdown_parser import (
    MarkdownParseError,
    extract_title_and_subtitle,
    markdown_to_html,
    parse_article,
    split_frontmatter,
)


def _soup(markdown_text: str) -> BeautifulSoup:
    return BeautifulSoup(markdown_to_html(markdown_text), "html.parser")


def test_split_frontmatter_extracts_yaml_block():
    raw = "---\ntitle: Hello\ntags: [a, b]\n---\n\nBody text\n"
    metadata, body = split_frontmatter(raw)
    assert metadata == {"title": "Hello", "tags": ["a", "b"]}
    assert body.strip() == "Body text"


def test_split_frontmatter_no_block_returns_empty_metadata():
    raw = "# Just a heading\n\nSome text.\n"
    metadata, body = split_frontmatter(raw)
    assert metadata == {}
    assert body == raw


def test_extract_title_from_h1_when_no_frontmatter():
    soup = _soup("# My Title\n\nSome paragraph.")
    title, subtitle = extract_title_and_subtitle(soup, {})
    assert title == "My Title"
    assert subtitle is None
    assert soup.find("h1") is None


def test_extract_title_prefers_frontmatter_but_still_removes_h1():
    soup = _soup("# Redundant Heading\n\nBody.")
    title, _ = extract_title_and_subtitle(soup, {"title": "Frontmatter Title"})
    assert title == "Frontmatter Title"
    assert soup.find("h1") is None


def test_extract_subtitle_from_following_blockquote():
    soup = _soup("# Title\n\n> A subtitle line\n\nBody paragraph.")
    _, subtitle = extract_title_and_subtitle(soup, {})
    assert subtitle == "A subtitle line"
    assert soup.find("blockquote") is None


def test_extract_subtitle_from_following_h2():
    soup = _soup("# Title\n\n## A subtitle heading\n\nBody paragraph.")
    _, subtitle = extract_title_and_subtitle(soup, {})
    assert subtitle == "A subtitle heading"


def test_no_title_raises():
    soup = _soup("Just a paragraph, no heading at all.")
    with pytest.raises(MarkdownParseError):
        extract_title_and_subtitle(soup, {})


def test_parse_article_bold_italic_link(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text(
        "# T\n\nSome **bold** and *italic* and a [link](https://example.com) here.\n",
        encoding="utf-8",
    )
    article = parse_article(md_file)
    runs = [(r.text, r.bold, r.italic, r.link_href) for r in article.blocks[0].runs]
    assert ("bold", True, False, None) in runs
    assert ("italic", False, True, None) in runs
    assert any(r[3] == "https://example.com" for r in runs)


def test_parse_article_lists(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\n* one\n* two\n\n1. first\n2. second\n", encoding="utf-8")
    article = parse_article(md_file)
    bullet, numbered = article.blocks[0], article.blocks[1]

    assert bullet.type.value == "bullet_list"
    assert ["".join(r.text for r in item) for item in bullet.items] == ["one", "two"]

    assert numbered.type.value == "numbered_list"
    assert ["".join(r.text for r in item) for item in numbered.items] == ["first", "second"]


def test_parse_article_blockquote_multi_paragraph(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\n> line one\n>\n> line two\n", encoding="utf-8")
    article = parse_article(md_file)
    quote = article.blocks[0]
    assert quote.type.value == "blockquote"
    assert len(quote.lines) == 2


def test_parse_article_code_block_with_language(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\n```python\nprint('hi')\n```\n", encoding="utf-8")
    article = parse_article(md_file)
    code = article.blocks[0]
    assert code.type.value == "code_block"
    assert code.language == "python"
    assert code.code == "print('hi')"


def test_parse_article_horizontal_rule(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\nBefore.\n\n---\n\nAfter.\n", encoding="utf-8")
    article = parse_article(md_file)
    assert "divider" in [b.type.value for b in article.blocks]


def test_parse_article_image_and_caption(tmp_path: Path):
    image_path = tmp_path / "pic.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    md_file = tmp_path / "article.md"
    md_file.write_text('# T\n\n![alt text](pic.png "a caption")\n', encoding="utf-8")
    article = parse_article(md_file)
    image = article.blocks[0]
    assert image.type.value == "image"
    assert image.alt == "alt text"
    assert image.caption == "a caption"
    assert image.source_path == image_path.resolve()


def test_parse_article_frontmatter_tags_truncated_and_canonical_url(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text(
        "---\ntitle: T\ntags: [a, b, c, d, e, f]\ncanonical_url: https://example.com/orig\n---\n\nBody.\n",
        encoding="utf-8",
    )
    article = parse_article(md_file)
    assert article.canonical_url == "https://example.com/orig"
    assert len(article.tags) == 5


def test_content_hash_stable_for_identical_content_different_path(tmp_path: Path):
    text = "# T\n\nSame body.\n"
    f1, f2 = tmp_path / "a.md", tmp_path / "b.md"
    f1.write_text(text, encoding="utf-8")
    f2.write_text(text, encoding="utf-8")
    assert parse_article(f1).content_hash == parse_article(f2).content_hash


def test_content_hash_changes_with_content(tmp_path: Path):
    f = tmp_path / "a.md"
    f.write_text("# T\n\nOriginal.\n", encoding="utf-8")
    first_hash = parse_article(f).content_hash
    f.write_text("# T\n\nEdited.\n", encoding="utf-8")
    second_hash = parse_article(f).content_hash
    assert first_hash != second_hash
