"""Field facts declared as dataclass metadata on the marketplace config classes."""

import pytest

from aimm_core.marketplaces.base import (
    Fallback,
    ItemConfig,
    MarketplaceConfig,
    location_keys,
    option_fallbacks,
    option_names,
    resolve_option,
    site_fallbacks,
)
from tests.conftest import DemoItemConfig, DemoMarketplaceConfig

# the rule of every option shared by all marketplaces
EXPECTED_FALLBACK = {
    "ai": Fallback.NOT_NONE,
    "notify": Fallback.NOT_NONE,
    "exclude_sellers": Fallback.NOT_NONE,
    "seller_locations": Fallback.NOT_NONE,
    "seller_min_rating": Fallback.NOT_NONE,
    "prompt": Fallback.NOT_NONE,
    "extra_prompt": Fallback.NOT_NONE,
    "rating_prompt": Fallback.NOT_NONE,
    "search_city": Fallback.TRUTHY,
    "city_name": Fallback.TRUTHY,
    "radius": Fallback.TRUTHY,
    "currency": Fallback.TRUTHY,
    "search_interval": Fallback.TRUTHY,
    "max_search_interval": Fallback.TRUTHY,
    "start_at": Fallback.TRUTHY,
    "max_price": Fallback.TRUTHY,
    "min_price": Fallback.TRUTHY,
    "rating": Fallback.TRUTHY,
}


@pytest.mark.parametrize("cls", [ItemConfig, MarketplaceConfig])
def test_option_fallbacks_of_the_shared_options(cls: type) -> None:
    assert option_fallbacks(cls) == EXPECTED_FALLBACK


@pytest.mark.parametrize("cls", [DemoItemConfig, DemoMarketplaceConfig])
def test_a_marketplace_adds_its_own_options(cls: type) -> None:
    assert option_fallbacks(cls) == {**EXPECTED_FALLBACK, "category": Fallback.TRUTHY}


def test_site_fallbacks() -> None:
    assert site_fallbacks(DemoItemConfig) == {
        ("ai_prompt", "min_price"): Fallback.ITEM_ONLY,
        ("ai_prompt", "max_price"): Fallback.ITEM_ONLY,
    }


def test_location_keys() -> None:
    assert set(location_keys(DemoItemConfig)) == {
        "search_region",
        "search_city",
        "city_name",
        "radius",
        "currency",
    }


def test_option_names() -> None:
    names = option_names(DemoMarketplaceConfig)
    assert {"category", "market_type", "search_city", "enabled"} <= names
    assert not {"name", "monitor_config"} & names
    assert {"search_phrases", "keywords", "marketplace"} <= option_names(DemoItemConfig)


def test_resolve_option_reads_rules_from_the_item_class() -> None:
    market = DemoMarketplaceConfig(
        name="demo", search_city=["houston"], start_at=["10:00"], seller_locations=["x"]
    )
    empty = DemoItemConfig(name="bike", search_phrases=["bike"], start_at=[], seller_locations=[])
    assert resolve_option("start_at", empty, market) == ["10:00"]  # truthy rule
    assert resolve_option("seller_locations", empty, market) == []  # not-None rule
    priced = DemoMarketplaceConfig(name="demo", search_city=["houston"], min_price="100")
    unpriced = DemoItemConfig(name="bike", search_phrases=["bike"])
    assert resolve_option("min_price", unpriced, priced) == "100"
    assert resolve_option("min_price", unpriced, priced, site="ai_prompt") is None
