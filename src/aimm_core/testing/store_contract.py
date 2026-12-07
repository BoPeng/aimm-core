"""Contract tests every store must pass: aimm runs them against SQLite and its test fake.

A store plugin runs them against its own store by subclassing ``StoreContract`` in its tests
and providing the ``store`` fixture, a new empty store for each test::

    import pytest
    from aimm_core.testing.store_contract import StoreContract

    class TestPostgresStore(StoreContract):
        @pytest.fixture
        def store(self):
            store = PostgresStore(url=...)
            yield store
            store.close()

The tests set the store's ``clock`` to a fake one (``clock`` fixture) to test expiry and leases.
"""

from __future__ import annotations

import threading
from typing import Any, Dict, Iterator, List

import pytest

from ..store import CLAIMED, FAILED, READY, SHARED, Store
from . import FakeClock


def _keys(store: Store, tenant: str, **conditions: Any) -> List[str]:
    """The keys of a tenant's cache entries that have not expired."""
    return [key for key, _ in store.cache_items(tenant, **conditions)]


def _record(listing_id: str, item: str = "bike", **values: Any) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "marketplace": "demo",
        "id": listing_id,
        "item": item,
        "time": 1_000_000.0,
        "stage": "notified",
        "title": f"listing {listing_id}",
    }
    record.update(values)
    return record


