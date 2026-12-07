"""Notifications: the base class of every channel, and the push channels' common message.

A channel is a ``NotificationConfig`` subclass, provided by a plugin that registers its class
under the entry point group ``aimm_core.notification``, with the channel type as
the name::

    [project.entry-points."aimm_core.notification"]
    mychannel = "aimm_mychannel:MyChannelConfig"

A channel implements ``send_message`` (a push channel, built on ``PushNotificationConfig``,
which writes the message) or ``notify``. Its fields have a role (``notification_field``): who
receives (RECIPIENT, from ``[user]``), how it is sent (CHANNEL, from the section), or settings
every channel shares (COMMON).
"""

import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field, fields
from enum import Enum
from logging import Logger
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    DefaultDict,
    Deque,
    Dict,
    List,
    Mapping,
    Tuple,
    Type,
    TypeVar,
    cast,
)

from .ai import AIResponse, retry_after
from .listing import Listing
from .plugins import Provider
from .seller import seller_status
from .utils import BaseConfig, hilight

if TYPE_CHECKING:
    from .digest import Digest


class NotificationStatus(Enum):
    NOT_NOTIFIED = 0
    EXPIRED = 1
    NOTIFIED = 2
    LISTING_CHANGED = 3
    LISTING_DISCOUNTED = 4


# dataclass metadata key and values describing where a notification field belongs
ROLE = "role"
RECIPIENT = "recipient"  # who receives: stays on [user]
CHANNEL = "channel"  # how it is sent (credentials, servers): [notification.*]
COMMON = "common"  # delivery settings shared by every channel type
SECTION = "section"  # set on a section only, never in [user]


def notification_field(role: str, default: Any = None) -> Any:
    """Declare a notification field together with its role."""
    return field(default=default, metadata={ROLE: role})


def fields_with_role(cls: type, role: str) -> Tuple[str, ...]:
    """Names of the fields of a notification class that have the given role."""
    return tuple(f.name for f in fields(cls) if f.metadata.get(ROLE) == role)


TNotificationConfig = TypeVar("TNotificationConfig", bound="NotificationConfig")
# the longest wait a rate-limited service may ask for before a message is tried again
MAX_RETRY_AFTER = 300


def _status(error: Exception) -> int | None:
    """The HTTP status of an error (its own ``status_code``, or its ``response``'s), if any."""
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


