"""Fixtures for all tests: a fake SMTP server, and no network.

``smtp`` replaces ``smtplib.SMTP`` and ``smtplib.SMTP_SSL`` with a fake that records every
connection and the messages it was given; a test makes it fail with ``fail_send`` or
``fail_login``.
"""

from __future__ import annotations

import smtplib
from email.message import Message
from typing import Any, Dict, List

import pytest

PASSWORD = "app-pass-1234"  # a fake password, to check that it is never shown


class FakeSMTPServer:
    """What the fake connections did: their settings, logins and messages."""

    def __init__(self) -> None:
        self.connections: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, Any]] = []
        # exceptions send_message raises, in order, before it succeeds
        self.fail_send: List[Exception] = []
        # whether login fails (with the password in the error, as a careless server might)
        self.fail_login = False


class FakeSMTP:
    """A connection to the fake server."""

    server: FakeSMTPServer
    ssl = False

    def __init__(self, host: str, port: int, **kwargs: Any) -> None:
        self.record: Dict[str, Any] = {
            "host": host,
            "port": port,
            "ssl": self.ssl,
            "starttls": False,
            "login": None,
        }
        self.server.connections.append(self.record)

    def __enter__(self) -> "FakeSMTP":
        """Open the connection."""
        return self

    def __exit__(self, *args: Any) -> None:
        """Close the connection."""
        pass

    def ehlo(self) -> None:
        pass

    def starttls(self, **kwargs: Any) -> None:
        self.record["starttls"] = True

    def login(self, user: str, password: str) -> None:
        if self.server.fail_login:
            raise smtplib.SMTPAuthenticationError(
                535, f"bad credentials {password}".encode()
            )
        self.record["login"] = (user, password)

    def send_message(self, msg: Message, from_addr: str, to_addrs: List[str]) -> None:
        if self.server.fail_send:
            raise self.server.fail_send.pop(0)
        self.server.messages.append({"msg": msg, "from": from_addr, "to": to_addrs})


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> FakeSMTPServer:
    server = FakeSMTPServer()
    plain = type("FakePlainSMTP", (FakeSMTP,), {"server": server, "ssl": False})
    secure = type("FakeSSLSMTP", (FakeSMTP,), {"server": server, "ssl": True})
    monkeypatch.setattr(smtplib, "SMTP", plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", secure)
    return server


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """A request or an SMTP connection that a test did not fake fails."""
    import requests  # type: ignore

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not use the network")

    monkeypatch.setattr(requests.Session, "request", refuse)
    monkeypatch.setattr(requests, "get", refuse)
    monkeypatch.setattr(smtplib.SMTP, "connect", refuse)


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests set GMAIL_SMTP_PASSWORD themselves."""
    monkeypatch.delenv("GMAIL_SMTP_PASSWORD", raising=False)


def parts(msg: Message) -> Dict[str, Any]:
    """The text, the HTML and the inline images of an email."""
    found: Dict[str, Any] = {"text": None, "html": None, "images": []}
    for part in msg.walk():
        if part.get_content_type() == "text/plain":
            found["text"] = part.get_payload(decode=True).decode()  # type: ignore[union-attr]
        elif part.get_content_type() == "text/html":
            found["html"] = part.get_payload(decode=True).decode()  # type: ignore[union-attr]
        elif part.get_content_maintype() == "image":
            found["images"].append(part)
    return found