class StoreContract:
    """What every store does; subclass it and provide a ``store`` fixture."""

    @pytest.fixture
    def store(self: "StoreContract") -> Iterator[Store]:
        raise NotImplementedError(
            "Provide a store fixture: a new, empty store per test."
        )

    @pytest.fixture
    def clock(self: "StoreContract", store: Store) -> FakeClock:
        fake = FakeClock()
        store.clock = fake
        return fake

    # --- caches -------------------------------------------------------------------------------

    def test_cache_values_round_trip(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        value = {
            "title": "Road bike",
            "price": "$100",
            "tags": ["a", "b"],
            "n": 3,
            "x": None,
        }
        store.cache_set("alice", "k", value, tag="listing-details")
        assert store.cache_get("alice", "k") == value
        assert store.cache_get("bob", "k") is None  # tenants never see each other's
        assert store.cache_get("alice", "missing") is None
        store.cache_set("alice", "k", [1, 2])
        assert store.cache_get("alice", "k") == [1, 2]
        assert store.cache_delete("alice", "k") is True
        assert store.cache_delete("alice", "k") is False
        assert store.cache_get("alice", "k") is None

    def test_cache_entries_expire(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.cache_set("alice", "short", 1, expire=10)
        store.cache_set("alice", "forever", 2)
        clock.advance(9)
        assert store.cache_get("alice", "short") == 1
        clock.advance(2)
        assert store.cache_get("alice", "short") is None
        assert _keys(store, "alice") == ["forever"]
        assert store.expire() >= 1
        assert store.cache_get("alice", "forever") == 2

    def test_cache_incr_keeps_its_expiry(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        assert store.cache_incr("alice", "n", expire=100, tag="counters") == 1
        clock.advance(50)
        assert store.cache_incr("alice", "n", 2, expire=100) == 3
        clock.advance(60)  # 110 seconds after it was made
        assert store.cache_get("alice", "n") is None
        assert store.cache_incr("alice", "n") == 1

    def test_cache_items_and_evict_by_tag_prefix_owner_and_time(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.cache_set("alice", "a/1", 1, tag="x", owner="demo")
        store.cache_set("alice", "a/2", 2, tag="y")
        store.cache_set("alice", "b/1", 3, tag="x")
        store.cache_set("bob", "a/1", 4, tag="x", owner="demo")
        assert _keys(store, "alice", prefix="a/") == ["a/1", "a/2"]
        assert _keys(store, "alice", tag="x") == ["a/1", "b/1"]
        assert store.cache_items("alice", prefix="b/") == [("b/1", 3)]
        assert store.cache_evict("alice", tag="x", prefix="a/") == 1
        assert _keys(store, "alice") == ["a/2", "b/1"]
        clock.advance(10)
        store.cache_set("bob", "new", 5, owner="demo")
        # the shared area and every tenant: the owner's entries set before a time
        assert store.cache_evict(None, owner="demo", before=clock() - 5) == 1
        assert _keys(store, "bob") == ["new"]
        assert store.cache_evict(None) == 3
        assert _keys(store, "alice") == [] and _keys(store, "bob") == []

    def test_the_shared_area_is_a_tenant_of_its_own(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.shared.set(
            ("listing-details", "https://x/1"), {"id": "1"}, tag="listing-details"
        )
        assert store.scope("alice").get(("listing-details", "https://x/1")) is None
        assert store.cache_get(SHARED, '["listing-details","https://x/1"]') == {
            "id": "1"
        }

    def test_a_scope_takes_tuple_keys_and_prefixes(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        scope = store.scope("alice")
        scope.set(("counters", "Search performed", "bike"), 2, tag="counters")
        scope.set(("counters-daily", 17, "Search performed", "bike"), 1)
        scope.set(("counters", "Search performed", "car"), 5)
        assert scope.get(("counters", "Search performed", "bike")) == 2
        assert [key for key, _ in scope.items(("counters",))] == [
            ("counters", "Search performed", "bike"),
            ("counters", "Search performed", "car"),
        ]
        assert dict(scope.items(("counters-daily",))) == {
            ("counters-daily", 17, "Search performed", "bike"): 1
        }
        assert scope.evict(prefix=("counters",)) == 2
        assert scope.get("missing", "default") == "default"

    # --- evaluations --------------------------------------------------------------------------

    def test_evaluations_are_kept_per_tenant_listing_and_item(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.evaluation_put("alice", _record("1"))
        store.evaluation_put("alice", _record("1", item="car", stage="rejected"))
        store.evaluation_put("bob", _record("1", title="Bob's"))
        assert (store.evaluation_get("alice", "demo", "1", "bike") or {})[
            "title"
        ] == "listing 1"
        assert (store.evaluation_get("bob", "demo", "1", "bike") or {})[
            "title"
        ] == "Bob's"
        assert store.evaluation_get("alice", "demo", "2", "bike") is None
        # a new decision replaces the old one
        store.evaluation_put("alice", _record("1", stage="excluded"))
        assert (store.evaluation_get("alice", "demo", "1", "bike") or {})[
            "stage"
        ] == "excluded"
        assert len(store.evaluation_query("alice")) == 2

    def test_evaluations_are_queried_and_deleted_by_conditions(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.evaluation_put("alice", _record("1", time=100.0))
        store.evaluation_put("alice", _record("2", time=300.0, stage="rejected"))
        store.evaluation_put("alice", _record("3", time=200.0, item="car"))
        store.evaluation_put("bob", _record("4", time=50.0, marketplace="other"))
        assert [r["id"] for r in store.evaluation_query("alice")] == ["1", "3", "2"]
        assert [r["id"] for r in store.evaluation_query("alice", item="bike")] == [
            "1",
            "2",
        ]
        assert [r["id"] for r in store.evaluation_query("alice", stage="rejected")] == [
            "2"
        ]
        assert [r["id"] for r in store.evaluation_query("alice", since=200.0)] == [
            "3",
            "2",
        ]
        everyone = store.evaluation_query(None)
        assert [(r["tenant"], r["id"]) for r in everyone] == [
            ("bob", "4"),
            ("alice", "1"),
            ("alice", "3"),
            ("alice", "2"),
        ]
        assert store.evaluation_delete(None, marketplace="other") == 1
        assert store.evaluation_delete("alice", before=250.0) == 2
        assert [r["id"] for r in store.evaluation_query("alice")] == ["2"]
        assert store.evaluation_delete("alice", listing_id="2", item="bike") == 1

    def test_evaluations_expire(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.evaluation_put("alice", _record("1"), expire_at=clock() + 10)
        store.evaluation_put("alice", _record("2"))
        clock.advance(11)
        assert store.evaluation_get("alice", "demo", "1", "bike") is None
        assert [r["id"] for r in store.evaluation_query("alice")] == ["2"]
        store.expire()
        assert store.evaluation_delete("alice") == 1

    # --- queues -------------------------------------------------------------------------------

    def test_jobs_are_claimed_in_order_and_finished(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        first = store.enqueue("search", "alice", {"item": "bike"})
        second = store.enqueue("search", "alice", {"item": "car"}, run="r1")
        assert first is not None and second is not None and first != second
        assert store.queue_count("search") == 2
        entry = store.claim("search", lease=60)
        assert (
            entry is not None
            and entry.id == first
            and entry.payload == {"item": "bike"}
        )
        assert entry.tenant == "alice" and entry.state == CLAIMED
        other = store.claim("search", lease=60)
        assert other is not None and other.id == second
        assert other.run == "r1"
        assert store.claim("search", lease=60) is None  # both are claimed
        assert store.queue_count("search") == 2  # claimed jobs are unfinished
        store.finish(entry.id)
        store.finish(other.id)
        assert store.queue_count("search") == 0
        assert store.queue_next("search") is None

    def test_a_claimed_job_whose_lease_ran_out_is_claimed_again(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.enqueue("details", "alice", {"url": "u"})
        entry = store.claim("details", lease=30)
        assert entry is not None
        assert store.claim("details", lease=30) is None
        assert store.queue_next("details") == clock() + 30
        clock.advance(31)  # the worker died: the job is done again
        again = store.claim("details", lease=30)
        assert again is not None and again.id == entry.id

    def test_jobs_are_retried_postponed_and_given_up(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        entry_id = store.enqueue("notify", "alice", {})
        assert entry_id is not None
        entry = store.claim("notify", lease=30)
        assert entry is not None
        store.retry(entry.id, delay=10, error="timeout")
        assert store.claim("notify", lease=30) is None
        assert store.queue_next("notify") == clock() + 10
        clock.advance(10)
        entry = store.claim("notify", lease=30)
        assert entry is not None and entry.attempts == 1 and entry.error == "timeout"
        store.retry(entry.id, delay=0, count=False)  # postponed: not an attempt
        entry = store.claim("notify", lease=30)
        assert entry is not None and entry.attempts == 1
        store.give_up(entry.id, "failed for good")
        assert store.claim("notify", lease=30) is None
        assert store.queue_count("notify") == 0
        [failed] = store.queue_entries("notify", state=FAILED)
        assert failed.error == "failed for good"
        assert store.queue_purge(state=FAILED) == 1

    def test_a_delayed_job_waits(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.enqueue("search", "alice", {}, delay=20)
        assert store.claim("search", lease=5) is None
        assert store.queue_tenants("search") == []
        assert store.queue_next("search") == clock() + 20
        clock.advance(20)
        assert store.claim("search", lease=5) is not None

    def test_a_job_with_a_key_is_queued_once_until_it_is_done(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        first = store.enqueue("search", "alice", {}, key="bike/demo")
        assert first is not None
        assert store.enqueue("search", "alice", {}, key="bike/demo") is None
        assert store.enqueue("search", "bob", {}, key="bike/demo") is not None
        entry = store.claim("search", lease=5, tenant="alice")
        assert entry is not None and entry.id == first and entry.key == "bike/demo"
        assert (
            store.enqueue("search", "alice", {}, key="bike/demo") is None
        )  # still claimed
        store.finish(first)
        assert store.enqueue("search", "alice", {}, key="bike/demo") is not None

    def test_jobs_are_claimed_by_tenant(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.enqueue("notify", "alice", {"n": 1})
        store.enqueue("notify", "bob", {"n": 2})
        store.enqueue("notify", "alice", {"n": 3})
        store.enqueue("other", "carol", {"n": 4})
        assert store.queue_tenants("notify") == ["alice", "bob"]
        entry = store.claim("notify", lease=5, tenant="alice")
        assert entry is not None and entry.payload == {"n": 1}
        entry = store.claim("notify", lease=5, tenant="bob")
        assert entry is not None and entry.payload == {"n": 2}
        assert store.queue_tenants("notify") == ["alice"]
        assert store.queue_count(tenant="alice") == 2
        assert [
            e.payload["n"] for e in store.queue_entries(tenant="alice", state=READY)
        ] == [3]

    def test_jobs_are_counted_by_run_and_purged_by_tenant(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.enqueue("search", "alice", {}, run="r1")
        store.enqueue("details", "alice", {}, run="r1")
        store.enqueue("details", "alice", {}, run="r2")
        store.enqueue("details", "bob", {}, run="r1")
        assert store.queue_count(run="r1") == 3
        assert store.queue_count("details", run="r1") == 2
        assert store.queue_count(tenant="alice", run="r1") == 2
        assert store.queue_purge("alice") == 3
        assert store.queue_count() == 1

    def test_two_threads_never_claim_the_same_job(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        for n in range(50):
            store.enqueue("search", "alice", {"n": n})
        claimed: List[int] = []
        lock = threading.Lock()

        def work() -> None:
            while True:
                entry = store.claim("search", lease=60)
                if entry is None:
                    return
                with lock:
                    claimed.append(entry.payload["n"])
                store.finish(entry.id)

        threads = [threading.Thread(target=work) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(claimed) == list(range(50))

    def test_recover_keeps_every_job(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.enqueue("search", "alice", {"n": 1})
        store.enqueue("search", "alice", {"n": 2})
        assert store.claim("search", lease=600) is not None
        store.recover()  # puts the claimed job back, or leaves it to its lease
        assert store.queue_count("search") == 2
        clock.advance(601)
        assert store.claim("search", lease=5) is not None
        assert store.claim("search", lease=5) is not None

    # --- schedule and state -------------------------------------------------------------------

    def test_the_schedule_keeps_the_next_run_of_each_timer(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.schedule_set("alice", "search:bike:demo", 100.0)
        store.schedule_set("alice", "digest:08:00", 200.0)
        store.schedule_set("bob", "search:bike:demo", 300.0)
        assert store.schedule_get("alice", "search:bike:demo") == 100.0
        assert store.schedule_get("alice", "missing") is None
        store.schedule_set("alice", "search:bike:demo", 150.0)
        assert store.schedule_get("alice", "search:bike:demo") == 150.0
        store.schedule_delete("alice", "digest:08:00")
        assert store.schedule_get("alice", "digest:08:00") is None
        assert store.schedule_get("alice", "search:bike:demo") == 150.0
        store.schedule_delete("alice")
        assert store.schedule_get("alice", "search:bike:demo") is None
        assert store.schedule_get("bob", "search:bike:demo") == 300.0

    def test_state_holds_small_values(
        self: "StoreContract", store: Store, clock: FakeClock
    ) -> None:
        store.state_set("alice", "digest/phone", 1234.5)
        store.state_set("alice", "digest/tablet", {"a": 1})
        store.state_set("bob", "digest/phone", 1.0)
        assert store.state_get("alice", "digest/phone") == 1234.5
        assert store.state_get("alice", "digest/tablet") == {"a": 1}
        assert store.state_get("alice", "missing") is None
        store.state_delete("alice", "digest/phone")
        assert store.state_get("alice", "digest/phone") is None
        assert store.scope("bob").state_get("digest/phone") == 1.0
