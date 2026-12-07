"""The [user] section, and what has been sent to the user."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, ClassVar, Dict, List

import pytest

from aimm_core.channels import supported_channels
from aimm_core.notification import (
    CHANNEL,
    RECIPIENT,
    NotificationStatus,
    PushNotificationConfig,
    notification_field,
)
from aimm_core.store import StoreScope
from aimm_core.testing import MemoryStore
from aimm_core.user import (
    User,
    UserConfig,
    recipient_options,
    sending_options,
    user_section,
)
from tests.conftest import demo_listing


@dataclass
class PagerChannel(PushNotificationConfig):
    """A channel with a recipient option of its own."""

    notify_method = "pager"
    required_fields: ClassVar[List[str]] = ["pager_url", "pager_number"]

    pager_url: str | None = notification_field(CHANNEL)
    pager_number: str | None = notification_field(RECIPIENT)


@pytest.fixture
def pager(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(supported_channels, "pager", PagerChannel)  # type: ignore[arg-type]


def test_a_user_names_who_receives(
    pager: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_CHAT", "42")
    user = user_section(
        "me",
        {
            "demo_chat": "${MY_CHAT}",
            "pager_number": "555",
            "notify_with": "demo",
            "max_retries": 2,
        },
    )
    # who receives, read as attributes
    assert user.recipients == {"demo_chat": "42", "pager_number": "555"}
    assert (user.demo_chat, user.pager_number) == ("42", "555")
    assert user.notify_with == ["demo"] and user.max_retries == 2
    assert user.message_format == "markdown"
    with pytest.raises(AttributeError):
        user.pager_url  # noqa: B018
    assert not hasattr(user, "nothing")
    assert user.channels() == []  # channels come from sections


def test_the_options_of_the_installed_channels(pager: None) -> None:
    # "email" is the recipient of aimm's own smtp provider
    assert recipient_options() == {"demo_chat", "pager_number", "email"}
    assert {"demo_token", "pager_url"} <= set(sending_options())
    assert not set(recipient_options()) & set(sending_options())


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({"demo_token": "t"}, "sets demo_token: a user names who receives"),
        ({"digest_at": "08:00"}, "the digest .digest_at., belong in email"),
        (
            {"color": "red"},
            "has no option color: no installed notification channel has it",
        ),
        (
            {"notify_with": [1]},
            "notify_with must be a list of email or notification section names",
        ),
        ({"remind": [1]}, "remind must be a time"),
        ({"remind": "10 minutes"}, "remind must be at least 1 hour"),
        ({"max_retries": "many"}, "max_retries must be an integer"),
    ],
)
def test_wrong_users_are_errors(
    pager: None, values: Dict[str, Any], error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        user_section("me", values)


@pytest.mark.parametrize(
    ("remind", "seconds"),
    [(None, None), (False, None), (True, 86400), ("2 hours", 7200), (3600, 3600)],
)
def test_remind(remind: Any, seconds: int | None) -> None:
    assert user_section("me", {"remind": remind}).remind == seconds


def test_what_was_sent_to_a_user_is_remembered(
    aimm_store: MemoryStore, tenant_store: StoreScope
) -> None:
    user = User(UserConfig(name="me"), store=tenant_store)
    listing = demo_listing("1", price="$100")
    assert user.notification_status(listing) == NotificationStatus.NOT_NOTIFIED
    user.to_cache(listing)
    assert tenant_store.get(user.notified_key(listing)) is not None
    assert user.notification_status(listing) == NotificationStatus.NOTIFIED

    user.config.remind = 1
    now = time.time()
    aimm_store.clock = lambda: now + 2
    assert user.notification_status(listing) == NotificationStatus.EXPIRED

    listing.price = "$90"
    assert user.notification_status(listing) == NotificationStatus.LISTING_DISCOUNTED
    listing.price = "$300"
    listing.description = "changed"
    assert user.notification_status(listing) == NotificationStatus.LISTING_CHANGED
    # a listing as a search page shows it: only its price is compared
    assert (
        user.notification_status(listing, compare_hash=False)
        == NotificationStatus.EXPIRED
    )


def test_a_disabled_user_is_not_notified(tenant_store: StoreScope) -> None:
    from aimm_core.ai import AIResponse
    from tests.conftest import DemoItemConfig

    user = User(UserConfig(name="me", enabled=False), store=tenant_store)
    listing = demo_listing("1")
    item = DemoItemConfig(name="bike", search_phrases=["bike"])
    assert not user.notify([listing], [AIResponse(5, "Great")], item)
    assert user.notification_status(listing) == NotificationStatus.NOT_NOTIFIED
