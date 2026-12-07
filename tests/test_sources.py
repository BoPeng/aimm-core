"""Where tenants come from: the layers of a configuration, the base's limits, the watcher."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

import pytest

from aimm_core.engine import DEFAULT_TENANT, FileSource, MemorySource
from aimm_core.engine.sources import (
    TenantData,
    check_tenant_sections,
    monitor_settings,
    tenant_config_data,
)
from aimm_core.testing import DemoChannel, DemoMarketplace, demo_listing
from aimm_core.utils import MonitorConfig
from tests.engine_util import base_config, make_engine, run, stock, tenant_config

BASE = """
[marketplace.demo]
search_city = "houston"

[ai.demo]

[notification.phone]
type = "demo"
demo_token = "t"
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    # a new modification time even within the same clock tick
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    return path


# --- layers ---------------------------------------------------------------------------------------


def test_a_base_config_with_items_and_no_tenants_is_one_tenant(tmp_path: Path) -> None:
    base = write(
        tmp_path / "config.toml",
        BASE + '[item.bike]\nsearch_phrases = "bike"\n[user]\n',
    )
    snapshot = FileSource(base).snapshot()
    assert list(snapshot.tenants) == [DEFAULT_TENANT]
    assert snapshot.base["item"]["bike"]["search_phrases"] == "bike"
    # without items, no tenant
    write(base, BASE)
    assert FileSource(base).snapshot().tenants == {}
    assert MemorySource(base_config()).snapshot().tenants == {}
    assert list(
        MemorySource({**base_config(), **tenant_config()}).snapshot().tenants
    ) == [DEFAULT_TENANT]


def test_each_tenant_file_is_laid_over_the_base(tmp_path: Path) -> None:
    base = write(tmp_path / "config.toml", BASE)
    alice = write(
        tmp_path / "alice.toml",
        '[item.bike]\nsearch_phrases = "bike"\n[marketplace.demo]\ncategory = "bikes"\n'
        '[user]\ndemo_chat = "42"\n',
    )
    bob = write(
        tmp_path / "users" / "bob.toml", '[item.tv]\nsearch_phrases = "tv"\n[user]\n'
    )
    snapshot = FileSource(base, [alice, bob]).snapshot()
    # each file is a tenant named after it; the base is not a tenant of its own
    assert list(snapshot.tenants) == ["alice", "bob"]
    data = tenant_config_data(snapshot.base, snapshot.tenants["alice"])
    # a tenant's section refines the base's key by key
    assert data["marketplace"]["demo"] == {
        "search_city": "houston",
        "category": "bikes",
    }
    assert data["user"] == {"demo_chat": "42"}
    assert data["ai"] == {"demo": {}}
    # versions change with the tenant's file, or the base
    before = snapshot.version("alice")
    write(alice, '[item.bike]\nsearch_phrases = "bike"\n[user]\ndemo_chat = "43"\n')
    after = FileSource(base, [alice, bob]).snapshot()
    assert after.version("alice") != before
    assert after.version("bob") == snapshot.version("bob")


def test_two_files_of_one_name_are_reported(tmp_path: Path) -> None:
    base = write(tmp_path / "config.toml", BASE)
    one = write(tmp_path / "a" / "alice.toml", '[item.bike]\nsearch_phrases = "bike"\n')
    two = write(tmp_path / "b" / "alice.toml", '[item.tv]\nsearch_phrases = "tv"\n')
    snapshot = FileSource(base, [one, two]).snapshot()
    assert "are both tenant alice" in (snapshot.tenants["alice"].error or "")


def test_a_file_that_cannot_be_read_is_reported(tmp_path: Path) -> None:
    base = write(tmp_path / "config.toml", BASE)
    alice = write(tmp_path / "alice.toml", "[item.bike\n")
    snapshot = FileSource(base, [alice, tmp_path / "missing.toml"]).snapshot()
    assert "Error parsing config file" in (snapshot.tenants["alice"].error or "")
    assert "cannot be read" in (snapshot.tenants["missing"].error or "")
    write(base, "[marketplace\n")
    assert "Error parsing" in (FileSource(base).snapshot().error or "")


