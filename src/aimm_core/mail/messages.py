"""What an email says: its title, its plain text and HTML parts, and its photos.

The HTML comes from the Jinja2 templates of this package (``templates/``): ``email.html.j2``
for listings, ``digest.html.j2`` for the full daily digest, both in the style of
``email_style.html.j2``. The plain-text part says the same for mail clients without HTML.
"""

from dataclasses import dataclass
from logging import Logger
from pathlib import Path
from typing import TYPE_CHECKING, Dict, Sequence, Tuple

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape

from ..ai import AIResponse
from ..digest import (
    MAX_ENTRIES,
    MAX_REJECTED,
    render_full_digest,
    split_quiet,
)
from ..listing import Listing
from ..notification import NotificationStatus
from ..seller import seller_status
from .images import MAX_IMAGE_BYTES, SAMPLE_IMAGE, fetch_image, resize_image_data

if TYPE_CHECKING:
    from ..digest import Digest

TEMPLATE_DIR = Path(__file__).parent / "templates"
PROJECT_URL = "https://github.com/BoPeng/aimm-core"
# headers of listing descriptions that the HTML part shows in bold
DESCRIPTION_HEADERS = ("About this vehicle", "Seller's description", "Description")


@dataclass(frozen=True)
class InlineImage:
    """A photo attached to an email, shown by the HTML part as ``cid:<cid>``."""

    data: bytes
    content_type: str
    cid: str


@dataclass(frozen=True)
class EmailContent:
    """The parts of an email: its plain text, its HTML, and the photos the HTML shows."""

    text: str
    html: str
    images: Tuple[InlineImage, ...] = ()


def _bold_headers(text: str) -> Markup:
    """The description, escaped, with its known section headers in bold."""
    safe = escape(text)
    for header in DESCRIPTION_HEADERS:
        safe = safe.replace(escape(header), Markup(f"<b>{header}</b>"))  # noqa: S704
    return Markup(safe)  # noqa: S704 — escaped above


def _stars(score: int) -> Markup:
    full = '<span style="color: #FFD700; font-size: 20px;">★</span>'
    empty = '<span style="color: #D3D3D3; font-size: 20px;">☆</span>'
    score = max(0, min(5, int(score)))
    return Markup(full * score + empty * (5 - score))  # noqa: S704 — constant markup


def environment() -> Environment:
    """The Jinja2 environment of the templates, escaping every value."""
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(["html", "xml", "j2"]),
    )
    env.filters["bold_headers"] = _bold_headers
    env.filters["seller_status"] = seller_status
    env.filters["stars"] = _stars
    return env


def _is_sent(ns: NotificationStatus, force: bool) -> bool:
    """Whether a listing of this status goes into the email."""
    return ns != NotificationStatus.NOTIFIED or force


def email_title(
    listings: Sequence[Listing],
    notification_status: Sequence[NotificationStatus],
    force: bool = False,
) -> str:
    """``"Found 2 new and 1 discounted bike listings from facebook"``; "" if none is sent."""
    import inflect

    def count(status: NotificationStatus) -> int:
        return sum(1 for x in notification_status if x == status)

    n_notified = count(NotificationStatus.NOTIFIED) if force else 0
    parts = [
        f"{n} {label}"
        for n, label in (
            (count(NotificationStatus.NOT_NOTIFIED), "new"),
            (count(NotificationStatus.LISTING_CHANGED), "updated"),
            (count(NotificationStatus.LISTING_DISCOUNTED), "discounted"),
            (count(NotificationStatus.EXPIRED) + n_notified, "revisitable"),
        )
        if n > 0
    ]
    if not parts:
        return ""
    if len(parts) > 1:
        parts[-1] = f"and {parts[-1]}"
    n_sent = sum(1 for ns in notification_status if _is_sent(ns, force))
    noun = inflect.engine().plural_noun("listing", n_sent)
    first = listings[0]
    name = f"{first.name} " if first.name else ""
    return f"Found {' '.join(parts)} {name}{noun} from {first.marketplace}"


