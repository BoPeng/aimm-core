"""Each notification section the user receives is a channel of its own, in a config."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List

import pytest

from ai_marketplace_monitor.ai import AIResponse
from ai_marketplace_monitor.channels import supported_channels
from ai_marketplace_monitor.config import Config, load_config_dicts
from ai_marketplace_monitor.digest import digest_channels
from ai_marketplace_monitor.notification import (
    CHANNEL,
    PushNotificationConfig,
    notification_field,
)
from ai_marketplace_monitor.testing import MemoryStore, demo_listing
from ai_marketplace_monitor.user import User, user_section
from tests.conftest import DemoChannel

HEAD = """
[marketplace.demo]
search_city = "houston"

[item.bike]
search_phrases = "bike"
"""


def _load(tmp_path: Path, text: str) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(HEAD + textwrap.dedent(text), encoding="utf-8")
    return Config([path])


@dataclass
class OtherChannel(PushNotificationConfig):
    """A channel type that sends plain text whatever the user's message_format."""

    notify_method = "other"
    required_fields: ClassVar[List[str]] = ["other_url"]

    other_url: str | None = notification_field(CHANNEL)

    def handle_message_format(self: "OtherChannel") -> None:
        self.message_format = "plain_text"

    def send_message(self: "OtherChannel", title: str, message: str, logger: Any = None) -> bool:
        return True


@pytest.fixture(autouse=True)
def plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(supported_channels, "other", OtherChannel)  # type: ignore[arg-type]


def test_a_section_value_wins_over_the_users(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
    [user]
    demo_chat = "1"

    [notification.group]
    demo_token = "1:bot"
    demo_chat = "-100"
    """,
    )
    [channel] = config.user.channels()
    assert isinstance(channel.config, DemoChannel)
    assert (channel.config.demo_token, channel.config.demo_chat) == ("1:bot", "-100")


def test_only_values_a_section_sets_replace_the_users(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
    [user]
    demo_chat = "1"
    max_retries = 1
    retry_delay = 0

    [notification.fast]
    demo_token = "a"

    [notification.slow]
    demo_token = "b"
    max_retries = 5
    """,
    )
    fast, slow = config.user.channels()
    # the section's defaults (5 retries, 60 seconds apart) are not its values
    assert (fast.config.max_retries, fast.config.retry_delay) == (1, 0)
    # a value the section sets wins, even when it equals the default
    assert (slow.config.max_retries, slow.config.retry_delay) == (5, 0)


def test_the_digest_goes_through_sections_with_digest_at(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
    [user]
    demo_chat = "1"

    [notification.daily]
    demo_token = "a"
    digest_at = "08:00"

    [notification.phone]
    demo_token = "t"
    """,
    )
    assert [c.name for c in config.user.channels()] == ["daily", "phone"]
    assert list(digest_channels(config.user)) == ["daily"]


def test_notify_with_names_sections_that_exist(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"\[user\]: There is no notification\.nope section"):
        _load(tmp_path, '[user]\ndemo_chat = "1"\nnotify_with = ["nope"]\n')


def test_a_user_without_a_config_has_no_channels() -> None:
    assert user_section("me", {"demo_chat": "1"}).channels() == []


@pytest.mark.parametrize("misplaced", [{"demo_token": "t"}, {"digest_at": "08:00"}])
def test_a_user_names_who_receives_not_how(misplaced: Dict[str, Any]) -> None:
    system, _ = load_config_dicts([])
    user = {
        "marketplace": {"demo": {"search_city": "houston"}},
        "item": {"bike": {"search_phrases": "bike"}},
        "user": misplaced,
    }
    with pytest.raises(ValueError, match=r"belong in notification\.\* sections"):
        Config.from_dicts(system, user)


def test_sections_given_as_data() -> None:
    config = Config.from_dict(
        {
            "marketplace": {"demo": {"search_city": "houston"}},
            "item": {"bike": {"search_phrases": "bike"}},
            "user": {"demo_chat": "1"},
            "notification": {"phone": {"demo_token": "t"}, "other": {"other_url": "u"}},
        }
    )
    assert [c.name for c in config.user.channels()] == ["phone", "other"]


def test_a_listing_is_sent_through_every_channel(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
    [user]
    demo_chat = "1"
    notify_with = ["first", "second"]

    [notification.first]
    demo_token = "first"

    [notification.second]
    demo_token = "second"
    """,
    )
    listing, rating = demo_listing("1", name="bike"), AIResponse(5, "A great match.")
    item = config.item["bike"]
    store = MemoryStore().scope("me")
    assert User(config.user, store=store).notify([listing], [rating], item, force=True)
    assert [name for name, _, _ in DemoChannel.sent] == ["first", "second"]


@pytest.mark.parametrize("user_format", [None, "plain_text", "markdown"])
def test_shared_format_and_channel_overrides(tmp_path: Path, user_format: str | None) -> None:
    setting = f'message_format = "{user_format}"' if user_format else ""
    config = _load(
        tmp_path,
        f"""
    [user]
    {setting}
    demo_chat = "1"

    [notification.phone]
    demo_token = "a"

    [notification.plain]
    demo_token = "b"
    message_format = "plain_text"

    [notification.markdown]
    demo_token = "c"
    message_format = "markdown"

    [notification.other]
    other_url = "https://other.example"
    """,
    )
    expected = user_format or "markdown"
    assert config.user.message_format == expected
    formats = {}
    for channel in config.user.channels():
        assert isinstance(channel.config, PushNotificationConfig)
        formats[channel.name] = channel.config.message_format
    assert formats == {
        "phone": expected,
        "plain": "plain_text",
        "markdown": "markdown",
        "other": "plain_text",
    }
