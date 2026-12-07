"""[email.*] sections: a kind of their own, which only plugins provide."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, List

import pytest

from aimm_core.channels import supported_emails
from aimm_core.cli import PLUGIN_GROUPS
from aimm_core.config import CORE_SECTIONS, Config
from aimm_core.digest import digest_channels
from aimm_core.mail import EmailNotificationConfig
from aimm_core.notification import (
    CHANNEL,
    RECIPIENT,
    NotificationConfig,
    notification_field,
)
from aimm_core.plugins import registry

HEAD = """
[marketplace.demo]
search_city = "houston"

[item.bike]
search_phrases = "bike"
"""


@dataclass
class DemoMail(NotificationConfig):
    """An email channel of a plugin."""

    notify_method = "demomail"
    section_kind: ClassVar[str] = "email"
    required_fields: ClassVar[List[str]] = ["mail_host"]

    mail_host: str | None = notification_field(CHANNEL)
    mail_to: str | None = notification_field(RECIPIENT)

    def send_message(
        self: "DemoMail", title: str, message: str, logger: Any = None
    ) -> bool:
        return True


@pytest.fixture
def mail(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(supported_emails, "demomail", DemoMail)  # type: ignore[arg-type]


def _load(tmp_path: Path, text: str) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(HEAD + textwrap.dedent(text), encoding="utf-8")
    return Config([path])


BOTH = """
[email.home]
mail_host = "smtp.example.com"
digest_at = "08:00"

[email.phone]
mail_host = "other.example.com"

[notification.phone]
type = "demo"
demo_token = "t"

[user]
demo_chat = "1"
mail_to = "me@example.com"
"""


def test_email_is_a_kind_of_section_with_smtp_built_in() -> None:
    assert "email" in CORE_SECTIONS
    assert "aimm_core.email" in PLUGIN_GROUPS
    assert registry("email")["smtp"] is EmailNotificationConfig


def test_any_server_needs_no_plugin(tmp_path: Path) -> None:
    config = _load(
        tmp_path,
        """
        [email.home]
        smtp_server = "smtp.example.com"
        smtp_password = "secret"

        [user]
        email = "me@example.com"
        """,
    )
    assert type(config.email["home"]) is EmailNotificationConfig
    assert [c.name for c in config.user.channels()] == ["email.home"]


@pytest.mark.parametrize(
    ("name", "package"),
    [("gmail", "aimm-email"), ("sohu", "aimm-email"), ("unitysvc", "aimm-unitysvc")],
)
def test_a_known_provider_that_is_missing_is_not_taken_for_a_server(
    tmp_path: Path, name: str, package: str
) -> None:
    if name in registry("email"):
        pytest.skip(f"{name} is installed")
    with pytest.raises(ValueError, match=f"pip install {package}"):
        _load(tmp_path, f"[email.{name}]\n[user]\n")
    # with a server of its own, the name is just a name
    _load(tmp_path, f'[email.{name}]\nsmtp_server = "smtp.example.com"\n[user]\n')


@pytest.mark.usefixtures("mail")
def test_the_user_receives_email_and_notification_sections(tmp_path: Path) -> None:
    config = _load(tmp_path, BOTH)
    assert list(config.email) == ["home", "phone"]
    channels = {c.name: c.config for c in config.user.channels()}
    # an email section is named email.<name>, so that the two kinds can share a name
    assert list(channels) == ["phone", "email.home", "email.phone"]
    assert channels["email.home"].mail_to == "me@example.com"  # type: ignore[attr-defined]
    assert list(digest_channels(config.user)) == ["email.home"]


@pytest.mark.usefixtures("mail")
@pytest.mark.parametrize(
    ("notify_with", "expected"),
    [
        ('["email.home"]', ["email.home"]),
        ('["notification.phone", "email.phone"]', ["phone", "email.phone"]),
        # a bare name is a notification section's, else an email section's
        ('["phone", "home"]', ["phone", "email.home"]),
    ],
)
def test_notify_with_names_either_kind(
    tmp_path: Path, notify_with: str, expected: List[str]
) -> None:
    config = _load(tmp_path, BOTH + f"notify_with = {notify_with}\n")
    assert [c.name for c in config.user.channels()] == expected


@pytest.mark.usefixtures("mail")
def test_notify_with_a_missing_section(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"There is no email\.nope section"):
        _load(tmp_path, BOTH + 'notify_with = ["email.nope"]\n')


@pytest.mark.usefixtures("mail")
def test_an_unknown_option_names_the_email_section(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"Email section .*has no option nope"):
        _load(tmp_path, "[email.home]\nnope = 1\n[user]\n")
