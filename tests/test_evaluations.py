"""The evaluation history: recording decisions and reading them back."""

from __future__ import annotations

import time
from typing import Any, List

import pytest

from aimm_core.evaluations import (
    EXCLUDED,
    NOTIFIED,
    PENDING,
    REJECTED,
    SOLD,
    EvaluationRecord,
    apply_price,
    iter_evaluations,
    record_evaluation,
    record_seen,
    update_evaluation,
)
from aimm_core.listing import Listing
from aimm_core.store import StoreScope
from aimm_core.testing import MemoryStore
from aimm_core.utils import MonitorConfig
from tests.conftest import (
    DemoItemConfig,
    DemoMarketplace,
    DemoMarketplaceConfig,
    demo_listing,
)


@pytest.fixture
def eval_cache(tenant_store: StoreScope) -> StoreScope:
    """The tenant's part of the store, where decisions are recorded."""
    return tenant_store


def _listing(listing_id: str = "1", title: str = "Road bike", **kwargs: Any) -> Listing:
    values: dict[str, Any] = {
        "name": "bike",
        "seller": "Jane",
        "condition": "used_good",
        "description": "a fine bike",
    }
    values.update(kwargs)
    return demo_listing(listing_id, title, **values)


def _record(
    listing_id: str = "1",
    *,
    item: str = "bike",
    stage: str = EXCLUDED,
    rating: int | None = None,
    when: float | None = None,
    **kwargs: Any,
) -> EvaluationRecord:
    record = EvaluationRecord.from_listing(
        _listing(listing_id, **kwargs), item=item, stage=stage, rating=rating
    )
    if when is not None:
        record.time = when
    return record


def _all(c: StoreScope, **kwargs: Any) -> List[EvaluationRecord]:
    return list(iter_evaluations(c, **kwargs))


# ---------------------------------------------------------------- storage


def test_record_round_trip(eval_cache: StoreScope) -> None:
    record = _record(stage=REJECTED, rating=2)
    record.ai_comment = "too far"
    record.reason = "rating 2 < 3: too far"
    record_evaluation(eval_cache, record)
    assert eval_cache.evaluation_get("demo", "1", "bike") is not None
    [back] = _all(eval_cache)
    assert back == record
    assert back.url == "https://demo.example/item/1"


def test_later_decision_overwrites_earlier(eval_cache: StoreScope) -> None:
    record_evaluation(eval_cache, _record(stage=REJECTED, rating=2))
    record_evaluation(eval_cache, _record(stage=NOTIFIED, rating=5))
    # another item keeps its own record of the same listing
    record_evaluation(eval_cache, _record(item="cycle", stage=EXCLUDED))
    records = {r.item: r for r in _all(eval_cache)}
    assert len(records) == 2
    assert records["bike"].stage == NOTIFIED
    assert records["bike"].rating == 5
    assert records["cycle"].stage == EXCLUDED


def test_records_expire(aimm_store: MemoryStore, eval_cache: StoreScope) -> None:
    now = time.time()
    aimm_store.clock = lambda: now
    record_evaluation(eval_cache, _record(when=now), days=0.1 / 86400)  # 0.1 seconds
    assert len(_all(eval_cache, days=1)) == 1
    aimm_store.clock = lambda: now + 0.3
    assert _all(eval_cache, days=1) == []


def test_iter_filters(eval_cache: StoreScope) -> None:
    now = time.time()
    record_evaluation(eval_cache, _record("1", stage=EXCLUDED, when=now - 3600))
    record_evaluation(eval_cache, _record("2", stage=NOTIFIED, when=now))
    record_evaluation(eval_cache, _record("3", item="tv", stage=NOTIFIED, when=now))
    assert {r.id for r in _all(eval_cache, stage=NOTIFIED)} == {"2", "3"}
    assert {r.id for r in _all(eval_cache, item="bike")} == {"1", "2"}
    assert {r.id for r in _all(eval_cache, since=now - 60)} == {"2", "3"}
    assert [r.id for r in _all(eval_cache, item="bike", stage=NOTIFIED)] == ["2"]


