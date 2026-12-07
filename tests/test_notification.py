"""The base of every channel: sections, retries, rate limits, push messages and test messages.

Messages go through ``DemoChannel`` (tests/conftest.py), which records them.
"""

from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from aimm_core import notification
from aimm_core.ai import AIResponse
from aimm_core.notification import (
    CHANNEL,
    COMMON,
    RECIPIENT,
    SECTION,
    NotificationConfig,
    NotificationStatus,
    fields_with_role,
)
from tests.conftest import DemoChannel, demo_listing

# ------------------------------------------------------------------------------- sections


def test_fields_have_roles() -> None:
    assert fields_with_role(DemoChannel, CHANNEL) == ("demo_token",)
    assert fields_with_role(DemoChannel, RECIPIENT) == ("demo_chat",)
    assert fields_with_role(DemoChannel, SECTION) == ("digest_at",)
    assert "max_retries" in fields_with_role(DemoChannel, COMMON)
    assert "message_format" in fields_with_role(DemoChannel, COMMON)


def test_a_section_remembers_the_values_it_sets() -> None:
    section = DemoChannel.from_section("phone", {"type": "demo", "demo_token": "t"})
    assert isinstance(section, DemoChannel)
    assert (section.name, section.demo_token) == ("phone", "t")
    assert vars(section)["set_keys"] == frozenset({"demo_token"})


def test_a_section_has_only_its_channels_options() -> None:
    with pytest.raises(ValueError, match="has no option _last_send_time, colour"):
        DemoChannel.from_section("phone", {"colour": "red", "_last_send_time": 1})


def test_digest_at_is_a_section_option() -> None:
    assert DemoChannel(name="p", digest_at="8:05").digest_at == "08:05"
    assert DemoChannel(name="p", digest_at=False).digest_at is None  # type: ignore[arg-type]
    for bad in ("25:00", "8am", "08:60", 8):
        with pytest.raises(ValueError, match="digest_at"):
            DemoChannel(name="p", digest_at=bad)  # type: ignore[arg-type]


def test_hooks_have_neutral_defaults() -> None:
    assert DemoChannel.starter_config() == "[notification.demo]\n"
    assert DemoChannel.starter_config("phone") == "[notification.phone]\n"
    assert DemoChannel.form_schema() is None and DemoChannel.option_help() == {}


# ------------------------------------------------------------------------- push messages


def channel(**kwargs: Any) -> DemoChannel:
    values = {"demo_token": "t", "demo_chat": "42", "retry_delay": 0, **kwargs}
    return DemoChannel(name="phone", **values)


def rated(score: int = 5, comment: str = "Great price.") -> AIResponse:
    return AIResponse(score=score, comment=comment, name="demo")


def test_a_channel_without_its_required_fields_sends_nothing() -> None:
    config = DemoChannel(name="phone", demo_token="t")
    listing = demo_listing("1", name="bike")
    assert not config.notify([listing], [rated()], [NotificationStatus.NOT_NOTIFIED])
    assert DemoChannel.sent == []


def test_markdown_message() -> None:
    listing = demo_listing("1", name="bike", description="Barely used.")
    assert channel().notify([listing], [rated()], [NotificationStatus.NOT_NOTIFIED])
    ((name, title, message),) = DemoChannel.sent
    assert name == "phone"
    assert title == "Found 1 new bike from demo"
    assert message.startswith(
        "[Great deal (5)] [**Road bike**](https://demo.example/item/1)\n"
    )
    assert "**Seller**: " in message and "Barely used." in message
    assert message.endswith("**AI**: Great price.")


def test_plain_text_message_without_a_rating() -> None:
    listing = demo_listing("1", name="bike", description="x" * 50)
    not_rated = AIResponse(score=1, comment=AIResponse.NOT_EVALUATED)
    config = channel(message_format="plain_text", with_description=10)
    assert config.notify([listing], [not_rated], [NotificationStatus.NOT_NOTIFIED])
    ((_, _, message),) = DemoChannel.sent
    assert message.startswith(
        "Road bike\n$100, Houston, TX\nhttps://demo.example/item/1\n"
    )
    assert message.endswith("x" * 10 + "...")
    assert "AI:" not in message


def test_html_is_not_a_message_format() -> None:
    with pytest.raises(
        ValueError, match="message_format must be 'plain_text' or 'markdown'"
    ):
        channel(message_format="html")


def test_one_message_per_status_and_none_for_notified_listings() -> None:
    listings = [demo_listing(str(i), name="bike") for i in range(4)]
    statuses = [
        NotificationStatus.NOT_NOTIFIED,
        NotificationStatus.NOTIFIED,
        NotificationStatus.LISTING_DISCOUNTED,
        NotificationStatus.EXPIRED,
    ]
    assert channel().notify(listings, [rated()] * 4, statuses)
    assert [title for _, title, _ in DemoChannel.sent] == [
        "Found 1 new bike from demo",
        "Found 1 discounted bike from demo",
        "Another look at 1 bike from demo",
    ]
    # nothing new
    DemoChannel.sent.clear()
    assert not channel().notify(listings[:1], [rated()], [NotificationStatus.NOTIFIED])
    assert DemoChannel.sent == []


