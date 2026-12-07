"""[region.*] sections, and the sections that search them (search_region)."""

from __future__ import annotations

from typing import Any, Dict

import pytest

from aimm_core.config import Config
from aimm_core.region import DEFAULT_RADIUS, RegionConfig
from tests.conftest import DemoMarketplace


@pytest.fixture
def regions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Demo marketplaces can use regions."""
    monkeypatch.setattr(DemoMarketplace, "supports_regions", True)


def _config(**sections: Any) -> Dict[str, Any]:
    data: Dict[str, Any] = {
        "marketplace": {"demo": {}},
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {},
        "region": {
            "texas": {
                "search_city": ["houston", {"demo": "dal", "other": "dallas-tx"}],
                "radius": [100, 200],
                "currency": "USD",
            },
            "gulf": {"search_city": ["houston", "galveston"]},
        },
    }
    for kind, value in sections.items():
        data[kind] = {**data.get(kind, {}), **value}
    return data


def test_a_region_lists_places_with_a_radius_name_and_currency() -> None:
    region = RegionConfig(
        name="r", search_city=["houston", {"demo": 77002}], currency="USD"  # type: ignore[arg-type]
    )
    assert region.search_city == ["houston", {"demo": "77002"}]
    assert region.radius == [DEFAULT_RADIUS, DEFAULT_RADIUS]
    assert region.city_name == ["Houston", "77002"]
    assert region.currency == ["USD", "USD"]
    assert RegionConfig(name="r", search_city="austin", radius=20).radius == [20]  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("values", "error"),
    [
        ({"search_city": [1.5]}, "search_city must be a list of strings or of tables"),
        (
            {"search_city": [{"demo": 1.5}]},
            "search_city must be a list of strings or of tables",
        ),
        (
            {"search_city": ["a", "b"], "radius": [1]},
            "radius .* must be an integer or a list",
        ),
        (
            {"search_city": ["a"], "radius": ["far"]},
            "radius must be an integer or a list",
        ),
        ({"search_city": ["a"], "city_name": ["A", "B"]}, "must be the same length"),
        (
            {"search_city": ["a"], "city_name": [1]},
            "city_name must be a list of strings",
        ),
        (
            {"search_city": ["a"], "currency": "Doubloons"},
            "currency Doubloons is not recognized",
        ),
        (
            {"search_city": ["a"], "currency": ["USD", "EUR"]},
            "currency .* must be the same",
        ),
    ],
)
def test_wrong_regions_are_errors(values: Dict[str, Any], error: str) -> None:
    with pytest.raises(ValueError, match=error):
        RegionConfig(name="r", **values)


def test_a_section_searches_the_places_of_its_regions(regions: None) -> None:
    cfg = Config.from_dict(
        _config(marketplace={"demo": {"search_region": ["texas", "gulf"]}})
    )
    market = cfg.marketplace["demo"]
    # its own type's value of a place given by type; a place of two regions once
    assert market.search_city == ["houston", "dal", "galveston"]
    assert market.city_name == ["Houston", "Dal", "Galveston"]
    assert market.radius == [100, 200, DEFAULT_RADIUS]
    assert market.currency == ["USD", "USD", None]


def test_an_items_region_replaces_its_own_cities(regions: None) -> None:
    item = {"search_phrases": "bike", "search_region": "gulf", "search_city": "austin"}
    cfg = Config.from_dict(_config(item={"bike": item}))
    assert cfg.item["bike"].search_city == ["houston", "galveston"]


def test_a_place_without_a_value_for_the_sections_type_is_an_error(
    regions: None,
) -> None:
    data = _config(marketplace={"demo": {"search_region": "far"}})
    data["region"]["far"] = {"search_city": [{"other": "x"}]}
    with pytest.raises(ValueError, match="has no demo value for"):
        Config.from_dict(data)


def test_a_disabled_region_adds_no_place(regions: None) -> None:
    data = _config(marketplace={"demo": {"search_region": ["gulf", "texas"]}})
    data["region"]["texas"]["enabled"] = False
    assert Config.from_dict(data).marketplace["demo"].search_city == [
        "houston",
        "galveston",
    ]


def test_an_unknown_region_is_an_error(regions: None) -> None:
    with pytest.raises(ValueError, match=r"Region .*nowhere.* does not exist"):
        Config.from_dict(_config(marketplace={"demo": {"search_region": "nowhere"}}))


@pytest.mark.parametrize("kind", ["marketplace", "item"])
def test_a_marketplace_without_regions_rejects_search_region(kind: str) -> None:
    sections = (
        {"marketplace": {"demo": {"search_region": "gulf"}}}
        if kind == "marketplace"
        else {"item": {"bike": {"search_phrases": "bike", "search_region": "gulf"}}}
    )
    with pytest.raises(
        ValueError, match=r"search_region, but .*cannot use \[region\.\*\]"
    ):
        Config.from_dict(_config(**sections))


def test_an_item_needs_a_place_to_search() -> None:
    with pytest.raises(
        ValueError, match="No search_city or search_region is specified for bike"
    ):
        Config.from_dict(_config())
    data = _config(marketplace={"demo": {"search_city": "houston"}})
    assert Config.from_dict(data).item["bike"].search_city is None
    data["item"]["bike"]["enabled"] = False
    del data["marketplace"]["demo"]["search_city"]
    Config.from_dict(data)  # a disabled item needs none
