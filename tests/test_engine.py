"""The engine: tenants sharing it, fairly and apart, its timers, quotas, store and shutdown."""

from __future__ import annotations

import asyncio
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, List

import pytest

from aimm_core.engine import Engine, EngineOptions, MemorySource
from aimm_core.engine.providers import Handle
from aimm_core.evaluations import (
    NOTIFIED,
    SOLD,
    EvaluationRecord,
    iter_evaluations,
    record_evaluation,
)
from aimm_core.listing import Listing
from aimm_core.marketplaces.base import DataPolicy, Quota
from aimm_core.store import SHARED, SqliteStore
from aimm_core.testing import (
    DemoAI,
    DemoChannel,
    DemoMarketplace,
    FakeClock,
    MemoryStore,
    demo_listing,
)
from tests.engine_util import FAST, base_config, make_engine, run, stock, tenant_config


def two_tenants(**options: Any) -> Engine:
    source = MemorySource(
        base_config(), {"alice": tenant_config("alice"), "bob": tenant_config("bob")}
    )
    return make_engine(source, **options)


def decided(engine: Engine, tenant: str) -> dict:
    return {r.id: r for r in iter_evaluations(engine.store.scope(tenant))}


async def test_identical_searches_and_listing_pages_are_read_once_for_all_tenants() -> (
    None
):
    engine = two_tenants()
    engine.open()
    # identical marketplace sections: one instance
    [marketplace] = engine.instances(DemoMarketplace)
    stock(engine, {"bike": [demo_listing("1"), demo_listing("2", "Another bike")]})
    await run(engine)
    assert sorted(marketplace.calls) == [
        "listing 1",
        "listing 2",
        "search bike",
        "seller s1",
        "seller s2",
    ]
    # each tenant decided, and was notified, on its own
    assert {r.stage for r in decided(engine, "alice").values()} == {NOTIFIED}
    assert {r.stage for r in decided(engine, "bob").values()} == {NOTIFIED}
    assert sorted(DemoChannel.sent_to) == [
        ("alice", "Found 2 new bikes from demo"),
        ("bob", "Found 2 new bikes from demo"),
    ]
    # AI answers belong to each tenant: asked once per tenant and listing
    assert len(engine.instances(DemoAI)[0].requests) == 4
    await engine.stop()


async def test_a_tenant_never_sees_another_tenants_data() -> None:
    engine = two_tenants()
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    engine.tenants["bob"].control.pause()
    await run(engine)
    assert set(decided(engine, "alice")) == {"1"} and decided(engine, "bob") == {}
    assert engine.tenants["alice"].counter.since(0) and not engine.tenants[
        "bob"
    ].counter.since(0)
    engine.resume("bob")
    await engine.drain()
    assert set(decided(engine, "bob")) == {"1"}
    await engine.stop()


def test_stages_take_jobs_from_the_tenants_in_turn() -> None:
    engine = two_tenants()
    engine.open()
    for n in range(4):
        engine.enqueue("decide", "alice", {"n": n})
    engine.enqueue("decide", "bob", {"n": 10})
    engine.enqueue("clean", SHARED, {})
    order = []
    while (entry := engine.next_job("decide")) is not None:
        order.append(entry.tenant)
        engine.store.finish(entry.id)
    # a large tenant cannot starve a small one
    assert order == ["alice", "bob", "alice", "alice", "alice"]
    # the engine's own jobs count as a tenant
    entry = engine.next_job("clean")
    assert entry is not None and entry.tenant == SHARED
    # a paused tenant waits
    engine.enqueue("decide", "alice", {})
    engine.pause("alice")
    assert engine.next_job("decide") is None
    engine.resume("alice")
    engine.pause()
    assert engine.next_job("decide") is None
    engine.close()


