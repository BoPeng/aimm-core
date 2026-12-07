"""Loading the config: files and data, the plugins' built-in sections, and their own tables."""

from __future__ import annotations

import copy
import sys
from dataclasses import asdict, dataclass, is_dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Type

import pytest

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from aimm_core.ai import supported_ai_backends
from aimm_core.channels import supported_channels
from aimm_core.config import (
    Config,
    load_config_dicts,
    load_system_config,
    section_owners,
    system_config_files,
)
from aimm_core.marketplaces import supported_marketplaces
from aimm_core.notification import CHANNEL, PushNotificationConfig, notification_field
from tests.conftest import DemoAI, DemoMarketplace

CONFIG = """
[marketplace.demo]
search_city = "houston"

[item.bike]
search_phrases = "bike"

[ai.demo]
model = "fast"

[notification.phone]
demo_token = "t"

[user]
demo_chat = "1"

[region.home]
search_city = ["houston", "dallas"]

[monitor]
evaluation_history_days = 30
"""


def _plain(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, dict):  # e.g. item_targets: {item: {marketplace: config}}
        return {name: _plain(v) for name, v in value.items()}
    if value is None:  # no [storage.*] section
        return None
    return vars(value)


def _snapshot(cfg: Config) -> Dict[str, Any]:
    return {key: _plain(value) for key, value in vars(cfg).items()}


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(CONFIG, encoding="utf-8")
    return path


def test_every_kind_of_section_is_loaded(config_file: Path) -> None:
    cfg = Config([config_file])
    assert cfg.marketplace["demo"].search_city == ["houston"]
    assert cfg.item["bike"].search_phrases == ["bike"]
    assert cfg.item_targets["bike"]["demo"] is cfg.item["bike"]
    assert cfg.ai["demo"].model == "fast"
    assert cfg.notification["phone"].demo_token == "t"  # type: ignore[attr-defined]
    assert cfg.region["home"].search_city == ["houston", "dallas"]
    assert cfg.monitor.evaluation_history_days == 30
    assert cfg.owned == {}
    assert [c.name for c in cfg.user.channels()] == ["phone"]


def test_from_dicts_matches_file_loading(config_file: Path) -> None:
    system, user = load_config_dicts([config_file])
    assert _snapshot(Config.from_dicts(system, user)) == _snapshot(
        Config([config_file])
    )


def test_a_config_is_built_from_data(config_file: Path) -> None:
    data = tomllib.loads(CONFIG)
    before = copy.deepcopy(data)
    assert _snapshot(Config.from_dict(data)) == _snapshot(Config([config_file]))
    assert data == before


def test_from_dicts_does_not_mutate_inputs(config_file: Path) -> None:
    system, user = load_config_dicts([config_file])
    system_before, user_before = copy.deepcopy(system), copy.deepcopy(user)
    Config.from_dicts(system, user)
    assert system == system_before
    assert user == user_before


def test_load_config_dicts_merges_user_files(tmp_path: Path) -> None:
    first = tmp_path / "a.toml"
    first.write_text(
        '[marketplace.demo]\nsearch_city = "houston"\n[user]\ndemo_chat = "x"\n'
    )
    second = tmp_path / "b.toml"
    second.write_text('[item.bike]\nsearch_phrases = "bike"\n')
    system, user = load_config_dicts([first, second])
    assert system == {}
    assert set(user) == {"marketplace", "user", "item"}
    assert "bike" in Config.from_dicts(system, user).item


def test_parse_error_message_kept(tmp_path: Path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("[item\n")
    with pytest.raises(ValueError, match="Error parsing config file"):
        load_config_dicts([bad])


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("", "does not contain a marketplace section"),
        (
            "[surprise]\nx = 1\n",
            "invalid section surprise: no installed plugin owns it",
        ),
        ("ai = 1\n", "ai section must be a dictionary"),
        ("[ai]\nfast = 1\n", "ai.fast must be a section of options"),
        ("[monitor]\nspeed = 1\n", "The monitor section has no option speed"),
        ("[region.r]\nsearch_city = 'a'\nwidth = 1\n", "Region r has no option width"),
        (
            "[marketplace.other]\nmarket_type = 'mars'\n",
            "market_type 'mars' is not installed",
        ),
        (
            "[marketplace.demo]\ncolor = 'red'\n",
            "sets color, which demo marketplaces do not",
        ),
        ("[ai.mine]\nprovider = 'mars'\n", "provider 'mars' is not installed"),
        (
            "[item.car]\nsearch_phrases = 'car'\nnotify = 'bob'\n",
            "sets notify, which demo",
        ),
        ("[item.car]\nsearch_phrases = 'car'\nai = 'big'\n", "AI big specified in car"),
        ("[user]\ncolor = 'red'\n", "[user] has no option color"),
    ],
)
def test_wrong_configs_are_errors(text: str, error: str) -> None:
    # the working config with these sections added, or nothing at all
    data: Dict[str, Any] = tomllib.loads(CONFIG) if text else {}
    for kind, value in tomllib.loads(text).items():
        if isinstance(value, dict) and isinstance(data.get(kind), dict):
            data[kind] = {**data[kind], **value}
        else:
            data[kind] = value
    with pytest.raises(ValueError) as e:
        Config.from_dict(data)
    assert error in str(e.value).replace("[cyan]", "").replace("[/cyan]", "")


def test_a_partial_config_needs_no_marketplace_user_or_item() -> None:
    cfg = Config.from_dict({"ai": {"demo": {}}}, partial=True)
    assert list(cfg.ai) == ["demo"] and cfg.marketplace == {} and cfg.item == {}


