"""``config.d``: a file for each user, over config.toml."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Dict, List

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
demo_chat = "owner"
"""


def user(item: str, chat: str) -> str:
    return f'[item.{item}]\nsearch_phrases = "{item}"\n\n[user]\ndemo_chat = "{chat}"\n'


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "amm_home", tmp_path)
    (tmp_path / "config.toml").write_text(BASE)
    (tmp_path / "config.d").mkdir()
    return tmp_path


def opened(home: Path) -> Engine:
    engine = Engine(
        cli.open_engine(None, [], logging.getLogger("t")).source,
        EngineOptions(),
        store=MemoryStore(),
    )
    engine.open()
    return engine


def items(engine: Engine) -> Dict[str, List[str]]:
    return {name: sorted(t.config.item_targets) for name, t in engine.tenants.items()}


def test_each_file_is_a_user(home: Path) -> None:
    (home / "config.d" / "jennifer.toml").write_text(user("bike", "jennifer"))
    (home / "config.d" / "bob.toml").write_text(user("guitar", "bob"))
    (home / "config.d" / "notes.txt").write_text("not a config")
    (home / "config.d" / ".hidden.toml").write_text("[nonsense")
    engine = opened(home)
    try:
        assert engine.errors == {}
        assert items(engine) == {"bob": ["guitar"], "jennifer": ["bike"]}
    finally:
        engine.close()


def test_an_invalid_file_is_left_out_and_the_others_run(home: Path) -> None:
    (home / "config.d" / "jennifer.toml").write_text(user("bike", "jennifer"))
    (home / "config.d" / "broken.toml").write_text("[item.x\n")
    (home / "config.d" / "wrong.toml").write_text('[item.x]\ncolour = "red"\n')
    engine = opened(home)
    try:
        assert list(engine.tenants) == ["jennifer"]
        assert set(engine.errors) == {"broken", "wrong"}
    finally:
        engine.close()


def test_a_users_file_may_hold_secrets_and_variables(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HER_TOKEN", "hers")
    (home / "config.d" / "jennifer.toml").write_text(
        user("bike", "j") + '\n[notification.mine]\ntype = "demo"\ndemo_token = "${HER_TOKEN}"\n'
    )
    engine = opened(home)
    try:
        assert engine.errors == {}
        channels = engine.tenants["jennifer"].config.user.channels()
        assert "hers" in {c.config.demo_token for c in channels}  # type: ignore[attr-defined]
    finally:
        engine.close()


def test_items_of_config_toml_stay_its_own(home: Path) -> None:
    (home / "config.toml").write_text(BASE + '\n[item.tv]\nsearch_phrases = "tv"\n')
    (home / "config.d" / "jennifer.toml").write_text(user("bike", "jennifer"))
    engine = opened(home)
    try:
        assert items(engine) == {"default": ["tv"], "jennifer": ["bike"]}
    finally:
        engine.close()


def test_files_are_noticed_as_they_come_and_go(home: Path) -> None:
    engine = opened(home)
    try:
        assert engine.tenants == {}
        added = home / "config.d" / "jennifer.toml"
        added.write_text(user("bike", "jennifer"))
        engine.sync()
        assert list(engine.tenants) == ["jennifer"]
        added.unlink()
        engine.sync()
        assert engine.tenants == {}
    finally:
        engine.close()


def test_config_leaves_the_folder_out(home: Path) -> None:
    (home / "config.d" / "jennifer.toml").write_text(user("bike", "jennifer"))
    (home / "mine.toml").write_text(user("tv", "me"))
    source = cli.open_engine(None, [], logging.getLogger("t"), layer=home / "mine.toml").source
    assert list(source.snapshot().tenants) == ["default"]


def test_the_command_takes_no_files(home: Path) -> None:
    for command in (["run", "alice.toml"], ["check", "5", "--tenant", "a.toml"]):
        with pytest.raises(SystemExit):
            cli.parser().parse_args(command)


def test_a_folder_source_without_a_folder_is_one_user(tmp_path: Path) -> None:
    (tmp_path / "config.toml").write_text(BASE + '\n[item.tv]\nsearch_phrases = "tv"\n')
    source = FileSource(tmp_path / "config.toml", directory=tmp_path / "config.d")
    assert list(source.snapshot().tenants) == ["default"]
