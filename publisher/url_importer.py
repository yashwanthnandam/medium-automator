"""Fetch a URL, extract its main content, convert to Markdown, and write an article
folder that flows through the exact same markdown_parser.parse_article() pipeline
used for hand-authored articles -- the rest of the app never needs to know an
article originated from a URL rather than a local file.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
import yaml
from bs4 import BeautifulSoup
from markdownify import markdownify

from publisher import image_handler
from publisher.config import ImportSettings
from publisher.logger import get_logger
from publisher.utils import slugify

logger = get_logger("url_importer")

_USER_AGENT = "Mozilla/5.0 (compatible; medium-publisher/0.1)"
# Never article content, wherever they appear.
_ALWAYS_STRIP_TAGS = ("script", "style", "nav", "aside")
# Site chrome *around* an article -- but inside one, <header> is usually where the
# post's own title and byline live, so these are only stripped when no semantic
# container (<article>/<main>) was found to narrow to.
_PAGE_CHROME_TAGS = ("header", "footer")


class UrlFetchError(Exception):
    pass


def fetch_html(url: str, timeout: float) -> str:
    """Fetch a URL's HTML with httpx -- the primary, cheaper path (no browser)."""
    response = httpx.get(
        url, timeout=timeout, follow_redirects=True, headers={"User-Agent": _USER_AGENT}
    )
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise UrlFetchError(f"GET {url} returned HTTP {response.status_code}") from exc
    return response.text


def render_with_browser(url: str, timeout_ms: int, headless: bool = True) -> str:
    """Fallback for SPA-rendered pages: render post-JS HTML with a throwaway browser."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="networkidle", timeout=timeout_ms)
            return page.content()
        finally:
            browser.close()


def extract_main_content(html: str) -> BeautifulSoup:
    """Readability-lite heuristic: prefer <article>, then <main>, then the <div> with
    the most text -- then strip page chrome from whatever was chosen.

    Chrome is stripped *after* the container is picked, and <header>/<footer> only
    when no <article>/<main> was found: narrowing to a semantic container already
    excludes the site's banner, while an in-article <header> is usually where the post's
    own title and byline live. Stripping those document-wide first threw them away.
    """
    soup = BeautifulSoup(html, "html.parser")
    container = soup.find("article") or soup.find("main")
    if container is None:
        divs = soup.find_all("div")
        container = max(divs, key=lambda tag: len(tag.get_text(strip=True))) if divs else soup
        strip_tags = _ALWAYS_STRIP_TAGS + _PAGE_CHROME_TAGS
    else:
        strip_tags = _ALWAYS_STRIP_TAGS

    content = BeautifulSoup(str(container), "html.parser")
    for tag_name in strip_tags:
        for tag in content.find_all(tag_name):
            tag.decompose()
    return content


def html_to_markdown(
    content: BeautifulSoup,
    image_dir: Path,
    base_url: str,
    settings: ImportSettings | None = None,
) -> str:
    """Download referenced images locally and rewrite relative URLs, then convert
    to Markdown via markdownify so the result re-enters markdown_parser unchanged."""
    settings = settings or ImportSettings()
    for img in content.find_all("img"):
        src = img.get("src")
        if not src:
            continue
        absolute_url = urljoin(base_url, src)
        try:
            local_path = image_handler.download_image(
                absolute_url,
                image_dir,
                timeout=settings.http_timeout_s,
                max_bytes=settings.max_image_bytes,
            )
            img["src"] = f"images/{local_path.name}"
        except Exception as exc:  # noqa: BLE001 - a broken image shouldn't fail the whole import
            logger.warning("Could not download image %s: %s", absolute_url, exc)

    for a in content.find_all("a"):
        href = a.get("href")
        if href:
            a["href"] = urljoin(base_url, href)

    return markdownify(str(content), heading_style="ATX").strip()


def import_from_url(
    url: str, articles_dir: Path, settings: ImportSettings | None = None
) -> Path:
    """Fetch, extract, convert, and write ``articles/<slug>/article.md`` + images/.

    Returns the resulting .md path, ready to be fed into markdown_parser.parse_article().
    """
    settings = settings or ImportSettings()
    logger.info("Fetching %s...", url)
    html = fetch_html(url, timeout=settings.http_timeout_s)
    visible_text_length = len(BeautifulSoup(html, "html.parser").get_text(strip=True))
    if visible_text_length < settings.min_static_text_length:
        logger.info(
            "Page looks JS-rendered (only %d chars of text); retrying with a browser...",
            visible_text_length,
        )
        html = render_with_browser(url, timeout_ms=settings.render_timeout_ms)

    title_tag = BeautifulSoup(html, "html.parser").find("title")
    title = title_tag.get_text(strip=True) if title_tag else urlparse(url).netloc

    slug = slugify(title)
    article_dir = articles_dir / slug
    image_dir = article_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)

    content = extract_main_content(html)
    markdown_body = html_to_markdown(content, image_dir, base_url=url, settings=settings)

    # No "# {title}" line: the frontmatter already carries the title, and a leading h1
    # makes the parser treat the *next* heading as a subtitle -- which on an imported
    # page means silently swallowing the article's first real section heading.
    frontmatter = yaml.safe_dump(
        {"title": title, "canonical_url": url}, sort_keys=False, allow_unicode=True
    ).strip()
    article_text = f"---\n{frontmatter}\n---\n\n{markdown_body}\n"

    article_path = article_dir / "article.md"
    article_path.write_text(article_text, encoding="utf-8")
    logger.info("Imported article written to %s", article_path)
    return article_path
