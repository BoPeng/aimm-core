"""The pipeline of one tenant: a search through every stage to the notification."""

from __future__ import annotations

from typing import Any, List

import pytest

from aimm_core.ai import AIResponse
from aimm_core.engine import MemorySource, check_listing
from aimm_core.engine.pipeline import message_groups, status_candidates
from aimm_core.evaluations import (
    EXCLUDED,
    NOTIFIED,
    REJECTED,
    SOLD,
    EvaluationRecord,
    iter_evaluations,
)
from aimm_core.marketplaces.base import DataPolicy
from aimm_core.testing import DemoAI, DemoChannel, DemoMarketplace, demo_listing
from aimm_core.utils import CacheType, CounterItem
from tests.engine_util import base_config, detailed, run, single, stock, tenant_config


def records(engine: Any, tenant: str = "default") -> dict:
    return {r.id: r for r in iter_evaluations(engine.store.scope(tenant))}


def marketplace(engine: Any) -> DemoMarketplace:
    [found] = engine.instances(DemoMarketplace)
    return found


async def test_a_search_goes_through_every_stage() -> None:
    engine = single(
        {
            **base_config(),
            **tenant_config(search_phrases=["bike", "trek"], antikeywords="broken"),
        }
    )
    engine.open()
    stock(
        engine,
        {
            "bike": [
                demo_listing("1", "Trek road bike"),
                demo_listing("2", "Road bike, broken frame"),
            ],
            "trek": [
                demo_listing("1", "Trek road bike"),
                demo_listing("3", "Trek hybrid"),
            ],
        },
    )
    await run(engine)
    calls = marketplace(engine).calls
    # each listing once; the excluded one is not opened; each seller's profile is read
    assert sorted(calls) == [
        "listing 1",
        "listing 3",
        "search bike",
        "search trek",
        "seller s1",
        "seller s3",
    ]
    decided = records(engine)
    assert {k: r.stage for k, r in decided.items()} == {
        "1": NOTIFIED,
        "2": EXCLUDED,
        "3": NOTIFIED,
    }
    assert decided["2"].reason == "excluded keyword: broken"
    # one message with both listings; the search page's title, the listing page's seller
    [(_, title, message)] = DemoChannel.sent
    assert title == "Found 2 new bikes from demo"
    assert "Trek road bike" in message and "Trek hybrid" in message
    assert "Seller 1" not in message and "Pat" in message  # the seller's status
    assert decided["1"].seller == "Seller 1" and decided["1"].rating == 4
    counts = engine.store.scope("default").get(
        (CacheType.COUNTERS.value, CounterItem.SEARCH_PERFORMED.value, "bike")
    )
    assert counts == 2
    await engine.stop()


async def test_listings_decided_before_stop_at_seen() -> None:
    engine = single(search_reuse=0)
    engine.open()
    stock(engine, {"bike": [demo_listing("1"), demo_listing("2", "Broken bike")]})
    await run(engine)
    mp = marketplace(engine)
    assert len(DemoChannel.sent) == 1
    mp.calls.clear()
    engine.search_now("default")
    await engine.drain()
    # the second search finds the same listings: decided, so not opened, rated nor sent
    assert mp.calls == ["search bike"]
    assert len(DemoChannel.sent) == 1
    assert len(engine.instances(DemoAI)[0].requests) == 2
    await engine.stop()


async def test_a_listing_that_cannot_be_read_is_skipped() -> None:
    engine = single()
    engine.open()
    stock(engine, {"bike": [demo_listing("1"), demo_listing("3")]})
    del marketplace(engine).details["1"]
    await run(engine)
    assert set(records(engine)) == {"3"}
    await engine.stop()


async def test_keywords_wait_for_the_description() -> None:
    engine = single({**base_config(), **tenant_config(keywords="carbon")})
    engine.open()
    stock(
        engine,
        {"bike": [demo_listing("1", "Trek"), demo_listing("3", "Trek")]},
        **{"3": detailed("3", description="carbon frame")},
    )
    await run(engine)
    decided = records(engine)
    # neither title says carbon; listing 3's description does
    assert decided["1"].stage == EXCLUDED and decided["3"].stage == NOTIFIED
    assert "listing 1" in marketplace(engine).calls
    await engine.stop()


