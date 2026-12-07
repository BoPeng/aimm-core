"""The [user] section: who receives notifications, and what has been sent to them.

A configuration is one user's (a tenant of the engine). The section names who receives (the
RECIPIENT fields of the installed channels, such as an address or a chat id), the sections the
user receives (``notify_with``, every enabled one when unset), and the delivery settings every
channel shares (``max_retries``, ``message_format``, ...). How messages are sent belongs in the
[email.*] and [notification.*] sections; ``channels.user_channels`` combines the two.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from logging import Logger
from typing import TYPE_CHECKING, Any, Collection, Dict, List, Mapping, Set, Tuple

from .ai import AIResponse
from .channels import Channel, channel_classes, channel_options
from .evaluations import NOTIFIED, EvaluationRecord, record_evaluation
from .listing import Listing
from .marketplaces.base import TItemConfig, option_names
from .notification import (
    RECIPIENT,
    NotificationStatus,
    PushNotificationConfig,
    fields_with_role,
)
from .utils import CacheType, Counter, CounterItem, convert_to_seconds, hilight

if TYPE_CHECKING:
    from .store import StoreScope


# the name of the [user] section, in messages
USER = "user"


@dataclass
class UserConfig(PushNotificationConfig):
    """The [user] section.

    It has the delivery settings every channel shares (COMMON fields, with their defaults), and
    the recipient values of the installed channels in ``recipients``, read as attributes
    (``user.chat_id``): a channel takes its fields from the user (``channels.channel_config``).
    """

    notify_with: List[str] | None = None
    remind: int | None = None
    # who receives, for each channel type, e.g. {"<channel>_chat_id": "..."}
    recipients: Dict[str, Any] = field(default_factory=dict)
    # the user's channels, set by Config.expand_notifications
    _channels: List[Channel] | None = field(default=None, repr=False, compare=False)

    def __getattr__(self: "UserConfig", name: str) -> Any:
        """A recipient value, as an attribute; AttributeError for anything else."""
        recipients = self.__dict__.get("recipients")
        if recipients is not None and name in recipients:
            return recipients[name]
        raise AttributeError(name)

    def handle_recipients(self: "UserConfig") -> None:
        if not isinstance(self.recipients, dict):
            raise ValueError("[user] recipients must be a table.")
        # each value as BaseConfig expands the fields: ${VAR} from the environment
        for key, value in list(self.recipients.items()):
            if isinstance(value, str):
                self.recipients[key] = self._value_from_environ(value)
            elif isinstance(value, list) and all(isinstance(x, str) for x in value):
                self.recipients[key] = [self._value_from_environ(x) for x in value]

    def channels(self: "UserConfig") -> List[Channel]:
        """The channels the user is notified through (see ``channels.user_channels``).

        Channels come from sections: a user made without a config has none.
        """
        return self._channels if self._channels is not None else []

    def handle_remind(self: "UserConfig") -> None:
        if self.remind is None:
            return

        if self.remind is False:
            self.remind = None
            return

        if self.remind is True:
            # if set to true but no specific time, set to 1 day
            self.remind = 60 * 60 * 24
            return

        if isinstance(self.remind, str):
            try:
                self.remind = convert_to_seconds(self.remind)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                raise ValueError(f"[user] remind {self.remind} is not recognized.") from e
            if self.remind < 60 * 60:
                raise ValueError("[user] remind must be at least 1 hour.")

        if not isinstance(self.remind, int):
            raise ValueError("[user] remind must be a time (e.g. 1 day) or false.")

    def handle_notify_with(self: "UserConfig") -> None:
        if self.notify_with is None:
            return

        if isinstance(self.notify_with, str):
            self.notify_with = [self.notify_with]

        if not isinstance(self.notify_with, list) or not all(
            isinstance(x, str) for x in self.notify_with
        ):
            raise ValueError(
                "[user] notify_with must be a list of email or notification section names."
            )


def recipient_options() -> Set[str]:
    """The recipient options of the installed channels."""
    return {f for cls in channel_classes() for f in fields_with_role(cls, RECIPIENT)}


def sending_options() -> Tuple[str, ...]:
    """Options of the installed channels that say how a message is sent."""
    recipients = recipient_options()
    return tuple(
        dict.fromkeys(
            f for cls in channel_classes() for f in channel_options(cls) if f not in recipients
        )
    )


def user_tables(
    section: Mapping[str, Any], account: str, named: Collection[str]
) -> Dict[str, Dict[str, Any]]:
    """The users of the ``[user]`` section, by name, as the options each sets.

    ``[user.<name>]`` is a user. Options of a plain ``[user]`` are those of the account's own
    user, named after the account. That user is added when there is no user at all, or when
    an item or marketplace names it (``named``: the names in their ``notify``).
    """
    users = {
        k: dict(v) for k, v in section.items() if isinstance(v, Mapping) and k != "recipients"
    }
    plain = {k: v for k, v in section.items() if k not in users}
    if plain or not users or account in named:
        users[account] = {**plain, **users.get(account, {})}
    return users


def user_section(name: str, values: Mapping[str, Any]) -> UserConfig:
    """One user (``[user.<name>]``), from the values in the config file.

    Raises ValueError for an option that belongs in a section (how messages are sent, the
    digest) and for one that neither a user nor an installed channel has.
    """
    misplaced = sorted(k for k in values if k in sending_options() or k == "digest_at")
    if misplaced:
        raise ValueError(
            f"[user] sets {', '.join(misplaced)}: a user names who receives "
            "(an address, a chat id, ...) and the sections it receives (notify_with); how "
            "messages are sent, and the digest (digest_at), belong in email.* and "
            "notification.* sections."
        )
    own = option_names(UserConfig) - {"recipients", "digest_at"}
    recipients = recipient_options()
    unknown = sorted(k for k in values if k not in own and k not in recipients)
    if unknown:
        raise ValueError(
            f"[user] has no option {', '.join(unknown)}: no installed "
            "notification channel has it."
        )
    user = UserConfig(
        name=name,
        recipients={k: v for k, v in values.items() if k in recipients},
        **{k: v for k, v in values.items() if k in own},
    )
    # what the user set (not its defaults), for the channels (see channels.channel_config)
    user.__dict__["set_keys"] = frozenset(values)
    return user


def to_price(price: str | None) -> float:
    """A price as a number; a missing or unreadable price is "very expensive"."""
    if not price or price == "**unspecified**":
        return 999999999
    matched = re.match(r"(\D*)\d+", price)
    if matched:
        currency = matched.group(1).strip()
        price = price.replace(currency, "")
    try:
        return float(price.split("|")[0].replace(",", "").replace(" ", ""))
    except ValueError:
        return 999999999


def price_dropped(old_price: str | None, new_price: str | None) -> bool:
    """Whether the new price is lower than the old one."""
    return to_price(old_price) > to_price(new_price)


class User:
    """The user of a tenant: who is notified, and what has been sent to them.

    What was sent is kept in the tenant's part of the store (``store``).
    """

    def __init__(
        self: "User",
        config: UserConfig,
        logger: Logger | None = None,
        store: "StoreScope | None" = None,
        account: str | None = None,
    ) -> None:
        # the account's own user keeps the keys of a one-user account
        self.account = account
        self.name = config.name
        self.config = config
        self.logger = logger
        self.store = store

    def notified_key(self: "User", listing: Listing) -> Tuple[str, ...]:
        key = (CacheType.USER_NOTIFIED.value, listing.marketplace, listing.id)
        return key if self.account in (None, self.name) else (*key, self.name)

    def _now(self: "User") -> datetime:
        return datetime.fromtimestamp(self.store.now()) if self.store else datetime.now()

    def to_cache(self: "User", listing: Listing) -> None:
        if self.store is None:
            return
        self.store.set(
            self.notified_key(listing),
            (self._now().strftime("%Y-%m-%d %H:%M:%S"), listing.hash, listing.price),
            tag=CacheType.USER_NOTIFIED.value,
        )

    def notification_status(
        self: "User", listing: Listing, compare_hash: bool = True
    ) -> NotificationStatus:
        """Whether the user was notified of the listing, and whether it changed since.

        ``compare_hash`` False ignores changes other than the price (a listing as a search
        page shows it has no description to compare).
        """
        notified = self.store.get(self.notified_key(listing)) if self.store else None
        if notified is None:
            return NotificationStatus.NOT_NOTIFIED

        # (date, hash, price): a list as the store keeps it
        notification_date, listing_hash, listing_price = notified

        if listing_price is not None and price_dropped(listing_price, listing.price):
            return NotificationStatus.LISTING_DISCOUNTED

        # if listing_hash is not None, we need to check if the listing is still valid
        if compare_hash and listing_hash is not None and listing_hash != listing.hash:
            return NotificationStatus.LISTING_CHANGED

        # notified before and remind is None, so one notification will remain valid forever
        if self.config.remind is None:
            return NotificationStatus.NOTIFIED

        # if remind is not None, we need to check the time
        expired = datetime.strptime(notification_date, "%Y-%m-%d %H:%M:%S") + timedelta(
            seconds=self.config.remind
        )
        # if expired is in the future, user is already notified.
        return NotificationStatus.NOTIFIED if expired > self._now() else NotificationStatus.EXPIRED

    def notify(
        self: "User",
        listings: List[Listing],
        ratings: List[AIResponse],
        item_config: TItemConfig,
        force: bool = False,
        days: float | None = None,
    ) -> bool:
        """Send the listings through the user's channels; whether any channel sent them.

        Each listing sent is remembered, and recorded as notified (kept ``days`` days).
        """
        if self.config.enabled is False:
            if self.logger:
                self.logger.info(f"""{hilight("[Notify]", "skip")} The user is disabled.""")
            return False
        statuses = [self.notification_status(listing) for listing in listings]

        sent = [
            channel.config.notify(  # type: ignore[attr-defined]
                listings, ratings, statuses, force=force, logger=self.logger
            )
            for channel in self.config.channels()
        ]
        if not any(sent):
            return False
        if self.store is None:
            return True
        Counter(self.store).increment(CounterItem.NOTIFICATIONS_SENT, item_config.name)
        for listing, rating, ns in zip(listings, ratings, statuses, strict=False):
            if force or ns != NotificationStatus.NOTIFIED:
                self.to_cache(listing)
                rated = rating.comment != AIResponse.NOT_EVALUATED
                record_evaluation(
                    self.store,
                    EvaluationRecord.from_listing(
                        listing,
                        item=item_config.name,
                        stage=NOTIFIED,
                        rating=rating.score if rated else None,
                        ai_comment=rating.comment if rated else "",
                        now=self.store.now(),
                    ),
                    days=days,
                )
        return True