@dataclass
class NotificationConfig(BaseConfig, Provider):
    # the channel type: the name of the channel's entry point
    notify_method: ClassVar[str] = ""
    required_fields: ClassVar[List[str]] = []
    # format of the digest if the channel does not follow message_format
    digest_format: ClassVar[str | None] = None
    # where a channel that sends the full digest (not the short one) has it, for the short
    # digests of other channels to point to, e.g. " in the email digest"; "" for a short one
    full_digest_where: ClassVar[str] = ""
    # the kind of its sections: "notification", or "email" for an email provider
    section_kind: ClassVar[str] = "notification"
    # how aimm names the channel to users ("My Channel")
    display_name: ClassVar[str] = ""
    # how the channel is offered for a new section
    type_description: ClassVar[str] = ""
    # the type of a section that names none, when several channels are installed
    is_default: ClassVar[bool] = False

    max_retries: int = notification_field(COMMON, 5)
    retry_delay: int = notification_field(COMMON, 60)
    # local time (HH:MM) of the daily digest this section sends; None for no digest
    digest_at: str | None = notification_field(SECTION)

    # Rate limiting configuration (disabled by default, but public for user config)
    rate_limit_enabled: bool = notification_field(COMMON, False)
    # seconds between sends per instance
    instance_rate_limit: float = notification_field(COMMON, 1.0)
    # messages per second across all instances
    global_rate_limit: int = notification_field(COMMON, 10)

    # Private tracking attributes
    _last_send_time: float | None = None

    # Class-level global tracking (shared across all notification types)
    _global_send_times: ClassVar[Deque[float]] = deque()
    _global_lock: ClassVar[threading.Lock] = threading.Lock()

    def handle_max_retries(self: "NotificationConfig") -> None:
        if not isinstance(self.max_retries, int):
            raise ValueError("max_retries must be an integer.")

    def handle_retry_delay(self: "NotificationConfig") -> None:
        if not isinstance(self.retry_delay, int):
            raise ValueError("retry_delay must be an integer.")

    def handle_digest_at(self: "NotificationConfig") -> None:
        if self.digest_at is None or self.digest_at is False:
            self.digest_at = None
            return
        matched = (
            re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", self.digest_at)
            if isinstance(self.digest_at, str)
            else None
        )
        if matched is None or int(matched.group(1)) > 23 or int(matched.group(2)) > 59:
            raise ValueError(
                f"{hilight(self.name)}: digest_at must be a local time such as '08:00'."
            )
        # schedule needs two-digit hours
        self.digest_at = f"{int(matched.group(1)):02d}:{matched.group(2)}"

    def _has_required_fields(self: "NotificationConfig") -> bool:
        return all(
            getattr(self, field, None) is not None for field in self.required_fields
        )

    # --- hooks: guidance other packages read, as data ---------------------------------------
    # Each has a neutral default; a plugin overrides the ones it supports.

    @classmethod
    def starter_config(cls: Type["NotificationConfig"], name: str = "") -> str:
        """The channel's part of the config aimm writes for a new user (TOML)."""
        return f"[{cls.section_kind}.{name or cls.notify_method}]\n"

    @classmethod
    def form_schema(cls: Type["NotificationConfig"]) -> "List[Dict[str, Any]] | None":
        """The form of a section of this channel, as fields a form describes."""
        return None

    @classmethod
    def option_help(cls: Type["NotificationConfig"]) -> Mapping[str, Any]:
        """Guidance on this channel's options, by option name."""
        return {}

    # --- end of hooks ---------------------------------------------------------------------------

    @classmethod
    def from_section(
        cls: Type[TNotificationConfig], name: str, values: Mapping[str, Any]
    ) -> TNotificationConfig:
        """A section of this channel type, from the values in the config file.

        The section remembers the keys it was given (``set_keys``): a value it was not given is
        a default, which does not replace the user's own value (see ``channels``). Raises
        ValueError for an option the channel does not have.
        """
        given = {k: v for k, v in values.items() if k not in ("type", "name")}
        allowed = {f.name for f in fields(cls)} - {"name"}
        unknown = sorted(k for k in given if k not in allowed or k.startswith("_"))
        if unknown:
            raise ValueError(
                f"{cls.section_kind.capitalize()} section {hilight(name)} has no option "
                f"{', '.join(unknown)}."
            )
        section = cls(name=name, **given)
        # not a field: it is not a config value, and fields are compared and copied
        section.__dict__["set_keys"] = frozenset(given)
        return section

    def send_message_with_retry(
        self: "NotificationConfig",
        title: str,
        message: str,
        logger: Logger | None = None,
    ) -> bool:
        """Send a message, waiting for the rate limits if enabled, and retrying on errors.

        An error the service answers with a 4xx status other than 429 (a wrong token, a bad
        request) is not retried: it would fail again. A 429 is retried after the wait the
        service asks for (``Retry-After``), at most ``MAX_RETRY_AFTER`` seconds.
        """
        if not self._has_required_fields():
            return False
        for attempt in range(self.max_retries):
            try:
                if self.rate_limit_enabled:
                    self._wait_for_rate_limit(logger)
                sent = self.send_message(title=title, message=message, logger=logger)
                if sent and logger:
                    logger.info(
                        f"""{hilight("[Notify]", "succ")} Sent {self.name} a message with title {hilight(title)}"""
                    )
                return sent
            except KeyboardInterrupt:
                raise
            except Exception as e:
                if logger:
                    logger.debug(
                        f"""{hilight("[Notify]", "fail")} Attempt {attempt + 1} failed: {e}"""
                    )
                status = _status(e)
                if status is not None and 400 <= status < 500 and status != 429:
                    if logger:
                        logger.error(
                            f"""{hilight("[Notify]", "fail")} {self.name} refused the message ({status}): {e}"""
                        )
                    return False
                if attempt < self.max_retries - 1:
                    wait = retry_after(e)
                    delay = (
                        self.retry_delay if wait is None else min(wait, MAX_RETRY_AFTER)
                    )
                    if logger:
                        logger.debug(
                            f"""{hilight("[Notify]", "fail")} Retrying in {delay:g} seconds..."""
                        )
                    time.sleep(delay)
                elif logger:
                    logger.error(
                        f"""{hilight("[Notify]", "fail")} Max retries reached. Failed to push note to {self.name}."""
                    )
        return False

    def _get_wait_time(self: "NotificationConfig") -> float:
        """Calculate instance-level wait time. Override for custom logic."""
        if not self.rate_limit_enabled or self._last_send_time is None:
            return 0.0

        elapsed = time.time() - self._last_send_time
        return max(0.0, self.instance_rate_limit - elapsed)

    def _get_global_wait_time(self: "NotificationConfig") -> float:
        """Seconds to wait so that channels send at most ``global_rate_limit`` a second."""
        cls = type(self)
        with cls._global_lock:
            if not cls._global_send_times:
                return 0.0

            current_time = time.time()

            # Remove timestamps older than 1 second
            while (
                cls._global_send_times
                and current_time - cls._global_send_times[0] > 1.0
            ):
                cls._global_send_times.popleft()

            if len(cls._global_send_times) < self.global_rate_limit:
                return 0.0

            # If we're at the limit, wait until the oldest message is more than 1 second old
            oldest_send_time = cls._global_send_times[0]
            wait_time = 1.0 - (current_time - oldest_send_time)
            return max(0.0, wait_time)

    @classmethod
    def _record_global_send_time(cls: Type["NotificationConfig"]) -> None:
        """Record the current time as a global send time."""
        with cls._global_lock:
            cls._global_send_times.append(time.time())

    def _wait_for_rate_limit(
        self: "NotificationConfig", logger: Logger | None = None
    ) -> None:
        """Wait for the rate limits, and record the send time."""
        if not self.rate_limit_enabled:
            return

        # Check both per-instance and global rate limits
        instance_wait = self._get_wait_time()
        global_wait = self._get_global_wait_time()

        # Use the longer of the two wait times
        wait_time = max(instance_wait, global_wait)

        if wait_time > 0:
            if logger:
                if global_wait > instance_wait:
                    logger.debug(
                        f"Rate limiting: waiting {wait_time:.1f} seconds (global limit: {self.global_rate_limit}s)"
                    )
                else:
                    logger.debug(
                        f"Rate limiting: waiting {wait_time:.1f} seconds (instance limit: {self.instance_rate_limit}s)"
                    )

            time.sleep(wait_time)

        # Record both per-instance and global send times
        self._last_send_time = time.time()
        self._record_global_send_time()

    def send_message(
        self: "NotificationConfig",
        title: str,
        message: str,
        logger: Logger | None = None,
    ) -> bool:
        raise NotImplementedError("send_message needs to be defined.")

    def send_digest(
        self: "NotificationConfig", digest: "Digest", logger: Logger | None = None
    ) -> bool:
        """Send the short (phone) daily digest, in the channel's format."""
        from .digest import render_phone_digest

        if not self._has_required_fields():
            return False
        fmt = (
            self.digest_format or getattr(self, "message_format", None) or "plain_text"
        )
        message = render_phone_digest(digest, fmt)
        return self.send_message_with_retry(digest.title, message, logger=logger)


