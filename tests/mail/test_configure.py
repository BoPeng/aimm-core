"""The configure chat's email tools: check the login and send a test, with SMTP faked."""

from __future__ import annotations

import smtplib
from typing import Any, Dict, Type

import pytest

from aimm_core.mail import EmailNotificationConfig
from aimm_core.mail import configure as cfg
from tests.mail.conftest import PASSWORD, FakeSMTPServer

APP_PASSWORD = "abcd efgh ijkl mnop"
SECTION: Dict[str, Any] = {
    "smtp_server": "smtp.example.com",
    "smtp_username": "me@example.com",
    "smtp_password": PASSWORD,
    # from [user]
    "email": "me@example.com",
    "name": "me",
}


@pytest.fixture(autouse=True)
def no_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)


def refuse_login(monkeypatch: pytest.MonkeyPatch, code: int, text: str) -> None:
    def login(self: Any, user: str, password: str) -> None:
        raise smtplib.SMTPAuthenticationError(code, f"{text} {password}".encode())

    monkeypatch.setattr(smtplib.SMTP, "login", login)
    monkeypatch.setattr(smtplib.SMTP_SSL, "login", login)


def tool(cls: Type[EmailNotificationConfig], provider: str, name: str) -> Any:
    return {t["name"]: t for t in cls.configure_tools(provider)}[name]


def test_the_tools_and_playbooks_are_offered() -> None:
    tools = {t["name"]: t for t in EmailNotificationConfig.configure_tools("smtp")}
    assert set(tools) == {"check_login", "send_test"}
    assert "confirm" not in tools["check_login"] and tools["send_test"]["confirm"]
    playbook = EmailNotificationConfig.playbook("email")
    assert "smtp.check_login" in playbook and "SMTP_PASSWORD" in playbook
    assert EmailNotificationConfig.playbook("ai") == ""


def test_check_login_logs_in_and_quits_without_sending(smtp: FakeSMTPServer) -> None:
    result = tool(EmailNotificationConfig, "smtp", "check_login")["run"](SECTION)
    assert result == {
        "server": "smtp.example.com",
        "port": 587,
        "security": "STARTTLS",
        "login": "accepted",
    }
    assert smtp.connections[0]["starttls"] is True
    assert smtp.connections[0]["login"] == ("me@example.com", PASSWORD)
    assert smtp.messages == []

    result = cfg.check_login(EmailNotificationConfig, {**SECTION, "smtp_port": 465})
    assert result["security"] == "TLS" and smtp.connections[1]["ssl"] is True


def test_the_password_comes_from_the_environment(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    section = {k: v for k, v in SECTION.items() if k != "smtp_password"}
    with pytest.raises(ValueError, match="SMTP_PASSWORD"):
        cfg.check_login(EmailNotificationConfig, section)
    monkeypatch.setenv("SMTP_PASSWORD", PASSWORD)
    cfg.check_login(EmailNotificationConfig, section)
    assert smtp.connections[0]["login"] == ("me@example.com", PASSWORD)


def test_a_refused_login_is_explained_without_the_password(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    refuse_login(monkeypatch, 535, "5.7.8 Authentication failed")
    with pytest.raises(RuntimeError, match="refused the username and password") as e:
        cfg.check_login(EmailNotificationConfig, SECTION)
    assert PASSWORD not in str(e.value) and "5.7.8" in str(e.value)


def test_connection_errors_name_the_server(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_starttls(self: Any, **kwargs: Any) -> None:
        raise smtplib.SMTPNotSupportedError(
            "STARTTLS extension not supported by server."
        )

    monkeypatch.setattr(smtplib.SMTP, "starttls", no_starttls)
    with pytest.raises(
        RuntimeError, match="does not offer STARTTLS: try smtp_port = 465"
    ):
        cfg.check_login(EmailNotificationConfig, SECTION)

    def unreachable(self: Any, *args: Any, **kwargs: Any) -> None:
        raise OSError(f"connection refused ({PASSWORD})")

    monkeypatch.setattr(smtplib.SMTP, "__init__", unreachable)
    with pytest.raises(
        RuntimeError, match=r"Could not log in at smtp\.example\.com:587"
    ) as e:
        cfg.check_login(EmailNotificationConfig, SECTION)
    assert PASSWORD not in str(e.value)


def test_send_test_sends_through_the_channel(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="no recipient"):
        cfg.send_test(EmailNotificationConfig, {**SECTION, "email": None})
    result = tool(EmailNotificationConfig, "smtp", "send_test")["run"](SECTION)
    assert result == {"sent": True, "to": ["me@example.com"]}
    msg = smtp.messages[0]["msg"]
    assert msg["Subject"] == cfg.TEST_TITLE and smtp.messages[0]["to"] == [
        "me@example.com"
    ]

    refuse_login(monkeypatch, 535, "no")
    with pytest.raises(RuntimeError, match="refused to log in, so nothing was sent"):
        cfg.send_test(EmailNotificationConfig, SECTION)


def test_only_one_login_method_is_tried(
    smtp: FakeSMTPServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Gmail closes the connection after a refused login: smtplib's next method would hide
    # the refusal behind SMTPServerDisconnected
    features = {"auth": "LOGIN PLAIN XOAUTH2 OAUTHBEARER"}
    monkeypatch.setattr(smtplib.SMTP, "esmtp_features", features, raising=False)
    cfg.check_login(EmailNotificationConfig, SECTION)
    assert features["auth"] == "PLAIN"
