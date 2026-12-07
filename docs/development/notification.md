# Writing a notification channel

A notification channel sends aimm's alerts (the listings a search found) and its daily digest
somewhere: a phone app, a chat, a webhook. aimm decides what to send and writes the text; a
**push channel** only sends a title and a message. This guide covers push channels; an email
channel, which renders its own HTML and sends the full digest, is in [email.md](email.md).

Real plugins to read: aimm-ntfy (a topic on an ntfy server, with a message per listing and
action buttons), aimm-telegram (a bot, with HTML formatting and long messages split),
aimm-pushover. Read [README.md](README.md) first.

## The class

A channel is a single dataclass, a subclass of
`ai_marketplace_monitor.notification.PushNotificationConfig`: its fields are the options, and its
methods send. It is registered under the channel type:

```toml
[project.entry-points."ai_marketplace_monitor.notification"]
mypush = "aimm_mypush:MyPushNotificationConfig"
```

A complete push channel, checked against the core (the guidance hooks are further down):

```python
"""MyPush notifications for AI Marketplace Monitor."""

from dataclasses import dataclass, fields
from logging import Logger
from typing import Any, ClassVar, Dict, List, Mapping, Type

import requests  # type: ignore

from ai_marketplace_monitor.notification import (
    CHANNEL,
    RECIPIENT,
    PushNotificationConfig,
    notification_field,
)

API_URL = "https://api.mypush.example/v1/messages"
MAX_TITLE = 250


class MyPushError(RuntimeError):
    """A message MyPush refused; its message never includes the token."""

    def __init__(self: "MyPushError", response: requests.Response, token: str | None) -> None:
        detail = response.text[:200]
        if token:
            detail = detail.replace(token, "***")
        super().__init__(f"MyPush returned {response.status_code}: {detail}")
        # what the core's retries read: 4xx is not retried, 429 waits for Retry-After
        self.status_code = response.status_code
        self.response = response


@dataclass
class MyPushNotificationConfig(PushNotificationConfig):
    """Send notifications through MyPush: the app's token in the section, the user's key in [user]."""

    notify_method = "mypush"
    display_name = "MyPush"
    type_description = "MyPush: notifications on your phone"
    required_fields: ClassVar[List[str]] = ["mypush_token", "mypush_user"]

    # how the message is sent: in [notification.<name>]; a secret, so only ever "${VAR}"
    mypush_token: str | None = notification_field(CHANNEL)
    # who receives it: in [user]
    mypush_user: str | None = notification_field(RECIPIENT)

    def handle_mypush_user(self: "MyPushNotificationConfig") -> None:
        if self.mypush_user is not None and not str(self.mypush_user).strip():
            raise ValueError("mypush_user must be the user key the MyPush app shows.")

    def send_message(
        self: "MyPushNotificationConfig",
        title: str,
        message: str,
        logger: Logger | None = None,
    ) -> bool:
        body: Dict[str, Any] = {
            "user": self.mypush_user,
            "title": title[:MAX_TITLE],
            "message": message,
            "format": self.message_format,  # "markdown" or "plain_text"
        }
        # the listings of this message (empty for a digest or a test message)
        if self.message_listings:
            body["url"] = self.message_listings[0].post_url.split("?")[0]
        response = requests.post(
            API_URL,
            json=body,
            headers={"Authorization": f"Bearer {self.mypush_token}"},
            timeout=10,
        )
        if not response.ok:
            # raised, so that the core retries (or not), then reports the failure
            raise MyPushError(response, self.mypush_token)
        return True
```

The user's configuration then looks like this:

```toml
[notification.mypush]             # the channel of that name; or any name with type = "mypush"
mypush_token = "${MYPUSH_TOKEN}"
digest_at = "08:00"               # and a daily digest at 8 in the morning

[user]
mypush_user = "u-123456"          # who receives
```

### Class attributes

| Attribute | Meaning |
| --- | --- |
| `notify_method` | The channel type, the same as the entry point's name. |
| `display_name`, `type_description` | How aimm and the configure chat name it. |
| `required_fields` | The fields without which the channel cannot send. A channel that lacks any of them is left out of the user's channels, silently: nothing is sent through it. |
| `digest_format` | The format of the digest, if not `message_format`. |
| `full_digest_where` | Set only by a channel that sends the full digest (email): see [email.md](email.md). |
| `is_default` | The type of a section that names none, when several channels are installed. |