def email_text(
    listings: Sequence[Listing],
    ratings: Sequence[AIResponse],
    notification_status: Sequence[NotificationStatus],
    force: bool = False,
) -> str:
    """The plain-text part: each listing sent, with its price, link, seller and rating."""
    prefixes = {
        NotificationStatus.NOTIFIED: "[NOTIFIED] ",
        NotificationStatus.EXPIRED: "[REMINDER] ",
        NotificationStatus.LISTING_CHANGED: "[UPDATED] ",
        NotificationStatus.LISTING_DISCOUNTED: "[DISCOUNTED] ",
    }
    messages = []
    for listing, rating, ns in zip(
        listings, ratings, notification_status, strict=False
    ):
        if not _is_sent(ns, force):
            continue
        rated = rating.comment != AIResponse.NOT_EVALUATED
        lines = [
            prefixes.get(ns, "")
            + (f"[{rating.conclusion} ({rating.score})] " if rated else "")
            + listing.title,
            f"{listing.price}, {listing.location}",
            listing.post_url.split("?")[0],
            f"Seller: {seller_status(listing.seller_info)}",
        ]
        if rated:
            lines.append(f"AI: {rating.comment}")
        messages.append("\n".join(lines))
    return "\n\n".join(messages) + f"\n\nSent by AI Marketplace Monitor ({PROJECT_URL})"


def listing_images(
    listings: Sequence[Listing], logger: Logger | None = None
) -> Dict[str, InlineImage]:
    """The photos of the listings that can be attached, by image URL."""
    images: Dict[str, InlineImage] = {}
    for listing in listings:
        if not listing.image or listing.image in images:
            continue
        fetched = fetch_image(listing.image, logger=logger)
        if fetched is None:
            if logger:
                logger.debug(f"Failed to fetch image: {listing.image}")
            continue
        data = resize_image_data(fetched[0])
        if len(data) > MAX_IMAGE_BYTES:
            if logger:
                logger.debug(f"Image too large: {len(data)} bytes, skipped.")
            continue
        images[listing.image] = InlineImage(data, fetched[1], f"image_{len(images)}")
    return images


def listing_email(
    listings: Sequence[Listing],
    ratings: Sequence[AIResponse],
    notification_status: Sequence[NotificationStatus],
    force: bool = False,
    logger: Logger | None = None,
) -> EmailContent:
    """The email of the listings sent (new, changed or reminders; all with ``force``)."""
    sent = [
        (listing, rating, ns)
        for listing, rating, ns in zip(
            listings, ratings, notification_status, strict=False
        )
        if _is_sent(ns, force)
    ]
    images = listing_images([x[0] for x in sent], logger=logger)
    html = (
        environment()
        .get_template("email.html.j2")
        .render(
            listings=sent,
            force=force,
            item_name=(listings[0].name or "").capitalize(),
            NotificationStatus=NotificationStatus,
            image_cids={url: image.cid for url, image in images.items()},
        )
    )
    return EmailContent(
        text=email_text(listings, ratings, notification_status, force),
        html=html,
        images=tuple(images.values()),
    )


def _count(n: int, noun: str) -> str:
    return f"{n:,} {noun if n == 1 else noun + ('es' if noun.endswith('ch') else 's')}"


def digest_email(digest: "Digest") -> EmailContent:
    """The full daily digest: every item, with its matches, updates and rejections."""
    active, quiet = split_quiet(digest)
    when = "today" if digest.is_daily else digest.window
    no_matches = (
        f"No matches {when}; aimm ran {_count(digest.total.searches, 'search')}."
    )
    quiet_line = (
        f"Nothing new {digest.window}: "
        + ", ".join(f"{x.name} ({_count(x.searches, 'search')})" for x in quiet)
        + "."
        if quiet
        else ""
    )
    html = (
        environment()
        .get_template("digest.html.j2")
        .render(
            digest=digest,
            items=active,
            quiet_line=quiet_line,
            no_matches=no_matches,
            max_entries=MAX_ENTRIES,
            max_rejected=MAX_REJECTED,
        )
    )
    return EmailContent(text=render_full_digest(digest), html=html)


def sample_listing() -> Tuple[Listing, AIResponse]:
    """A sample listing, clearly marked as a test, with a photo bundled with this package.

    Every part of an alert is filled in, so that a test email shows the real layout.
    """
    listing = Listing(
        marketplace="aimm",
        name="test notification",
        id="aimm-test-notification",
        title="aimm test notification",
        image=SAMPLE_IMAGE.as_uri(),
        price="$100",
        post_url=PROJECT_URL,
        location="Houston, TX",
        seller="AI Marketplace Monitor",
        condition="New",
        description=(
            "This is a test message from AI Marketplace Monitor (aimm), not a real listing. "
            "A real notification shows the listing's description here."
        ),
    )
    rating = AIResponse(
        score=5,
        comment=(
            "Test: this is where aimm's AI explains how well a listing matches what you are "
            "looking for."
        ),
        name="test",
    )
    return listing, rating
