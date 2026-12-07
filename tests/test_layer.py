"""``--config FILE``: your own file laid over config.toml, as one configuration."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from aimm_core import cli
from aimm_core.engine import Engine, EngineOptions, FileSource
from aimm_core.testing import MemoryStore

BASE = """\
[marketplace.demo]
search_city = "houston"

[ai.demo]

[notification.phone]
type = "demo"
demo_token = "t"

[user]
demo_chat = "me"
"""
MINE = """\
[item.bike]
search_phrases = "bike"

[marketplace.demo]
search_city = "austin"

[notification.other]
type = "demo"
demo_token = "${MY_TOKEN}"
"""


@pytest.fixture
def files(tmp_path: Path) -> Path:
    (tmp_path / "config.toml").write_text(BASE)
    (tmp_path / "mine.toml").write_text(MINE)
    return tmp_path


def source(files: Path) -> FileSource:
    return FileSource(files / "config.toml", layer=files / "mine.toml")


def test_the_two_files_are_one_configuration(files: Path) -> None:
    snapshot = source(files).snapshot()
    # the account is named after your file
    assert list(snapshot.tenants) == ["mine"]
    # refined key by key, and added to
    assert snapshot.base["marketplace"]["demo"]["search_city"] == "austin"
    assert set(snapshot.base["notification"]) == {"phone", "other"}


def test_your_file_may_hold_secrets_and_variables(
    files: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_TOKEN", "from-the-environment")
    engine = Engine(source(files), EngineOptions(), store=MemoryStore())
    engine.open()
    try:
        assert engine.errors == {}
        (tenant,) = engine.tenants.values()
        tokens = {c.name: c.config.demo_token for c in tenant.config.user.channels()}  # type: ignore[attr-defined]
        assert tokens == {"phone": "t", "other": "from-the-environment"}
    finally:
        engine.close()


def test_a_file_that_is_not_there_yet_adds_nothing(files: Path) -> None:
    snapshot = FileSource(files / "config.toml", layer=files / "none.toml").snapshot()
    assert snapshot.error is None and snapshot.tenants == {}


def test_a_broken_file_is_named(files: Path) -> None:
    (files / "mine.toml").write_text("[item.bike\n")
    error = source(files).snapshot().error
    assert error is not None and "mine.toml" in error


def test_a_layer_is_not_for_several_users(files: Path) -> None:
    with pytest.raises(ValueError, match="either"):
        FileSource(files / "config.toml", [files / "a.toml"], layer=files / "mine.toml")


def test_config_names_your_file_and_base_the_config_under_it(files: Path) -> None:
    args = cli.parser().parse_args(["run", "--config", str(files / "mine.toml")])
    assert args.layer == files / "mine.toml" and args.path is None
    with pytest.raises(SystemExit):
        cli.parser().parse_args(["run", "--base", str(files)])
    assert cli.layer_file(files, files / "mine.toml") == files / "mine.toml"
    # naming config.toml itself lays nothing over it
    assert cli.layer_file(files, files / "config.toml") is None
    with pytest.raises(ValueError, match="AIMM_HOME"):
        cli.layer_file(None, files)


def test_the_database_stays_beside_config_toml(files: Path, tmp_path: Path) -> None:
    engine = cli.open_engine(files, [], logging.getLogger("t"), layer=files / "mine.toml")
    assert engine.options.store_defaults["path"] == str(files / "mine.db")
    assert isinstance(engine.source, FileSource)
    assert engine.source.layer_path == files / "mine.toml"
