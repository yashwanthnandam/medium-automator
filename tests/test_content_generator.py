from pathlib import Path

from publisher.content_generator import extract_title, write_generated_article


def test_extract_title_from_frontmatter():
    text = "---\ntitle: My Great Topic\ntags: [a, b]\n---\n\nBody.\n"
    assert extract_title(text) == "My Great Topic"


def test_extract_title_from_heading_when_no_frontmatter():
    text = "# A Heading Title\n\nBody.\n"
    assert extract_title(text) == "A Heading Title"


def test_extract_title_falls_back_when_nothing_found():
    assert extract_title("Just a paragraph, no title anywhere.") == "generated-article"


def test_write_generated_article_creates_slugged_file(tmp_path: Path):
    text = "---\ntitle: A Test Topic!\n---\n\nBody.\n"
    path = write_generated_article(text, tmp_path)
    assert path == tmp_path / "a-test-topic" / "article.md"
    assert path.read_text(encoding="utf-8") == text