async def test_queued_jobs_are_resumed_after_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "aimm.db"
    source = MemorySource(base_config(), {"alice": tenant_config("alice")})
    # no workers rate listings: the jobs wait in the store when the engine stops
    first = make_engine(
        source, store=SqliteStore(path=path), concurrency={"evaluate": 0}
    )
    first.open()
    stock(first, {"bike": [demo_listing("1"), demo_listing("2", "Another bike")]})
    await first.start()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10
    while first.store.queue_count("evaluate") < 2:
        assert loop.time() < deadline
        await asyncio.sleep(0.01)
    await first.stop()
    first.store.close()
    assert DemoChannel.sent == []

    second = make_engine(source, store=SqliteStore(path=path))
    second.open()
    stock(second, {"bike": []})
    await run(second)
    # the rated listings were sent, and the item was not searched again: its next run is stored
    assert DemoChannel.sent_to == [("alice", "Found 2 new bikes from demo")]
    assert second.instances(DemoMarketplace)[0].calls == []
    await second.stop()
    second.store.close()


async def test_a_job_that_keeps_failing_is_given_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = two_tenants(max_attempts=2)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})

    def broken(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("channel down")

    from aimm_core import user

    monkeypatch.setattr(user.User, "notify", broken)
    await run(engine)
    failed = engine.store.queue_entries("notify", state="failed")
    assert {e.tenant for e in failed} == {"alice", "bob"}
    assert all("channel down" in e.error and e.attempts == 2 for e in failed)
    await engine.stop()


def test_plugin_calls_are_one_at_a_time_unless_thread_safe() -> None:
    def busiest(handle: Handle) -> int:
        running: List[int] = [0]
        peak: List[int] = [0]
        lock = threading.Lock()

        def work() -> None:
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1

        async def main() -> None:
            await asyncio.gather(*(handle.call(work) for _ in range(3)))

        asyncio.run(main())
        return peak[0]

    assert busiest(Handle("a", object(), lock=threading.Lock())) == 1
    assert busiest(Handle("b", object(), lock=None)) > 1


async def test_instances_are_shared_by_identical_sections_and_stopped_when_unused() -> (
    None
):
    source = MemorySource(
        base_config(), {"alice": tenant_config("alice"), "bob": tenant_config("bob")}
    )
    engine = make_engine(source)
    engine.open()
    [shared] = engine.instances(DemoMarketplace)
    assert shared.store is engine.store.shared or shared.store == engine.store.shared
    stopped: List[str] = []
    for instance in engine.instances(DemoMarketplace):
        instance.stop = lambda: stopped.append("stopped")  # type: ignore[method-assign]
    # bob's marketplace now differs: an instance of its own
    source.set(
        "bob",
        {**tenant_config("bob"), "marketplace": {"demo": {"search_city": "austin"}}},
    )
    assert engine.sync() == ["bob"]
    assert len(engine.instances(DemoMarketplace)) == 2 and stopped == []
    source.remove("alice")
    assert engine.sync() == ["alice"]
    assert stopped == ["stopped"] and len(engine.instances(DemoMarketplace)) == 1
    engine.close()


async def test_a_status_check_updates_what_marketplaces_find(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    engine = make_engine(
        MemorySource(base_config(), {"alice": tenant_config("alice")}), clock=clock
    )
    engine.open()
    tenant = engine.tenants["alice"]
    record_evaluation(
        tenant.store,
        EvaluationRecord.from_listing(
            demo_listing("1"), item="bike", stage=NOTIFIED, now=clock.now - 3600
        ),
    )

    def check_status(
        self: DemoMarketplace, records: List[EvaluationRecord], as_of: Any
    ) -> int:
        for record in records:
            record.state = SOLD
            record.checked = clock.now
        return len(records)

    monkeypatch.setattr(DemoMarketplace, "check_status", check_status)
    from aimm_core.engine.pipeline import check_status as run_check

    assert await run_check(engine, tenant) == 1
    [record] = decided(engine, "alice").values()
    assert (record.state, record.state_changed, record.checked) == (
        SOLD,
        clock.now,
        clock.now,
    )
    # checked recently: not again
    assert await run_check(engine, tenant) == 0
    engine.close()


async def test_the_cleaner_applies_each_marketplace_data_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    engine = make_engine(
        MemorySource(base_config(), {"alice": tenant_config("alice")}), clock=clock
    )
    engine.open()
    store = engine.store
    old = demo_listing("1", description="old")
    old.to_cache(old.post_url, store.shared)
    scope = store.scope("alice")
    record_evaluation(
        scope,
        EvaluationRecord.from_listing(old, item="bike", stage=NOTIFIED, now=clock.now),
    )
    clock.advance(200)
    fresh = demo_listing("2", description="fresh")
    fresh.to_cache(fresh.post_url, store.shared)
    gone = EvaluationRecord.from_listing(
        fresh, item="bike", stage=NOTIFIED, now=clock.now
    )
    gone.state = SOLD
    record_evaluation(scope, gone)
    # without a policy nothing goes
    engine.enqueue("clean", SHARED, {})
    await run(engine)
    assert len(scope.evaluation_query()) == 2
    monkeypatch.setattr(
        DemoMarketplace,
        "data_policy",
        classmethod(lambda cls: DataPolicy(retention=100, delete_when_gone=True)),
    )
    engine.enqueue("clean", SHARED, {})
    await engine.drain()
    # older than the retention, and gone: both deleted
    assert scope.evaluation_query() == []
    assert Listing.from_cache(old.post_url, store.shared) is None
    assert Listing.from_cache(fresh.post_url, store.shared) is None
    await engine.stop()


class QuotaMarketplace(DemoMarketplace):
    """A demo marketplace that allows 4 calls a day."""

    def quota(self: "QuotaMarketplace") -> Quota:
        return Quota(calls=4, period=86400)


async def test_a_quota_stretches_intervals_then_stops_searches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(
        __import__("aimm_core.marketplaces", fromlist=["x"]).supported_marketplaces,
        "demo",
        QuotaMarketplace,
    )
    clock = FakeClock(datetime(2026, 10, 8, 1, 0).timestamp())
    engine = make_engine(
        MemorySource(
            base_config(),
            {
                "alice": tenant_config(
                    "alice", search_interval=600, max_search_interval=600
                )
            },
        ),
        clock=clock,
    )
    engine.open()
    stock(engine, {"bike": []})
    await run(engine)
    tenant = engine.tenants["alice"]
    handle = tenant.marketplaces["demo"]
    quota = engine.quota_of(handle)
    assert quota is not None and engine.quotas.used(quota, "demo", clock.now) == 1
    key = ("alice", "search:bike:demo")
    assert engine.schedule.due_time(key) == clock.now + 600
    # half used: intervals stretch
    engine.quotas.spend(quota, "demo", clock.now, 2)
    [timer] = [t for t in engine.schedule.timers("alice") if t.kind == "search"]
    assert timer.next_run(clock.now) == clock.now + 600 * 2
    # used up: no search until the next day, said once
    engine.quotas.spend(quota, "demo", clock.now)
    assert timer.next_run(clock.now) == engine.quotas.period_end(quota, clock.now)
    marketplace = engine.instances(QuotaMarketplace)[0]
    marketplace.calls.clear()
    engine.search_now("alice")
    await engine.drain()
    assert marketplace.calls == []
    assert engine.schedule.due_time(key) == engine.quotas.period_end(quota, clock.now)
    await engine.stop()


async def test_a_daily_digest_is_sent_at_its_time() -> None:
    clock = FakeClock(datetime(2026, 10, 8, 7, 0).timestamp())
    base = base_config(
        notification={
            "phone": {"type": "demo", "demo_token": "t", "digest_at": "08:00"}
        }
    )
    engine = make_engine(
        MemorySource(base, {"alice": tenant_config("alice")}), clock=clock
    )
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})
    await run(engine)
    # the first digest job only starts the channel's window: nothing yet
    assert [t for _, t in DemoChannel.sent_to] == ["Found 1 new bike from demo"]
    assert (
        engine.schedule.due_time(("alice", "digest:08:00"))
        == datetime(2026, 10, 8, 8, 0).timestamp()
    )
    clock.now = datetime(2026, 10, 8, 8, 0, 1).timestamp()
    engine.tick()
    await engine.drain()
    assert DemoChannel.sent_to[-1] == (
        "alice",
        "AI Marketplace Monitor daily digest: 1 match",
    )
    # once
    engine.schedule.add(engine.schedule.get(("alice", "digest:08:00")), clock.now)  # type: ignore[arg-type]
    engine.tick()
    await engine.drain()
    assert len(DemoChannel.sent_to) == 2
    await engine.stop()