def test_lower_history_days_hides_and_evicts_old_records(
    eval_cache: StoreScope,
) -> None:
    now = time.time()
    record_evaluation(eval_cache, _record("old", when=now - 3 * 86400), days=30)
    record_evaluation(eval_cache, _record("new", when=now - 3600), days=30)
    assert {r.id for r in _all(eval_cache, days=30)} == {"old", "new"}
    # saved with a 30-day expiry; lowering the setting still applies to them
    assert [r.id for r in _all(eval_cache, days=1)] == ["new"]
    assert eval_cache.evaluation_get("demo", "old", "bike") is None
    assert eval_cache.evaluation_get("demo", "new", "bike") is not None
    # filtered reads evict too
    record_evaluation(
        eval_cache, _record("old", item="tv", when=now - 3 * 86400), days=30
    )
    assert _all(eval_cache, item="bike", stage=EXCLUDED, days=1)[0].id == "new"
    assert eval_cache.evaluation_get("demo", "old", "tv") is None


@pytest.mark.parametrize(
    ("old", "new", "price", "previous", "changed"),
    [
        ("$100", "$80", "$80", "$100", True),  # a changed price
        (
            "$100",
            "$80 | $100",
            "$80 | $100",
            "$100",
            True,
        ),  # the card shows a new, lower price
        ("", "$80 | $100", "$80 | $100", "$100", False),  # first sighting: no drop seen
        ("$80 | $100", "$80 | $100", "$80 | $100", "$100", False),  # same reduced card
        (
            "$80",
            "$80 | $100",
            "$80 | $100",
            "$100",
            False,
        ),  # old price learned, not a change
        ("$100", "$100", "$100", "", False),  # unchanged
        ("$100", "", "$100", "", False),  # no price on the card
    ],
)
def test_apply_price(
    old: str, new: str, price: str, previous: str, changed: bool
) -> None:
    record = _record(price=old) if old else _record(price="")
    apply_price(record, new, 1000.0)
    assert (record.price, record.previous_price) == (price, previous)
    assert record.price_changed == (1000.0 if changed else 0.0)


def test_new_reduced_listing_knows_its_previous_price(eval_cache: StoreScope) -> None:
    record_evaluation(eval_cache, _record(price="$80 | $100", when=T))
    (saved,) = _all(eval_cache)
    assert (saved.price, saved.previous_price, saved.price_changed) == (
        "$80 | $100",
        "$100",
        0.0,
    )


def test_unchanged_reduced_price_is_not_a_change(eval_cache: StoreScope) -> None:
    record_evaluation(eval_cache, _record(price="$80 | $100", stage=NOTIFIED, when=T))
    record_seen(eval_cache, "demo", "1", "bike", "$80 | $100", now=T + 500)
    (saved,) = _all(eval_cache)
    assert (saved.previous_price, saved.price_changed) == ("$100", 0.0)


# decisions must fall inside the history, so the tests count from now
T = time.time()


def test_record_seen_updates_status_but_not_the_decision(
    eval_cache: StoreScope,
) -> None:
    record_evaluation(eval_cache, _record(stage=NOTIFIED, rating=5, when=T + 100))
    record_seen(eval_cache, "demo", "1", "bike", "$80", now=T + 500)
    (saved,) = _all(eval_cache)
    assert (saved.time, saved.stage, saved.rating) == (T + 100, NOTIFIED, 5)
    assert (saved.last_seen, saved.price, saved.previous_price) == (
        T + 500,
        "$80",
        "$100",
    )


def test_record_seen_ignores_listings_without_a_record(eval_cache: StoreScope) -> None:
    record_seen(eval_cache, "demo", "1", "bike", "$80", now=T + 500)
    assert _all(eval_cache) == []


