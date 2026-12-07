# Writing an email channel

Email has sections of its own, `[email.<name>]`. aimm's `smtp` provider
(`aimm_core.mail.EmailNotificationConfig`) serves any SMTP server. A provider with a known
server subclasses it (aimm-email's `gmail`, aimm-unitysvc's `unitysvc`); one that sends another
way, such as an HTTP API, is written as below. A plugin registers its class under the `aimm_core.email` entry point group, and sets
`section_kind = "email"`. The class is a channel (read [notification.md](notification.md)
first) that
differs from a push channel in four ways:

| | Push channel | Email channel |
| --- | --- | --- |
| Base class | `PushNotificationConfig`: aimm writes the message | `NotificationConfig`: the channel writes the message, HTML and text |
| Alerts | `notify` is aimm's; you write `send_message(title, message)` | you write `notify(...)`, which renders the listings, and `send_message`, which sends what `notify` rendered |
| Daily digest | the short one (at most 1000 characters), aimm's `send_digest` | the full one: you override `send_digest`; `full_digest_where` says so |
| Recipients | one id (a chat, a user key) | one address or several, as a list |

The reference is aimm-email: `email` (any SMTP server) and `gmail` (a preset of it), HTML from
Jinja2 templates, listing photos attached inline, and a `check_login` tool. An email service with
an HTTP API works the same way; only `send_message` changes.

An email service that delivers to an address the user has registered with the service needs
none of this: aimm-unitysvc's channel is a push channel, and UnitySVC's `notify` service
delivers its messages wherever the user's UnitySVC preferences say, email among them.

## Why not PushNotificationConfig

`PushNotificationConfig.notify` writes each message itself, as Markdown or plain text
(`message_format` accepts only those two), and gives `send_message` the finished text. An email
wants HTML, with links and photos, and a plain-text part for mail clients without HTML. So an
email channel subclasses `NotificationConfig` and renders the message itself.

`NotificationConfig` has no `notify`: aimm calls `notify` on every channel of the user, so an
email channel **must define it**.

## The example

An email channel over an HTTP API, checked against the core (an alert, and the full digest,
after which the short digests of push channels point to it):

```python
"""MyMail: an email channel for AI Marketplace Monitor, sent through MyMail's HTTP API."""

import html
from dataclasses import dataclass
from logging import Logger
from typing import TYPE_CHECKING, Any, ClassVar, Dict, List

import requests  # type: ignore

from aimm_core.ai import AIResponse
from aimm_core.digest import render_full_digest
from aimm_core.listing import Listing
from aimm_core.notification import (
    CHANNEL,
    RECIPIENT,
    NotificationConfig,
    NotificationStatus,
    notification_field,
)
from aimm_core.seller import seller_status

if TYPE_CHECKING:
    from aimm_core.digest import Digest

API_URL = "https://api.mymail.example/v1/send"


class MyMailError(RuntimeError):
    def __init__(self: "MyMailError", response: requests.Response) -> None:
        super().__init__(f"MyMail returned {response.status_code}")
        self.status_code = response.status_code
        self.response = response


@dataclass
class MyMailNotificationConfig(NotificationConfig):
    notify_method = "mymail"
    section_kind: ClassVar[str] = "email"
    display_name = "MyMail"
    type_description = "email through MyMail"
    # this channel sends the full digest: the short digests of other channels say where it is
    full_digest_where: ClassVar[str] = " in the email digest"
    required_fields: ClassVar[List[str]] = ["mymail_to", "mymail_api_key"]

    # who receives: one address or several, in [user]
    mymail_to: List[str] | None = notification_field(RECIPIENT)
    mymail_api_key: str | None = notification_field(CHANNEL)

    def handle_mymail_to(self: "MyMailNotificationConfig") -> None:
        if isinstance(self.mymail_to, str):
            self.mymail_to = [self.mymail_to]

    # the HTML of the email being sent, set by notify and send_digest; not annotated, so
    # that it is not a config option
    _html = ""

    def notify(
        self: "MyMailNotificationConfig",
        listings: List[Listing],
        ratings: List[AIResponse],
        notification_status: List[NotificationStatus],
        force: bool = False,
        logger: Logger | None = None,
    ) -> bool:
        """One email with the listings the user has not been sent (all of them with force)."""
        if not self._has_required_fields():
            return False
        rows = [
            (listing, rating)
            for listing, rating, status in zip(listings, ratings, notification_status)
            if force or status != NotificationStatus.NOTIFIED
        ]
        if not rows:
            return False
        title = f"Found {len(rows)} new {rows[0][0].name} listing(s)"
        text = "\n\n".join(
            f"{x.title}\n{x.price}, {x.location}\n{x.post_url.split('?')[0]}\n"
            f"Seller: {seller_status(x.seller_info)}\nAI: {r.comment}"
            for x, r in rows
        )
        self._html = "".join(
            f'<p><a href="{html.escape(x.post_url.split("?")[0])}">{html.escape(x.title)}</a>'
            f"<br>{html.escape(x.price)}, {html.escape(x.location)}"
            f"<br>Seller: {html.escape(seller_status(x.seller_info))}"
            f"<br>AI: {html.escape(r.comment)}</p>"
            for x, r in rows
        )
        try:
            # the core's retries and rate limits around send_message
            return self.send_message_with_retry(title, text, logger=logger)
        finally:
            self._html = ""

    def send_digest(
        self: "MyMailNotificationConfig", digest: "Digest", logger: Logger | None = None
    ) -> bool:
        """The full digest, not the short one push channels send."""
        if not self._has_required_fields():
            return False
        text = render_full_digest(digest)
        self._html = f"<pre>{html.escape(text)}</pre>"
        try:
            return self.send_message_with_retry(digest.title, text, logger=logger)
        finally:
            self._html = ""

    def send_message(
        self: "MyMailNotificationConfig",
        title: str,
        message: str,
        logger: Logger | None = None,
    ) -> bool:
        body: Dict[str, Any] = {"to": self.mymail_to, "subject": title, "text": message}
        if self._html:
            body["html"] = self._html
        response = requests.post(
            API_URL,
            json=body,
            headers={"Authorization": f"Bearer {self.mymail_api_key}"},
            timeout=30,
        )
        if not response.ok:
            raise MyMailError(response)
        return True
```