# --- the base's limits ---------------------------------------------------------------------------


def settings(**values: Any) -> MonitorConfig:
    return MonitorConfig(name="monitor", **values)


def test_tenant_sections_limit_what_a_tenant_file_sets() -> None:
    hosted = settings(tenant_sections=["item", "marketplace", "notification"])
    check_tenant_sections(
        "alice", {"item": {"bike": {}}, "marketplace": {"demo": {}}}, hosted
    )
    for data, named in (
        ({"ai": {"shared": {"model": "x"}}}, r"\[ai\.shared\]"),
        ({"user": {"demo_chat": "1"}}, r"\[user\]"),
        ({"storage": {"local": {}}}, r"\[storage\.local\]"),
        ({"monitor": {"evaluation_history_days": 3}}, r"\[monitor\]"),
    ):
        with pytest.raises(
            ValueError, match=f"sets {named}, but a tenant may set only item"
        ):
            check_tenant_sections("alice", data, hosted)
    # without a limit, everything (a local aimm)
    check_tenant_sections("alice", {"ai": {"x": {}}, "monitor": {}}, settings())


def test_a_tenant_file_never_sets_secrets_or_locked_keys() -> None:
    for key in ("api_key", "smtp_password", "demo_token", "service_api_key", "secret"):
        with pytest.raises(ValueError, match=f"sets notification.x.{key}, a secret"):
            check_tenant_sections(
                "alice", {"notification": {"x": {key: "v"}}}, settings()
            )
    locked = settings(locked_keys=["marketplace.ebay.app_id", "marketplace.*.category"])
    with pytest.raises(
        ValueError, match=r"sets marketplace\.ebay\.app_id, which the base config locks"
    ):
        check_tenant_sections(
            "alice", {"marketplace": {"ebay": {"app_id": "x"}}}, locked
        )
    with pytest.raises(
        ValueError, match=r"marketplace\.demo\.category, which the base config locks"
    ):
        check_tenant_sections(
            "alice", {"marketplace": {"demo": {"category": "x"}}}, locked
        )
    check_tenant_sections(
        "alice", {"marketplace": {"ebay": {"search_city": "1"}}}, locked
    )


@pytest.mark.parametrize(
    "data, path",
    [
        ({"item": {"bike": {"description": "${HOST_VALUE}"}}}, "item.bike.description"),
        (
            {"item": {"bike": {"search_phrases": ["a", "${HOST_VALUE}"]}}},
            "item.bike.search_phrases",
        ),
        (
            {"item": {"bike": {"search_city": {"demo": "${HOST_VALUE}"}}}},
            "search_city.demo",
        ),
        ({"user": {"demo_chat": "${HOST_VALUE}"}}, "user.demo_chat"),
        ({"notification": {"x": {"type": "${HOST_VALUE}"}}}, "notification.x.type"),
        # a plugin's own table may have any shape
        ({"plugin_table": {"a": [{"b": "${HOST_VALUE}"}]}}, "plugin_table.a.b"),
        ({"plugin_list": ["${HOST_VALUE}"]}, "plugin_list"),
        # an option that is trimmed when it is read
        (
            {"item": {"bike": {"description": " ${HOST_VALUE}\n"}}},
            "item.bike.description",
        ),
    ],
)
def test_a_tenant_file_never_reads_the_environment(
    data: Dict[str, Any], path: str
) -> None:
    with pytest.raises(
        ValueError, match=rf"{path.replace('.', '[.]')}.*environment variable"
    ):
        check_tenant_sections("alice", data, settings())