async def test_stop_lets_jobs_finish_and_closes_what_the_engine_opened(
    tmp_path: Path,
) -> None:
    from aimm_core.engine import FileSource

    (tmp_path / "config.toml").write_text(
        '[marketplace.demo]\nsearch_city = "houston"\n[item.bike]\nsearch_phrases = "bike"\n'
        '[user]\n[storage.local]\npath = "data.db"\n'
    )
    engine = Engine(FileSource(tmp_path / "config.toml"), EngineOptions(**FAST))
    engine.open()
    store = engine.store
    # the database is next to the base config
    assert isinstance(store, SqliteStore) and store.path == str(tmp_path / "data.db")
    await engine.start()
    await engine.drain()
    await engine.stop()
    with pytest.raises(RuntimeError, match="not open"):
        _ = engine.store
    # the timers' next runs are kept for the next start
    reopened = SqliteStore(path=tmp_path / "data.db")
    assert reopened.schedule_get("default", "search:bike:demo") is not None
    reopened.close()


def test_a_given_store_is_left_open() -> None:
    store = MemoryStore()
    engine = make_engine(
        MemorySource({**base_config(), **tenant_config()}), store=store
    )
    engine.open()
    engine.close()
    store.cache_set("x", "k", 1)  # still usable
    assert store.cache_get("x", "k") == 1


