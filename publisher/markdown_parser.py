"""Parse a Markdown article file into the :class:`~publisher.models.Article` block model.

Pipeline: read file -> split YAML frontmatter -> markdown -> HTML -> BeautifulSoup ->
extract title/subtitle -> walk remaining top-level tags into ContentBlocks.
"""

from __future__ import annotations

import json
import re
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
# Markdown treats a single newline inside a paragraph as a space, so source-wrapped
# lines must be collapsed before they reach the editor: page.keyboard.type() sends a
# literal "\n" as an Enter keypress, which would split the paragraph mid-sentence.
_WHITESPACE_RE = re.compile(r"\s+")
_NESTED_LIST_TAGS = ("ul", "ol")
_TABLE_CELL_TAGS = ("th", "td")
# Medium has no table block; a row reads best as one list item with its cells joined.
_TABLE_CELL_SEPARATOR = " -- "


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


def clean_text(node: Tag | NavigableString) -> str:
    """Readable plain text for a node: newlines and runs of spaces collapse to one space.

    ``Tag.get_text(strip=True)`` strips each text fragment *individually* and joins them
    with nothing, so ``<h2>Why <b>code review</b> matters</h2>`` collapses to
    ``'Whycode reviewmatters'``. Normalizing the untouched ``get_text()`` instead keeps
    the word boundaries that surround inline markup.
    """
    return _WHITESPACE_RE.sub(" ", node.get_text()).strip()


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
        title = clean_text(h1)
        if not title:
            raise MarkdownParseError("Article's leading '# Heading' is empty")

    if h1 is not None:
        next_sibling = h1.find_next_sibling()
        h1.decompose()
        if subtitle is None and next_sibling is not None:
            if next_sibling.name == "blockquote" and len(next_sibling.find_all("p", recursive=False)) <= 1:
                subtitle = clean_text(next_sibling)
                next_sibling.decompose()
            elif next_sibling.name == "h2":
                subtitle = clean_text(next_sibling)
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
        produced, consumed_next = _dispatch(tag, next_tag, base_dir)
        blocks.extend(produced)
        i += 2 if consumed_next else 1
    return blocks


def _dispatch(tag: Tag, next_tag: Tag | None, base_dir: Path) -> tuple[list[ContentBlock], bool]:
    """Turn one top-level tag into zero or more ContentBlocks.

    Returns ``(blocks, consumed_next)``; ``consumed_next`` tells the caller that
    ``next_tag`` was folded into this block (currently only an image's caption
    paragraph) and must not be visited again.
    """
    name = tag.name

    if name in _HEADING_TAGS:
        return [_build_heading(tag)], False

    if name == "p":
        return _dispatch_paragraph(tag, next_tag, base_dir)

    if name == "ul":
        return [_build_list(tag, ordered=False)], False

    if name == "ol":
        return [_build_list(tag, ordered=True)], False

    if name == "blockquote":
        return [_build_blockquote(tag)], False

    if name == "pre":
        return [_build_code_block(tag)], False

    if name == "hr":
        return [DividerBlock()], False

    if name == "table":
        return _build_table(tag), False

    logger.warning("Skipping unsupported top-level tag <%s>; degrading to plain text", name)
    text = clean_text(tag)
    if not text:
        return [], False
    return [ParagraphBlock(runs=[InlineRun(text=text)])], False


def _dispatch_paragraph(
    tag: Tag, next_tag: Tag | None, base_dir: Path
) -> tuple[list[ContentBlock], bool]:
    """A ``<p>`` is an image block, a text block, or -- when Markdown put an inline
    image beside prose -- both: the image is emitted as its own block *before* the
    text rather than being silently dropped along with its file."""
    images = tag.find_all("img")
    if not images:
        return [_build_paragraph(tag)], False

    text_runs = _parse_inline_runs(tag)
    if not text_runs:
        # A lone image paragraph: the only case that can also claim a caption.
        caption, consumed = _extract_image_caption(images[0], next_tag)
        blocks: list[ContentBlock] = [_build_image(images[0], base_dir, caption)]
        blocks.extend(_build_image(img, base_dir, None) for img in images[1:])
        return blocks, consumed

    logger.warning(
        "Paragraph mixes %d image(s) with text; emitting each image as its own block "
        "above the text (Medium has no inline-image-in-paragraph equivalent).",
        len(images),
    )
    blocks = [_build_image(img, base_dir, None) for img in images]
    blocks.append(ParagraphBlock(runs=text_runs))
    return blocks, False


def _extract_image_caption(img: Tag, next_tag: Tag | None) -> tuple[str | None, bool]:
    """Caption from the ![alt](src "title") syntax wins; else a following italic-only <p>."""
    title = img.get("title")
    if title:
        return title, False
    if next_tag is not None and next_tag.name == "p":
        em = next_tag.find("em")
        if em is not None and clean_text(next_tag) == clean_text(em):
            return clean_text(em), True
    return None, False


