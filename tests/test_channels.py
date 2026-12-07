"""The channels of the user: one per section received, with the user's values under the section's."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from ai_marketplace_monitor.ai import AIResponse
from ai_marketplace_monitor.channels import (
    channel_config,
    notification_section,
    received_sections,
    supported_channels,
)
from ai_marketplace_monitor.notification import NotificationStatus
from ai_marketplace_monitor.testing import demo_listing
from tests.conftest import DemoChannel, DemoUser


def sections(**values: Dict[str, Any]) -> Dict[str, Any]:
    """[notification.<name>] sections, by name."""
    return {k: notification_section(k, v) for k, v in values.items()}


def test_the_channel_types_are_the_plugins() -> None:
    assert dict(supported_channels) == {"demo": DemoChannel}
    assert supported_channels.type_key == "type"


def test_a_notification_section_is_a_section_of_its_channel() -> None:
    section = notification_section("phone", {"type": "demo", "demo_token": "t"})
    assert isinstance(section, DemoChannel) and section.demo_token == "t"
    assert isinstance(notification_section("demo", {}), DemoChannel)  # by its name
    assert isinstance(notification_section("phone", {"demo_token": "t"}), DemoChannel)
    with pytest.raises(ValueError, match="type 'nope' is not installed"):
        notification_section("phone", {"type": "nope"})


def test_two_sections_of_a_channel_are_two_channels() -> None:
    user = DemoUser(
        demo_chat="42", sections=sections(phone={"demo_token": "a"}, tablet={"demo_token": "b"})
    )
    channels = user.channels()
    assert [c.name for c in channels] == ["phone", "tablet"]
    assert [c.config.demo_token for c in channels] == ["a", "b"]  # type: ignore[attr-defined]
    # who receives comes from the user
    assert all(c.config.demo_chat == "42" for c in channels)  # type: ignore[attr-defined]


def test_a_section_value_wins_over_the_users() -> None:
    user = DemoUser(
        demo_chat="42",
        message_format="plain_text",
        sections=sections(
            phone={"demo_token": "a", "demo_chat": "7", "message_format": "markdown"}
        ),
    )
    (channel,) = user.channels()
    assert channel.config.demo_chat == "7"  # type: ignore[attr-defined]
    assert channel.config.message_format == "markdown"  # type: ignore[attr-defined]


def test_only_values_a_section_sets_replace_the_users() -> None:
    user = DemoUser(demo_chat="42", max_retries=3, sections=sections(phone={"demo_token": "a"}))
    (channel,) = user.channels()
    # the section's default max_retries (5) does not replace the user's
    assert channel.config.max_retries == 3
    # a section built without set_keys sets every value it has
    config = channel_config(DemoChannel, user, DemoChannel(name="x", demo_token="b"))
    assert config.max_retries == 5


def test_identical_sections_send_once() -> None:
    user = DemoUser(
        demo_chat="42", sections=sections(phone={"demo_token": "a"}, again={"demo_token": "a"})
    )
    assert [c.name for c in user.channels()] == ["phone"]


def test_disabled_and_incomplete_sections_are_left_out() -> None:
    user = DemoUser(
        demo_chat="42",
        sections=sections(
            off={"demo_token": "a", "enabled": False},
            incomplete={"type": "demo"},
            phone={"demo_token": "b"},
        ),
    )
    assert [c.name for c in user.channels()] == ["phone"]
    # a user without a chat id receives none of them
    assert DemoUser(sections=user.sections).channels() == []


def test_notify_with_names_the_sections_received() -> None:
    all_sections = sections(phone={"demo_token": "a"}, tablet={"demo_token": "b"})
    user = DemoUser(notify_with=["tablet", "phone", "tablet"])
    assert received_sections(user, all_sections) == ["tablet", "phone"]
    with pytest.raises(ValueError, match=r"There is no notification\.nope section"):
        received_sections(DemoUser(notify_with=["nope"]), all_sections)


def test_a_listing_is_sent_through_every_channel() -> None:
    user = DemoUser(
        demo_chat="42", sections=sections(phone={"demo_token": "a"}, tablet={"demo_token": "b"})
    )
    listing, rating = demo_listing("1", name="bike"), AIResponse(5, "A great match.")
    for channel in user.channels():
        assert channel.config.notify(  # type: ignore[attr-defined]
            [listing], [rating], [NotificationStatus.NOT_NOTIFIED]
        )
    assert [name for name, _, _ in DemoChannel.sent] == ["phone", "tablet"]


def test_a_preset_of_a_channel_is_chosen_by_name_not_by_its_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Preset(DemoChannel):
        notify_method = "preset"

    monkeypatch.setitem(supported_channels, "preset", Preset)  # type: ignore[arg-type]
    # the options are the base type's: the section is a demo one
    assert isinstance(notification_section("phone", {"demo_token": "t"}), DemoChannel)
    assert not isinstance(notification_section("phone", {"demo_token": "t"}), Preset)
    # by its name, or its type, it is the preset
    assert isinstance(notification_section("preset", {"demo_token": "t"}), Preset)
    assert isinstance(notification_section("x", {"type": "preset"}), Preset)


def test_a_channel_keeps_its_own_defaults_unless_the_user_sets_them() -> None:
    from dataclasses import dataclass

    from ai_marketplace_monitor.notification import COMMON, notification_field
    from ai_marketplace_monitor.user import user_section

    @dataclass
    class Paced(DemoChannel):
        notify_method = "paced"
        rate_limit_enabled: bool = notification_field(COMMON, True)

    section = Paced.from_section("phone", {"demo_token": "t"})
    # the user sets who receives, not the pacing: the channel's default stays
    plain = channel_config(Paced, user_section("me", {"demo_chat": "1"}), section)
    assert plain.rate_limit_enabled is True and plain.name == "phone"
    off = channel_config(
        Paced, user_section("me", {"demo_chat": "1", "rate_limit_enabled": False}), section
    )
    assert off.rate_limit_enabled is False
