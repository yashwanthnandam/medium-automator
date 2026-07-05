"""Local image resolution/validation, plus downloading of remote images for URL imports."""

from __future__ import annotations

from pathlib import Path

import httpx

from publisher.logger import get_logger
from publisher.utils import sha256_hexdigest

logger = get_logger("image_handler")

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_IMAGE_BYTES = 25_000_000


class ImageNotFoundError(FileNotFoundError):
    pass


class ImageValidationError(ValueError):
    pass


def resolve_image_path(src: str, article_dir: Path) -> Path:
    """Resolve a Markdown image ``src`` relative to the article file's own directory."""
    path = (article_dir / src).resolve()
    if not path.is_file():
        raise ImageNotFoundError(f"Image not found: {path} (referenced as {src!r})")
    return path


def validate_image(path: Path, max_bytes: int = MAX_IMAGE_BYTES) -> None:
    """Check the image's extension and size are within what Medium accepts."""
    if path.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ImageValidationError(
            f"Unsupported image type {path.suffix!r} for {path}; allowed: {sorted(ALLOWED_EXTENSIONS)}"
        )
    size = path.stat().st_size
    if size > max_bytes:
        raise ImageValidationError(
            f"Image {path} is {size} bytes, exceeds the {max_bytes} byte limit"
        )


def download_image(url: str, dest_dir: Path, client: httpx.Client | None = None) -> Path:
    """Download an image referenced by a URL-imported article into ``dest_dir``.

    Named by a content hash prefix plus original extension, so re-importing the same
    page doesn't accumulate duplicate copies of an unchanged image.
    """
    owns_client = client is None
    http_client = client or httpx.Client(follow_redirects=True, timeout=15.0)
    try:
        response = http_client.get(url)
        response.raise_for_status()
        content = response.content
    finally:
        if owns_client:
            http_client.close()

    suffix = Path(url.split("?", 1)[0]).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        suffix = ".png"

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"{sha256_hexdigest(content)[:16]}{suffix}"
    if not dest_path.exists():
        dest_path.write_bytes(content)
        logger.info("Downloaded image %s -> %s", url, dest_path)
    else:
        logger.debug("Image already present, skipping download: %s", dest_path)
    return dest_path