def test_a_tenant_file_may_mention_a_dollar_sign() -> None:
    data = {
        "item": {
            "bike": {
                "description": "under ${50}, or ${HOST_VALUE} off",
                "max_price": "$5",
            }
        }
    }
    check_tenant_sections("alice", data, settings())


def test_the_engine_settings_are_checked() -> None:
    assert monitor_settings(
        {"monitor": {"tenant_sections": "item"}}
    ).tenant_sections == ["item"]
    with pytest.raises(ValueError, match="no option colour"):
        monitor_settings({"monitor": {"colour": "red"}})
    with pytest.raises(ValueError, match="tenant_sections must be a list of names"):
        monitor_settings({"monitor": {"tenant_sections": [1]}})


# --- tenants in the engine -----------------------------------------------------------------------


def test_only_the_base_config_reads_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOST_VALUE", "kept-by-the-host")
    shared = BASE + '[monitor]\ntenant_sections = ["item", "user"]\n'
    shared = shared.replace('demo_token = "t"', 'demo_token = "${HOST_VALUE}"')
    base = write(tmp_path / "config.toml", shared)
    own = '[item.bike]\nsearch_phrases = "bike"\n[user]\ndemo_chat = "1"\n'
    alice = write(tmp_path / "alice.toml", own)
    bob = write(
        tmp_path / "bob.toml",
        own.replace('"bike"\n', '"bike"\ndescription = "${HOST_VALUE}"\n'),
    )
    engine = make_engine(FileSource(base, [alice, bob]))
    engine.open()
    try:
        assert list(engine.tenants) == ["alice"]
        phone = engine.tenants["alice"].config.notification["phone"]
        assert vars(phone)["demo_token"] == "kept-by-the-host"
        assert "item.bike.description" in engine.errors["bob"][1]
        assert "kept-by-the-host" not in engine.errors["bob"][1]
    finally:
        engine.close()
    # a base config that is the one tenant reads it anywhere
    write(
        base,
        BASE
        + '[item.bike]\nsearch_phrases = "bike"\ndescription = "${HOST_VALUE}"\n[user]\n',
    )
    engine = make_engine(FileSource(base))
    engine.open()
    try:
        item = engine.tenants[DEFAULT_TENANT].config.item["bike"]
        assert item.description == "kept-by-the-host"
    finally:
        engine.close()


async def test_a_hosted_tenant_sets_only_what_the_base_allows() -> None:
    base = base_config(
        monitor={
            "tenant_sections": ["item", "marketplace", "notification", "user"],
            "locked_keys": ["marketplace.demo.search_city"],
        }
    )
    source = MemorySource(base)
    # only search_phrases, and who the user is: every marketplace, the base's AI and channel
    source.set(
        "t1",
        {"item": {"bike": {"search_phrases": "bike"}}, "user": {"demo_chat": "c1"}},
    )
    engine = make_engine(source)
    engine.open()
    assert list(engine.tenants) == ["t1"] and engine.errors == {}
    stock(engine, {"bike": [demo_listing("1")]})
    await run(engine)
    assert DemoChannel.sent_to == [("c1", "Found 1 new bike from demo")]
    # a tenant setting what the base keeps is refused, naming it; its old config keeps running
    source.set(
        "t1",
        {
            "item": {"bike": {"search_phrases": "bike"}},
            "user": {"demo_chat": "c1"},
            "ai": {"demo": {"model": "x"}},
        },
    )
    assert engine.sync() == []
    assert "sets [ai.demo]" in engine.errors["t1"][1]
    assert "t1" in engine.tenants
    source.set(
        "t1",
        {
            "item": {"bike": {"search_phrases": "bike"}},
            "user": {"demo_chat": "c1"},
            "marketplace": {"demo": {"search_city": "austin"}},
        },
    )
    engine.sync()
    assert (
        "marketplace.demo.search_city, which the base config locks"
        in engine.errors["t1"][1]
    )
    # a channel of the tenant's own
    source.set(
        "t1",
        {
            "item": {"bike": {"search_phrases": "bike"}},
            "user": {"demo_chat": "c1"},
            "notification": {"mine": {"type": "demo"}},
        },
    )
    assert engine.sync() == ["t1"]
    assert engine.errors == {}
    await engine.stop()


