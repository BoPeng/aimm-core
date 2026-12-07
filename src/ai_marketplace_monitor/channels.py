"""The channels the user is notified through: one for each section the user receives.

The user receives the [notification.*] sections named in ``notify_with`` (every enabled one
when it is unset). Each section sends on its own, with the user's values (who receives: an
address, a chat id, ...) under the section's: the user can receive two sections of the same
channel type. Alerts and the digest (from the sections with a ``digest_at``) go through these
channels.

A [notification.*] section is a channel of the type a plugin provides (``supported_channels``),
found as every section's provider is (``plugins.Registry.resolve``): its ``type``, else its
name, else the channel its options belong to, else the only (or default) installed channel.
"""

from dataclasses import dataclass, fields, replace
from typing import Any, Dict, List, Mapping, Tuple, Type

from .notification import CHANNEL, RECIPIENT, NotificationConfig, fields_with_role
from .plugins import Registry

ENTRY_POINT_GROUP = "ai_marketplace_monitor.notification"


@dataclass(frozen=True)
class Channel:
    """One way the user is notified: a [notification.*] section, with the user's values."""

    # the section's name
    name: str
    config: "NotificationConfig"


def channel_options(cls: Type[NotificationConfig]) -> Tuple[str, ...]:
    """The options that tell a channel type apart: who receives and how it is sent."""
    return fields_with_role(cls, CHANNEL) + fields_with_role(cls, RECIPIENT)


def detect_channel(registry: Registry, section: Mapping[str, Any]) -> List[str]:
    """The channel types whose own options a [notification.*] section sets.

    A type that is a subclass of another found (a preset, e.g. gmail of email) is left out:
    the options are the base type's, and a preset is chosen by name or ``type``.
    """
    found = {
        channel_type: cls
        for channel_type, cls in registry.items()
        if any(section.get(f) is not None for f in channel_options(cls))
    }
    return [
        channel_type
        for channel_type, cls in found.items()
        if not any(other is not cls and issubclass(cls, other) for other in found.values())
    ]


# the channel types plugins provide, for [notification.*] sections
supported_channels: Registry[NotificationConfig] = Registry(
    ENTRY_POINT_GROUP,
    NotificationConfig,
    section="notification",
    type_key="type",
    label="Notification",
    noun="notification channel",
    nouns="notification channels",
    detect=detect_channel,
)


def notification_section(name: str, values: Mapping[str, Any]) -> NotificationConfig:
    """A ``[notification.<name>]`` section: a section of the channel type it resolves to.

    Raises ValueError for a section whose channel is not installed or cannot be told, or with
    an option its channel does not have.
    """
    channel_type = supported_channels.resolve(name, values)
    assert channel_type is not None  # notification sections always have a type
    return supported_channels[channel_type].from_section(name, values)


def channel_config(
    cls: Type["NotificationConfig"], user_config: Any, section: Any = None
) -> "NotificationConfig":
    """A channel of type ``cls`` with the user's values, and the section's over them.

    Only the values the user and the section set count, not their defaults: a section with
    just a password keeps the user's ``max_retries``, and an option neither sets has the
    channel's own default (e.g. a channel that paces its messages).
    """
    user_keys = vars(user_config).get("set_keys")
    values: Dict[str, Any] = {}
    for f in fields(cls):
        if user_keys is not None and f.name not in user_keys:
            continue
        value = getattr(user_config, f.name, None)
        if value is not None:
            values[f.name] = value
    values["name"] = user_config.name
    names = {f.name for f in fields(cls)}
    if section is not None:
        set_keys = vars(section).get("set_keys")
        for key, value in vars(section).items():
            if (
                key in names
                and key not in ("type", "name", "request")
                and value is not None
                and (set_keys is None or key in set_keys)
            ):
                values[key] = value
        # the channel is named after its section, not the user
        values["name"] = section.name
    return cls(**values)


def received_sections(user_config: Any, sections: Mapping[str, Any]) -> List[str]:
    """The enabled sections the user receives, by name, in order, each once.

    Raises ValueError for a ``notify_with`` entry that names no section.
    """
    names = list(sections) if user_config.notify_with is None else user_config.notify_with
    for name in names:
        if name not in sections:
            raise ValueError(f"There is no notification.{name} section.")
    return list(dict.fromkeys(n for n in names if sections[n].enabled is not False))


def user_channels(user_config: Any, sections: Mapping[str, Any]) -> List[Channel]:
    """The channels of the user, one for each section the user receives.

    A channel without its required fields is left out. A channel that is the same as an
    earlier one (it would send the same message) is left out too.
    """
    out: List[Channel] = []
    for name in received_sections(user_config, sections):
        section = sections[name]
        config = channel_config(type(section), user_config, section)
        # the same but for its name: it would send the same message
        same = any(replace(c.config, name=config.name) == config for c in out)
        if config._has_required_fields() and not same:
            out.append(Channel(name, config))
    return out
