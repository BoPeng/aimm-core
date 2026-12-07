"""Listing photos for emails: downloaded, made smaller, and attached inline."""

import io
import mimetypes
from logging import Logger
from pathlib import Path
from typing import Tuple
from urllib.parse import urlparse
from urllib.request import url2pathname

import requests  # type: ignore
from PIL import Image

PACKAGE_DIR = Path(__file__).parent
# the photo of a sample listing (see messages.sample_listing)
SAMPLE_IMAGE = PACKAGE_DIR / "sample_listing.jpg"
# a photo larger than this, even once resized, is left out of the email
MAX_IMAGE_BYTES = 1024 * 1024
FETCH_TIMEOUT = 10
FETCH_ATTEMPTS = 2


def fetch_image(url: str, logger: Logger | None = None) -> Tuple[bytes, str] | None:
    """A listing photo and its content type; None if it cannot be had.

    A ``file://`` URL is read only for a file of this package (the sample photo), so that a
    listing cannot attach a local file.
    """
    if url.startswith("file://"):
        path = Path(url2pathname(urlparse(url).path)).resolve()
        if not path.is_relative_to(PACKAGE_DIR.resolve()) or not path.is_file():
            if logger:
                logger.debug(f"Not a bundled image: {url}")
            return None
        return path.read_bytes(), mimetypes.guess_type(path.name)[0] or "image/jpeg"
    if not url.startswith(("https://", "http://")):
        return None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            response = requests.get(url, timeout=FETCH_TIMEOUT)
            response.raise_for_status()
            return response.content, response.headers.get("Content-Type", "image/jpeg")
        except requests.RequestException as e:
            if logger:
                logger.debug(f"Failed to fetch {url} (attempt {attempt + 1}): {e}")
    return None


def resize_image_data(
    image_data: bytes, max_width: int = 800, max_height: int = 600
) -> bytes:
    """The image made to fit ``max_width`` x ``max_height``.

    It is kept as it is if it fits, if it is a GIF (which may be animated), or if Pillow
    cannot read it.
    """
    try:
        image = Image.open(io.BytesIO(image_data))
        if image.format in (None, "GIF"):
            return image_data
        width, height = image.size
        ratio = min(max_width / width, max_height / height)
        if ratio >= 1:
            return image_data
        resized = image.resize(
            (int(width * ratio), int(height * ratio)), Image.Resampling.LANCZOS
        )
        buffer = io.BytesIO()
        resized.save(buffer, format=image.format)
        return buffer.getvalue()
    except Exception:
        # not an image Pillow reads: sent as it is
        return image_data
