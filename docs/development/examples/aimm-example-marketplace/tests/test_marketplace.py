"""The example marketplace: its config, its searches, and a run of aimm's engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest
from ai_marketplace_monitor.config import Config
from ai_marketplace_monitor.engine import Engine, EngineOptions, MemorySource
from ai_marketplace_monitor.engine.sources import check_tenant_sections, monitor_settings
from ai_marketplace_monitor.evaluations import EXCLUDED, NOTIFIED, SOLD, iter_evaluations
from ai_marketplace_monitor.marketplaces import supported_marketplaces
from ai_marketplace_monitor.testing import (
    DemoAI,
    DemoChannel,
    MemoryStore,
    install_demo_providers,
)

from aimm_example_marketplace import ExampleMarketplace, FeedSearch

FEED: Dict[str, Any] = {
    "listings": [
        {
            "id": "101",
            "title": "Trek road bike 56cm",
            "price": 350,
            "city": "houston",
            "location": "Houston, TX",
            "image": "https://market.example/img/101.jpg",
            "condition": "good",
            "description": "Shimano 105, new tires.",
            "seller": "s1",
        },
        # excluded by the item's antikeywords
        {
            "id": "102",
            "title": "Road bike for parts",
            "price": 80,
            "city": "houston",
            "condition": "fair",
            "seller": "s2",
        },
        # above max_price: the search leaves it out
        {
            "id": "103",
            "title": "Specialized road bike",
            "price": 900,
            "city": "houston",
            "seller": "s1",
        },
        # in another city
        {
            "id": "104",
            "title": "Cannondale road bike",
            "price": 300,
            "city": "austin",
            "seller": "s2",
        },
        # sold
        {
            "id": "105",
            "title": "Giant road bike",
            "price": 250,
            "city": "houston",
            "status": "sold",
            "seller": "s2",
        },
    ],
    "sellers": {
        "s1": {
            "name": "Pat",
            "joined_year": 2015,
            "rating": 4.8,
            "rating_count": 25,
            "active_listings": 3,
            "sold_listings": 12,
        },
        "s2": {"name": "Sam", "joined_year": 2024},
    },
}

# no polling, short waits: the engine runs until it has nothing left to do
FAST: Dict[str, Any] = {
    "poll_interval": 0,
    "notify_settle": 0.005,
    "retry_delay": 0.005,
    "idle_wait": 0.02,
}


@pytest.fixture(autouse=True)
def demo(monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo AI service and channel of aimm's testing helpers, as "demo"."""
    install_demo_providers(monkeypatch)


@pytest.fixture
def feed(tmp_path: Path) -> Path:
    path = tmp_path / "listings.json"
    path.write_text(json.dumps(FEED), encoding="utf-8")
    return path


def config_of(feed: Path) -> Dict[str, Any]:
    """A configuration: the example marketplace in Houston, the demo AI and channel."""
    return {
        "marketplace": {"example": {"feed": str(feed), "search_city": "houston"}},
        # the demo AI rates every listing 4 ("Good match") unless told otherwise; the test
        # photos are not downloaded
        "ai": {"demo": {"use_images": False}},
        "notification": {"phone": {"type": "demo", "demo_token": "t"}},
        "item": {
            "bike": {"search_phrases": "road bike", "max_price": 500, "antikeywords": "parts"}
        },
        "user": {"demo_chat": "me"},
    }


def marketplace_of(config: Config) -> ExampleMarketplace:
    instance = ExampleMarketplace("example")
    instance.configure(config.marketplace["example"])  # type: ignore[arg-type]
    return instance


def test_the_entry_point_registers_the_marketplace() -> None:
    assert supported_marketplaces["example"] is ExampleMarketplace


def test_item_options_fall_back_to_the_marketplace(feed: Path) -> None:
    data = config_of(feed)
    data["marketplace"]["example"]["condition"] = ["good", "like_new"]
    config = Config.from_dict(data)
    [page] = marketplace_of(config).search_pages(config.item["bike"])
    assert isinstance(page, FeedSearch)
    # the city and condition of the marketplace, the price of the item
    assert (page.city, page.conditions, page.max_price) == ("houston", ("good", "like_new"), 500)
    assert page.url == (
        "https://market.example/houston/search?q=road+bike&max=500.0&condition=good%2Clike_new"
    )


