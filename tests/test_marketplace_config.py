"""The options of marketplace and item sections, as the base config classes check them."""

from __future__ import annotations

from typing import Any

import pytest

from aimm_core.marketplaces.base import (
    MarketplaceConfig,
    is_location,
    location_value,
)
from tests.conftest import DemoItemConfig, DemoMarketplaceConfig


def _item(**kwargs: Any) -> DemoItemConfig:
    return DemoItemConfig(name="bike", search_phrases=["bike"], **kwargs)


def test_values_of_a_table_by_marketplace_type() -> None:
    assert location_value("houston", "demo") == "houston"
    assert location_value({"demo": "houston", "other": "77096"}, "other") == "77096"
    assert location_value({"Demo": "houston"}, "demo") == "houston"
    assert location_value({"other": "77096"}, "demo") is None
    assert is_location({"demo": "houston"}) and is_location("houston")
    assert not is_location({}) and not is_location({"demo": 3}) and not is_location(3)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"demo": "houston", "other": "77096"}, ["houston"]),
        (["dallas", {"demo": "houston", "other": "77096"}], ["dallas", "houston"]),
        ("houston", ["houston"]),
        (77002, ["77002"]),  # a ZIP code written as a number is its text
        ([], []),  # an item's falls back to its marketplace's
    ],
)
def test_a_section_takes_the_value_of_its_type(value: Any, expected: list) -> None:
    assert DemoMarketplaceConfig(name="demo", search_city=value).search_city == expected


def test_a_table_without_the_sections_type_is_an_error() -> None:
    with pytest.raises(ValueError, match="has no value for demo marketplaces"):
        DemoMarketplaceConfig(name="demo", search_city={"other": "77096"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="search_city must be a string, a table"):
        DemoMarketplaceConfig(name="demo", search_city=[" "])


def test_a_marketplace_checks_its_own_format(monkeypatch: pytest.MonkeyPatch) -> None:
    def check(self: Any, city: str) -> None:
        if not city.isdigit():
            raise ValueError(f"{city} is not a ZIP code")

    monkeypatch.setattr(DemoMarketplaceConfig, "check_search_city", check)
    zip_code: Any = "77002"
    assert DemoMarketplaceConfig(name="demo", search_city=zip_code).search_city == [
        "77002"
    ]
    with pytest.raises(ValueError, match="not a ZIP code"):
        DemoMarketplaceConfig(name="demo", search_city=["houston"])


def test_the_location_options_follow_search_city() -> None:
    config = DemoMarketplaceConfig(
        name="demo",
        search_city=["houston", "dallas"],
        radius=[10, 20],
        currency="USD",  # type: ignore[arg-type]
    )
    assert config.city_name == ["Houston", "Dallas"]
    assert config.currency == ["USD", "USD"]
    with pytest.raises(ValueError, match="radius must be None if search_city is None"):
        DemoMarketplaceConfig(name="demo", radius=10)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="same length as search_city"):
        DemoMarketplaceConfig(name="demo", search_city=["houston"], radius=[10, 20])
    with pytest.raises(ValueError, match="currency XYZ is not recognized"):
        DemoMarketplaceConfig(name="demo", search_city=["houston"], currency="XYZ")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "error"),
    [
        ({"max_price": "100 USD"}, None),
        ({"max_price": 100}, None),
        ({"max_price": "cheap"}, "max_price must be a number"),
        ({"min_price": "100 XYZ"}, "min_price currency XYZ is not recognized"),
        ({"rating": 6}, "rating must be one or a list of integers between 1 and 5"),
        ({"start_at": ["10:00", "*:30", "*:*:15"]}, None),
        ({"start_at": "25:00"}, "start_at 25:00 is not recognized"),
        ({"search_interval": "10m"}, None),
        ({"search_interval": 0}, "search_interval must be at least 1 second"),
        ({"seller_min_rating": 4}, None),
        ({"seller_min_rating": 6}, "seller_min_rating must be a number from 0 to 5"),
        ({"search_phrases": []}, "search_phrases list is empty"),
        ({"keywords": 1}, "keywords must be a list"),
        ({"category": 1}, "category must be a string"),
    ],
)
def test_options_are_checked(kwargs: dict, error: str | None) -> None:
    values = {"name": "bike", "search_phrases": ["bike"], **kwargs}
    if error is None:
        DemoItemConfig(**values)
    else:
        with pytest.raises(ValueError, match=error):
            DemoItemConfig(**values)


def test_options_are_normalized() -> None:
    item = _item(
        keywords="carbon",
        antikeywords="broken",
        search_interval="1h",  # type: ignore[arg-type]
        max_price=300,  # type: ignore[arg-type]
        seller_min_rating=4,
    )
    assert item.keywords == ["carbon"] and item.antikeywords == ["broken"]
    assert item.search_interval == 3600
    assert item.max_price == "300"
    assert item.seller_min_rating == 4.0 and isinstance(item.seller_min_rating, float)


def test_marketplace_sections() -> None:
    config = MarketplaceConfig(name="home", market_type="demo")
    assert config.market_type == "demo"
    with pytest.raises(ValueError, match="market must be a string"):
        MarketplaceConfig(name="home", market_type=1)  # type: ignore[arg-type]
