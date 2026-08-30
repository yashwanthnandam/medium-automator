"""Generate article Markdown via OpenAI, then hand it to the same
markdown_parser.parse_article() pipeline used for hand-written and imported articles.

Two things this module has to get right, because everything downstream assumes them:

1. The model's raw reply is *not* trusted to be a clean Markdown document. Chat models
   routinely wrap a whole document in a ```markdown fence and prepend a line of
   commentary. Left alone, that turns the entire article into a single code block with
   no title, which the parser then rejects outright. :func:`normalize_generated_markdown`
   strips that packaging and guarantees a frontmatter block with a title.
2. The system prompt only forbids what the publishing pipeline genuinely can't render,
   and says why for each -- so generated articles aren't blandly constrained for
   limitations that no longer exist (see README's "How it works" section).
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml
from openai import OpenAI

from publisher.config import GenerationSettings
from publisher.logger import get_logger
from publisher.utils import slugify

logger = get_logger("content_generator")

_FENCE_RE = re.compile(r"^\s*```(?:markdown|md)?\s*\n(?P<body>.*?)\n\s*```\s*$", re.DOTALL)
_HEADING_RE = re.compile(r"^#{1,6}\s+(?P<text>.+?)\s*#*\s*$")

_SYSTEM_PROMPT = """You are an experienced technical writer producing an article for \
Medium as Markdown with YAML frontmatter.

Output format -- return the article and nothing else. No preamble, no sign-off, and do \
not wrap the document in a code fence:
- Start with a YAML frontmatter block between --- markers containing `title`, \
`subtitle`, and `tags` (a list of up to 5 short lowercase topic tags).
- Follow with the article body in Markdown. Do not repeat the title as a heading.

Formatting -- the publishing pipeline renders these reliably, so use them freely:
- Headings: ## and ### only (never #, which is reserved for the title).
- Paragraphs, **bold**, *italic*, and [links](https://example.com).
- Bullet lists ("* item"), numbered lists ("1. item"), and blockquotes ("> text").

Avoid these -- the pipeline degrades them:
- Fenced code blocks: Medium has no code-block equivalent here, so they arrive as plain \
paragraphs and its smart quotes mangle them. Describe code in prose, or keep any \
snippet to a short `inline code` span.
- Images and horizontal rules: supply neither; the pipeline handles images only when \
the author provides local files.
- Tables and nested lists: a table is rewritten as a bullet list (one item per row) \
and a nested list is flattened to one level. Write a flat list or prose if that \
isn't what you want.

Substance -- this matters more than the formatting:
- 700-1100 words. Open with a concrete situation, claim, or question, not a definition \
and not "In today's fast-paced world".
- Make a specific argument and support it. Prefer concrete detail -- a real mechanism, a \
number, a named trade-off, a worked example -- over general advice.
- Vary sentence length. Cut hedging, filler transitions, and any sentence that only \
restates the previous one.
- Acknowledge at least one genuine counterargument or limitation.
- End with a specific takeaway, not a summary of what the reader just read.
- Use at least two ## headings and at least one list."""


def build_user_prompt(topic: str, tags: list[str] | None = None) -> str:
    prompt = f"Write an article about: {topic}"
    if tags:
        prompt += f"\nSuggested tags to consider (pick up to 5 relevant ones): {', '.join(tags)}"
    return prompt


def strip_code_fence(text: str) -> str:
    """Unwrap a whole-document ```markdown fence if the model added one.

    Only an outer fence wrapping the entire reply is removed -- a fence around part of
    the body is left alone for the Markdown parser to handle as a code block.
    """
    match = _FENCE_RE.match(text.strip())
    if match is None:
        return text.strip()
    logger.info("Model wrapped its reply in a code fence; unwrapping it.")
    return match.group("body").strip()


def extract_title(markdown_text: str) -> str:
    """Pull the frontmatter title (or first heading) out for use as a slug source."""
    for line in markdown_text.split("\n"):
        stripped = line.strip()
        if stripped.lower().startswith("title:"):
            return stripped.split(":", 1)[1].strip().strip('"').strip("'")
        heading = _HEADING_RE.match(stripped)
        if heading:
            return heading.group("text")
    return "generated-article"


def normalize_generated_markdown(text: str, fallback_title: str) -> str:
    """Return Markdown that ``markdown_parser.parse_article`` is guaranteed to accept.

    Unwraps an outer code fence, then -- if the model skipped the frontmatter block --
    synthesizes one from the first heading (or ``fallback_title``) so the article still
    publishes with a real title instead of failing the parse outright.
    """
    body = strip_code_fence(text)
    if not body:
        raise ValueError("Model returned an empty article")

    if body.startswith("---"):
        return body

    title = extract_title(body)
    if title == "generated-article":
        title = fallback_title
    logger.warning("Model omitted the YAML frontmatter block; synthesizing one titled %r.", title)
    frontmatter = yaml.safe_dump({"title": title}, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{frontmatter}\n---\n\n{body}"


def generate_article_markdown(
    topic: str,
    tags: list[str] | None = None,
    settings: GenerationSettings | None = None,
) -> str:
    """Call OpenAI's chat completions API and return usable Markdown (with frontmatter)."""
    settings = settings or GenerationSettings()
    client = OpenAI()
    response = client.chat.completions.create(
        model=settings.model,
        temperature=settings.temperature,
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(topic, tags)},
        ],
    )
    content = response.choices[0].message.content
    if not content or not content.strip():
        raise RuntimeError("OpenAI returned an empty response")

    finish_reason = response.choices[0].finish_reason
    if finish_reason == "length":
        # Worth surfacing: a truncated reply usually loses the article's ending, and
        # sometimes the closing of a construct the parser then mis-reads.
        logger.warning(
            "Model hit its output limit -- the article may be cut off mid-sentence. "
            "Review the generated file before publishing."
        )
    logger.info(
        "Generated %d characters with %s (finish_reason=%s).",
        len(content),
        settings.model,
        finish_reason,
    )
    return normalize_generated_markdown(content, fallback_title=topic)


def write_generated_article(markdown_text: str, articles_dir: Path) -> Path:
    """Write generated Markdown to ``articles/<slug>/article.md``, returning its path.

    A slug that is already taken gets a numeric suffix rather than being overwritten --
    generating twice on one topic should leave you with both drafts, not silently
    destroy the first.
    """
    slug = slugify(extract_title(markdown_text))
    article_dir = articles_dir / slug
    suffix = 2
    while (article_dir / "article.md").exists():
        article_dir = articles_dir / f"{slug}-{suffix}"
        suffix += 1

    article_dir.mkdir(parents=True, exist_ok=True)
    article_path = article_dir / "article.md"
    article_path.write_text(markdown_text, encoding="utf-8")
    logger.info("Generated article written to %s", article_path)
    return article_path