## Fields and their roles

Each option is a dataclass field declared with `notification_field(role, default=None)`. The
role says where it belongs:

| Role | Where | For |
| --- | --- | --- |
| `CHANNEL` | the `[notification.<name>]` section only; an error in `[user]` | how a message is sent: a token, a server, a sending option |
| `RECIPIENT` | `[user]` (a section may also set it, over the user's) | who receives: a chat id, a user key, an address |
| `COMMON` | `[user]` or the section | aimm's delivery settings; do not declare your own |
| `SECTION` | the section only | `digest_at` |

aimm's own fields, which every channel has:

| Field | Role | Default | Meaning |
| --- | --- | --- | --- |
| `message_format` | COMMON | `"markdown"` | `"markdown"` or `"plain_text"`: how aimm writes the message. |
| `with_description` | COMMON | `None` | The listing's description in the message: `None` or `true` all of it, `false` or `0` none, a number that many characters. |
| `max_retries`, `retry_delay` | COMMON | `5`, `60` | Tries of a message, and seconds between them. |
| `rate_limit_enabled`, `instance_rate_limit`, `global_rate_limit` | COMMON | `False`, `1.0`, `10` | Pacing: seconds between messages of this channel, and messages per second across all channels. |
| `digest_at` | SECTION | `None` | The local time (`"08:00"`) of the section's daily digest; none without it. |

Why recipients live in `[user]`: a configuration is one user's, and a host may share
`[notification.*]` sections (with the host's token) between all its users, each of whom only
writes who they are. The channel aimm sends through is the section's values over the user's.
So:

- Put the credentials and the service's settings in `CHANNEL` fields, and who receives in
  `RECIPIENT` fields.
- **Prefix your field names with the channel type** (`mypush_user`, `telegram_chat_id`,
  `ntfy_topic`). `[user]` holds the recipient fields of every installed channel in one table:
  two channels with a field of the same name would both take the same value.
- Name secret fields so aimm recognizes them (`mypush_token`; see
  [README.md](README.md#secrets-are-var-references)).

A `handle_<field>` checks a value as for any section. Do not echo a credential in its error.

### How a section finds its channel

A `[notification.*]` section is served by the channel its `type` names, else the channel its
name names, else **the channel whose own fields it sets**: `[notification.phone]` with
`mypush_token = ...` is a MyPush section. Only `CHANNEL` and `RECIPIENT` fields count. A preset,
a subclass of another channel (aimm-email's `gmail` of `email`), is left out of this, so that a
section with `smtp_*` options is `email`; a preset declares its inherited fields again without a
role, and is chosen by name or `type`.

## Sending

The user's channels are the sections in `notify_with` of `[user]` (every enabled section without
it). For each search that found listings to send, aimm calls each channel's `notify`.
`PushNotificationConfig.notify` writes the message and calls `send_message_with_retry`, which
calls your `send_message(title, message, logger)`:

- One message per kind of news: new listings ("Found 2 new bikes from ebay"), listings seen
  again after the user's `remind` time ("Another look at ..."), changed ones ("Found 1 updated
  ..."), and cheaper ones ("Found 1 discounted ...").
- The message has, for each listing, its rating, title and link, price and place, what is known
  about the seller (always: "not verified" when nothing is), the description (as
  `with_description` says) and the AI's comment, in `message_format`, separated by blank lines.
- While `send_message` runs, `self.message_listings` holds the `Listing`s of the message, for
  a channel that can attach a link or a photo (`post_url`, `image`). It is empty for a digest or
  a test message.

`send_message` returns `True` when the service accepted the message. **On failure, raise**; do not
return `False`, which means "not sent, and do not try again".

### Retries, and why 4xx is not retried

`send_message_with_retry` waits for the rate limits (if enabled), calls `send_message`, and on an
exception:

| The exception | aimm |
| --- | --- |
| has an HTTP `status_code` from 400 to 499, but 429 (on itself or its `response`) | logs that the service refused the message, and gives up: no retry |
| has `status_code` 429 | waits as long as the response's `Retry-After` header says (at most 300 seconds), then tries again |
| anything else (a 5xx, a timeout, no connection) | waits `retry_delay` seconds (60 by default), then tries again, up to `max_retries` tries |

A 4xx says the request itself is wrong (a bad token, an unknown chat, a message too long): sent
again, it fails again, and each try would hold the channel for another minute. A 429 says "not
now", and the service says when. So give your exception `status_code`, and `response` with its
`headers` for a 429; `requests.HTTPError` (from `raise_for_status()`) has both. A service that
does not answer with HTTP statuses (an SMTP server) decides itself: aimm-email returns `False`
when the server refuses the login, because a retry would be refused too.

A service that limits how often one chat receives (Telegram) can wait inside `send_message`, as
aimm-telegram does, but only briefly: the call holds the channel.

### A message per listing, or other formats

Override `notify` for another layout. aimm-ntfy's `ntfy_per_listing` sends each listing as a
notification of its own, titled with the listing, its photo attached and opening the listing
when tapped; it builds the text from `listing.price`, `listing.location`, `rating.comment` and
`seller_status(listing.seller_info)` (from `ai_marketplace_monitor.seller`), sets
`self.message_listings = (listing,)`, and still sends each through `send_message_with_retry` for
the retries and rate limits. Its `notify` skips listings whose status is `NOTIFIED` unless
`force` is set, as `PushNotificationConfig.notify` does.

Split a message that is too long for the service rather than cutting it: aimm-ntfy and
aimm-telegram split at the blank lines between listings.

### The daily digest

A section with `digest_at` gets the daily digest. `NotificationConfig.send_digest(digest)`
renders the short digest (`render_phone_digest`, at most 1000 characters: totals, the top
matches, updates) in `digest_format` or `message_format`, and sends it through
`send_message_with_retry` with `digest.title`. A push channel needs nothing more. When the user
also has a channel that sends the full digest (email), it is sent first, and the short digest's
"...and 3 more items" line says where they are ("in the email digest").

## The configure chat

A channel teaches aimm-configure about itself with class methods that return plain data (see
[README.md](README.md#the-configure-chat-and-mcp)). From the example:

```python
@classmethod
def starter_config(cls: Type["MyPushNotificationConfig"], name: str = "") -> str:
    return (
        f"[notification.{name or 'mypush'}]\n"
        'type = "mypush"\n'
        'mypush_token = "${MYPUSH_TOKEN}"\n'
        '# who receives is in [user]: mypush_user = "..."\n'
    )

@classmethod
def option_help(cls: Type["MyPushNotificationConfig"]) -> Mapping[str, Any]:
    return {
        "mypush_token": {
            "determine": "The token of the user's MyPush application.",
            "format": '"${MYPUSH_TOKEN}"',
            "secret": True,
        },
        "mypush_user": "The user key the MyPush app shows under Settings. Set in [user].",
    }

@classmethod
def playbook(cls: Type["MyPushNotificationConfig"], kind: str) -> str:
    if kind == "notification":
        return (
            "- MyPush: the section has mypush_token (only as ${MYPUSH_TOKEN}); who "
            "receives is mypush_user in [user]. Offer mypush.send_test once both are set."
        )
    return ""

@classmethod
def configure_tools(
    cls: Type["MyPushNotificationConfig"], provider: str
) -> List[Dict[str, Any]]:
    return [
        {
            "name": "send_test",
            "help": "Send a test message to mypush_user, to check the setup.",
            "args": {},
            "run": send_test,
            # aimm-configure asks the user this before it runs the tool
            "confirm": "Send a test message to your phone?",
        }
    ]


def send_test(section: Mapping[str, Any]) -> Dict[str, Any]:
    """Send a test message through the channel's own code.

    ``section`` has the values in effect of the section, [user]'s under it, ${VAR} read.
    """
    allowed = {f.name for f in fields(MyPushNotificationConfig)} - {"name"}
    values = {k: v for k, v in section.items() if k in allowed and v is not None}
    channel = MyPushNotificationConfig.from_section("mypush", values)
    if not channel.mypush_user:
        raise ValueError("Set mypush_user in [user] first.")
    channel.send_message("AI Marketplace Monitor test", "If you can read this, MyPush works.")
    return {"sent": True}
```

- `starter_config(name)` gets the section's name.
- `playbook` is read for `"notification"` and for `"user"` (where the recipients are).
- A tool's `section` has the section's values in effect with `[user]`'s under them, so a
  `send_test` reaches the recipient. Build the channel with `from_section(name, values)`, which
  runs the same checks as the configuration, and send through your own `send_message`.
- A tool that sends something has a `confirm` text: the user is asked first.
- The most helpful tool finds a value the user cannot easily look up: aimm-telegram's
  `telegram.find_chat_id` lists the chats that have recently written to the bot, with their ids,
  for `telegram_chat_id`; aimm-ntfy's `ntfy.suggest_topic` makes a topic name that is hard to
  guess, and `ntfy.check_server` checks the server, token and topic without publishing.

## Testing

Run the engine with the demo marketplace and AI, and your channel, with the service faked. A
test checked against the core:

```python
async def test_push_example_through_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    install_demo_providers(monkeypatch)
    # in the plugin's own tests, its entry point registers it; here, for one test
    monkeypatch.setitem(supported_channels, "mypush", aimm_mypush.MyPushNotificationConfig)
    sent: List[Dict[str, Any]] = []

    def post(url: str, json: Any = None, headers: Any = None, timeout: Any = None) -> FakeResponse:
        sent.append({"json": json, "auth": headers["Authorization"]})
        return FakeResponse(200)

    monkeypatch.setattr(aimm_mypush.requests, "post", post)
    base = {
        "marketplace": {"demo": {"search_city": "houston"}},
        "ai": {"demo": {"use_images": False}},
        "notification": {"mypush": {"mypush_token": "tok-1"}},
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {"mypush_user": "u-1"},
    }
    engine = Engine(MemorySource(base), EngineOptions(**FAST), store=MemoryStore())
    engine.open()
    for marketplace in engine.instances(DemoMarketplace):
        marketplace.results = {"bike": [demo_listing("1")]}
        marketplace.details = {"1": demo_listing("1", description="Good.", seller="Pat")}
    await engine.start()
    await engine.drain()
    [message] = sent
    assert message["auth"] == "Bearer tok-1" and message["json"]["user"] == "u-1"
    assert message["json"]["title"] == "Found 1 new bike from demo"
    assert message["json"]["url"] == "https://demo.example/item/1"
    await engine.stop()
```

And the retries, without the engine:

```python
def test_push_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    replies = [FakeResponse(401), FakeResponse(429, headers={"retry-after": "0"}), FakeResponse()]
    calls = []

    def post(*args: Any, **kwargs: Any) -> FakeResponse:
        calls.append(1)
        return replies.pop(0)

    monkeypatch.setattr(aimm_mypush.requests, "post", post)
    channel = aimm_mypush.MyPushNotificationConfig.from_section(
        "mypush", {"mypush_token": "t", "mypush_user": "u", "retry_delay": 0}
    )
    # a 401 is not retried
    assert channel.send_message_with_retry("t", "m") is False and len(calls) == 1
    # a 429 waits for Retry-After, then succeeds
    assert channel.send_message_with_retry("t", "m") is True and len(calls) == 3
```

`FakeResponse` is a small class with `status_code`, `ok`, `headers`, `text` and `json()`. Also
test that the token is refused in `[user]` (`user_section("user", {"mypush_token": "x"})` raises)
and in a tenant's file (`check_tenant_sections`, see [marketplace.md](marketplace.md#testing)).

## Checklist

- [ ] The entry point under `ai_marketplace_monitor.notification`, named `notify_method`.
- [ ] A `PushNotificationConfig` dataclass: `CHANNEL` fields for how it is sent, `RECIPIENT`
      fields for who receives, all prefixed with the channel type; `required_fields`.
- [ ] Secret fields named so aimm recognizes them; never in messages or errors.
- [ ] `send_message` returns `True`, and raises on failure with `status_code` (and `response`
      for a 429); a timeout on every request.
- [ ] Long messages split, titles cut to the service's limit.
- [ ] `display_name`, `type_description`, `starter_config`, `option_help`, `playbook`, and a
      `send_test` tool with `confirm`; a tool that finds the recipient's id if the service has
      one.
- [ ] Tests: an engine run with a faked service; 4xx and 429.
