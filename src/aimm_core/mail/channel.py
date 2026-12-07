"""The ``smtp`` email provider: any SMTP server.

An ``[email.<name>]`` section says how mail is sent (``smtp_server``, ``smtp_port``,
``smtp_username``, ``smtp_password``, ``smtp_from``); the ``[user]`` section says who receives
it (``email``, one address or several). Each alert is an HTML email with the listings (and
their photos, attached inline) and a plain-text part; the daily digest is the full one, so the
short digests of other channels point to it. A section of any name that names no type is one.

A provider with a known server subclasses ``EmailNotificationConfig``: it declares the SMTP
options again without a role (so that a section of its own server is not taken for it), fills
them in, and may change what the configure chat says (``password_env``, ``check_what``,
``check_hint``, ``check_settings``, ``login_refused``).
"""

import smtplib
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from logging import Logger
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Dict,
    Iterator,
    List,
    Mapping,
    Tuple,
    Type,
    cast,
)

from ..ai import AIResponse
from ..listing import Listing
from ..notification import (
    CHANNEL,
    RECIPIENT,
    NotificationConfig,
    NotificationStatus,
    notification_field,
)
from ..utils import hilight
from .messages import EmailContent, digest_email, email_title, listing_email

if TYPE_CHECKING:
    from ..digest import Digest

DEFAULT_PORT = 587
# the port of SMTP over TLS from the start (SMTPS); other ports use STARTTLS
SSL_PORT = 465
SMTP_TIMEOUT = 30
SENDER_NAME = "AI Marketplace Monitor"
# the password an [email.smtp] section names in its starter config
SMTP_PASSWORD_ENV = "SMTP_PASSWORD"


class EmailError(Exception):
    """A failure to send an email, with the password left out of its message."""


class LoginError(EmailError):
    """The server refused the username and password: trying again does not help."""


def _redact(text: str, secret: str | None) -> str:
    return text.replace(secret, "***") if secret else text


def _smtp_reply(e: smtplib.SMTPResponseException) -> str:
    """A server's reply as text on one line, e.g. "535 5.7.8 Username and Password not ..."."""
    reply = e.smtp_error
    text = reply.decode("utf-8", "replace") if isinstance(reply, bytes) else str(reply)
    return f"{e.smtp_code} {' '.join(text.split())}"


def _one_login_method(smtp: smtplib.SMTP) -> None:
    """Have smtplib try only the first login method the server offers, not each in turn.

    After refusing a login, Gmail closes the connection, so smtplib's next try fails with
    SMTPServerDisconnected and the refusal (535 Username and Password not accepted) is lost.
    """
    features = getattr(smtp, "esmtp_features", None)
    if not isinstance(features, dict):
        return
    offered = str(features.get("auth", "")).upper().split()
    # smtplib's order of preference
    for method in ("CRAM-MD5", "PLAIN", "LOGIN"):
        if method in offered:
            features["auth"] = method
            return


