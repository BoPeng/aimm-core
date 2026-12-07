"""The SQLite store, and the test fake, pass the store contract (ai_marketplace_monitor.testing)."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest

from ai_marketplace_monitor.config import Config
from ai_marketplace_monitor.store import (
    SqliteStorageConfig,
    SqliteStore,
    Store,
    StoreError,
    open_storage,
    storage_section,
    supported_stores,
)
from ai_marketplace_monitor.testing import MemoryStore
from ai_marketplace_monitor.testing.store_contract import StoreContract


class TestMemoryStore(StoreContract):
    @pytest.fixture
    def store(self: "TestMemoryStore") -> Iterator[Store]:
        store = MemoryStore()
        yield store
        store.close()


class TestSqliteStore(StoreContract):
    @pytest.fixture
    def store(self: "TestSqliteStore", tmp_path: Path) -> Iterator[Store]:
        store = SqliteStore(path=tmp_path / "aimm.db")
        yield store
        store.close()


def test_sqlite_is_the_one_built_in_store() -> None:
    assert dict(supported_stores) == {"sqlite": SqliteStore}
    assert supported_stores.default() == "sqlite"


def test_a_storage_section_finds_its_store_as_other_sections_do() -> None:
    # its provider, else its name, else the default (sqlite)
    assert storage_section("x", {"provider": "sqlite"}).provider == "sqlite"
    assert storage_section("sqlite", {}).provider == "sqlite"
    local = storage_section("local", {"path": "aimm.db"})
    assert isinstance(local, SqliteStorageConfig) and local.provider == "sqlite"
    assert local.options() == {"path": "aimm.db"}
    with pytest.raises(ValueError, match="no option colour"):
        storage_section("local", {"colour": "red"})
    with pytest.raises(ValueError, match="postgres"):
        storage_section("x", {"provider": "postgres"})


def test_open_storage_passes_options_and_the_defaults_a_store_has(tmp_path: Path) -> None:
    store = open_storage(None, defaults={"path": tmp_path / "a.db", "other": 1})
    assert isinstance(store, SqliteStore) and store.path == str(tmp_path / "a.db")
    store.close()
    # the section's own option wins over the default
    config = storage_section("local", {"path": str(tmp_path / "b.db")})
    store = open_storage(config, defaults={"path": "x"})
    assert isinstance(store, SqliteStore) and store.path == str(tmp_path / "b.db")
    store.close()


def test_a_config_has_one_storage_section_at_most() -> None:
    base = {
        "marketplace": {"demo": {"search_city": "houston"}},
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {},
    }
    assert Config.from_dict(base).storage is None
    config = Config.from_dict({**base, "storage": {"local": {"path": "x.db"}}})
    assert config.storage is not None and config.storage.provider == "sqlite"
    with pytest.raises(ValueError, match="2 storage sections"):
        Config.from_dict({**base, "storage": {"a": {}, "b": {}}})


def test_a_sqlite_store_keeps_its_data_across_restarts(tmp_path: Path) -> None:
    store = SqliteStore(path=tmp_path / "aimm.db")
    store.cache_set("alice", "k", {"v": 1})
    store.enqueue("search", "alice", {"item": "bike"})
    store.close()
    store = SqliteStore(path=tmp_path / "aimm.db")
    assert store.cache_get("alice", "k") == {"v": 1}
    entry = store.claim("search", lease=600)
    assert entry is not None and entry.payload == {"item": "bike"}
    store.close()
    # the engine stopped before finishing it: the next start does it again
    store = SqliteStore(path=tmp_path / "aimm.db")
    assert store.claim("search", lease=600) is None
    store.recover()
    again = store.claim("search", lease=600)
    assert again is not None and again.id == entry.id
    store.close()


def test_a_corrupted_database_says_what_to_do(tmp_path: Path) -> None:
    path = tmp_path / "aimm.db"
    path.write_bytes(b"this is not a database" * 200)
    with pytest.raises(StoreError, match="Move it away or delete it"):
        SqliteStore(path=path)


class EnvironmentStore(MemoryStore):
    """A store the environment sets up, as a database plugin would be."""

    name = "fromenv"
    environment_hint = "AIMM_FROMENV"

    @classmethod
    def environment_options(cls) -> dict | None:  # type: ignore[override]
        import os

        return {} if os.environ.get("AIMM_FROMENV") else None


class OtherEnvironmentStore(EnvironmentStore):
    name = "otherenv"


def test_without_a_section_the_store_the_environment_sets_up_is_used(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from ai_marketplace_monitor.store import environment_storage

    monkeypatch.setitem(supported_stores, "fromenv", EnvironmentStore)
    logger = logging.getLogger("test")
    # installed but not set up: SQLite, and a warning that says what to set
    monkeypatch.delenv("AIMM_FROMENV", raising=False)
    with caplog.at_level(logging.WARNING):
        assert environment_storage(logger) is None
    assert "AIMM_FROMENV is not set" in caplog.text
    monkeypatch.setenv("AIMM_FROMENV", "1")
    config = environment_storage(logger)
    assert config is not None and config.provider == "fromenv"
    assert isinstance(open_storage(config), EnvironmentStore)
    # two set up at once: aimm does not guess
    monkeypatch.setitem(supported_stores, "otherenv", OtherEnvironmentStore)
    with pytest.raises(ValueError, match="fromenv, otherenv"):
        environment_storage(logger)


def test_a_storage_section_wins_over_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from ai_marketplace_monitor.engine import Engine
    from ai_marketplace_monitor.engine.sources import MemorySource

    monkeypatch.setitem(supported_stores, "fromenv", EnvironmentStore)
    monkeypatch.setenv("AIMM_FROMENV", "1")
    engine = Engine(MemorySource({}))
    engine.open()
    assert isinstance(engine.store, EnvironmentStore)
    engine.close()
    section = {"storage": {"local": {"path": str(tmp_path / "a.db")}}}
    engine = Engine(MemorySource(section))
    engine.open()
    assert isinstance(engine.store, SqliteStore)
    engine.close()
