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
from publisher.logger import get_logger
from publisher.utils import slugify

logger = get_logger("url_importer")

_USER_AGENT = "Mozilla/5.0 (compatible; medium-publisher/0.1)"
_STRIP_TAGS = ("nav", "aside", "script", "style", "footer", "header")
_MIN_TEXT_LENGTH_FOR_STATIC_FETCH = 200


class UrlFetchError(Exception):
    pass


def fetch_html(url: str, timeout: float = 15.0) -> str:
    """Fetch a URL's HTML with httpx -- the primary, cheaper path (no browser)."""
    response = httpx.get(
        url, timeout=timeout, follow_redirects=True, headers={"User-Agent": _USER_AGENT}
    )
    if response.status_code >= 400:
        raise UrlFetchError(f"GET {url} returned HTTP {response.status_code}")
    return response.text


def render_with_browser(url: str, headless: bool = True) -> str:
    """Fallback for SPA-rendered pages: render post-JS HTML with a throwaway browser."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless)
        try:
            page = browser.new_page()
            page.goto(url, wait_until="networkidle", timeout=30000)
            return page.content()
        finally:
            browser.close()


def extract_main_content(html: str) -> BeautifulSoup:
    """Readability-lite heuristic: prefer <article>, then <main>, then the <div>
    with the most text -- after stripping obvious non-content chrome."""
    soup = BeautifulSoup(html, "html.parser")
    for tag_name in _STRIP_TAGS:
        for tag in soup.find_all(tag_name):
            tag.decompose()

    article_tag = soup.find("article")
    if article_tag is not None:
        return BeautifulSoup(str(article_tag), "html.parser")

    main_tag = soup.find("main")
    if main_tag is not None:
        return BeautifulSoup(str(main_tag), "html.parser")

    candidates = soup.find_all("div")
    if not candidates:
        return soup
    best = max(candidates, key=lambda tag: len(tag.get_text(strip=True)))
    return BeautifulSoup(str(best), "html.parser")


def html_to_markdown(content: BeautifulSoup, image_dir: Path, base_url: str) -> str:
    """Download referenced images locally and rewrite relative URLs, then convert
    to Markdown via markdownify so the result re-enters markdown_parser unchanged."""
    for img in content.find_all("img"):
        src = img.get("src")
        if not src:
            continue
        absolute_url = urljoin(base_url, src)
        try:
            local_path = image_handler.download_image(absolute_url, image_dir)
            img["src"] = f"images/{local_path.name}"
        except Exception as exc:  # noqa: BLE001 - a broken image shouldn't fail the whole import
            logger.warning("Could not download image %s: %s", absolute_url, exc)

    for a in content.find_all("a"):
        href = a.get("href")
        if href:
            a["href"] = urljoin(base_url, href)

    return markdownify(str(content), heading_style="ATX").strip()


def import_from_url(url: str, articles_dir: Path) -> Path:
    """Fetch, extract, convert, and write ``articles/<slug>/article.md`` + images/.

    Returns the resulting .md path, ready to be fed into markdown_parser.parse_article().
    """
    logger.info("Fetching %s...", url)
    html = fetch_html(url)
    visible_text_length = len(BeautifulSoup(html, "html.parser").get_text(strip=True))
    if visible_text_length < _MIN_TEXT_LENGTH_FOR_STATIC_FETCH:
        logger.info(
            "Page looks JS-rendered (only %d chars of text); retrying with a browser...",
            visible_text_length,
        )
        html = render_with_browser(url)

    title_tag = BeautifulSoup(html, "html.parser").find("title")
    title = title_tag.get_text(strip=True) if title_tag else urlparse(url).netloc

    slug = slugify(title)
    article_dir = articles_dir / slug
    image_dir = article_dir / "images"
    image_dir.mkdir(parents=True, exist_ok=True)

    content = extract_main_content(html)
    markdown_body = html_to_markdown(content, image_dir, base_url=url)

    frontmatter = yaml.safe_dump({"title": title, "canonical_url": url}, sort_keys=False).strip()
    article_text = f"---\n{frontmatter}\n---\n\n# {title}\n\n{markdown_body}\n"

    article_path = article_dir / "article.md"
    article_path.write_text(article_text, encoding="utf-8")
    logger.info("Imported article written to %s", article_path)
    return article_path
