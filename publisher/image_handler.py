"""Local image resolution/validation, plus downloading of remote images for URL imports."""

from __future__ import annotations

from pathlib import Path

import httpx

from publisher.logger import get_logger
from publisher.utils import sha256_hexdigest

logger = get_logger("image_handler")

ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_IMAGE_BYTES = 25_000_000

# A remote image often has no extension in its URL (or a misleading one), so the
# server's Content-Type decides. Guessing ".png" for a JPEG, as this used to, produced
# files whose extension contradicted their bytes.
_CONTENT_TYPE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}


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


def suffix_for(url: str, content_type: str | None) -> str | None:
    """Pick a file extension from the URL, else the Content-Type. None if neither
    names a format Medium accepts."""
    url_suffix = Path(url.split("?", 1)[0]).suffix.lower()
    if url_suffix in ALLOWED_EXTENSIONS:
        return url_suffix
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    return _CONTENT_TYPE_EXTENSIONS.get(media_type)


def download_image(
    url: str,
    dest_dir: Path,
    client: httpx.Client | None = None,
    timeout: float = 15.0,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> Path:
    """Download an image referenced by a URL-imported article into ``dest_dir``.

    Named by a content hash prefix plus the extension implied by the URL or the
    server's Content-Type, so re-importing the same page doesn't accumulate duplicate
    copies of an unchanged image.
    """
    owns_client = client is None
    http_client = client or httpx.Client(follow_redirects=True, timeout=timeout)
    try:
        response = http_client.get(url)
        response.raise_for_status()
        content = response.content
        content_type = response.headers.get("content-type")
    finally:
        if owns_client:
            http_client.close()

    if len(content) > max_bytes:
        raise ImageValidationError(
            f"{url} is {len(content)} bytes, exceeds the {max_bytes} byte limit"
        )

    suffix = suffix_for(url, content_type)
    if suffix is None:
        raise ImageValidationError(
            f"{url} is not an image format Medium accepts "
            f"(Content-Type: {content_type!r}); allowed: {sorted(ALLOWED_EXTENSIONS)}"
        )

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"{sha256_hexdigest(content)[:16]}{suffix}"
    if not dest_path.exists():
        dest_path.write_bytes(content)
        logger.info("Downloaded image %s -> %s", url, dest_path)
    else:
        logger.debug("Image already present, skipping download: %s", dest_path)
    return dest_path
