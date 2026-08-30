"""Local image validation and the remote-download naming that used to mislabel files."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from publisher.image_handler import (
    ImageNotFoundError,
    ImageValidationError,
    download_image,
    resolve_image_path,
    suffix_for,
    validate_image,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32


def _client(content: bytes = _PNG, content_type: str = "image/jpeg") -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content, headers={"content-type": content_type})

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.mark.parametrize(
    "url,content_type,expected",
    [
        ("https://x.test/a.png", None, ".png"),
        ("https://x.test/a.PNG", None, ".png"),
        ("https://x.test/photo", "image/jpeg", ".jpg"),
        ("https://x.test/photo?w=1", "image/webp", ".webp"),
        ("https://x.test/photo", "image/jpeg; charset=binary", ".jpg"),
        ("https://x.test/page", "text/html", None),
        ("https://x.test/a.svg", "image/svg+xml", None),
    ],
)
def test_suffix_for(url: str, content_type: str | None, expected: str | None):
    assert suffix_for(url, content_type) == expected


def test_extensionless_url_is_named_from_its_content_type(tmp_path: Path):
    """Defaulting to '.png' regardless of the bytes produced files whose extension
    contradicted their content."""
    path = download_image("https://x.test/photo", tmp_path, client=_client())
    assert path.suffix == ".jpg"


def test_unsupported_content_type_is_rejected_not_renamed(tmp_path: Path):
    with pytest.raises(ImageValidationError):
        download_image("https://x.test/page", tmp_path, client=_client(content_type="text/html"))


def test_oversized_download_is_rejected(tmp_path: Path):
    with pytest.raises(ImageValidationError):
        download_image("https://x.test/a.png", tmp_path, client=_client(), max_bytes=4)


def test_identical_content_is_downloaded_once(tmp_path: Path):
    first = download_image("https://x.test/a.png", tmp_path, client=_client())
    second = download_image("https://x.test/a.png", tmp_path, client=_client())
    assert first == second
    assert len(list(tmp_path.iterdir())) == 1


def test_missing_local_image_raises(tmp_path: Path):
    with pytest.raises(ImageNotFoundError):
        resolve_image_path("nope.png", tmp_path)


def test_validate_rejects_unsupported_extension(tmp_path: Path):
    bad = tmp_path / "a.gif"
    bad.write_bytes(_PNG)
    with pytest.raises(ImageValidationError):
        validate_image(bad)
