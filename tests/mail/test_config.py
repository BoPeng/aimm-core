"""[email.*] sections in aimm's config: smtp, by name, type and options."""

from __future__ import annotations

import sys
from typing import Any, Dict

import pytest

from aimm_core.channels import email_section, supported_channels, supported_emails
from aimm_core.config import Config

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from aimm_core.mail import EmailNotificationConfig
from tests.mail.conftest import PASSWORD


def load(text: str) -> Config:
    """A config of these sections (no marketplace or item needed)."""
    return Config.from_dict(tomllib.loads(text), partial=True)


def test_smtp_is_an_email_provider_not_a_notification_channel() -> None:
    assert supported_emails["smtp"] is EmailNotificationConfig
    assert not {"smtp", "email"} & set(supported_channels)


@pytest.mark.parametrize(
    ("name", "values", "cls"),
    [
        ("smtp", {}, EmailNotificationConfig),  # by its name
        ("mail", {"type": "smtp"}, EmailNotificationConfig),
        # by its options
        ("mine", {"smtp_server": "smtp.example.com"}, EmailNotificationConfig),
        ("mine", {"smtp_username": "me@gmail.com"}, EmailNotificationConfig),
        ("mine", {"email": "me@example.com"}, EmailNotificationConfig),
    ],
)
def test_the_type_of_a_section(name: str, values: Dict[str, Any], cls: type) -> None:
    assert type(email_section(name, values)) is cls


def test_a_section_of_any_other_name_is_an_smtp_server() -> None:
    assert type(email_section("mine", {})) is EmailNotificationConfig


def test_values_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAIL_SERVER", "smtp.example.com")
    monkeypatch.setenv("MAIL_PORT", "2525")
    monkeypatch.setenv("MAIL_PASSWORD", PASSWORD)
    section = email_section(
        "mail",
        {
            "type": "smtp",
            "smtp_server": "${MAIL_SERVER}",
            "smtp_port": "${MAIL_PORT}",
            "smtp_password": "${MAIL_PASSWORD}",
        },
    )
    assert isinstance(section, EmailNotificationConfig)
    assert (section.smtp_server, section.smtp_port, section.smtp_password) == (
        "smtp.example.com",
        2525,
        PASSWORD,
    )


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({"email": "not an address"}, "email must be an email address"),
        ({"email": ["me@example.com", 3]}, "email must be an email address"),
        ({"smtp_port": 0}, "smtp_port must be a port number"),
        ({"smtp_port": "smtp"}, "smtp_port must be a port number"),
        (
            {"smtp_username": ""},
            "A non-empty value is required for option smtp_username.",
        ),
        (
            {"smtp_password": "  "},
            "A non-empty value is required for option smtp_password.",
        ),
        ({"colour": "red"}, "has no option colour"),
    ],
)
def test_wrong_values(values: Dict[str, Any], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        email_section("mail", {"type": "smtp", **values})


def test_the_recipients_come_from_the_user() -> None:
    config = load(
        f"""
[email.mail]
type = "smtp"
smtp_server = "smtp.example.com"
smtp_password = "{PASSWORD}"

[email.other]
smtp_username = "me@gmail.com"
smtp_password = "{PASSWORD}"
email = "other@example.com"    # a section may name its own recipient

[user]
email = ["me@example.com", "you@example.com"]
"""
    )
    channels = {c.name: c.config for c in config.user.channels()}
    assert set(channels) == {"email.mail", "email.other"}
    mail, other = channels["email.mail"], channels["email.other"]
    assert isinstance(mail, EmailNotificationConfig) and isinstance(
        other, EmailNotificationConfig
    )
    assert mail.email == ["me@example.com", "you@example.com"]
    assert (mail.smtp_server, mail.smtp_password) == ("smtp.example.com", PASSWORD)
    assert other.email == ["other@example.com"]
    assert other.server() == ("smtp.gmail.com", 587)


def test_a_channel_without_a_recipient_or_password_is_left_out() -> None:
    config = load('[email.mail]\nsmtp_server = "smtp.example.com"\n[user]\n')
    assert config.user.channels() == []


def test_the_user_does_not_say_how_mail_is_sent() -> None:
    with pytest.raises(ValueError, match="smtp_server"):
        load('[email.mail]\ntype = "smtp"\n[user]\nsmtp_server = "smtp.example.com"\n')


@pytest.mark.parametrize("cls", [EmailNotificationConfig])
def test_the_starter_config_is_a_section_of_the_channel(
    cls: type, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SMTP_PASSWORD", PASSWORD)
    for name in ("", "mine"):
        text = cls.starter_config(name)  # type: ignore[attr-defined]
        sections = tomllib.loads(text)["email"]
        ((section_name, values),) = sections.items()
        assert section_name == (name or cls.notify_method)  # type: ignore[attr-defined]
        assert type(email_section(section_name, values)) is cls


def test_the_guidance() -> None:
    for cls in (EmailNotificationConfig,):
        assert cls.display_name and cls.type_description
        help_ = cls.option_help()
        assert {"email", "smtp_server", "smtp_password", "smtp_username"} <= set(help_)
        schema = cls.form_schema()
        assert all({"key", "label", "type"} <= set(f) for f in schema)
        assert (
            next(f for f in schema if f["key"] == "smtp_password")["type"] == "password"
        )
    assert EmailNotificationConfig.full_digest_where == " in the email digest"
