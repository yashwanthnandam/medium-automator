"""Generate article Markdown via OpenAI, then hand it to the same
markdown_parser.parse_article() pipeline used for hand-written and imported articles.

The system prompt deliberately restricts the model to constructs this project's
Medium-editor pipeline renders reliably (see README's "How it works" section) --
code blocks, dividers, links, and images are all currently degraded or dropped, so
asking the model to avoid them means generated articles actually publish cleanly.
"""

from __future__ import annotations

from pathlib import Path

from openai import OpenAI

from publisher.logger import get_logger
from publisher.utils import slugify

logger = get_logger("content_generator")

_SYSTEM_PROMPT = """You are a skilled writer producing an article for Medium as Markdown \
with YAML frontmatter.

Output format:
- Start with a YAML frontmatter block between --- markers containing at least `title`, \
and optionally `subtitle` and `tags` (a list of up to 5 short lowercase topic tags).
- Follow with the article body in Markdown.

Formatting rules -- the target publishing pipeline renders these constructs reliably; \
nothing else, so only use what's listed:
- Headings: use ## and ### only (not #).
- Paragraphs, **bold**, and *italic* are all fine.
- Bullet lists ("* item") and numbered lists ("1. item") are fine.
- Blockquotes ("> text") are fine.
- Do NOT use fenced code blocks, horizontal rules (---), links, or images -- none of \
these render reliably right now and will be stripped or degraded.

Write a well-structured, substantive article of roughly 500-900 words on the requested \
topic, with at least one heading and one list."""


def build_user_prompt(topic: str, tags: list[str] | None = None) -> str:
    prompt = f"Write an article about: {topic}"
    if tags:
        prompt += f"\nSuggested tags to consider (pick up to 5 relevant ones): {', '.join(tags)}"
    return prompt


def generate_article_markdown(topic: str, tags: list[str] | None = None, model: str = "gpt-4o") -> str:
    """Call OpenAI's chat completions API and return the raw Markdown (with frontmatter)."""
    client = OpenAI()
    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(topic, tags)},
        ],
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("OpenAI returned an empty response")
    return content.strip()


def extract_title(markdown_text: str) -> str:
    """Pull the frontmatter title (or first heading) out for use as a slug source."""
    for line in markdown_text.split("\n"):
        stripped = line.strip()
        if stripped.lower().startswith("title:"):
            return stripped.split(":", 1)[1].strip().strip('"').strip("'")
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return "generated-article"


def write_generated_article(markdown_text: str, articles_dir: Path) -> Path:
    """Write generated Markdown to articles/<slug>/article.md, returning its path."""
    slug = slugify(extract_title(markdown_text))
    article_dir = articles_dir / slug
    article_dir.mkdir(parents=True, exist_ok=True)
    article_path = article_dir / "article.md"
    article_path.write_text(markdown_text, encoding="utf-8")
    logger.info("Generated article written to %s", article_path)
    return article_path
