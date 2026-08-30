"""Small standalone helpers with no dependency on the rest of the package."""

from __future__ import annotations

import hashlib
import random
import re
import time
import unicodedata

from publisher.logger import get_logger

logger = get_logger("utils")

_SLUG_STRIP_RE = re.compile(r"[^a-z0-9-]+")
_SLUG_COLLAPSE_RE = re.compile(r"-+")


def slugify(text: str, max_length: int = 60) -> str:
    """Turn arbitrary text into a filesystem/URL-safe slug, e.g. for import folder names."""
    normalized = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = normalized.lower().replace(" ", "-")
    slug = _SLUG_STRIP_RE.sub("-", slug)
    slug = _SLUG_COLLAPSE_RE.sub("-", slug).strip("-")
    return slug[:max_length].rstrip("-") or "article"


def timestamp_for_filename() -> str:
    """Return a sortable timestamp suitable for embedding in a filename."""
    return time.strftime("%Y%m%d_%H%M%S")


# Medium's own limit, not a preference -- there is no value in making it configurable.
MAX_TAGS = 5


def truncate_tags(tags: list[str], max_tags: int = MAX_TAGS) -> list[str]:
    """Medium allows at most ``max_tags`` tags per story; log and truncate if over."""
    if len(tags) > max_tags:
        logger.warning(
            "Article has %d tags, Medium allows at most %d; dropping: %s",
            len(tags),
            max_tags,
            tags[max_tags:],
        )
    return tags[:max_tags]


def random_delay_ms(bounds: tuple[int, int]) -> int:
    """Randomized per-keystroke delay in ms, for page.keyboard.type(delay=...)."""
    return random.randint(*bounds)


def human_pause(bounds: tuple[float, float]) -> None:
    """Randomized pacing delay mimicking a human pausing between paragraphs/articles.

    Distinct from the "no arbitrary sleep()" rule elsewhere in this project, which is
    about never using sleep as a substitute for waiting on verified page state. This
    never does that -- it only adds human-like pacing on top of already-settled state.
    """
    time.sleep(random.uniform(*bounds))


def sha256_hexdigest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Cloudflare (and similar bot-management) checks navigator.webdriver and Chromium's
# "AutomationControlled" blink feature as its first, cheapest automation signals.
# Overriding both doesn't defeat deeper CDP-level detection, but it's the difference
# between an automated browser looping the challenge forever and a human being able to
# get past it once.
STEALTH_INIT_SCRIPT = "Object.defineProperty(navigator, 'webdriver', { get: () => undefined });"


def browser_launch_kwargs(channel: str | None) -> dict:
    """Extra kwargs for playwright.chromium.launch() that reduce bot-detection signals.

    ``channel="chrome"`` uses the real, already-installed Google Chrome instead of
    Playwright's bundled test build of Chromium, which some bot-detection services
    fingerprint more aggressively than a genuine Chrome binary.
    """
    kwargs: dict = {"args": ["--disable-blink-features=AutomationControlled"]}
    if channel:
        kwargs["channel"] = channel
    return kwargs