def _build_heading(tag: Tag) -> HeadingBlock:
    source_level = int(tag.name[1])
    level = _HEADING_LEVEL_MAP.get(tag.name, 1)
    runs = _parse_inline_runs(tag)
    if source_level >= 4:
        logger.warning(
            "Downgrading <h%d> %r to Medium's smaller heading size",
            source_level,
            "".join(run.text for run in runs),
        )
    return HeadingBlock(level=level, source_level=source_level, runs=runs)


def _build_paragraph(tag: Tag) -> ParagraphBlock:
    return ParagraphBlock(runs=_parse_inline_runs(tag))


def _build_list(tag: Tag, ordered: bool) -> BulletListBlock | NumberedListBlock:
    """Flatten one list level into items.

    Medium's editor models a single-level list, so a nested ``<ul>``/``<ol>`` inside an
    ``<li>`` is emitted as further items of this list rather than being concatenated
    into its parent item's text (which is what walking the ``<li>`` wholesale would do,
    running "Parent" and "Child" together as "ParentChild").
    """
    items: list[list[InlineRun]] = []
    for li in tag.find_all("li", recursive=False):
        own_runs = _parse_inline_runs(li)
        if own_runs:
            items.append(own_runs)
        for nested in li.find_all(_NESTED_LIST_TAGS, recursive=False):
            nested_block = _build_list(nested, ordered=nested.name == "ol")
            if nested_block.items:
                logger.warning(
                    "Flattening a nested list under %r -- Medium's editor has no nested-list model.",
                    "".join(run.text for run in own_runs),
                )
            items.extend(nested_block.items)
    return NumberedListBlock(items=items) if ordered else BulletListBlock(items=items)


def _build_table(tag: Tag) -> list[ContentBlock]:
    """Convert a table to a bullet list, one item per row, cells joined.

    Falling through to the generic unsupported-tag path instead ran every cell in the
    whole table together into a single paragraph ("NameAgeAlice30"), losing the row
    structure entirely.
    """
    rows: list[list[InlineRun]] = []
    for row in tag.find_all("tr"):
        cells = [clean_text(cell) for cell in row.find_all(_TABLE_CELL_TAGS)]
        joined = _TABLE_CELL_SEPARATOR.join(cell for cell in cells if cell)
        if joined:
            rows.append([InlineRun(text=joined)])

    if not rows:
        logger.warning("Skipping an empty table.")
        return []
    logger.warning(
        "Converting a %d-row table to a bullet list -- Medium's editor has no table block.",
        len(rows),
    )
    return [BulletListBlock(items=rows)]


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
    return _trim_edge_whitespace(_merge_adjacent_runs(_collapse_boundary_whitespace(runs)))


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
            # Collapse source line wrapping to single spaces here: a literal "\n" left
            # in a run would be typed into Medium's editor as an Enter keypress, cutting
            # the paragraph in half mid-sentence. Only <br> yields a real line break.
            text = _WHITESPACE_RE.sub(" ", str(child))
            if text:
                runs.append(InlineRun(text=text, bold=bold, italic=italic, code=code, link_href=link_href))
            continue

        name = child.name
        if name in _NESTED_LIST_TAGS:
            # Handled by _build_list, which lifts nested items out as their own entries.
            continue
        if name == "img":
            # Handled by _dispatch_paragraph, which emits it as a separate block.
            continue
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


def _collapse_boundary_whitespace(runs: list[InlineRun]) -> list[InlineRun]:
    """Close up the doubled space left between two runs by whatever sat between them.

    An inline ``<img>`` or a nested list is lifted out into its own block, and a ``<br>``
    becomes a hard-break run -- in each case the text on both sides still carries the
    space that used to separate it from the removed node, so "See  here." and a line
    starting with a stray space are what reach the editor without this.
    """
    result: list[InlineRun] = []
    for run in runs:
        text = run.text
        if result and result[-1].text.endswith((" ", "\n")) and text.startswith(" "):
            text = text.lstrip(" ")
        if not text:
            continue
        result.append(run.model_copy(update={"text": text}))
    return result


def _trim_edge_whitespace(runs: list[InlineRun]) -> list[InlineRun]:
    """Drop the leading/trailing whitespace a block picks up from source indentation.

    Interior spacing is left alone -- the single space between ``</strong>`` and the
    next word is load-bearing.
    """
    trimmed = [run.model_copy() for run in runs]
    if trimmed:
        trimmed[0] = trimmed[0].model_copy(update={"text": trimmed[0].text.lstrip()})
    if trimmed:
        trimmed[-1] = trimmed[-1].model_copy(update={"text": trimmed[-1].text.rstrip()})
    return [run for run in trimmed if run.text]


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
