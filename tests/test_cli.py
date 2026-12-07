"""The command line: aimm run, aimm check, aimm --version."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Tuple

import pytest

from aimm_core import __version__, cli
from aimm_core.engine import Engine
from aimm_core.listing import Listing
from aimm_core.testing import DemoChannel, DemoMarketplace, demo_listing

CONFIG = """
[marketplace.demo]
search_city = "houston"

[ai.demo]

[notification.phone]
type = "demo"
demo_token = "t"

[user]
demo_chat = "me"

[item.bike]
search_phrases = "bike"
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make tmp_path aimm's home, so that its config.toml is the base config."""
    monkeypatch.setattr(cli, "amm_home", tmp_path)


@pytest.fixture(autouse=True)
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands log to the "aimm" logger, without setting up the process's logging."""
    monkeypatch.setattr(cli, "setup_logging", lambda verbose, log_dir: logging.getLogger("aimm"))


@pytest.fixture
def config(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


@pytest.fixture
def pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every demo listing page shows a carbon bike."""

    def details(
        self: DemoMarketplace, post_url: str, *args: Any, **kwargs: Any
    ) -> Tuple[Listing, bool]:
        listing_id = self.listing_id(post_url)
        return demo_listing(listing_id, "Carbon bike", description="A carbon bike."), False

    monkeypatch.setattr(DemoMarketplace, "get_listing_details", details)


def test_version_lists_aimm_and_its_plugins(capsys: pytest.CaptureFixture) -> None:
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"aimm-core {__version__}"
    assert cli.versions()[0] == ("aimm-core", __version__)


def test_without_a_command_the_help_is_shown(capsys: pytest.CaptureFixture) -> None:
    assert cli.main([]) == 1
    assert "run" in capsys.readouterr().out


def test_the_base_config_of_a_path(tmp_path: Path) -> None:
    assert cli.base_config(tmp_path) == tmp_path.resolve() / "config.toml"
    assert cli.base_config(tmp_path / "x.toml") == (tmp_path / "x.toml").resolve()


@pytest.mark.usefixtures("home")
def test_run_without_items_or_tenants_says_so(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "config.toml").write_text("[ai.demo]\n", encoding="utf-8")
    assert cli.main(["run"]) == 1
    assert "Nothing to run" in caplog.text
    assert cli.main(["run", str(tmp_path / "alice.toml")]) == 1
    assert "No such file" in caplog.text


@pytest.mark.usefixtures("home")
def test_run_runs_a_tenant_of_each_file_over_the_base(
    tmp_path: Path, pages: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = CONFIG.split("[user]")[0]
    (tmp_path / "config.toml").write_text(base, encoding="utf-8")
    for name in ("alice", "bob"):
        (tmp_path / f"{name}.toml").write_text(
            f'[user]\ndemo_chat = "{name}"\n[item.bike]\nsearch_phrases = "bike"\n',
            encoding="utf-8",
        )
    seen = []

    async def run_once(self: Engine) -> None:
        self.open()
        seen.append(sorted(self.tenants))
        for marketplace in self.instances(DemoMarketplace):
            marketplace.results = {"bike": [demo_listing("1")]}
        await self.start()
        await self.drain()
        await self.stop()

    monkeypatch.setattr(Engine, "run", run_once)
    files = [str(tmp_path / "alice.toml"), str(tmp_path / "bob.toml")]
    assert cli.main(["run", *files]) == 0
    assert seen == [["alice", "bob"]]
    assert sorted(DemoChannel.sent_to) == [
        ("alice", "Found 1 new bike from demo"),
        ("bob", "Found 1 new bike from demo"),
    ]


@pytest.mark.usefixtures("home")
def test_run_runs_the_engine_of_the_config(
    config: Path, pages: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run_once(self: Engine) -> None:
        self.open()
        for marketplace in self.instances(DemoMarketplace):
            marketplace.results = {"bike": [demo_listing("1")]}
        await self.start()
        await self.drain()
        await self.stop()

    monkeypatch.setattr(Engine, "run", run_once)
    assert cli.main(["run"]) == 0
    assert DemoChannel.sent_to == [("me", "Found 1 new bike from demo")]
    # the database is next to the config
    assert (config.parent / "aimm.db").exists()


@pytest.mark.usefixtures("home")
def test_check_says_what_a_search_would_decide(
    config: Path, pages: None, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    assert cli.main(["check", "https://demo.example/item/5"]) == 0
    assert "Carbon bike" in caplog.text
    assert "A search would decide: [cyan]notified[/cyan]" in caplog.text
    assert "The user: not notified" in caplog.text
    assert DemoChannel.sent == []
    # asked to, it sends
    assert cli.main(["check", "5", "--notify", "--for", "bike"]) == 0
    assert DemoChannel.sent_to == [("me", "Found 1 new bike from demo")]


@pytest.mark.usefixtures("home")
def test_check_needs_a_listing_of_the_items_marketplaces(
    config: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert cli.main(["check", "https://elsewhere.example/1"]) == 1
    assert "is not a listing" in caplog.text
    config.write_text(CONFIG + '[item.tv]\nsearch_phrases = "tv"\n', encoding="utf-8")
    assert cli.main(["check", "5"]) == 1
    assert "Choose an item with --for: bike, tv" in caplog.text


def test_the_default_base_config_is_not_made_by_reading_its_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "amm_home", tmp_path / "home")
    assert cli.base_config(None) == tmp_path / "home" / "config.toml"
    assert not (tmp_path / "home").exists()


def test_a_plugin_adds_its_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def add_command(commands: Any) -> None:
        hello = commands.add_parser("hello", help="say hello")
        cli.config_options(hello)
        hello.set_defaults(func=lambda args: print(f"hello {args.layer}") or 0)

    class Entry:
        name = "hello"

        def load(self) -> Any:
            return add_command

    real = cli.entry_points
    monkeypatch.setattr(
        cli,
        "entry_points",
        lambda group: [Entry()] if group == cli.COMMANDS_GROUP else real(group=group),
    )
    assert cli.main(["hello", "-r", "x.toml"]) == 0
    assert capsys.readouterr().out == "hello x.toml\n"


async def test_run_engine_runs_others_beside_the_engine_and_cancels_them(
    config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    stopped = []

    async def run_once(self: Engine) -> None:
        await asyncio.sleep(0.05)

    async def server() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    monkeypatch.setattr(Engine, "run", run_once)
    engine = cli.open_engine(config, [], logging.getLogger("aimm"))
    await cli.run_engine(engine, server())
    assert stopped == [True]
