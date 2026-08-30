from pathlib import Path

import pytest

from publisher.content_generator import (
    extract_title,
    normalize_generated_markdown,
    strip_code_fence,
    write_generated_article,
)
from publisher.markdown_parser import parse_article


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


def test_strip_code_fence_unwraps_a_whole_document_fence():
    """Chat models routinely wrap a whole reply in ```markdown. Left alone, the entire
    article parses as one code block with no title, and publishing fails outright."""
    text = "```markdown\n---\ntitle: T\n---\n\nBody.\n```"
    assert strip_code_fence(text).startswith("---\ntitle: T")


def test_strip_code_fence_leaves_a_partial_fence_alone():
    text = "---\ntitle: T\n---\n\nIntro.\n\n```python\nprint('hi')\n```\n\nOutro."
    assert strip_code_fence(text) == text.strip()


def test_normalize_synthesizes_frontmatter_from_a_heading():
    text = "# Real Title\n\nBody paragraph."
    out = normalize_generated_markdown(text, fallback_title="topic")
    assert out.startswith("---\n")
    assert "title: Real Title" in out
    assert "# Real Title" in out


def test_normalize_falls_back_to_the_topic_when_there_is_no_title():
    out = normalize_generated_markdown("Just prose, no title.", fallback_title="my topic")
    assert "title: my topic" in out


def test_normalize_leaves_valid_frontmatter_untouched():
    text = "---\ntitle: T\n---\n\nBody."
    assert normalize_generated_markdown(text, fallback_title="x") == text


def test_normalize_rejects_an_empty_reply():
    with pytest.raises(ValueError):
        normalize_generated_markdown("   ", fallback_title="x")


def test_normalized_output_always_parses(tmp_path: Path):
    """The contract this module owes the rest of the app: whatever the model returns,
    parse_article() can read it."""
    for raw in (
        "```markdown\n# Fenced Title\n\nBody.\n```",
        "# Bare Heading\n\nBody.",
        "Prose with no title at all.",
        "---\ntitle: Proper\n---\n\nBody.",
    ):
        path = write_generated_article(
            normalize_generated_markdown(raw, fallback_title="fallback topic"), tmp_path
        )
        assert parse_article(path).title


def test_write_generated_article_does_not_clobber_an_existing_article(tmp_path: Path):
    first = write_generated_article("---\ntitle: Same Topic\n---\n\nFirst.\n", tmp_path)
    second = write_generated_article("---\ntitle: Same Topic\n---\n\nSecond.\n", tmp_path)

    assert first != second
    assert "First." in first.read_text(encoding="utf-8")
    assert "Second." in second.read_text(encoding="utf-8")
