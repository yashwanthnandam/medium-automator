"""Pydantic models for parsed articles, their content blocks, and publish history rows."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, Field


class InlineRun(BaseModel):
    """A run of text sharing the same inline formatting, in document order."""

    text: str
    bold: bool = False
    italic: bool = False
    code: bool = False
    link_href: str | None = None


class BlockType(str, Enum):
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    BULLET_LIST = "bullet_list"
    NUMBERED_LIST = "numbered_list"
    BLOCKQUOTE = "blockquote"
    CODE_BLOCK = "code_block"
    DIVIDER = "divider"
    IMAGE = "image"


class HeadingBlock(BaseModel):
    type: Literal[BlockType.HEADING] = BlockType.HEADING
    # Medium only offers two heading sizes; source_level records the original h1-h6.
    level: Literal[1, 2]
    source_level: int
    runs: list[InlineRun]


class ParagraphBlock(BaseModel):
    type: Literal[BlockType.PARAGRAPH] = BlockType.PARAGRAPH
    runs: list[InlineRun]


class BulletListBlock(BaseModel):
    type: Literal[BlockType.BULLET_LIST] = BlockType.BULLET_LIST
    items: list[list[InlineRun]]


class NumberedListBlock(BaseModel):
    type: Literal[BlockType.NUMBERED_LIST] = BlockType.NUMBERED_LIST
    items: list[list[InlineRun]]


class BlockquoteBlock(BaseModel):
    type: Literal[BlockType.BLOCKQUOTE] = BlockType.BLOCKQUOTE
    lines: list[list[InlineRun]]


class CodeBlock(BaseModel):
    type: Literal[BlockType.CODE_BLOCK] = BlockType.CODE_BLOCK
    code: str
    # Medium has no language picker; kept only for source/history traceability.
    language: str | None = None


class DividerBlock(BaseModel):
    type: Literal[BlockType.DIVIDER] = BlockType.DIVIDER


class ImageBlock(BaseModel):
    type: Literal[BlockType.IMAGE] = BlockType.IMAGE
    source_path: Path
    alt: str = ""
    caption: str | None = None


ContentBlock = Annotated[
    Union[
        HeadingBlock,
        ParagraphBlock,
        BulletListBlock,
        NumberedListBlock,
        BlockquoteBlock,
        CodeBlock,
        DividerBlock,
        ImageBlock,
    ],
    Field(discriminator="type"),
]


class Article(BaseModel):
    title: str
    subtitle: str | None = None
    tags: list[str] = Field(default_factory=list)
    canonical_url: str | None = None
    blocks: list[ContentBlock] = Field(default_factory=list)
    source_path: Path | None = None
    content_hash: str | None = None


class PublishStatus(str, Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    FAILED = "failed"


class PublishMode(str, Enum):
    DRAFT = "draft"
    PUBLISH = "publish"


class PublishRecord(BaseModel):
    id: int | None = None
    article_path: str
    content_hash: str
    status: PublishStatus
    mode: PublishMode
    medium_url: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime
