"""Parse a Markdown article file into the :class:`~publisher.models.Article` block model.

Pipeline: read file -> split YAML frontmatter -> markdown -> HTML -> BeautifulSoup ->
extract title/subtitle -> walk remaining top-level tags into ContentBlocks.
"""

from __future__ import annotations

import json
from pathlib import Path

import markdown as md
import yaml
from bs4 import BeautifulSoup, NavigableString, Tag

from publisher import image_handler
from publisher.logger import get_logger
from publisher.models import (
    Article,
    BlockquoteBlock,
    BulletListBlock,
    CodeBlock,
    ContentBlock,
    DividerBlock,
    HeadingBlock,
    ImageBlock,
    InlineRun,
    NumberedListBlock,
    ParagraphBlock,
)
from publisher.utils import sha256_hexdigest, truncate_tags

logger = get_logger("markdown_parser")

_MD_EXTENSIONS = ["fenced_code", "sane_lists", "tables"]
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HEADING_LEVEL_MAP = {"h2": 1, "h3": 2, "h4": 2, "h5": 2, "h6": 2}


class MarkdownParseError(ValueError):
    """Raised when an article can't be parsed into a valid Article (e.g. no title)."""


def split_frontmatter(raw_text: str) -> tuple[dict, str]:
    """Extract a leading ``---`` YAML block; returns (metadata, remaining_markdown)."""
    if not raw_text.startswith("---"):
        return {}, raw_text
    lines = raw_text.split("\n")
    if lines[0].strip() != "---":
        return {}, raw_text
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            frontmatter_text = "\n".join(lines[1:i])
            remaining = "\n".join(lines[i + 1 :])
            metadata = yaml.safe_load(frontmatter_text) or {}
            if not isinstance(metadata, dict):
                raise MarkdownParseError("Frontmatter must be a YAML mapping")
            return metadata, remaining
    return {}, raw_text


def markdown_to_html(body: str) -> str:
    """Convert the Markdown body (frontmatter already stripped) to an HTML fragment."""
    return md.markdown(body, extensions=_MD_EXTENSIONS)


def extract_title_and_subtitle(soup: BeautifulSoup, frontmatter: dict) -> tuple[str, str | None]:
    """Determine title/subtitle and mutate ``soup`` to remove the nodes they consumed.

    Frontmatter ``title``/``subtitle`` win if present. The document's first ``<h1>``,
    if any, is always removed from the tree (it would otherwise duplicate Medium's own
    Title field). If no frontmatter subtitle was given and the node immediately
    following that ``<h1>`` is a single-paragraph blockquote or an ``<h2>``, it is
    consumed as the subtitle too; a multi-paragraph blockquote there is left alone and
    parsed as a normal body blockquote instead.
    """
    title = frontmatter.get("title")
    subtitle = frontmatter.get("subtitle")

    h1 = soup.find("h1")
    if title is None:
        if h1 is None:
            raise MarkdownParseError(
                "Article has no title: no leading '# Heading' and no frontmatter 'title'"
            )
        title = h1.get_text(strip=True)

    if h1 is not None:
        next_sibling = h1.find_next_sibling()
        h1.decompose()
        if subtitle is None and next_sibling is not None:
            if next_sibling.name == "blockquote" and len(next_sibling.find_all("p", recursive=False)) <= 1:
                subtitle = next_sibling.get_text(strip=True)
                next_sibling.decompose()
            elif next_sibling.name == "h2":
                subtitle = next_sibling.get_text(strip=True)
                next_sibling.decompose()

    return title, subtitle


def walk_blocks(soup: BeautifulSoup, base_dir: Path) -> list[ContentBlock]:
    """Walk the remaining top-level tags in document order into a list of ContentBlocks."""
    blocks: list[ContentBlock] = []
    tags = soup.find_all(recursive=False)
    i = 0
    while i < len(tags):
        tag = tags[i]
        next_tag = tags[i + 1] if i + 1 < len(tags) else None
        block, consumed_next = _dispatch(tag, next_tag, base_dir)
        if block is not None:
            blocks.append(block)
        i += 2 if consumed_next else 1
    return blocks


def _dispatch(tag: Tag, next_tag: Tag | None, base_dir: Path) -> tuple[ContentBlock | None, bool]:
    name = tag.name

    if name in _HEADING_TAGS:
        return _build_heading(tag), False

    if name == "p":
        img = tag.find("img")
        if img is not None and not tag.get_text(strip=True):
            caption, consumed = _extract_image_caption(img, next_tag)
            return _build_image(img, base_dir, caption), consumed
        return _build_paragraph(tag), False

    if name == "ul":
        return _build_list(tag, ordered=False), False

    if name == "ol":
        return _build_list(tag, ordered=True), False

    if name == "blockquote":
        return _build_blockquote(tag), False

    if name == "pre":
        return _build_code_block(tag), False

    if name == "hr":
        return DividerBlock(), False

    logger.warning("Skipping unsupported top-level tag <%s>; degrading to plain text", name)
    text = tag.get_text(strip=True)
    if not text:
        return None, False
    return ParagraphBlock(runs=[InlineRun(text=text)]), False


def _extract_image_caption(img: Tag, next_tag: Tag | None) -> tuple[str | None, bool]:
    """Caption from the ![alt](src "title") syntax wins; else a following italic-only <p>."""
    title = img.get("title")
    if title:
        return title, False
    if next_tag is not None and next_tag.name == "p":
        em = next_tag.find("em")
        if em is not None and next_tag.get_text(strip=True) == em.get_text(strip=True):
            return em.get_text(strip=True), True
    return None, False


def _build_heading(tag: Tag) -> HeadingBlock:
    source_level = int(tag.name[1])
    level = _HEADING_LEVEL_MAP.get(tag.name, 1)
    text = tag.get_text(strip=True)
    if source_level >= 4:
        logger.warning("Downgrading <h%d> %r to Medium's smaller heading size", source_level, text)
    return HeadingBlock(level=level, source_level=source_level, runs=[InlineRun(text=text)])


def _build_paragraph(tag: Tag) -> ParagraphBlock:
    return ParagraphBlock(runs=_parse_inline_runs(tag))


def _build_list(tag: Tag, ordered: bool) -> BulletListBlock | NumberedListBlock:
    items = [_parse_inline_runs(li) for li in tag.find_all("li", recursive=False)]
    return NumberedListBlock(items=items) if ordered else BulletListBlock(items=items)


def _build_blockquote(tag: Tag) -> BlockquoteBlock:
    paragraphs = tag.find_all("p", recursive=False)
    if not paragraphs:
        return BlockquoteBlock(lines=[_parse_inline_runs(tag)])
    return BlockquoteBlock(lines=[_parse_inline_runs(p) for p in paragraphs])


def _build_code_block(tag: Tag) -> CodeBlock:
    code_tag = tag.find("code")
    language = None
    if code_tag is not None:
        for css_class in code_tag.get("class", []):
            if css_class.startswith("language-"):
                language = css_class[len("language-") :]
                break
        code_text = code_tag.get_text()
    else:
        code_text = tag.get_text()
    if code_text.endswith("\n"):
        code_text = code_text[:-1]
    return CodeBlock(code=code_text, language=language)


def _build_image(img: Tag, base_dir: Path, caption: str | None) -> ImageBlock:
    src = img.get("src", "")
    alt = img.get("alt") or ""
    source_path = image_handler.resolve_image_path(src, base_dir)
    image_handler.validate_image(source_path)
    return ImageBlock(source_path=source_path, alt=alt, caption=caption)


def _parse_inline_runs(tag: Tag) -> list[InlineRun]:
    runs: list[InlineRun] = []
    _walk_inline(tag, bold=False, italic=False, code=False, link_href=None, runs=runs)
    return _merge_adjacent_runs(runs)


def _walk_inline(
    node: Tag,
    bold: bool,
    italic: bool,
    code: bool,
    link_href: str | None,
    runs: list[InlineRun],
) -> None:
    for child in node.children:
        if isinstance(child, NavigableString):
            text = str(child)
            if text:
                runs.append(InlineRun(text=text, bold=bold, italic=italic, code=code, link_href=link_href))
            continue

        name = child.name
        if name in ("strong", "b"):
            _walk_inline(child, True, italic, code, link_href, runs)
        elif name in ("em", "i"):
            _walk_inline(child, bold, True, code, link_href, runs)
        elif name == "code":
            _walk_inline(child, bold, italic, True, link_href, runs)
        elif name == "a":
            _walk_inline(child, bold, italic, code, child.get("href"), runs)
        elif name == "br":
            runs.append(InlineRun(text="\n", bold=bold, italic=italic, code=code, link_href=link_href))
        else:
            _walk_inline(child, bold, italic, code, link_href, runs)


def _merge_adjacent_runs(runs: list[InlineRun]) -> list[InlineRun]:
    merged: list[InlineRun] = []
    for run in runs:
        if merged and _same_style(merged[-1], run):
            merged[-1] = merged[-1].model_copy(update={"text": merged[-1].text + run.text})
        else:
            merged.append(run)
    return merged


def _same_style(a: InlineRun, b: InlineRun) -> bool:
    return (a.bold, a.italic, a.code, a.link_href) == (b.bold, b.italic, b.code, b.link_href)


def compute_content_hash(article: Article) -> str:
    """Hash the article's content only -- not its file path or any timestamp -- so
    dedup/resume logic keys purely on whether the article's meaning has changed."""
    payload = article.model_dump(exclude={"source_path", "content_hash"}, mode="json")
    encoded = json.dumps(payload, sort_keys=True).encode("utf-8")
    return sha256_hexdigest(encoded)


def parse_article(path: str | Path) -> Article:
    """Full pipeline: read ``path`` and return a fully-populated, hashed Article."""
    path = Path(path)
    raw_text = path.read_text(encoding="utf-8")
    frontmatter, body = split_frontmatter(raw_text)

    html = markdown_to_html(body)
    soup = BeautifulSoup(html, "html.parser")

    title, subtitle = extract_title_and_subtitle(soup, frontmatter)
    blocks = walk_blocks(soup, path.parent)

    tags = truncate_tags(list(frontmatter.get("tags") or []))
    canonical_url = frontmatter.get("canonical_url")

    article = Article(
        title=title,
        subtitle=subtitle,
        tags=tags,
        canonical_url=canonical_url,
        blocks=blocks,
        source_path=path,
    )
    article.content_hash = compute_content_hash(article)
    return article
