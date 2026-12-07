"""What an email says: title, text and HTML, photos, and the full digest."""

from __future__ import annotations

import io
from typing import Any, List

import pytest
from PIL import Image

from aimm_core.ai import AIResponse
from aimm_core.digest import Digest, DigestListing, ItemDigest
from aimm_core.mail import EmailNotificationConfig, images, sample_listing
from aimm_core.mail.messages import digest_email, email_text, email_title, listing_email
from aimm_core.notification import NotificationStatus
from aimm_core.testing import demo_listing
from tests.mail.conftest import parts

NEW = NotificationStatus.NOT_NOTIFIED
RATED = AIResponse(score=4, comment="Good price & nice <frame>.")
UNRATED = AIResponse(score=1, comment=AIResponse.NOT_EVALUATED)


def jpeg(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(buffer, format="JPEG")
    return buffer.getvalue()


class FakeResponse:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.headers = {"Content-Type": "image/jpeg"}

    def raise_for_status(self) -> None:
        pass


@pytest.mark.parametrize(
    ("statuses", "force", "title"),
    [
        ([NEW], False, "Found 1 new bike listing from demo"),
        ([NEW, NEW], False, "Found 2 new bike listings from demo"),
        (
            [NEW, NotificationStatus.LISTING_DISCOUNTED],
            False,
            "Found 1 new and 1 discounted bike listings from demo",
        ),
        (
            [NotificationStatus.EXPIRED],
            False,
            "Found 1 revisitable bike listing from demo",
        ),
        ([NotificationStatus.NOTIFIED], False, ""),
        (
            [NotificationStatus.NOTIFIED],
            True,
            "Found 1 revisitable bike listing from demo",
        ),
    ],
)
def test_the_title(statuses: List[NotificationStatus], force: bool, title: str) -> None:
    listings = [demo_listing(str(i), name="bike") for i in range(len(statuses))]
    assert email_title(listings, statuses, force=force) == title


def test_the_text_part() -> None:
    listings = [demo_listing("1", "Trek <b>bike</b>"), demo_listing("2", "Old bike")]
    statuses = [NEW, NotificationStatus.NOTIFIED]
    text = email_text(listings, [RATED, UNRATED], statuses)
    assert "[Good match (4)] Trek <b>bike</b>" in text
    assert "https://demo.example/item/1\n" in text  # without the query
    assert "Seller: not verified" in text
    assert "AI: Good price & nice <frame>." in text
    # already notified: not sent again unless forced
    assert "Old bike" not in text
    assert "[NOTIFIED] Old bike" in email_text(
        listings, [RATED, UNRATED], statuses, force=True
    )


def test_the_html_part_escapes_what_listings_say() -> None:
    listing = demo_listing(
        "1",
        "Trek <script>alert(1)</script>",
        name="bike",
        description="Description\nLike new <b>really</b>",
        seller_info={"warnings": ["new account"]},
    )
    content = listing_email([listing], [RATED], [NEW])
    html = content.html
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "<b>Description</b>" in html and "&lt;b&gt;really&lt;/b&gt;" in html
    assert "Good price &amp; nice &lt;frame&gt;." in html
    assert html.count("★") == 4 and html.count("☆") == 1
    assert "Warning signs: new account" in html and "#FFF4E5" in html
    assert 'href="https://demo.example/item/1"' in html
    assert "NEW" in html and "Latest Bike Listings" in html
    assert "Brought to you by" not in html
    assert content.images == ()


def test_an_unrated_listing_says_so() -> None:
    html = listing_email([demo_listing("1")], [UNRATED], [NEW]).html
    assert "has not been evaluated by AI" in html and "★" not in html


def test_the_photo_is_attached_inline() -> None:
    listing, rating = sample_listing()
    content = listing_email([listing], [rating], [NEW])
    (image,) = content.images
    assert image.cid == "image_0" and image.content_type == "image/jpeg"
    assert image.data == images.SAMPLE_IMAGE.read_bytes()
    assert 'src="cid:image_0"' in content.html


def test_a_downloaded_photo_is_made_smaller(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: List[str] = []

    def get(url: str, **kwargs: Any) -> FakeResponse:
        urls.append(url)
        return FakeResponse(jpeg(1600, 1200))

    monkeypatch.setattr(images.requests, "get", get)
    one = demo_listing("1", image="https://img.example/1.jpg")
    two = demo_listing("2", image="https://img.example/1.jpg")  # the same photo, once
    content = listing_email([one, two], [RATED, RATED], [NEW, NEW])
    assert urls == ["https://img.example/1.jpg"]
    (image,) = content.images
    assert Image.open(io.BytesIO(image.data)).size == (800, 600)
    assert content.html.count('src="cid:image_0"') == 2


def test_a_photo_that_cannot_be_had_is_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import requests  # type: ignore

    def fail(url: str, **kwargs: Any) -> None:
        raise requests.ConnectionError("down")

    monkeypatch.setattr(images.requests, "get", fail)
    content = listing_email(
        [demo_listing("1", image="https://img.example/1.jpg")], [RATED], [NEW]
    )
    assert content.images == () and "cid:" not in content.html


def test_a_listing_cannot_attach_a_local_file(tmp_path: Any) -> None:
    secret = tmp_path / "secret.jpg"
    secret.write_bytes(jpeg(10, 10))
    assert images.fetch_image(secret.as_uri()) is None
    assert images.fetch_image("ftp://example.com/x.jpg") is None


def test_resizing_keeps_small_images_and_non_images() -> None:
    small = jpeg(100, 100)
    assert images.resize_image_data(small) == small
    assert images.resize_image_data(b"not an image") == b"not an image"


def test_the_message_has_text_html_and_photos() -> None:
    listing, rating = sample_listing()
    config = EmailNotificationConfig(
        name="mail",
        email=["me@example.com", "you@example.com"],
        smtp_from="aimm@example.com",
    )
    msg = config.build_message("A title", listing_email([listing], [rating], [NEW]))
    assert msg.get_content_type() == "multipart/related"
    assert msg["From"] == "AI Marketplace Monitor <aimm@example.com>"
    assert msg["To"] == "me@example.com, you@example.com"
    found = parts(msg)
    assert "aimm test notification" in found["text"] and "<html>" in found["html"]
    (image,) = found["images"]
    assert image["Content-ID"] == "<image_0>"
    assert image.get_content_type() == "image/jpeg"


def digest() -> Digest:
    match = DigestListing(
        title="Trek <bike>",
        price="$300 (was $400)",
        url="https://demo.example/item/1",
        location="Houston, TX",
        item="bike",
        time=0,
        rating=5,
    )
    rejected = DigestListing(
        title="Rusty",
        price="$20",
        url="https://demo.example/item/2",
        location="",
        item="bike",
        time=0,
        rating=1,
        comment="Too rusty",
    )
    bike = ItemDigest(
        name="bike",
        searches=3,
        notified=[match],
        rejected=[rejected],
        excluded={"price": 2},
    )
    quiet = ItemDigest(name="lamp", searches=4)
    return Digest(
        since=1_800_000_000 - 86400,
        until=1_800_000_000,
        total=ItemDigest(
            name="Total",
            searches=7,
            notified=[match],
            rejected=[rejected],
            excluded={"price": 2},
        ),
        items=[bike, quiet],
    )


def test_the_full_digest() -> None:
    content = digest_email(digest())
    html, text = content.html, content.text
    assert "Daily digest" in html and "in the last 24 hours" in html
    assert "Trek &lt;bike&gt;" in html and "<bike>" not in html
    assert "Rejected by AI (1)" in html and "Too rusty" in html
    assert "Nothing new in the last 24 hours: lamp (4 searches)." in html
    assert "email section that sends it" in html and "user section" not in html
    # the text part is the core's full digest
    assert (
        "Trek <bike>" in text and "Rejected by AI (1)" in text and "Too rusty" in text
    )


def test_a_digest_without_matches() -> None:
    empty = Digest(
        since=0, until=86400, total=ItemDigest(name="Total", searches=1), items=[]
    )
    assert "No matches today; aimm ran 1 search." in digest_email(empty).html
