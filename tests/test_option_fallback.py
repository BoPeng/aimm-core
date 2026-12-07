"""Pin how item options fall back to marketplace options where the base class uses them."""

from typing import Any, Dict, List, Tuple

import pytest

from aimm_core.config import Config
from aimm_core.listing import Listing
from aimm_core.marketplaces.base import resolve_option
from tests.conftest import (
    DemoAI,
    DemoAIConfig,
    DemoItemConfig,
    DemoMarketplace,
    DemoMarketplaceConfig,
    demo_listing,
)


@pytest.fixture
def listing() -> Listing:
    return demo_listing("1", location="Houston, TX", seller="Some Guy")


def _market(**kwargs: Any) -> DemoMarketplaceConfig:
    kwargs.setdefault("search_city", ["houston"])
    return DemoMarketplaceConfig(name="demo", **kwargs)


def _item(**kwargs: Any) -> DemoItemConfig:
    return DemoItemConfig(name="bike", search_phrases=["bike"], **kwargs)


def _search_cities(item: DemoItemConfig, market: DemoMarketplaceConfig) -> List[str]:
    mp = DemoMarketplace()
    mp.configure(market)
    return [page.city for page in mp.search_pages(item)]


def test_search_city_empty_item_list_falls_back_to_marketplace() -> None:
    assert _search_cities(_item(search_city=[]), _market(search_city=["houston"])) == [
        "houston"
    ]


def test_search_city_item_overrides_marketplace() -> None:
    assert _search_cities(
        _item(search_city=["dallas"]), _market(search_city=["houston"])
    ) == ["dallas"]


def _check(
    item: DemoItemConfig, market: DemoMarketplaceConfig, listing: Listing
) -> bool:
    mp = DemoMarketplace()
    mp.configure(market)
    return mp.exclusion_reason(listing, item, description_available=False) is None


def test_seller_locations_empty_item_list_wins(listing: Listing) -> None:
    assert _check(
        _item(seller_locations=[]), _market(seller_locations=["dallas"]), listing
    )


def test_seller_locations_unset_item_uses_marketplace(listing: Listing) -> None:
    assert not _check(_item(), _market(seller_locations=["dallas"]), listing)


def test_exclude_sellers_empty_item_list_wins(listing: Listing) -> None:
    assert _check(
        _item(exclude_sellers=[]), _market(exclude_sellers=["some guy"]), listing
    )


def test_exclude_sellers_unset_item_uses_marketplace(listing: Listing) -> None:
    assert not _check(_item(), _market(exclude_sellers=["some guy"]), listing)


def test_seller_min_rating_item_zero_turns_it_off() -> None:
    rated = demo_listing(
        "1", seller_info={"seller": {"id": "9", "rating": 3.0, "rating_count": 10}}
    )
    assert not _check(_item(), _market(seller_min_rating=4), rated)
    assert _check(_item(seller_min_rating=0), _market(seller_min_rating=4), rated)


# ------------------------------------------------------------- sections read from a config


def _loaded(market: Dict[str, Any], item: Dict[str, Any]) -> Tuple[Any, Any]:
    """The item and marketplace sections of a config that has these options."""
    config = Config.from_dict(
        {
            "marketplace": {"demo": {"search_city": "houston", **market}},
            "item": {"bike": {"search_phrases": "bike", **item}},
            "user": {"demo_chat": "1"},
            "ai": {
                "demo": {"api_key": "key"},
                "other": {"provider": "demo", "api_key": "key"},
            },
        }
    )
    return config.item["bike"], config.marketplace["demo"]


@pytest.mark.parametrize(
    ("key", "item_value", "market_value", "expected"),
    [
        # an empty item value falls back to the marketplace's
        ("category", None, "bikes", "bikes"),
        ("category", "road", "bikes", "road"),
        ("category", "", "bikes", "bikes"),
        ("max_price", None, 300, "300"),
        ("max_price", 200, 300, "200"),
        ("min_price", None, 100, "100"),
        ("radius", None, [50], [50]),
        # an empty item value is the item's
        ("ai", None, ["other"], ["other"]),
        ("ai", [], ["other"], []),
        ("ai", ["demo"], ["other"], ["demo"]),
        ("prompt", None, "MARKET PROMPT", "MARKET PROMPT"),
        ("prompt", "", "MARKET PROMPT", ""),
        ("seller_locations", [], ["dallas"], []),
        ("exclude_sellers", None, ["some guy"], ["some guy"]),
    ],
)
def test_options_of_a_config_fall_back_to_the_marketplace(
    key: str, item_value: Any, market_value: Any, expected: Any
) -> None:
    item, market = _loaded(
        {key: market_value}, {} if item_value is None else {key: item_value}
    )
    assert resolve_option(key, item, market) == expected


def test_radius_empty_item_list_falls_back_to_marketplace() -> None:
    item, market = _loaded({"radius": [50]}, {"search_city": [], "radius": []})
    assert resolve_option("search_city", item, market) == ["houston"]
    assert resolve_option("radius", item, market) == [50]


def _prompt(market: Dict[str, Any], item: Dict[str, Any], listing: Listing) -> str:
    item_config, market_config = _loaded(market, item)
    return DemoAI(DemoAIConfig(name="demo")).get_prompt(
        listing, item_config, market_config
    )


def test_prompt_empty_item_string_wins(listing: Listing) -> None:
    assert "MARKET PROMPT" not in _prompt(
        {"prompt": "MARKET PROMPT"}, {"prompt": ""}, listing
    )


def test_prompt_unset_item_uses_marketplace(listing: Listing) -> None:
    assert "MARKET PROMPT" in _prompt({"prompt": "MARKET PROMPT"}, {}, listing)


def test_extra_prompt_unset_item_uses_marketplace(listing: Listing) -> None:
    assert "MARKET EXTRA" in _prompt({"extra_prompt": "MARKET EXTRA"}, {}, listing)


def test_extra_prompt_empty_item_string_wins(listing: Listing) -> None:
    assert "MARKET EXTRA" not in _prompt(
        {"extra_prompt": "MARKET EXTRA"}, {"extra_prompt": ""}, listing
    )


def test_rating_prompt_empty_item_string_wins(listing: Listing) -> None:
    assert "MARKET RATING" not in _prompt(
        {"rating_prompt": "MARKET RATING"}, {"rating_prompt": ""}, listing
    )


def test_rating_prompt_unset_item_uses_marketplace(listing: Listing) -> None:
    assert "MARKET RATING" in _prompt({"rating_prompt": "MARKET RATING"}, {}, listing)


def test_ai_prompt_price_ignores_marketplace(listing: Listing) -> None:
    assert "Max price" not in _prompt({"max_price": 300}, {}, listing)


def test_ai_prompt_price_uses_item(listing: Listing) -> None:
    assert "Max price 200" in _prompt({"max_price": 300}, {"max_price": 200}, listing)
