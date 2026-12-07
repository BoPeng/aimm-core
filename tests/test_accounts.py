"""An account is one configuration, named after its ``--config`` file (else ``default``).

Its logs and database carry its name.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from aimm_core import cli
from aimm_core.engine import FileSource

BASE = '[marketplace.demo]\nsearch_city = "h"\n\n[item.tv]\nsearch_phrases = "tv"\n'


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "amm_home", tmp_path)
    (tmp_path / "config.toml").write_text(BASE)
    return tmp_path


def test_the_account_is_named_after_the_file(home: Path) -> None:
    assert cli.account_name(None) == "default"
    assert cli.account_name(home / "elsewhere" / "tom.toml") == "tom"
    for name, layer in (("default", None), ("tom", home / "tom.toml")):
        engine = cli.open_engine(None, [], logging.getLogger("t"), layer=layer)
        assert engine.options.store_defaults["path"] == str(home / f"{name}.db")
        assert list(engine.source.snapshot().tenants) == [name]


def test_each_account_has_its_own_log(home: Path) -> None:
    cli.setup_logging(False, home, account="jen").info("hello")
    logging.shutdown()
    assert "hello" in (home / "jen.log").read_text()
    assert not (home / "aimm.log").exists()


def test_the_old_database_becomes_the_defaults(home: Path) -> None:
    (home / "aimm.db").write_text("old")
    (home / "aimm.db-wal").write_text("wal")
    cli.open_engine(None, [], logging.getLogger("t"))
    assert (home / "default.db").read_text() == "old"
    assert (home / "default.db-wal").read_text() == "wal"
    assert not (home / "aimm.db").exists()


def test_another_account_leaves_the_old_database(home: Path) -> None:
    (home / "aimm.db").write_text("old")
    cli.open_engine(None, [], logging.getLogger("t"), layer=home / "tom.toml")
    assert (home / "aimm.db").exists() and not (home / "default.db").exists()


def test_there_is_no_folder_of_users(home: Path) -> None:
    (home / "config.d").mkdir()
    (home / "config.d" / "alice.toml").write_text("[item.x]\nsearch_phrases='x'\n")
    engine = cli.open_engine(None, [], logging.getLogger("t"))
    assert list(engine.source.snapshot().tenants) == ["default"]
    assert isinstance(engine.source, FileSource)


def test_plugins_keep_a_file_for_each_account(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from aimm_core import utils

    monkeypatch.setattr(utils, "amm_home", home)
    monkeypatch.setattr(utils, "_account", "default")
    (home / "facebook-session.json").write_text("kept")
    # the default account takes over the file aimm kept without a prefix
    assert utils.account_file("facebook-session.json") == home / "default-facebook-session.json"
    assert (home / "default-facebook-session.json").read_text() == "kept"
    cli.open_engine(None, [], logging.getLogger("t"), layer=home / "tom.toml")
    assert utils.account_file("facebook-session.json") == home / "tom-facebook-session.json"