# --- what plugins add: built-in sections and tables of their own ------------------------------


class RegionsMarketplace(DemoMarketplace):
    """A marketplace that ships regions, and owns [shared] and [labels.*] tables."""

    market_type = "regional"
    supports_regions = True
    owned_sections: ClassVar[tuple] = ("shared", "labels")
    path: ClassVar[Path | None] = None
    checked: ClassVar[List[Any]] = []

    @classmethod
    def system_config_path(cls: Type["RegionsMarketplace"]) -> Path | None:
        return cls.path

    @classmethod
    def check_owned(cls: Type["RegionsMarketplace"], name: str, value: Any) -> None:
        cls.checked.append((name, value))
        if name == "shared" and not isinstance(value.get("color", ""), str):
            raise ValueError("shared color must be a string")


@dataclass
class SharedTokenChannel(PushNotificationConfig):
    """A channel whose token may come from the [shared] table."""

    notify_method = "shared"
    owned_sections: ClassVar[tuple] = ("shared",)
    required_fields: ClassVar[List[str]] = ["shared_token"]

    shared_token: str | None = notification_field(CHANNEL)

    @classmethod
    def section_defaults(
        cls: Type["SharedTokenChannel"], name: str, owned: Mapping[str, Any]
    ) -> Dict[str, Any]:
        token = owned.get("shared", {}).get("token")
        return {} if token is None else {"shared_token": token}


class SharedAI(DemoAI):
    owned_sections: ClassVar[tuple] = ("shared",)

    @classmethod
    def section_defaults(
        cls: Type["SharedAI"], name: str, owned: Mapping[str, Any]
    ) -> Dict[str, Any]:
        return {"model": owned.get("shared", {}).get("model", "tiny")}


@pytest.fixture
def plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    builtin = tmp_path / "builtin.toml"
    builtin.write_text(
        '[region.texas]\nsearch_city = ["houston", { regional = "dal" }]\nradius = 100\n'
        '[region.home]\nsearch_city = ["austin"]\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(RegionsMarketplace, "path", builtin)
    monkeypatch.setattr(RegionsMarketplace, "checked", [])
    monkeypatch.setitem(supported_marketplaces, "regional", RegionsMarketplace)  # type: ignore[arg-type]
    monkeypatch.setitem(supported_channels, "shared", SharedTokenChannel)  # type: ignore[arg-type]
    monkeypatch.setitem(supported_ai_backends, "shared", SharedAI)  # type: ignore[arg-type]


def test_built_in_sections_come_from_the_plugins(
    plugins: None, config_file: Path
) -> None:
    assert len(system_config_files()) == 1
    system = load_system_config()
    assert set(system["region"]) == {"texas", "home"}
    cfg = Config([config_file])
    assert cfg.region["texas"].radius == [100, 100]
    # the user's sections win over the built-in ones
    assert cfg.region["home"].search_city == ["houston", "dallas"]


def test_without_plugins_there_are_no_built_in_sections(config_file: Path) -> None:
    assert system_config_files() == []
    assert load_config_dicts([])[0] == {}


def test_tables_a_plugin_owns_are_kept_as_they_are(plugins: None) -> None:
    data = tomllib.loads(CONFIG)
    data["shared"] = {"token": "from-shared", "color": "red"}
    data["labels"] = {"es": {"Sold": "Vendido"}}
    cfg = Config.from_dict(data)
    assert cfg.owned == {
        "shared": {"token": "from-shared", "color": "red"},
        "labels": data["labels"],
    }
    # each table is checked once by each distinct check
    assert RegionsMarketplace.checked == [
        ("shared", data["shared"]),
        ("labels", data["labels"]),
    ]
    data["shared"]["color"] = 1
    with pytest.raises(ValueError, match="shared color must be a string"):
        Config.from_dict(data)


def test_a_plugin_gives_its_sections_values_from_its_tables(plugins: None) -> None:
    data = tomllib.loads(CONFIG)
    data["shared"] = {"token": "from-shared", "model": "big"}
    data["notification"].update(
        {
            "bot": {"type": "shared"},
            "own": {"type": "shared", "shared_token": "own"},
        }
    )
    data["ai"].update(
        {"mine": {"provider": "shared"}, "set": {"provider": "shared", "model": "m"}}
    )
    cfg = Config.from_dict(data)
    tokens = {n: getattr(s, "shared_token", None) for n, s in cfg.notification.items()}
    assert tokens == {"phone": None, "bot": "from-shared", "own": "own"}
    assert (cfg.ai["mine"].model, cfg.ai["set"].model, cfg.ai["demo"].model) == (
        "big",
        "m",
        "fast",
    )
    # what a plugin gives counts as set by the section: it is not replaced by the user's values
    assert cfg.notification["bot"].__dict__["set_keys"] == {"shared_token"}


def test_a_plugin_cannot_own_aimm_sections(monkeypatch: pytest.MonkeyPatch) -> None:
    class Greedy(DemoMarketplace):
        owned_sections: ClassVar[tuple] = ("item",)

    monkeypatch.setitem(supported_marketplaces, "greedy", Greedy)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"claims the \[item\] sections"):
        section_owners()


def test_several_classes_of_a_plugin_own_a_table(plugins: None) -> None:
    owners = section_owners()
    assert owners["shared"] == [RegionsMarketplace, SharedAI, SharedTokenChannel]
    assert owners["labels"] == [RegionsMarketplace]