def test_status_candidates_are_capped_per_item() -> None:
    from aimm_core.engine.pipeline import STATUS_MAX_PER_ITEM, status_candidates

    now = 1_000_000.0
    found = status_candidates(
        [
            EvaluationRecord.from_listing(
                demo_listing(str(n)), item="bike", stage=NOTIFIED, now=now - 60 * n
            )
            for n in range(STATUS_MAX_PER_ITEM + 3)
        ],
        now,
    )
    # the most recent ones
    assert [r.id for r in found["demo"]] == [str(n) for n in range(STATUS_MAX_PER_ITEM)]


async def test_a_change_found_after_a_digest_cutoff_is_dated_at_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock(datetime(2026, 10, 8, 8, 0, 30).timestamp())
    cutoff = datetime(2026, 10, 8, 8, 0).timestamp()
    base = base_config(
        notification={
            "phone": {"type": "demo", "demo_token": "t", "digest_at": "08:00"}
        }
    )
    engine = make_engine(
        MemorySource(base, {"alice": tenant_config("alice")}), clock=clock
    )
    engine.open()
    tenant = engine.tenants["alice"]
    record_evaluation(
        tenant.store,
        EvaluationRecord.from_listing(
            demo_listing("1"), item="bike", stage=NOTIFIED, now=clock.now - 7200
        ),
    )
    # the channel received yesterday's digest
    tenant.store.state_set("digest/phone", cutoff - 86400)
    cutoffs: List[Any] = []

    def check_status(
        self: DemoMarketplace, records: List[EvaluationRecord], as_of: Any
    ) -> int:
        cutoffs.append(as_of)
        records[0].state = SOLD
        return 1

    monkeypatch.setattr(DemoMarketplace, "check_status", check_status)
    stock(engine, {"bike": []})
    await run(engine)
    # the digest job checked the status as of its cutoff, and the change is dated at it
    assert cutoffs == [cutoff]
    [record] = decided(engine, "alice").values()
    assert (record.state, record.state_changed) == (SOLD, cutoff)
    assert DemoChannel.sent_to[-1] == (
        "alice",
        "AI Marketplace Monitor daily digest: 1 match",
    )
    await engine.stop()


