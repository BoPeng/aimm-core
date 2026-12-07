"""Sending over SMTP (faked): alerts, the digest, retries and errors."""

from __future__ import annotations

import logging
import smtplib
from typing import Any

import pytest

from aimm_core.digest import ItemDigest, send_digest
from aimm_core.mail import EmailNotificationConfig, sample_listing
from aimm_core.notification import NotificationStatus
from aimm_core.testing import DemoChannel, demo_listing, install_demo_providers
from tests.mail.conftest import PASSWORD, FakeSMTPServer, parts
from tests.mail.test_config import load
from tests.mail.test_messages import RATED, digest

NEW = NotificationStatus.NOT_NOTIFIED


def channel(**kwargs: Any) -> EmailNotificationConfig:
    values = {
        "email": ["me@example.com"],
        "smtp_server": "smtp.example.com",
        "smtp_username": "me@example.com",
        "smtp_password": PASSWORD,
        "retry_delay": 0,
        **kwargs,
    }
    return EmailNotificationConfig(name="mail", **values)


def test_an_alert_is_sent_with_starttls(smtp: FakeSMTPServer) -> None:
    listing, rating = sample_listing()
    assert channel().notify([listing], [rating], [NEW]) is True
    (connection,) = smtp.connections
    assert connection == {
        "host": "smtp.example.com",
        "port": 587,
        "ssl": False,
        "starttls": True,
        "login": ("me@example.com", PASSWORD),
    }
    (sent,) = smtp.messages
    assert sent["from"] == "me@example.com" and sent["to"] == ["me@example.com"]
    msg = sent["msg"]
    assert msg["Subject"] == "Found 1 new test notification listing from aimm"
    found = parts(msg)
    assert "aimm test notification" in found["text"]
    assert "cid:image_0" in found["html"] and len(found["images"]) == 1


def test_port_465_uses_tls_from_the_start(smtp: FakeSMTPServer) -> None:
    assert channel(smtp_port=465).send_message("Hi", "text") is True
    (connection,) = smtp.connections
    assert connection["ssl"] is True and connection["starttls"] is False


def test_the_defaults_of_server_username_and_sender(smtp: FakeSMTPServer) -> None:
    config = EmailNotificationConfig(
        name="mail",
        email=["me@example.org"],
        smtp_password=PASSWORD,
        smtp_username="relay-user",
    )
    # the username is not an address: the sender is the first recipient
    assert config.sender() == "me@example.org"
    assert config.server() == ("smtp.example.org", 587)
    assert config.send_message("Hi", "text") is True
    assert smtp.connections[0]["login"] == ("relay-user", PASSWORD)


def test_nothing_is_sent_without_recipient_or_password(smtp: FakeSMTPServer) -> None:
    listing, rating = sample_listing()
    assert channel(email=None).notify([listing], [rating], [NEW]) is False
    assert channel(smtp_password=None).notify([listing], [rating], [NEW]) is False
    # nothing new
    assert channel().notify([listing], [rating], [NotificationStatus.NOTIFIED]) is False
    assert smtp.connections == []


def test_a_failure_is_retried(smtp: FakeSMTPServer) -> None:
    smtp.fail_send = [smtplib.SMTPServerDisconnected("gone"), OSError("reset")]
    assert channel(max_retries=3).notify([demo_listing("1")], [RATED], [NEW]) is True
    assert len(smtp.connections) == 3 and len(smtp.messages) == 1


def test_errors_never_show_the_password(
    smtp: FakeSMTPServer, caplog: pytest.LogCaptureFixture
) -> None:
    logger = logging.getLogger("test")
    caplog.set_level(logging.DEBUG)
    smtp.fail_send = [smtplib.SMTPDataError(554, f"rejected {PASSWORD}".encode())] * 2
    assert (
        channel(max_retries=2).send_message_with_retry("Hi", "text", logger=logger)
        is False
    )
    assert len(smtp.connections) == 2
    assert "Max retries reached" in caplog.text and "rejected ***" in caplog.text
    assert PASSWORD not in caplog.text


def test_a_refused_login_is_not_retried(
    smtp: FakeSMTPServer, caplog: pytest.LogCaptureFixture
) -> None:
    smtp.fail_login = True
    logger = logging.getLogger("test")
    caplog.set_level(logging.DEBUG)
    assert (
        channel(max_retries=3).send_message_with_retry("Hi", "text", logger=logger)
        is False
    )
    assert len(smtp.connections) == 1
    assert "refused to log in as me@example.com" in caplog.text
    assert PASSWORD not in caplog.text


def test_the_digest_is_the_full_one(smtp: FakeSMTPServer) -> None:
    assert channel().send_digest(digest()) is True
    (sent,) = smtp.messages
    msg = sent["msg"]
    assert msg["Subject"] == "AI Marketplace Monitor daily digest: 1 match"
    found = parts(msg)
    assert "Daily digest" in found["html"] and "Rejected by AI (1)" in found["text"]
    assert found["images"] == []


def test_short_digests_point_to_the_email_digest(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_demo_providers(monkeypatch)
    config = load(
        f"""
[notification.phone]
type = "demo"
demo_token = "t"
digest_at = "08:00"

[email.mail]
type = "smtp"
smtp_server = "smtp.example.com"
smtp_password = "{PASSWORD}"
digest_at = "08:00"

[user]
email = "me@example.com"
demo_chat = "c"
"""
    )
    # many items with AI summaries, so that the short digest leaves some out
    full = digest()
    for n in range(30):
        full.items.append(
            ItemDigest(
                name=f"item {n}",
                searches=1,
                excluded={"x": 1},
                summary="Quiet day. " * 5,
            )
        )
    assert send_digest(config.user, full) == {"email.mail": True, "phone": True}
    assert len(smtp.messages) == 1
    ((_, title, message),) = DemoChannel.sent
    assert title == full.title
    assert "in the email digest" in message
