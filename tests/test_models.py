import pytest
from pydantic import ValidationError

from publisher.models import (
    Article,
    BlockType,
    DividerBlock,
    HeadingBlock,
    InlineRun,
    ParagraphBlock,
)


def test_heading_block_rejects_invalid_level():
    with pytest.raises(ValidationError):
        HeadingBlock(level=3, source_level=4, runs=[InlineRun(text="x")])


def test_article_blocks_discriminated_union_roundtrip():
    article = Article(
        title="T",
        blocks=[
            HeadingBlock(level=1, source_level=2, runs=[InlineRun(text="H")]),
            ParagraphBlock(runs=[InlineRun(text="P")]),
            DividerBlock(),
        ],
    )
    restored = Article.model_validate(article.model_dump(mode="json"))
    assert [b.type for b in restored.blocks] == [
        BlockType.HEADING,
        BlockType.PARAGRAPH,
        BlockType.DIVIDER,
    ]


def test_inline_run_defaults():
    run = InlineRun(text="hi")
    assert run.bold is False
    assert run.italic is False
    assert run.code is False
    assert run.link_href is None


def test_article_defaults_are_empty_not_none():
    article = Article(title="T")
    assert article.tags == []
    assert article.blocks == []
    assert article.subtitle is None
