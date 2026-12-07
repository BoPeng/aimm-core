"""search_city as a table of values by marketplace type, in sections and regions."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, List, Type

import pytest

from aimm_core.config import Config
from aimm_core.marketplaces import supported_marketplaces
from aimm_core.marketplaces.base import ItemConfig, MarketplaceConfig
from tests.conftest import DemoMarketplace, DemoMarketplaceConfig

USER = '[user]\ndemo_chat = "1"\n'
DEMO = "[marketplace.demo]\n"


def _config(tmp_path: Path, text: str) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(text + USER), encoding="utf-8")
    return Config([path])


@pytest.fixture
def regions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let demo marketplaces search [region.*] sections (they cannot by default)."""
    monkeypatch.setattr(DemoMarketplace, "supports_regions", True)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('{ demo = "houston", other = "77096" }', ["houston"]),
        ('["dallas", { demo = "houston", other = "77096" }]', ["dallas", "houston"]),
        ('"houston"', ["houston"]),
    ],
)
def test_a_section_takes_the_value_of_its_type(
    tmp_path: Path, value: str, expected: List[str]
) -> None:
    config = _config(
        tmp_path,
        DEMO + f"search_city = {value}\n" + '[item.bike]\nsearch_phrases = "bike"\n',
    )
    market = config.marketplace["demo"]
    assert market.search_city == expected
    assert market.city_name == [
        c.capitalize() for c in expected
    ]  # named by its own value


def test_a_table_without_the_sections_type_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="has no value for demo marketplaces"):
        _config(
            tmp_path,
            DEMO
            + 'search_city = { other = "77096" }\n[item.bike]\nsearch_phrases = "b"\n',
        )


