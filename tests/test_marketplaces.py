"""The marketplace plugins: found through entry points, and the type of each section."""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from aimm_core.marketplaces import (
    item_marketplaces,
    marketplace_class,
    marketplace_type,
    supported_marketplaces,
)
from aimm_core.marketplaces.base import MarketplaceConfig
from tests.conftest import DemoMarketplace


class OtherMarketplace(DemoMarketplace):
    market_type = "other"


def test_marketplaces_are_a_registry_of_plugins() -> None:
    """Loading, broken plugins and the convention are tested for every family in test_plugins."""
    assert supported_marketplaces.group == "aimm_core.marketplaces"
    assert supported_marketplaces.type_key == "market_type"
    assert supported_marketplaces["demo"] is DemoMarketplace


# ------------------------------------------------------------------ the type of a section


@pytest.mark.parametrize(
    "name, section, expected",
    [
        ("demo", {}, "demo"),
        ("mymarket", {}, "demo"),  # section names are free: the only marketplace
        ("mymarket", {"market_type": "demo"}, "demo"),
        ("mymarket", {"market_type": "Demo"}, "demo"),
        ("mymarket", {"market_type": ""}, "demo"),
    ],
)
def test_the_type_of_a_marketplace_section(
    name: str, section: Dict[str, Any], expected: str
) -> None:
    assert marketplace_type(name, section) == expected


def test_with_several_marketplaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(supported_marketplaces, "other", OtherMarketplace)  # type: ignore[arg-type]
    assert marketplace_type("other", {}) == "other"  # named after a marketplace
    assert (
        marketplace_type("other", {"market_type": "demo"}) == "demo"
    )  # market_type first
    assert supported_marketplaces.default() is None
    with pytest.raises(ValueError, match="must set market_type to one of demo, other"):
        marketplace_type("mymarket", {})
    # unless one declares itself the default
    monkeypatch.setattr(OtherMarketplace, "is_default", True)
    assert supported_marketplaces.default() == "other"
    assert marketplace_type("mymarket", {}) == "other"


def test_market_type_must_be_a_string() -> None:
    with pytest.raises(ValueError, match="market_type must be a string"):
        marketplace_type("mymarket", {"market_type": 1})


def test_without_marketplaces(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(supported_marketplaces, "demo")
    assert supported_marketplaces.default() is None
    with pytest.raises(ValueError, match="No marketplace is installed"):
        marketplace_type("mymarket", {})


def test_the_class_of_a_section() -> None:
    assert (
        marketplace_class(MarketplaceConfig(name="home", market_type="demo"))
        is DemoMarketplace
    )
    assert (
        marketplace_class(MarketplaceConfig(name="home")) is DemoMarketplace
    )  # the default
    with pytest.raises(ValueError, match="the ebay marketplace is not installed"):
        marketplace_class(MarketplaceConfig(name="home", market_type="ebay"))


# ------------------------------------------------------------------ the marketplaces of an item

MARKETS: Dict[str, Any] = {"houston": {}, "dallas": {}}


def test_an_item_without_marketplace_is_searched_in_every_marketplace() -> None:
    assert item_marketplaces("bike", {}, MARKETS) == ["houston", "dallas"]
    assert item_marketplaces("bike", {"marketplace": ""}, MARKETS) == [
        "houston",
        "dallas",
    ]


@pytest.mark.parametrize(
    ("marketplace", "expected"),
    [
        ("dallas", ["dallas"]),
        (["dallas", "houston"], ["dallas", "houston"]),
        (["dallas", "dallas"], ["dallas"]),
    ],
)
def test_an_item_names_its_marketplaces(marketplace: Any, expected: List[str]) -> None:
    assert item_marketplaces("bike", {"marketplace": marketplace}, MARKETS) == expected


@pytest.mark.parametrize(
    ("marketplace", "error"),
    [
        ("austin", "does not exist: .*austin"),
        ([], "a marketplace name or a list"),
        (3, "a marketplace name or a list"),
    ],
)
def test_an_item_names_existing_marketplaces(marketplace: Any, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        item_marketplaces("bike", {"marketplace": marketplace}, MARKETS)