def test_wrong_options_are_reported(feed: Path) -> None:
    data = config_of(feed)
    data["item"]["bike"]["condition"] = "broken"
    with pytest.raises(ValueError, match="condition must be one or more of"):
        Config.from_dict(data)
    data = config_of(feed)
    data["marketplace"]["example"]["search_city"] = "Houston, TX"
    with pytest.raises(ValueError, match="is not a city code"):
        Config.from_dict(data)


def test_a_tenant_never_sets_the_feed_token(feed: Path) -> None:
    tenant = {"marketplace": {"example": {"feed_token": "abc"}}}
    with pytest.raises(ValueError, match="a secret"):
        check_tenant_sections("alice", tenant, monitor_settings({}))


def test_a_search_reads_what_a_search_page_shows(feed: Path) -> None:
    config = Config.from_dict(config_of(feed))
    marketplace = marketplace_of(config)
    [page] = marketplace.search_pages(config.item["bike"])
    listings = marketplace.read_search_page(page)
    assert [x.id for x in listings] == ["101", "102"]
    first = listings[0]
    assert (first.marketplace, first.price, first.post_url) == (
        "example",
        "$350",
        "https://market.example/item/101",
    )
    # the listing's page has the rest
    details, from_cache = marketplace.get_listing_details(first.post_url, config.item["bike"])
    assert not from_cache
    assert (details.description, details.seller, details.seller_id) == (
        "Shimano 105, new tires.",
        "Pat",
        "example:s1",
    )


def test_urls_and_locations() -> None:
    assert ExampleMarketplace.listing_id("https://market.example/item/101?ref=x") == "101"
    assert ExampleMarketplace.listing_id("https://elsewhere.example/item/101") == ""
    assert (
        ExampleMarketplace.seller_id_from_url("https://market.example/seller/s1") == "example:s1"
    )
    assert ExampleMarketplace.location_from_url("https://market.example/austin/search?q=x") == (
        "austin"
    )
    [found] = ExampleMarketplace.find_location("Houston")
    assert found["search_city"] == "houston"


def test_the_configure_tool_reads_the_feed(feed: Path) -> None:
    [tool] = ExampleMarketplace.configure_tools("example")
    result = tool["run"]({"feed": str(feed)})
    assert result["listings"] == 5 and result["cities"] == ["austin", "houston"]


async def test_the_engine_finds_rates_and_notifies(feed: Path) -> None:
    engine = Engine(MemorySource(config_of(feed)), EngineOptions(**FAST), store=MemoryStore())
    await engine.start()
    await engine.drain()
    assert engine.errors == {}
    tenant = engine.tenants["default"]
    records = {r.id: r for r in iter_evaluations(tenant.store)}
    # 101 rated and notified; 102 excluded before the AI; 103, 104 and 105 never found
    assert {k: r.stage for k, r in records.items()} == {"101": NOTIFIED, "102": EXCLUDED}
    [ai] = engine.instances(DemoAI)
    [request] = ai.requests
    # the AI read the listing's page and the seller's profile
    assert "Shimano 105" in request["prompt"] and "12 sold listings" in request["prompt"]
    assert DemoChannel.sent_to == [("me", "Found 1 new bike from example")]
    _, _, message = DemoChannel.sent[0]
    assert "https://market.example/item/101" in message

    # the listing sells: the status check finds it
    FEED["listings"][0]["status"] = "sold"
    try:
        feed.write_text(json.dumps(FEED), encoding="utf-8")
        [marketplace] = engine.instances(ExampleMarketplace)
        marketplace.configure(marketplace.config)  # read the feed again
        record = records["101"]
        assert marketplace.check_status([record]) == 1 and record.state == SOLD
    finally:
        FEED["listings"][0].pop("status")
    await engine.stop()
