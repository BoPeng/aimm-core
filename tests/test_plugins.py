"""The plugin registries: found through entry points, and the provider of each section."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import EntryPoint
from typing import Any, ClassVar, Dict, List

import pytest

from aimm_core import plugins
from aimm_core.ai import supported_ai_backends
from aimm_core.channels import supported_channels, supported_emails
from aimm_core.marketplaces import supported_marketplaces
from aimm_core.notification import (
    CHANNEL,
    PushNotificationConfig,
    notification_field,
)
from aimm_core.plugins import Registry, registries, registry
from aimm_core.store import supported_stores
from tests.conftest import DemoAI, DemoMarketplace


class _Loaded:
    """An entry point whose object is already imported."""

    def __init__(self, name: str, obj: Any) -> None:
        self.name = name
        self.value = f"tests:{name}"
        self.obj = obj

    def load(self) -> Any:
        return self.obj


class OtherMarketplace(DemoMarketplace):
    market_type = "other"


class OtherAI(DemoAI):
    pass


@dataclass
class OtherChannel(PushNotificationConfig):
    notify_method = "other"
    required_fields: ClassVar[List[str]] = ["other_url"]

    other_url: str | None = notification_field(CHANNEL)


def resolve_provider(kind: str, name: str, section: Dict[str, Any]) -> str | None:
    """The provider of the section ``[<kind>.<name>]``."""
    return registry(kind).resolve(name, section)


# a provider of each family, as a plugin registers it
PROVIDERS: Dict[str, type] = {
    "marketplace": OtherMarketplace,
    "ai": OtherAI,
    "notification": OtherChannel,
}
KINDS = list(PROVIDERS)


def fresh(kind: str) -> Registry:
    """A registry like the family's, before anything is loaded."""
    r = registry(kind)
    return Registry(
        r.group,
        r.base,
        section=r.section,
        type_key=r.type_key,
        label=r.label,
        noun=r.noun,
        nouns=r.nouns,
        detect=r.detect,
    )


def test_every_family_has_a_registry() -> None:
    assert registries() == {
        "marketplace": supported_marketplaces,
        "ai": supported_ai_backends,
        "notification": supported_channels,
        "email": supported_emails,
        "storage": supported_stores,
    }
    assert {kind: r.group for kind, r in registries().items()} == {
        "marketplace": "aimm_core.marketplaces",
        "ai": "aimm_core.ai",
        "notification": "aimm_core.notification",
        "email": "aimm_core.email",
        "storage": "aimm_core.store",
    }
    assert {kind: r.type_key for kind, r in registries().items()} == {
        "marketplace": "market_type",
        "ai": "provider",
        "notification": "type",
        "email": "type",
        "storage": "provider",
    }
    with pytest.raises(ValueError, match="There are no region plugins"):
        registry("region")


