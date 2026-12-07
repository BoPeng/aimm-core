"""The tools and playbook text email providers add to aimm's configure chat.

aimm-configure calls ``configure_tools`` and ``playbook`` of ``EmailNotificationConfig``; the
tools are plain dicts. Each ``run`` gets the values in effect of the section (with ``[user]``'s
values under it, ``${VAR}`` read); it never changes the configuration.
"""

import os
import smtplib
from dataclasses import fields
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Mapping, Type

if TYPE_CHECKING:
    from .channel import EmailNotificationConfig

TEST_TITLE = "AI Marketplace Monitor test"
TEST_MESSAGE = (
    "This is a test email from AI Marketplace Monitor. If you can read it, email "
    "notifications work."
)


def channel(
    cls: Type["EmailNotificationConfig"], section: Mapping[str, Any]
) -> "EmailNotificationConfig":
    """The channel of a section's values, with what it needs to log in."""
    allowed = {f.name for f in fields(cls)} - {"name"}
    values = {k: v for k, v in section.items() if k in allowed and v is not None}
    env = cls.password_env
    if not values.get("smtp_password") and os.environ.get(env):
        values["smtp_password"] = os.environ[env]
    mail = cls.from_section(cls.notify_method, values)
    mail.check_settings()
    if not mail.smtp_password:
        raise ValueError(
            f'There is no password: set smtp_password (e.g. "${{{env}}}") or the environment '
            f"variable {env}."
        )
    if not mail.smtp_username and not mail.smtp_from and not mail.recipients():
        raise ValueError("Set smtp_username (the account to log in as) first.")
    return mail


def check_login(
    cls: Type["EmailNotificationConfig"], section: Mapping[str, Any]
) -> Dict[str, Any]:
    """Connect, secure the connection, log in and quit, without sending anything."""
    from .channel import SSL_PORT, LoginError, _redact

    mail = channel(cls, section)
    host, port = mail.server()
    try:
        with mail.smtp_session():
            pass
    except LoginError as e:
        raise RuntimeError(mail.login_refused(host, str(e))) from None
    except smtplib.SMTPNotSupportedError:
        raise RuntimeError(
            f"{host}:{port} does not offer STARTTLS: try smtp_port = {SSL_PORT} (TLS from the "
            "start), or check smtp_server."
        ) from None
    except (smtplib.SMTPException, OSError) as e:
        hint = (
            f" Check smtp_server and smtp_port ({port}: "
            + ("TLS from the start" if port == SSL_PORT else "STARTTLS")
            + ")."
        )
        raise RuntimeError(
            f"Could not log in at {host}:{port}: {type(e).__name__}: "
            f"{_redact(str(e), mail.smtp_password)}.{hint}"
        ) from None
    return {
        "server": host,
        "port": port,
        "security": "TLS" if port == SSL_PORT else "STARTTLS",
        "login": "accepted",
    }


def send_test(
    cls: Type["EmailNotificationConfig"], section: Mapping[str, Any]
) -> Dict[str, Any]:
    """Send a test email to the recipients, through the channel's own code."""
    mail = channel(cls, section)
    recipients = mail.recipients()
    if not recipients:
        raise ValueError("There is no recipient: set email in [user].")
    if not mail.send_message(TEST_TITLE, TEST_MESSAGE):
        host, _ = mail.server()
        raise RuntimeError(
            f"{host} refused to log in, so nothing was sent: run check_login for the reason."
        )
    return {"sent": True, "to": recipients}


def tools(cls: Type["EmailNotificationConfig"], provider: str) -> List[Dict[str, Any]]:
    def bound(run: Callable[..., Dict[str, Any]]) -> Callable[..., Dict[str, Any]]:
        return lambda section: run(cls, section)

    return [
        {
            "name": "check_login",
            "help": (
                f"Check {cls.check_what}: connect, secure the connection, log in and quit, "
                "without sending anything. Says what is wrong when the login is refused"
                f"{cls.check_hint}."
            ),
            "args": {},
            "run": bound(check_login),
        },
        {
            "name": "send_test",
            "help": "Send a test email to the address(es) in email of [user].",
            "args": {},
            "run": bound(send_test),
            "confirm": "Send a test email to your address?",
        },
    ]


def playbook(cls: Type["EmailNotificationConfig"], kind: str) -> str:
    if kind != "email":
        return ""
    return (
        "- An [email.<name>] section says how mail is sent: smtp_server (smtp.<domain of the "
        "sender> by default), smtp_port (587, STARTTLS; 465 for TLS from the start), "
        f'smtp_username and smtp_password = "${{{cls.password_env}}}" (a secret: an '
        "environment variable). Prefer the section of a provider that has one (see the "
        "installed email providers).\n"
        "- Who receives is email in [user] (one address or a list), not in the section.\n"
        "- Run smtp.check_login (it logs in and quits, sending nothing) to check the server, "
        "port and password, then offer smtp.send_test."
    )
