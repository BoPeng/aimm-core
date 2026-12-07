"""`request`: a note in any section saying what the user asked for, kept out of everything else."""

from __future__ import annotations

from pathlib import Path

import pytest

from aimm_core.config import Config
from tests.conftest import DemoChannel, DemoItemConfig

BASE = """
[marketplace.demo]
search_city = "houston"
request = "I live in Houston"

[user]
demo_chat = "1"
request = "Alice gets demo messages"

[item.bike]
search_phrases = "bike"
request = "a road bike"

[ai.demo]
api_key = "demo-key"
request = "use the demo AI"

[notification.phone]
demo_token = "123:abc"
demo_chat = "2"
request = "demo bot"

[region.home]
search_city = ["houston"]
request = "home region"

[monitor]
request = "defaults"
"""


def _load(tmp_path: Path, text: str) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return Config([path])


def test_request_accepted_on_every_section(tmp_path: Path) -> None:
    cfg = _load(tmp_path, BASE)
    assert cfg.marketplace["demo"].request == "I live in Houston"
    assert cfg.item["bike"].request == "a road bike"
    assert cfg.ai["demo"].request == "use the demo AI"
    assert cfg.notification["phone"].request == "demo bot"
    assert cfg.region["home"].request == "home region"
    assert cfg.monitor.request == "defaults"
    assert cfg.user.request == "Alice gets demo messages"


def test_notification_request_is_not_merged_into_user(tmp_path: Path) -> None:
    # alice has no notify_with, so she receives notification.phone
    cfg = _load(tmp_path, BASE)
    phone = next(c for c in cfg.user.channels() if c.name == "phone")
    assert isinstance(phone.config, DemoChannel)
    assert phone.config.demo_token == "123:abc"
    assert phone.config.request == "Alice gets demo messages"
    assert cfg.user.request == "Alice gets demo messages"


def test_request_must_be_a_string() -> None:
    with pytest.raises(ValueError, match="request must be a string"):
        DemoItemConfig(name="bike", search_phrases=["bike"], request=3)  # type: ignore[arg-type]


def test_request_is_not_env_expanded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIMM_TEST_REQUEST", "expanded")
    item = DemoItemConfig(
        name="bike", search_phrases=["bike"], request="${AIMM_TEST_REQUEST}"
    )
    assert item.request == "${AIMM_TEST_REQUEST}"


def test_request_does_not_change_hash() -> None:
    plain = DemoItemConfig(name="bike", search_phrases=["bike"])
    with_request = DemoItemConfig(
        name="bike", search_phrases=["bike"], request="anything"
    )
    assert plain.hash == with_request.hash
    other = DemoItemConfig(name="bike", search_phrases=["scooter"])
    assert plain.hash != other.hash