async def test_items_need_only_search_phrases_where_marketplaces_search_everywhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = base_config(marketplace={"demo": {}})
    source = MemorySource(
        base,
        {
            "t": {
                "item": {"bike": {"search_phrases": "bike"}},
                "user": {"demo_chat": "t"},
            }
        },
    )
    engine = make_engine(source)
    engine.open()
    assert "No search_city" in engine.errors["t"][1]
    monkeypatch.setattr(DemoMarketplace, "requires_location", False)
    source.set(
        "t",
        {"item": {"bike": {"search_phrases": "road bike"}}, "user": {"demo_chat": "t"}},
    )
    assert engine.sync() == ["t"]
    engine.close()


async def test_the_watcher_rebuilds_tenants_whose_file_changed(tmp_path: Path) -> None:
    base = write(tmp_path / "config.toml", BASE)
    alice = write(
        tmp_path / "alice.toml",
        '[item.bike]\nsearch_phrases = "bike"\n[item.tv]\nsearch_phrases = "tv"\n[user]\ndemo_chat = "a"\n',
    )
    bob = write(tmp_path / "bob.toml", '[item.bike]\nsearch_phrases = "bike"\n[user]\n')
    engine = make_engine(FileSource(base, [alice, bob]))
    engine.open()
    assert sorted(engine.tenants) == ["alice", "bob"]
    # the timers fired at start; push them into the future
    for timer in engine.schedule.timers("alice"):
        engine.schedule.add(timer, engine.clock.time() + 3600)
    assert engine.sync() == []  # nothing changed
    write(
        alice,
        '[item.bike]\nsearch_phrases = "bike"\n[item.tv]\nsearch_phrases = "television"\n[user]\ndemo_chat = "a"\n',
    )
    assert engine.sync() == ["alice"]
    now = engine.clock.time()
    due = {
        t.name: engine.schedule.due_time(t.key) or 0
        for t in engine.schedule.timers("alice")
    }
    # only the changed item searches at once; the other keeps its next run
    assert due["search:tv:demo"] <= now
    assert due["search:bike:demo"] > now + 3000
    assert engine.store.scope("alice").state_get("changed/tv") is not None
    assert engine.store.scope("alice").state_get("changed/bike") is None
    # a file that is gone is reported; the tenant keeps its last config
    bob.unlink()
    assert engine.sync() == []
    assert "cannot be read" in engine.errors["bob"][1] and "bob" in engine.tenants
    engine.close()


async def test_a_tenant_whose_config_is_wrong_is_reported_once_and_others_run(
    tmp_path: Path,
) -> None:
    source = MemorySource(
        base_config(),
        {"good": tenant_config("good"), "bad": {"item": {"bike": {}}, "user": {}}},
    )
    engine = make_engine(source)
    engine.open()
    assert list(engine.tenants) == ["good"]
    assert "search_phrases list is empty" in engine.errors["bad"][1]
    assert engine.sync() == []  # the same config is not tried again
    source.set("bad", tenant_config("bad"))
    assert engine.sync() == ["bad"] and "bad" not in engine.errors
    source.remove("bad")
    assert engine.sync() == ["bad"] and "bad" not in engine.tenants
    engine.close()


def test_tenant_data_keeps_the_layers_apart() -> None:
    layers = TenantData(
        {"item": {"bike": {"search_phrases": "bike"}}, "user": {"email": "a"}}
    )
    data: Dict[str, Any] = tenant_config_data(
        {"item": {"tv": {"search_phrases": "tv"}}}, layers
    )
    assert sorted(data["item"]) == ["bike", "tv"] and data["user"] == {"email": "a"}
    assert layers.data == {
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {"email": "a"},
    }