@pytest.mark.parametrize("kind", KINDS)
def test_plugins_are_loaded_from_their_group(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    groups: List[str] = []

    def entry_points(group: str) -> List[Any]:
        groups.append(group)
        return (
            [_Loaded("other", PROVIDERS[kind])] if group == registry(kind).group else []
        )

    monkeypatch.setattr(plugins, "entry_points", entry_points)
    r = fresh(kind)
    assert groups == []  # nothing is loaded until the registry is read
    assert "other" in r
    assert groups == [registry(kind).group]
    assert dict(r) == {"other": PROVIDERS[kind]}
    assert r["other"] is PROVIDERS[kind] and r.get("nope") is None
    assert list(r.keys()) == ["other"] and len(r) == 1 and r.errors == {}


@pytest.mark.parametrize("kind", KINDS)
def test_a_broken_plugin_is_reported_not_fatal(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    group = registry(kind).group
    entries = [
        EntryPoint("broken", "aimm_no_such_plugin:Provider", group),
        EntryPoint("notaclass", "json:dumps", group),
        _Loaded("other", PROVIDERS[kind]),
    ]
    monkeypatch.setattr(plugins, "entry_points", lambda group: entries)
    r = fresh(kind)
    with pytest.warns(
        UserWarning, match=f"The broken {r.noun} plugin .* cannot be loaded"
    ):
        assert list(r) == ["other"]
    assert r.errors["broken"].startswith("ModuleNotFoundError")
    assert r.errors["notaclass"] == f"json:dumps is not a {r.base.__name__} class"
    assert f"No {r.noun} is installed" in r.missing_message()
    assert (
        "The broken plugin failed to load: ModuleNotFoundError" in r.missing_message()
    )
    # a section that names the broken plugin is told why it cannot be used
    with pytest.raises(
        ValueError, match="'broken' could not be loaded: ModuleNotFoundError"
    ):
        r.resolve("mine", {r.type_key: "broken"})


def test_builtins_and_providers_a_test_adds_come_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        plugins, "entry_points", lambda group: [_Loaded("demo", OtherAI)]
    )
    r = Registry(
        "group",
        DemoAI,
        section="ai",
        type_key="provider",
        label="AI service",
        noun="AI service",
        nouns="AI services",
        builtins={"demo": DemoAI},
    )
    dict.__setitem__(r, "mine", OtherAI)  # as monkeypatch.setitem does
    assert dict(r) == {"demo": DemoAI, "mine": OtherAI}


# ------------------------------------------------------------------ the provider of a section


@pytest.mark.parametrize("kind", KINDS)
def test_the_type_key_names_the_provider(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = registry(kind)
    monkeypatch.setitem(r, "other", PROVIDERS[kind])
    assert resolve_provider(kind, "mine", {r.type_key: "other"}) == "other"
    assert resolve_provider(kind, "mine", {r.type_key: " Other "}) == "other"
    # before the section's name
    assert resolve_provider(kind, "gmail", {r.type_key: "other"}) == "other"
    with pytest.raises(ValueError, match=f"{r.type_key} must be a string"):
        resolve_provider(kind, "mine", {r.type_key: 1})


@pytest.mark.parametrize("kind", KINDS)
def test_the_name_names_the_provider(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(registry(kind), "other", PROVIDERS[kind])
    assert resolve_provider(kind, "other", {}) == "other"
    assert resolve_provider(kind, "Other", {}) == "other"


@pytest.mark.parametrize("kind", KINDS)
def test_a_provider_that_is_not_installed(kind: str) -> None:
    r = registry(kind)
    with pytest.raises(
        ValueError, match=f"{r.type_key} 'nope' is not installed.*aimm-nope"
    ):
        resolve_provider(kind, "mine", {r.type_key: "nope"})
    # marketplace_type leaves this to the config
    assert r.resolve("mine", {r.type_key: "nope"}, check=False) == "nope"


@pytest.mark.parametrize("kind", ["marketplace", "ai", "notification"])
def test_the_only_or_default_provider(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = registry(kind)
    assert resolve_provider(kind, "mine", {}) == "demo"  # the only one installed
    monkeypatch.setitem(r, "other", PROVIDERS[kind])
    with pytest.raises(
        ValueError, match=f"must set {r.type_key} to one of demo, other"
    ):
        resolve_provider(kind, "mine", {})
    # unless one declares itself the default
    monkeypatch.setattr(PROVIDERS[kind], "is_default", True, raising=False)
    assert resolve_provider(kind, "mine", {}) == "other"


@pytest.mark.parametrize("kind", ["marketplace", "ai", "notification"])
def test_without_providers(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    r = registry(kind)
    monkeypatch.delitem(r, "demo")
    with pytest.raises(
        ValueError, match=f"No {r.noun} is installed.*plugins: install one"
    ):
        resolve_provider(kind, "mine", {})
    with pytest.raises(
        ValueError, match=f"'nope' is not installed. No {r.noun} is installed"
    ):
        resolve_provider(kind, "mine", {r.type_key: "nope"})


def test_ai_sections() -> None:
    assert resolve_provider("ai", "demo", {}) == "demo"  # [ai.demo]
    assert resolve_provider("ai", "mymodel", {"provider": "demo"}) == "demo"
    assert (
        resolve_provider("ai", "mymodel", {"model": "fast"}) == "demo"
    )  # the only one


def test_notification_sections_by_their_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(supported_channels, "other", OtherChannel)  # type: ignore[arg-type]
    # the channel whose own options the section sets
    assert resolve_provider("notification", "phone", {"demo_token": "t"}) == "demo"
    assert resolve_provider("notification", "phone", {"other_url": "u"}) == "other"
    # options of two channels, or of none: the section must name its type
    with pytest.raises(ValueError, match="must set type to one of demo, other"):
        resolve_provider("notification", "phone", {"demo_token": "t", "other_url": "u"})
    with pytest.raises(ValueError, match="must set type"):
        resolve_provider("notification", "phone", {"max_retries": 1})
    # the type and the name come first
    assert resolve_provider("notification", "other", {"demo_token": "t"}) == "other"
    assert (
        resolve_provider("notification", "x", {"type": "demo", "other_url": "u"})
        == "demo"
    )


def test_every_provider_class_has_the_config_hooks() -> None:
    from aimm_core.plugins import Provider, provider_classes

    classes = provider_classes()
    assert {DemoMarketplace, DemoAI} <= set(classes)
    for cls in classes:
        assert issubclass(cls, Provider)
        assert cls.owned_sections == ()
        assert cls.system_config_path() is None
        assert cls.section_defaults("x", {}) == {}
        cls.check_owned("x", {})
    # each class once, in registry order: marketplaces, AI, channels
    assert len(classes) == len(set(classes))
    assert classes.index(DemoMarketplace) < classes.index(DemoAI)