def test_a_tables_value_is_checked_in_the_marketplaces_format(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def check(self: Any, city: str) -> None:
        if city != city.lower():
            raise ValueError(f"search_city {city!r} has incorrect format")

    monkeypatch.setattr(DemoMarketplaceConfig, "check_search_city", check)
    with pytest.raises(ValueError, match="'Houston' has incorrect format"):
        _config(
            tmp_path,
            DEMO
            + 'search_city = { demo = "Houston" }\n[item.bike]\nsearch_phrases = "b"\n',
        )


REGION = """
[region.texas]
search_city = [{ demo = "houston", other = "77002" }, { demo = "dallas", other = "75201" }]
radius = 50
"""


def test_a_region_lists_its_cities_by_type(tmp_path: Path, regions: None) -> None:
    config = _config(
        tmp_path,
        REGION
        + DEMO
        + 'search_region = "texas"\n[item.bike]\nsearch_phrases = "bike"\n',
    )
    market = config.marketplace["demo"]
    assert market.search_city == ["houston", "dallas"]
    assert market.city_name == ["Houston", "Dallas"]
    assert market.radius == [50, 50]
    assert config.region["texas"].search_city[0] == {
        "demo": "houston",
        "other": "77002",
    }


def test_a_region_without_the_sections_type_is_an_error(
    tmp_path: Path, regions: None
) -> None:
    with pytest.raises(ValueError, match=r"Region .*texas.* has no demo value"):
        _config(
            tmp_path,
            '[region.texas]\nsearch_city = [{ other = "77002" }]\n'
            + DEMO
            + 'search_region = "texas"\n[item.bike]\nsearch_phrases = "bike"\n',
        )


def test_a_regions_value_is_checked_in_the_marketplaces_format(
    tmp_path: Path, regions: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def check(self: Any, city: str) -> None:
        if not city.isdigit():
            raise ValueError(f"{city} is not a ZIP code")

    monkeypatch.setattr(DemoMarketplaceConfig, "check_search_city", check)
    with pytest.raises(
        ValueError, match=r"Region .*texas.*, used by .*demo.*: houston is not a ZIP"
    ):
        _config(
            tmp_path,
            REGION
            + DEMO
            + 'search_region = "texas"\n[item.bike]\nsearch_phrases = "bike"\n',
        )


def test_a_region_without_currency_still_has_its_cities(
    tmp_path: Path, regions: None
) -> None:
    """A region without currency has none for each place, not no place at all."""
    config = _config(
        tmp_path,
        '[region.mine]\nsearch_city = ["houston", "dallas"]\n'
        + DEMO
        + 'search_region = "mine"\n[item.bike]\nsearch_phrases = "bike"\n',
    )
    assert config.marketplace["demo"].search_city == ["houston", "dallas"]


def test_a_place_of_two_regions_is_searched_once(tmp_path: Path, regions: None) -> None:
    config = _config(
        tmp_path,
        REGION
        + '[region.gulf]\nsearch_city = ["houston", "galveston"]\n'
        + DEMO
        + 'search_region = ["texas", "gulf"]\n[item.bike]\nsearch_phrases = "bike"\n',
    )
    assert config.marketplace["demo"].search_city == ["houston", "dallas", "galveston"]


# ------------------------------------------------------------------ items of several types


@dataclass
class OtherMarketplaceConfig(MarketplaceConfig):
    location_type: ClassVar[str] = "other"


@dataclass
class OtherItemConfig(ItemConfig):
    location_type: ClassVar[str] = "other"


class OtherMarketplace(DemoMarketplace):
    market_type = "other"
    supports_regions = True
    config_class = OtherMarketplaceConfig  # type: ignore[assignment]
    item_config_class = OtherItemConfig  # type: ignore[assignment]

    @classmethod
    def get_config(cls: Type["OtherMarketplace"], **kwargs: Any) -> Any:
        return OtherMarketplaceConfig(**kwargs)

    @classmethod
    def get_item_config(cls: Type["OtherMarketplace"], **kwargs: Any) -> Any:
        return OtherItemConfig(**kwargs)


@pytest.fixture
def other_type(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(supported_marketplaces, "other", OtherMarketplace)  # type: ignore[arg-type]


def test_an_item_of_two_types_sets_a_place_for_each(
    tmp_path: Path, other_type: None
) -> None:
    config = _config(
        tmp_path,
        DEMO
        + '[marketplace.second]\nmarket_type = "other"\n'
        + '[item.bike]\nsearch_phrases = "bike"\nradius = 30\n'
        + 'search_city = { demo = "houston", other = "77096" }\n',
    )
    targets = config.item_targets["bike"]
    assert targets["demo"].search_city == ["houston"]
    assert targets["second"].search_city == ["77096"]
    assert targets["demo"].radius == targets["second"].radius == [30]


def test_an_item_of_two_sections_of_one_type_still_cannot(tmp_path: Path) -> None:
    with pytest.raises(
        ValueError, match="sets search_city but is searched in marketplaces"
    ):
        _config(
            tmp_path,
            DEMO
            + 'search_city = "houston"\n[marketplace.dallas]\nsearch_city = "dallas"\n'
            + '[item.bike]\nsearch_phrases = "bike"\nsearch_city = { demo = "austin" }\n',
        )


def test_a_region_gives_each_type_its_value(
    tmp_path: Path, regions: None, other_type: None
) -> None:
    config = _config(
        tmp_path,
        REGION
        + DEMO
        + 'search_region = "texas"\n'
        + '[marketplace.second]\nmarket_type = "other"\nsearch_region = "texas"\n'
        + '[item.bike]\nsearch_phrases = "bike"\n',
    )
    assert config.marketplace["demo"].search_city == ["houston", "dallas"]
    assert config.marketplace["second"].search_city == ["77002", "75201"]
    # each place keeps the region's name for it, taken from the first value of its table
    assert config.marketplace["second"].city_name == ["Houston", "Dallas"]


def test_an_item_with_a_region_takes_the_value_of_each_marketplace(
    tmp_path: Path, regions: None, other_type: None
) -> None:
    config = _config(
        tmp_path,
        REGION
        + DEMO
        + '[marketplace.second]\nmarket_type = "other"\n'
        + '[item.bike]\nsearch_phrases = "bike"\nsearch_region = "texas"\n',
    )
    targets = config.item_targets["bike"]
    assert targets["demo"].search_city == ["houston", "dallas"]
    assert targets["second"].search_city == ["77002", "75201"]