async def test_a_paused_engine_does_not_search_until_resumed() -> None:
    engine = single()
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    engine.pause()
    await run(engine)
    assert marketplace(engine).calls == []
    engine.resume()
    await engine.drain()
    assert marketplace(engine).calls[0] == "search bike"
    await engine.stop()


async def test_rejected_listings_are_recorded_with_their_reason() -> None:
    engine = single()
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    engine.instances(DemoAI)[0].default_answer = "Rating 2: Only the case."
    await run(engine)
    [record] = records(engine).values()
    assert (record.stage, record.rating) == (REJECTED, 2)
    assert record.reason == "rating 2 < 4: Only the case."
    assert DemoChannel.sent == []
    await engine.stop()


async def test_the_first_search_takes_the_first_rating() -> None:
    engine = single({**base_config(), **tenant_config(rating=[3, 4])}, search_reuse=0)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    engine.instances(DemoAI)[0].default_answer = "Rating 3: Fair."
    await run(engine)
    assert records(engine)["1"].stage == NOTIFIED
    stock(engine, {"bike": [demo_listing("2", "Another bike")]})
    engine.search_now("default")
    await engine.drain()
    assert records(engine)["2"].stage == REJECTED
    await engine.stop()


async def test_a_price_drop_notifies_again() -> None:
    engine = single(search_reuse=0)
    engine.open()
    stock(engine, {"bike": [demo_listing("1", price="$100")]})
    await run(engine)
    assert len(DemoChannel.sent) == 1
    stock(engine, {"bike": [demo_listing("1", price="$80")]})
    engine.search_now("default")
    await engine.drain()
    assert len(DemoChannel.sent) == 2
    assert "discounted" in DemoChannel.sent[-1][1]
    record = records(engine)["1"]
    assert (record.price, record.previous_price) == ("$80", "$100")
    # the same price again: nothing to say
    engine.search_now("default")
    await engine.drain()
    assert len(DemoChannel.sent) == 2
    await engine.stop()


async def test_a_changed_item_decides_again() -> None:
    source = MemorySource({**base_config(), **tenant_config()})
    from tests.engine_util import make_engine

    engine = make_engine(source, search_reuse=0)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    engine.instances(DemoAI)[0].default_answer = "Rating 3: Fair."
    await run(engine)
    assert records(engine)["1"].stage == REJECTED
    # the item now accepts a 3: its search runs at once, and the listing is rated again
    source.base["item"]["bike"]["rating"] = 3
    assert engine.sync() == ["default"]
    stock(engine, {"bike": [demo_listing("1")]})
    await engine.drain()
    assert records(engine)["1"].stage == NOTIFIED
    assert len(DemoChannel.sent) == 1
    await engine.stop()


async def test_ai_services_are_tried_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    from aimm_core import ai

    monkeypatch.setattr(ai.time, "sleep", lambda seconds: None)
    config = {
        **base_config(
            ai={
                "first": {"provider": "demo"},
                "second": {"provider": "demo", "model": "x"},
            }
        ),
        **tenant_config(),
    }
    engine = single(config)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    first, second = engine.instances(DemoAI)
    first.config.max_retries = 1
    first.answers = [RuntimeError("down")]
    first.default_answer = "no rating here"
    await run(engine)
    assert len(first.requests) == 1 and len(second.requests) == 1
    assert records(engine)["1"].stage == NOTIFIED
    await engine.stop()


async def test_without_an_ai_listings_are_not_evaluated_but_notified() -> None:
    config = {**base_config(), **tenant_config()}
    del config["ai"]
    engine = single(config)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    await run(engine)
    [record] = records(engine).values()
    assert record.stage == NOTIFIED and record.rating is None
    assert "AI:" not in DemoChannel.sent[0][2]
    await engine.stop()


async def test_check_runs_the_pipeline_on_one_listing_without_recording() -> None:
    engine = single()
    engine.open()
    stock(engine, {}, **{"7": detailed("7", "Carbon bike")})
    tenant = engine.tenants["default"]
    result = await check_listing(
        engine, tenant, "https://demo.example/item/7", "bike", "demo"
    )
    assert result.listing.title == "Carbon bike" and result.excluded is None
    assert result.rating.score == 4 and result.decision == NOTIFIED
    assert result.listing.seller_info["seller"]["rating"] == 4.9
    assert records(engine) == {} and DemoChannel.sent == []
    # from the caches the second time, unless refreshed
    again = await check_listing(
        engine, tenant, "https://demo.example/item/7", "bike", "demo"
    )
    assert again.from_cache and len(engine.instances(DemoAI)[0].requests) == 1
    await check_listing(
        engine, tenant, "https://demo.example/item/7", "bike", "demo", True
    )
    assert len(engine.instances(DemoAI)[0].requests) == 2
    with pytest.raises(ValueError, match="not searched in"):
        await check_listing(
            engine, tenant, "https://demo.example/item/7", "car", "demo"
        )
    engine.close()