def test_digest_timers_follow_config_changes() -> None:
    clock = FakeClock(datetime(2026, 10, 8, 9, 0).timestamp())
    source = MemorySource(
        base_config(
            notification={
                "phone": {"type": "demo", "demo_token": "t", "digest_at": "08:00"}
            }
        ),
        {"alice": tenant_config("alice")},
    )
    engine = make_engine(source, clock=clock)
    engine.open()

    def names() -> List[str]:
        return sorted(
            t.name for t in engine.schedule.timers("alice") if t.kind == "digest"
        )

    assert names() == ["digest:08:00"]
    source.base["notification"]["phone"]["digest_at"] = "20:00"
    engine.sync()
    assert names() == ["digest:20:00"]
    assert engine.store.schedule_get("alice", "digest:08:00") is None
    del source.base["notification"]["phone"]["digest_at"]
    engine.sync()
    assert names() == []
    engine.close()


async def test_jobs_of_removed_tenants_are_dropped_and_timers_survive_failures() -> (
    None
):
    source = MemorySource(base_config(), {"alice": tenant_config("alice")})
    engine = make_engine(source)
    engine.open()
    # a job of a tenant removed while aimm was stopped is dropped by the cleaner
    engine.store.enqueue("decide", "gone", {})
    engine.enqueue("clean", SHARED, {})
    await run(engine)
    assert engine.store.queue_count(tenant="gone") == 0
    # a removed tenant gets no new jobs
    assert engine.enqueue("decide", "gone", {}) is None
    # a timer whose firing fails is tried again, not lost
    [timer] = [t for t in engine.schedule.timers("alice") if t.kind == "search"]
    engine.schedule.add(timer, engine.clock.time())
    real = engine.enqueue

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("store down")

    engine.enqueue = broken  # type: ignore[method-assign]
    engine.tick()
    engine.enqueue = real  # type: ignore[method-assign]
    assert timer.key in engine.schedule
    await engine.stop()


def test_a_notified_listing_is_not_decided_again_after_a_config_change() -> None:
    from aimm_core.engine.pipeline import reconsider

    engine = make_engine(MemorySource(base_config(), {"alice": tenant_config("alice")}))
    engine.open()
    tenant = engine.tenants["alice"]
    item, market = (
        tenant.config.item_targets["bike"]["demo"],
        tenant.config.marketplace["demo"],
    )
    listing = demo_listing("1")
    now = engine.clock.time()
    tenant.store.state_set("changed/bike", now)
    old = EvaluationRecord.from_listing(
        listing, item="bike", stage=NOTIFIED, now=now - 60
    )
    assert not reconsider(tenant, old, listing, item, market, now)
    old.stage = "rejected"
    assert reconsider(tenant, old, listing, item, market, now)
    engine.close()


def test_a_broken_base_config_stops_the_engine_unless_it_may_open_anyway(
    tmp_path: Path,
) -> None:
    from aimm_core.engine import FileSource

    base = tmp_path / "config.toml"
    base.write_text("[marketplace\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Error parsing"):
        Engine(FileSource(base), EngineOptions(**FAST), store=None).open()
    engine = Engine(
        FileSource(base),
        EngineOptions(
            **FAST,
            open_broken_base=True,
            store_defaults={"path": str(tmp_path / "a.db")},
        ),
    )
    engine.open()
    assert "Error parsing" in engine.errors["base"][1] and engine.tenants == {}
    engine.close()