@dataclass
class EmailNotificationConfig(NotificationConfig):
    """Email over SMTP: HTML alerts with photos, and the full daily digest."""

    notify_method = "smtp"
    section_kind: ClassVar[str] = "email"
    # [email.<any name>] is an SMTP server unless it names another provider
    is_default: ClassVar[bool] = True
    display_name = "Email"
    type_description = "email through any SMTP server (your provider's, or a relay)"
    full_digest_where: ClassVar[str] = " in the email digest"
    required_fields: ClassVar[List[str]] = ["email", "smtp_password"]
    # for the configure chat: the variable the password is read from, what check_login checks,
    # and what its help adds
    password_env: ClassVar[str] = SMTP_PASSWORD_ENV
    check_what: ClassVar[str] = "the SMTP server and account"
    check_hint: ClassVar[str] = ""

    # who receives: one address or several, normally in [user]
    email: List[str] | None = notification_field(RECIPIENT)
    smtp_server: str | None = notification_field(CHANNEL)
    smtp_port: int | None = notification_field(CHANNEL)
    smtp_username: str | None = notification_field(CHANNEL)
    smtp_password: str | None = notification_field(CHANNEL)
    smtp_from: str | None = notification_field(CHANNEL)

    # the email being sent (its HTML and photos), set by notify and send_digest for
    # send_message; not annotated, so that it is not a config field
    _content = cast("EmailContent | None", None)

    def handle_email(self: "EmailNotificationConfig") -> None:
        if self.email is None:
            return
        if isinstance(self.email, str):
            self.email = [self.email]
        if not isinstance(self.email, list) or not all(
            isinstance(x, str) and "@" in x and "." in x.split("@")[-1]
            for x in self.email
        ):
            raise ValueError(
                f"{hilight(self.name)}: email must be an email address or a list of them."
            )
        self.email = [x.strip() for x in self.email]

    def _string(self: "EmailNotificationConfig", option: str) -> None:
        value = getattr(self, option)
        if value is None:
            return
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"A non-empty value is required for option {option}.")
        setattr(self, option, value.strip())

    def handle_smtp_server(self: "EmailNotificationConfig") -> None:
        self._string("smtp_server")

    def handle_smtp_port(self: "EmailNotificationConfig") -> None:
        if self.smtp_port is None:
            return
        # a port from ${VAR} is a string
        if isinstance(self.smtp_port, str) and self.smtp_port.strip().isdigit():
            self.smtp_port = int(self.smtp_port)
        if (
            isinstance(self.smtp_port, bool)
            or not isinstance(self.smtp_port, int)
            or not 1 <= self.smtp_port <= 65535
        ):
            raise ValueError("smtp_port must be a port number between 1 and 65535.")

    def handle_smtp_username(self: "EmailNotificationConfig") -> None:
        self._string("smtp_username")

    def handle_smtp_password(self: "EmailNotificationConfig") -> None:
        self._string("smtp_password")

    def handle_smtp_from(self: "EmailNotificationConfig") -> None:
        self._string("smtp_from")

    # --- guidance ---------------------------------------------------------------------------

    @classmethod
    def starter_config(cls: Type["EmailNotificationConfig"], name: str = "") -> str:
        return (
            f"[email.{name or cls.notify_method}]\n"
            f'type = "{cls.notify_method}"\n'
            'smtp_server = "smtp.example.com"\n'
            "smtp_port = 587\n"
            'smtp_username = "me@example.com"\n'
            'smtp_password = "${SMTP_PASSWORD}"\n'
            '# smtp_from = "me@example.com"   # the sender; smtp_username by default\n'
            '# who receives is in [user]: email = "me@example.com"\n'
        )

    @classmethod
    def option_help(cls: Type["EmailNotificationConfig"]) -> Mapping[str, Any]:
        return {
            "email": (
                "Who receives the emails: an address or a list of them, normally in [user] "
                '(email = ["me@example.com", "partner@example.com"]).'
            ),
            "smtp_server": (
                "The SMTP server of your email provider, e.g. smtp.office365.com; by default "
                "smtp.<domain of the sender>."
            ),
            "smtp_port": (
                f"{DEFAULT_PORT} (STARTTLS) by default; {SSL_PORT} for a server that uses TLS "
                "from the start."
            ),
            "smtp_username": "The account to log in as; the sender's address by default.",
            "smtp_password": (
                'The password of the SMTP account, e.g. "${SMTP_PASSWORD}" to read it from '
                "the environment. A secret: only the base config may set it."
            ),
            "smtp_from": (
                "The sender's address; smtp_username (if it is an address) or the first "
                "recipient by default."
            ),
        }

    @classmethod
    def form_schema(cls: Type["EmailNotificationConfig"]) -> List[Dict[str, Any]]:
        help_ = cls.option_help()
        return [
            {
                "key": "smtp_server",
                "label": "SMTP server",
                "type": "text",
                "help": help_["smtp_server"],
            },
            {
                "key": "smtp_port",
                "label": "SMTP port",
                "type": "number",
                "help": help_["smtp_port"],
            },
            {
                "key": "smtp_username",
                "label": "Username",
                "type": "text",
                "help": help_["smtp_username"],
            },
            {
                "key": "smtp_password",
                "label": "Password",
                "type": "password",
                "required": True,
                "help": help_["smtp_password"],
            },
            {
                "key": "smtp_from",
                "label": "From",
                "type": "text",
                "advanced": True,
                "help": help_["smtp_from"],
            },
        ]

    @classmethod
    def configure_tools(
        cls: Type["EmailNotificationConfig"], provider: str
    ) -> List[Dict[str, Any]]:
        """The tools of aimm's configure chat: check the login, send a test email."""
        from .configure import tools

        return tools(cls, provider)

    @classmethod
    def playbook(cls: Type["EmailNotificationConfig"], kind: str) -> str:
        """What the configure chat's playbook says about this channel (email or Gmail)."""
        from .configure import playbook

        return playbook(cls, kind)

    def check_settings(self: "EmailNotificationConfig") -> None:
        """Raise ValueError if something the configure chat needs to log in is missing."""

    def login_refused(self: "EmailNotificationConfig", host: str, reason: str) -> str:
        """Why the server refused to log in, and what to do, for the AI to tell the user."""
        return (
            f"{host} refused the username and password: {reason}. Check smtp_username and "
            "the password; some providers (Gmail, Outlook, Yahoo, iCloud) want an app password "
            "instead of the account's password."
        )

    # --- sending ----------------------------------------------------------------------------

    def recipients(self: "EmailNotificationConfig") -> List[str]:
        return list(self.email or [])

    def sender(self: "EmailNotificationConfig") -> str:
        """The From address: smtp_from, else an address smtp_username, else a recipient."""
        if self.smtp_from:
            return self.smtp_from
        if self.smtp_username and "@" in self.smtp_username:
            return self.smtp_username
        recipients = self.recipients()
        return recipients[0] if recipients else self.smtp_username or ""

    def server(self: "EmailNotificationConfig") -> Tuple[str, int]:
        """The SMTP server and port: by default smtp.<domain of the sender>, port 587."""
        server = self.smtp_server or f"smtp.{self.sender().split('@')[-1]}"
        return server, self.smtp_port or DEFAULT_PORT

    def login_name(self: "EmailNotificationConfig") -> str:
        """The account to log in as: smtp_username, else the sender."""
        return self.smtp_username or self.sender()

    @contextmanager
    def smtp_session(self: "EmailNotificationConfig") -> Iterator[smtplib.SMTP]:
        """A connection to the SMTP server, secured (TLS or STARTTLS) and logged in.

        Raises LoginError (without the password) if the server refuses the login, and
        smtplib.SMTPException or OSError if it cannot be reached or secured. The connection
        is closed (QUIT) at the end of the ``with`` block.
        """
        host, port = self.server()
        password = self.smtp_password or ""
        context = ssl.create_default_context()
        smtp = (
            smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT, context=context)
            if port == SSL_PORT
            else smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
        )
        with smtp:
            smtp.ehlo()
            if port != SSL_PORT:
                smtp.starttls(context=context)
                smtp.ehlo()
            _one_login_method(smtp)
            try:
                smtp.login(self.login_name(), password)
            except smtplib.SMTPAuthenticationError as e:
                raise LoginError(_redact(_smtp_reply(e), password)) from None
            yield smtp

    def notify(
        self: "EmailNotificationConfig",
        listings: List[Listing],
        ratings: List[AIResponse],
        notification_status: List[NotificationStatus],
        force: bool = False,
        logger: Logger | None = None,
    ) -> bool:
        """Send one email with the new, changed and revisitable listings."""
        if not self._has_required_fields():
            if logger:
                logger.debug(
                    f"Missing required fields {', '.join(self.required_fields)}. "
                    f"No {self.notify_method} notification sent."
                )
            return False
        title = email_title(listings, notification_status, force=force)
        if not title:
            if logger:
                logger.debug("No new listings. No email sent.")
            return False
        content = listing_email(
            listings, ratings, notification_status, force, logger=logger
        )
        return self._send(title, content, logger)

    def send_digest(
        self: "EmailNotificationConfig", digest: "Digest", logger: Logger | None = None
    ) -> bool:
        """Send the full daily digest: HTML, and the same as plain text."""
        if not self._has_required_fields():
            return False
        return self._send(digest.title, digest_email(digest), logger)

    def _send(
        self: "EmailNotificationConfig",
        title: str,
        content: EmailContent,
        logger: Logger | None,
    ) -> bool:
        # the base class waits for the rate limits and retries; send_message reads the HTML
        self._content = content
        try:
            return self.send_message_with_retry(title, content.text, logger=logger)
        finally:
            self._content = None

    def build_message(
        self: "EmailNotificationConfig", title: str, content: EmailContent
    ) -> MIMEMultipart:
        """The email: a text and an HTML alternative, with the photos the HTML shows."""
        msg = MIMEMultipart("related")
        msg["Subject"] = title
        msg["From"] = formataddr((SENDER_NAME, self.sender()))
        msg["To"] = ", ".join(self.recipients())
        alternative = MIMEMultipart("alternative")
        msg.attach(alternative)
        alternative.attach(MIMEText(content.text, "plain", "utf-8"))
        if content.html:
            # the HTML part last: mail clients prefer it
            alternative.attach(MIMEText(content.html, "html", "utf-8"))
        for image in content.images:
            subtype = image.content_type.split("/")[-1].split(";")[0].strip() or None
            part = (
                MIMEImage(image.data, _subtype=subtype)
                if subtype
                else MIMEImage(image.data)
            )
            part.add_header("Content-ID", f"<{image.cid}>")
            part.add_header(
                "Content-Disposition", "inline", filename=f"{image.cid}.{subtype}"
            )
            msg.attach(part)
        return msg

    def send_message(
        self: "EmailNotificationConfig",
        title: str,
        message: str,
        logger: Logger | None = None,
    ) -> bool:
        """Send an email: the one notify or send_digest prepared, or ``message`` as text.

        Returns False, without trying again, if the server refuses to log in; raises
        EmailError (without the password) for other failures, which the base class retries.
        """
        content = self._content or EmailContent(text=message, html="")
        recipients = self.recipients()
        if not recipients:
            if logger:
                logger.debug("No recipients specified. No email sent.")
            return False
        msg = self.build_message(title, content)
        host, port = self.server()
        try:
            with self.smtp_session() as smtp:
                smtp.send_message(msg, from_addr=self.sender(), to_addrs=recipients)
        except LoginError as e:
            if logger:
                logger.error(
                    f"""{hilight("[Notify]", "fail")} {self.name}: {host}:{port} refused to log in as {self.login_name()}: {e}"""
                )
            return False
        except (smtplib.SMTPException, OSError) as e:
            # the message of an error may quote what the client sent
            raise EmailError(
                f"{host}:{port}: {type(e).__name__}: {_redact(str(e), self.smtp_password)}"
            ) from None
        return True