## Alerts: notify

`notify(listings, ratings, notification_status, force=False, logger=None)` is called once per
search that found listings to send, with three lists of the same length:

| Argument | Meaning |
| --- | --- |
| `listings` | the `Listing`s: `title`, `price`, `location`, `post_url` (drop the query in links), `image` (a photo URL, or `""`), `description`, `condition`, `seller`, `seller_info`, and `name`, the item's name |
| `ratings` | each listing's `AIResponse`: `score` (1 to 5), `conclusion` ("Good match"), `comment`; `comment == AIResponse.NOT_EVALUATED` when no AI rated it |
| `notification_status` | each listing's `NotificationStatus`: `NOT_NOTIFIED` (new), `EXPIRED` (sent before, and the user's `remind` time has passed), `LISTING_CHANGED`, `LISTING_DISCOUNTED`, or `NOTIFIED` (sent before: leave it out unless `force`) |
| `force` | send every listing, sent before or not (`aimm check --notify`) |

Return whether the email was sent: aimm records the listings as notified only when one of the
user's channels sent them.

- **Write about the seller every time**, with `seller_status(listing.seller_info)` from
  `aimm_core.seller`. It always says something ("not verified" when nothing is
  known), so that a message without a word about the seller is not mistaken for a checked one.
- Escape everything that comes from a listing in HTML (`html.escape`, or a template engine with
  autoescaping: aimm-email's Jinja2 environment escapes every value).
- Write a plain-text part too, with the same content.
- Photos: `listing.image` is a URL that may expire. aimm-email downloads and shrinks each
  photo and attaches it inline (`Content-ID`, shown as `cid:` in the HTML), so the email still
  shows it later.
- Send through `send_message_with_retry(title, text)`, not `send_message` directly, so the
  retries and rate limits apply. The base class calls `send_message(title, message)` with the
  text only, so keep the rendered email on the instance while it is sent (`_html` above,
  `_content` in aimm-email), and clear it afterwards. An attribute without a type annotation is
  not a dataclass field, so it is not an option. With nothing rendered (a test message),
  `send_message` sends `message` as text.

## The full daily digest

A section with `digest_at` receives the digest. A channel with `full_digest_where` sends the
**full** digest, and is sent before the other channels: once it has succeeded,
`digest.more_where` is set to its `full_digest_where`, and the short digests of the push
channels end their lists with "...and 3 more items in the email digest". Write
`full_digest_where` to read well after "more items" (`" in the email digest"`).

Override `send_digest(digest, logger)` and render the `Digest` (from
`aimm_core.digest`):

| `Digest` | |
| --- | --- |
| `title` | "AI Marketplace Monitor daily digest: 3 matches" |
| `period`, `window`, `is_daily` | "2026-10-18 08:00 to 2026-10-19 08:00"; "in the last 24 hours", or "since Mon Oct 12 08:00" for a catch-up digest |
| `total` | an `ItemDigest` of everything |
| `items` | an `ItemDigest` per item (a marketplace that is displayed separately has its own) |

| `ItemDigest` | |
| --- | --- |
| `name`, `searches`, `summary` | the item, its searches in the window, and the AI's summary of its day (`""` if none) |
| `notified`, `updates`, `rejected` | `DigestListing`s: `title`, `price`, `url`, `location`, `rating`, `comment`, `state` (`"sold"`, `"pending"` or `""`) |
| `excluded`, `n_excluded`, `evaluated` | excluded listings by reason, their number, and every listing decided on |

The helpers aimm-email uses:

| Helper (`aimm_core.digest`) | |
| --- | --- |
| `render_full_digest(digest)` | The full digest as plain text: totals, then each item with its matches, updates and rejected listings. Use it for the text part. |
| `split_quiet(digest)` | The items with something in the window, and the quiet ones (to list in one line). |
| `MAX_ENTRIES`, `MAX_REJECTED` | How many matches and rejected listings per item the text lists (20 and 5): use the same in HTML. |
| `render_phone_digest(digest, fmt)` | The short digest; `fmt` may also be `"html"`. |

Return `True` only when the digest was sent: a digest that failed is sent again (with the same
window) when aimm restarts or reloads its configuration.

## Recipients

Who receives is a `RECIPIENT` field in `[user]`, like a push channel's, but a list:

```python
# from aimm_core/mail/channel.py
email: List[str] | None = notification_field(RECIPIENT)

def handle_email(self: "EmailNotificationConfig") -> None:
    if self.email is None:
        return
    if isinstance(self.email, str):
        self.email = [self.email]
    ...
```

```toml
[user]
email = ["me@example.com", "partner@example.com"]
```

Accept a string for one address. aimm's `smtp` names its field `email`; any other channel that
also has a recipient field `email` receives the same addresses, which is what a user expects of
an address. Use your own prefix (`mymail_to`) for anything else.

## Secrets and servers

- The password or API key is a `CHANNEL` field named so aimm recognizes it as a secret
  (`smtp_password`, `mymail_api_key`), written only as `"${VAR}"` in the base config.
- A preset for a provider (aimm-email's `gmail`) is a subclass that fills defaults in its
  `handle_<field>` methods (Gmail's server and port; the password from `GMAIL_SMTP_PASSWORD`).
  It declares the inherited fields again without a role, so that a section with `smtp_*`
  options is detected as aimm's `smtp`, not as both; the preset is chosen by name
  (`[email.gmail]`) or `type = "gmail"`. Register both under their own entry points. The base
  channel sets `is_default = True`, so that a section of any other name is its; the preset sets
  it back to `False`.
- SMTP errors have no HTTP status, so decide what is worth retrying: aimm's
  `send_message` returns `False` (no retry) when the server refuses the login, and raises its
  own `EmailError` (retried) for anything else, with the password taken out of the message.

## The configure chat: check_login

Email is easy to get wrong (the server, the port, an app password instead of the account's), so
give the chat a tool that checks the login without sending anything. aimm's
`smtp.check_login` (and aimm-email's `gmail.check_login`) connects, secures the connection, logs in and
quits, and on failure says what to do:

```python
# from aimm_core/mail/configure.py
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
        raise RuntimeError(_login_refused(mail, host, str(e))) from None
    ...
    return {
        "server": host,
        "port": port,
        "security": "TLS" if port == SSL_PORT else "STARTTLS",
        "login": "accepted",
    }
```

- `channel(cls, section)` builds the channel from the section's values (with `[user]`'s under
  them, `${VAR}` read) with `cls.from_section`, and raises a clear error for what is missing.
- `_login_refused` turns the server's refusal into advice: for Gmail, that it takes an app
  password, with the link to make one.
- Its `send_test` sends a test email through the channel's own `send_message`, with
  `"confirm": "Send a test email to your address?"`.
- Its playbook tells the chat to run `check_login` before saving, then to offer `send_test`.

## Checklist

- [ ] A `NotificationConfig` dataclass (not `PushNotificationConfig`) with
      `section_kind = "email"`, under `aimm_core.email`.
- [ ] `notify` renders HTML and text, with `seller_status` for every listing, leaves out
      `NOTIFIED` listings unless `force`, and sends through `send_message_with_retry`.
- [ ] `send_digest` sends the full digest, with `render_full_digest` for the text part;
      `full_digest_where` set.
- [ ] A list `RECIPIENT` field for the addresses; secrets as `CHANNEL` fields with secret
      names.
- [ ] Errors: retried only where a retry can help; no password in any message.
- [ ] `check_login` and `send_test` (with `confirm`) tools, `option_help`, `playbook`,
      `starter_config`.