def test_a_channel_sees_the_listings_of_the_message_it_sends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: List[Any] = []

    def send(self: DemoChannel, title: str, message: str, logger: Any = None) -> bool:
        seen.append(self.message_listings)
        return True

    monkeypatch.setattr(DemoChannel, "send_message", send)
    listings = [demo_listing("1", name="bike"), demo_listing("2", name="bike")]
    config = channel()
    config.notify(listings, [rated()] * 2, [NotificationStatus.NOT_NOTIFIED] * 2)
    assert seen == [tuple(listings)]
    assert config.message_listings == ()


# ---------------------------------------------------------------------------- retries


def test_a_failed_send_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: List[str] = []

    def send(self: DemoChannel, title: str, message: str, logger: Any = None) -> bool:
        calls.append(title)
        if len(calls) < 3:
            raise RuntimeError("503")
        return True

    monkeypatch.setattr(DemoChannel, "send_message", send)
    monkeypatch.setattr(notification.time, "sleep", lambda s: None)
    assert channel(max_retries=3).send_message_with_retry("t", "m") is True
    assert len(calls) == 3
    calls.clear()
    assert channel(max_retries=2).send_message_with_retry("t", "m") is False
    assert len(calls) == 2


# ------------------------------------------------------------------------- rate limits


class TestRateLimiting:
    @pytest.fixture
    def base_config(self) -> NotificationConfig:
        config = NotificationConfig(name="test_base")
        config.rate_limit_enabled = True
        return config

    def test_get_wait_time_disabled(self) -> None:
        config = NotificationConfig(name="test")
        config._last_send_time = time.time() - 0.5
        assert config._get_wait_time() == 0.0

    def test_get_wait_time_enabled(self, base_config: NotificationConfig) -> None:
        base_config._last_send_time = time.time() - 0.5
        assert 0.4 < base_config._get_wait_time() <= 0.6

    def test_get_wait_time_no_previous_send(
        self, base_config: NotificationConfig
    ) -> None:
        base_config._last_send_time = None
        assert base_config._get_wait_time() == 0.0

    def test_global_rate_limit(self) -> None:
        config = NotificationConfig(name="test", global_rate_limit=30)
        NotificationConfig._global_send_times.clear()
        assert config._get_global_wait_time() == 0.0
        # old sends are forgotten
        for _ in range(50):
            NotificationConfig._global_send_times.append(time.time() - 2.0)
        assert config._get_global_wait_time() == 0.0
        # 30 sends in the last second: wait until the oldest is a second old
        now = time.time()
        for i in range(30):
            NotificationConfig._global_send_times.append(now - 0.9 + i * 0.03)
        assert 0 < config._get_global_wait_time() <= 0.11
        # the limit is the channel's own
        assert (
            NotificationConfig(
                name="more", global_rate_limit=40
            )._get_global_wait_time()
            == 0
        )
        NotificationConfig._global_send_times.clear()

    def test_rate_limited_sends_wait(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sleeps: List[float] = []
        monkeypatch.setattr(notification.time, "sleep", sleeps.append)
        NotificationConfig._global_send_times.clear()
        config = channel(rate_limit_enabled=True, instance_rate_limit=10.0)
        assert config.send_message_with_retry("t", "m") and sleeps == []
        assert config.send_message_with_retry("t", "m")
        assert len(sleeps) == 1 and 9 < sleeps[0] <= 10
        NotificationConfig._global_send_times.clear()


class _HTTPError(Exception):
    def __init__(
        self: "_HTTPError", status: int, headers: Dict[str, str] | None = None
    ) -> None:
        super().__init__(f"HTTP {status}")
        self.status_code = status
        self.response = type(
            "R", (), {"status_code": status, "headers": headers or {}}
        )()


@pytest.mark.parametrize(
    ("errors", "sent", "attempts", "sleeps"),
    [
        ([_HTTPError(401)], False, 1, []),  # a wrong token: not tried again
        ([_HTTPError(500), None], True, 2, [0]),  # a server error: tried again
        (
            [_HTTPError(429, {"retry-after": "7"}), None],
            True,
            2,
            [7.0],
        ),  # the wait asked for
        (
            [_HTTPError(429, {"retry-after": "9999"}), None],
            True,
            2,
            [300],
        ),  # at most 5 minutes
    ],
)
def test_what_is_tried_again(
    monkeypatch: pytest.MonkeyPatch,
    errors: List[Any],
    sent: bool,
    attempts: int,
    sleeps: List[float],
) -> None:
    waited: List[float] = []
    monkeypatch.setattr(notification.time, "sleep", waited.append)
    calls: List[int] = []

    def send(self: Any, title: str, message: str, logger: Any = None) -> bool:
        calls.append(1)
        error = errors[len(calls) - 1]
        if error is not None:
            raise error
        return True

    monkeypatch.setattr(DemoChannel, "send_message", send)
    config = channel(max_retries=3, retry_delay=0)
    assert config.send_message_with_retry("t", "m") is sent
    assert len(calls) == attempts and waited == sleeps