def test_listings_of_a_marketplace_displayed_separately_have_their_own_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listings = [
        demo_listing("1"),
        demo_listing("2", marketplace="other"),
        demo_listing("3"),
    ]
    ratings: List[AIResponse] = [
        AIResponse(5, "a"),
        AIResponse(4, "b"),
        AIResponse(4, "c"),
    ]
    assert [[x.id for x in g] for g, _ in message_groups(listings, ratings)] == [
        ["1", "2", "3"]
    ]
    monkeypatch.setattr(DemoMarketplace, "display_separately", True)
    groups = message_groups(listings, ratings)
    assert [[x.id for x in g] for g, _ in groups] == [["1", "3"], ["2"]]
    assert [[r.comment for r in rs] for _, rs in groups] == [["a", "c"], ["b"]]


def test_status_candidates_are_recent_notified_listings() -> None:
    now = 1_000_000.0

    def record(
        lid: str, stage: str = NOTIFIED, age: float = 3600, **values: Any
    ) -> EvaluationRecord:
        r = EvaluationRecord.from_listing(
            demo_listing(lid), item="bike", stage=stage, now=now - age
        )
        for name, value in values.items():
            setattr(r, name, value)
        return r

    found = status_candidates(
        [
            record("1"),
            record("2", stage=REJECTED),
            record("3", age=8 * 86400),  # too old
            record("4", state=SOLD),
            record("5", checked=now - 3600),  # checked recently
        ],
        now,
    )
    assert {m: [r.id for r in rs] for m, rs in found.items()} == {"demo": ["1"]}


def test_the_hooks_have_neutral_defaults() -> None:
    from tests.conftest import DemoMarketplaceConfig

    config = DemoMarketplaceConfig(name="demo")
    DemoMarketplace.validate_config(config)
    marketplace = DemoMarketplace()
    marketplace.configure(config)
    assert marketplace.quota() is None
    assert DemoMarketplace.data_policy() == DataPolicy(None, None, False)
    assert DemoMarketplace.display_separately is False
    assert DemoMarketplace.requires_location is True
    assert DemoMarketplace.thread_safe is False and marketplace.store is None
    assert DemoMarketplace.system_config_path() is None
    assert DemoMarketplace.starter_config() == "[marketplace.demo]\n"
    assert DemoMarketplace.ai_context() == "Demo"
    assert DemoMarketplace.item_form_schema() is None
    assert DemoMarketplace.form_schema() is None
    assert DemoMarketplace.find_location("houston") is None
    assert DemoMarketplace.location_from_url("https://demo.example/search") is None
    assert DemoMarketplace.seller_id_from_url("https://demo.example/seller/1") == ""
    assert DemoMarketplace.option_help() == {}
    assert DemoMarketplace.playbook("item") == ""
    assert DemoMarketplace.owned_sections == ()
    assert DemoMarketplace.section_defaults("demo", {}) == {}
    assert DemoMarketplace.resources() == ()
    assert marketplace.check_status([], None) == 0


async def test_a_search_counts_itself_for_first_and_later_options() -> None:
    engine = single()
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    seen: List[int] = []
    demo = marketplace(engine)
    pages = demo.search_pages

    def counting(item_config: Any) -> Any:
        seen.append(item_config.searched_count)
        return pages(item_config)

    demo.search_pages = counting  # type: ignore[method-assign]
    item_config = engine.tenants["default"].config.item["bike"]
    before = item_config.hash
    await run(engine)
    engine.search_now("default")
    await run(engine)
    # an option of [first, later] values reads the count: 1 on the first search, then 2
    assert seen == [1, 2]
    # the count is not an option: the AI's cached answers (keyed by the hash) stay valid
    assert item_config.hash == before
    await engine.stop()