@dataclass
class PushNotificationConfig(NotificationConfig):
    """A channel that sends text: aimm writes the message, the channel sends it."""

    # the listings of the message being sent, set by notify (empty otherwise); not
    # annotated, so that it is not a config field
    message_listings = cast(Tuple[Listing, ...], ())
    message_format: str | None = notification_field(COMMON)
    with_description: int | None = notification_field(COMMON)

    def handle_message_format(self: "PushNotificationConfig") -> None:
        if self.message_format is None:
            self.message_format = "markdown"

        # html is not offered: markdown formats a message on every channel that renders it
        # (a channel that takes HTML builds it itself)
        if self.message_format not in ["plain_text", "markdown"]:
            raise ValueError("message_format must be 'plain_text' or 'markdown'.")

    def handle_with_description(self: "PushNotificationConfig") -> None:
        if self.with_description is None:
            return

        if self.with_description is True:
            self.with_description = 1
        elif self.with_description is False:
            self.with_description = 0

        if not isinstance(self.with_description, int) or self.with_description < 0:
            raise ValueError(
                "with_description must be a boolean or a positive integer number."
            )

    def notify(
        self: "PushNotificationConfig",
        listings: List[Listing],
        ratings: List[AIResponse],
        notification_status: List[NotificationStatus],
        force: bool = False,
        logger: Logger | None = None,
    ) -> bool:
        if not self._has_required_fields():
            if logger:
                logger.debug(
                    f"Missing required fields  {', '.join(self.required_fields)}. No {self.notify_method} notification sent."
                )
            return False
        #
        # we send listings with different status with different messages
        msgs: DefaultDict[NotificationStatus, List[Tuple[Listing, str]]] = defaultdict(
            list
        )
        import inflect

        p = inflect.engine()
        for listing, rating, ns in zip(
            listings, ratings, notification_status, strict=False
        ):
            if ns == NotificationStatus.NOTIFIED and not force:
                continue
            if self.with_description is None:
                desc = listing.description
            elif self.with_description == 0:
                desc = ""
            elif (
                self.with_description == 1
                or len(listing.description) < self.with_description
            ):
                desc = listing.description
            else:
                desc = listing.description[: self.with_description] + "..."

            # always, so that a missing seller check shows (see seller_status); before the
            # description, which channels with a length limit may cut off
            seller = seller_status(listing.seller_info)
            if self.message_format == "plain_text":
                desc_newline = "\n" if desc else ""
                msg = (
                    (
                        f"{listing.title}\n{listing.price}, {listing.location}\n"
                        f"{listing.post_url.split('?')[0]}\nSeller: {seller}{desc_newline}{desc}"
                    )
                    if rating.comment == AIResponse.NOT_EVALUATED
                    else (
                        f"[{rating.conclusion} ({rating.score})] {listing.title}\n"
                        f"{listing.price}, {listing.location}\n"
                        f"{listing.post_url.split('?')[0]}\nSeller: {seller}\n{desc}{desc_newline}"
                        f"\nAI: {rating.comment}"
                    )
                )
            elif self.message_format == "markdown":
                desc_newline = "\n" if desc else ""
                msg = (
                    (
                        f"[**{listing.title}**]({listing.post_url.split('?')[0]})\n"
                        f"{listing.price}, {listing.location}\n**Seller**: {seller}"
                        f"{desc_newline}{desc}"
                    )
                    if rating.comment == AIResponse.NOT_EVALUATED
                    else (
                        f"[{rating.conclusion} ({rating.score})] "
                        f"[**{listing.title}**]({listing.post_url.split('?')[0]})\n"
                        f"{listing.price}, {listing.location}\n**Seller**: {seller}\n"
                        f"{desc}{desc_newline}"
                        f"\n**AI**: {rating.comment}"
                    )
                )
            msgs[ns].append((listing, msg))

        if not msgs:
            if logger:
                logger.debug("No new listings to notify.")
            return False

        for ns, listing_msg in msgs.items():
            if ns == NotificationStatus.NOT_NOTIFIED:
                title = f"Found {len(listing_msg)} new {p.plural_noun(listing.name, len(listing_msg))} from {listing.marketplace}"
            elif ns == NotificationStatus.EXPIRED:
                title = f"Another look at {len(listing_msg)} {p.plural_noun(listing.name, len(listing_msg))} from {listing.marketplace}"
            elif ns == NotificationStatus.LISTING_CHANGED:
                title = f"Found {len(listing_msg)} updated {p.plural_noun(listing.name, len(listing_msg))} from {listing.marketplace}"
            elif ns == NotificationStatus.LISTING_DISCOUNTED:
                title = f"Found {len(listing_msg)} discounted {p.plural_noun(listing.name, len(listing_msg))} from {listing.marketplace}"
            else:
                title = f"Resend {len(listing_msg)} {p.plural_noun(listing.name, len(listing_msg))} from {listing.marketplace}"

            message = "\n\n".join([x[1] for x in listing_msg])
            # the listings of this message, for a channel that sends more than text (their
            # links and photos)
            self.message_listings = tuple(x[0] for x in listing_msg)
            try:
                if not self.send_message_with_retry(title, message, logger=logger):
                    return False
            finally:
                self.message_listings = ()
        return True
