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


def test_heading_keeps_word_boundaries_around_inline_markup(tmp_path: Path):
    """get_text(strip=True) strips each fragment then joins with nothing, turning
    'Why **code review** matters' into 'Whycode reviewmatters'."""
    md_file = tmp_path / "article.md"
    md_file.write_text(
        "---\ntitle: T\n---\n\n## Why **code review** matters *today*\n", encoding="utf-8"
    )
    heading = parse_article(md_file).blocks[0]
    assert "".join(r.text for r in heading.runs) == "Why code review matters today"


def test_heading_preserves_inline_formatting(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("---\ntitle: T\n---\n\n## Plain **bold** end\n", encoding="utf-8")
    heading = parse_article(md_file).blocks[0]
    assert [(r.text, r.bold) for r in heading.runs] == [
        ("Plain ", False),
        ("bold", True),
        (" end", False),
    ]


def test_title_and_subtitle_keep_word_boundaries(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# A *very* good title\n\n## A **bold** subtitle\n\nBody.\n", encoding="utf-8")
    article = parse_article(md_file)
    assert article.title == "A very good title"
    assert article.subtitle == "A bold subtitle"


def test_source_wrapped_paragraph_stays_one_line(tmp_path: Path):
    """A single newline is a space in Markdown; left in a run it would be typed into
    Medium's editor as an Enter keypress, splitting the paragraph mid-sentence."""
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\nThis sentence is wrapped\nacross two source lines.\n", encoding="utf-8")
    paragraph = parse_article(md_file).blocks[0]
    text = "".join(r.text for r in paragraph.runs)
    assert text == "This sentence is wrapped across two source lines."
    assert "\n" not in text


def test_explicit_line_break_is_preserved(tmp_path: Path):
    """A trailing-two-space <br> survives as a "\\n" the driver turns into Shift+Enter,
    and the space that followed it in the source is not left dangling."""
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\nLine one  \nLine two\n", encoding="utf-8")
    paragraph = parse_article(md_file).blocks[0]
    assert "".join(r.text for r in paragraph.runs) == "Line one\nLine two"


def test_paragraph_edges_are_trimmed(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\n**Bold** start and *italic* end\n", encoding="utf-8")
    paragraph = parse_article(md_file).blocks[0]
    assert paragraph.runs[0].text == "Bold"
    assert paragraph.runs[0].bold
    assert paragraph.runs[-1].text == " end"


def test_nested_list_items_are_flattened_not_concatenated(tmp_path: Path):
    """Walking the <li> wholesale ran 'Parent' and 'Child' together as 'ParentChild'."""
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\n* Parent\n    * Child one\n    * Child two\n* Second\n", encoding="utf-8")
    bullet = parse_article(md_file).blocks[0]
    assert ["".join(r.text for r in item) for item in bullet.items] == [
        "Parent",
        "Child one",
        "Child two",
        "Second",
    ]


def test_image_beside_text_is_kept_as_its_own_block(tmp_path: Path):
    """An <img> sharing a paragraph with prose used to be dropped entirely."""
    image_path = tmp_path / "pic.png"
    image_path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\nSee ![alt](pic.png) here.\n", encoding="utf-8")
    blocks = parse_article(md_file).blocks
    assert [b.type.value for b in blocks] == ["image", "paragraph"]
    assert blocks[0].source_path == image_path.resolve()
    assert "".join(r.text for r in blocks[1].runs) == "See here."


def test_inline_code_run_is_marked(tmp_path: Path):
    md_file = tmp_path / "article.md"
    md_file.write_text("# T\n\nUse the `--force` flag.\n", encoding="utf-8")
    paragraph = parse_article(md_file).blocks[0]
    assert any(r.code and r.text == "--force" for r in paragraph.runs)


def test_table_becomes_one_list_item_per_row(tmp_path: Path):
    """Falling through to the unsupported-tag path ran every cell in the table together
    into a single paragraph, losing the row structure."""
    md_file = tmp_path / "article.md"
    md_file.write_text(
        "---\ntitle: T\n---\n\n| Name | Age |\n| --- | --- |\n| Alice | 30 |\n| Bob | 25 |\n",
        encoding="utf-8",
    )
    block = parse_article(md_file).blocks[0]
    assert block.type.value == "bullet_list"
    assert ["".join(r.text for r in item) for item in block.items] == [
        "Name -- Age",
        "Alice -- 30",
        "Bob -- 25",
    ]