def test_update_evaluation_sets_state_and_its_time(eval_cache: StoreScope) -> None:
    record_evaluation(eval_cache, _record(stage=NOTIFIED, when=T + 100))
    update_evaluation(
        eval_cache, "demo", "1", "bike", state=PENDING, checked=T + 200, now=T + 200
    )
    update_evaluation(
        eval_cache, "demo", "1", "bike", state=PENDING, checked=T + 300, now=T + 300
    )
    (saved,) = _all(eval_cache)
    assert (saved.state, saved.state_changed, saved.checked, saved.time) == (
        PENDING,
        T + 200,
        T + 300,
        T + 100,
    )
    assert update_evaluation(eval_cache, "demo", "2", "bike", state=SOLD) is None


def test_record_evaluation_keeps_the_status(eval_cache: StoreScope) -> None:
    record_evaluation(eval_cache, _record(stage=REJECTED, when=T + 100))
    update_evaluation(
        eval_cache, "demo", "1", "bike", state=SOLD, checked=T + 150, now=T + 150
    )
    # decided again on the next search, at a lower price
    record_evaluation(eval_cache, _record(stage=REJECTED, when=T + 200, price="$90"))
    (saved,) = _all(eval_cache)
    assert (saved.time, saved.state, saved.checked) == (T + 200, SOLD, T + 150)
    assert (saved.price, saved.previous_price) == ("$90", "$100")
    assert saved.last_seen == T + 200


# ---------------------------------------------------------------- config


def test_monitor_config_evaluation_history_days() -> None:
    assert (
        MonitorConfig(name="monitor", evaluation_history_days=7).evaluation_history_days
        == 7
    )
    assert MonitorConfig(name="monitor").evaluation_history_days is None
    for bad in (0, -1, "30", True, 1.5):
        with pytest.raises(ValueError, match="evaluation_history_days"):
            MonitorConfig(name="monitor", evaluation_history_days=bad)  # type: ignore[arg-type]


# ---------------------------------------------------------------- decision points


def _marketplace(**kwargs: Any) -> DemoMarketplace:
    kwargs.setdefault("search_city", ["houston"])
    mp = DemoMarketplace()
    mp.configure(DemoMarketplaceConfig(name="demo", **kwargs))
    return mp


def _item(**kwargs: Any) -> DemoItemConfig:
    return DemoItemConfig(name="bike", search_phrases=["bike"], **kwargs)


@pytest.mark.parametrize(
    ("item_kwargs", "market_kwargs", "listing_kwargs", "reason"),
    [
        (
            {"antikeywords": ["broken", "parts"]},
            {},
            {"title": "Broken bike"},
            "excluded keyword: broken",
        ),
        ({"keywords": ["carbon"]}, {}, {}, "missing required keywords: carbon"),
        (
            {"title_keywords": ["carbon"]},
            {},
            {"title": "Road bike", "description": "carbon frame"},
            "missing required title keywords: carbon",
        ),
        ({"title_keywords": ["carbon"]}, {}, {"title": "Carbon road bike"}, None),
        (
            {},
            {"seller_locations": ["dallas"]},
            {"location": "Katy, TX"},
            "out of area: Katy, TX",
        ),
        ({}, {"exclude_sellers": ["jane"]}, {}, "banned seller: Jane"),
        ({}, {}, {}, None),
    ],
)
def test_exclusion_reason(
    item_kwargs: Any, market_kwargs: Any, listing_kwargs: Any, reason: str | None
) -> None:
    mp = _marketplace(**market_kwargs)
    item = _item(**item_kwargs)
    listing = _listing(**listing_kwargs)
    assert mp.exclusion_reason(listing, item) == reason


def test_a_store_that_cannot_be_read_is_never_fatal() -> None:
    unreadable: Any = _Unreadable(MemoryStore(), "me")
    assert update_evaluation(unreadable, "demo", "1", "bike", state=SOLD) is None
    assert record_seen(unreadable, "demo", "1", "bike", "$80") is None
    record_evaluation(unreadable, _record())
    assert list(iter_evaluations(unreadable)) == []


class _Unreadable(StoreScope):
    def evaluation_get(self: "_Unreadable", *args: Any) -> Any:
        raise RuntimeError("the store cannot be read")

    def evaluation_query(self: "_Unreadable", **conditions: Any) -> Any:
        raise RuntimeError("the store cannot be read")
