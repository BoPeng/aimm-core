"""When timers fire: intervals, start_at, digests, the schedule, its store, and quotas."""

from __future__ import annotations

import random
from datetime import datetime

import pytest

from aimm_core.engine import MemorySource
from aimm_core.engine.schedule import (
    DEFAULT_SEARCH_INTERVAL,
    MAX_STRETCH,
    Quotas,
    Schedule,
    Timer,
    next_daily,
    next_interval,
    next_start_at,
)
from aimm_core.marketplaces.base import Quota
from aimm_core.testing import FakeClock, MemoryStore
from tests.engine_util import base_config, make_engine, tenant_config


def at(*args: int) -> float:
    return datetime(*args).timestamp()  # type: ignore[arg-type]


def test_the_next_search_is_between_the_two_intervals() -> None:
    rng = random.Random(1)
    for _ in range(50):
        assert 100 + 600 <= next_interval(100, 600, 900, rng) <= 100 + 900
    # without a maximum, up to half again as long; without an interval, the default
    assert 600 <= next_interval(0, 600, None, rng) <= 900
    assert (
        DEFAULT_SEARCH_INTERVAL
        <= next_interval(0, None, None, rng)
        <= DEFAULT_SEARCH_INTERVAL * 1.5
    )
    # a maximum below the interval is the interval
    assert next_interval(0, 600, 300, rng) == 600
    assert next_interval(0, 600, 600, rng, stretch=3) == 1800


@pytest.mark.parametrize(
    ("now", "patterns", "expected"),
    [
        (at(2026, 10, 8, 9, 0), ["10:30"], at(2026, 10, 8, 10, 30)),
        (at(2026, 10, 8, 11, 0), ["10:30"], at(2026, 10, 9, 10, 30)),
        (at(2026, 10, 8, 10, 30), ["10:30"], at(2026, 10, 9, 10, 30)),  # after, not at
        (at(2026, 10, 8, 9, 0), ["10:30:15"], at(2026, 10, 8, 10, 30, 15)),
        (at(2026, 10, 8, 9, 20), ["*:15"], at(2026, 10, 8, 10, 15)),
        (at(2026, 10, 8, 9, 10), ["*:15:30"], at(2026, 10, 8, 9, 15, 30)),
        (at(2026, 10, 8, 9, 10, 40), ["*:*:30"], at(2026, 10, 8, 9, 11, 30)),
        (at(2026, 10, 8, 9, 0), ["22:00", "*:30"], at(2026, 10, 8, 9, 30)),
    ],
)
def test_start_at_times(now: float, patterns: list, expected: float) -> None:
    assert next_start_at(now, patterns) == expected


def test_the_next_digest_is_the_next_daily_time() -> None:
    assert next_daily(at(2026, 10, 8, 7, 0), "08:00") == at(2026, 10, 8, 8, 0)
    assert next_daily(at(2026, 10, 8, 8, 0), "08:00") == at(2026, 10, 9, 8, 0)


def test_the_schedule_fires_timers_in_order() -> None:
    schedule = Schedule()
    a, b, c = (Timer("t", name, "search") for name in "abc")
    schedule.add(b, 20)
    schedule.add(a, 10)
    schedule.add(c, 30)
    assert schedule.next_due() == 10 and len(schedule) == 3
    assert [t.name for t in schedule.pop_due(20)] == ["a", "b"]
    # adding again replaces the timer's time
    schedule.add(c, 5)
    assert schedule.next_due() == 5 and schedule.due_time(("t", "c")) == 5
    assert [t.name for t in schedule.pop_due(100)] == ["c"]
    assert schedule.next_due() is None
    # held while paused, then due on resume
    schedule.hold(a)
    assert schedule.get(("t", "a")) is a and ("t", "a") not in schedule
    assert [t.name for t in schedule.release(50, "t")] == ["a"]
    assert schedule.due_time(("t", "a")) == 50
    schedule.add(Timer("u", "x", "status"), 60)
    assert [t.name for t in schedule.remove("t")] == ["a"]
    assert [t.tenant for t in schedule.timers()] == ["u"]


def test_quotas_are_counted_per_period_in_the_shared_area() -> None:
    store = MemoryStore()
    quotas = Quotas(store.shared)
    quota = Quota(calls=10, period=100)
    assert quotas.used(quota, "demo", 150) == 0
    assert quotas.spend(quota, "demo", 150, 3) == 3
    assert quotas.stretch(quota, "demo", 150) == 1.0
    quotas.spend(quota, "demo", 160, 4)
    # 3 of 10 left: intervals are 0.5 / 0.3 times longer
    assert quotas.stretch(quota, "demo", 160) == pytest.approx(0.5 / 0.3)
    quotas.spend(quota, "demo", 170, 3)
    assert (
        quotas.exhausted(quota, "demo", 170)
        and quotas.stretch(quota, "demo", 170) == MAX_STRETCH
    )
    assert quotas.period_end(quota, 170) == 200
    # a new period starts afresh; a quota with a key is shared by every marketplace using it
    assert quotas.used(quota, "demo", 200) == 0
    shared = Quota(calls=10, period=100, key="app-1")
    quotas.spend(shared, "demo", 150)
    assert quotas.used(shared, "other", 150) == 1


def test_search_timers_fire_at_start_then_at_their_interval() -> None:
    clock = FakeClock(at(2026, 10, 8, 9, 0))
    store = MemoryStore()
    source = MemorySource(
        base_config(),
        {"alice": tenant_config("alice", search_interval=600, max_search_interval=900)},
    )
    engine = make_engine(source, store=store, clock=clock)
    engine.open()
    key = ("alice", "search:bike:demo")
    assert engine.schedule.due_time(key) == clock.now  # new: at once
    fired = engine.tick()
    assert [t.name for t in fired if t.tenant == "alice"] == ["search:bike:demo"]
    assert store.queue_count("search", tenant="alice") == 1
    due = engine.schedule.due_time(key)
    assert due is not None and clock.now + 600 <= due <= clock.now + 900
    # kept in the store
    assert store.schedule_get("alice", "search:bike:demo") == due
    # nothing more fires before it
    clock.advance(599)
    assert [t for t in engine.tick() if t.tenant == "alice"] == []
    # a timer that fires while its search is still queued does not queue it twice
    clock.now = due
    engine.tick()
    assert store.queue_count("search", tenant="alice") == 1
    engine.close()

    # a restart keeps the next run: nothing searches again at once
    clock.advance(10)
    again = make_engine(source, store=store, clock=clock)
    again.open()
    assert again.schedule.due_time(key) == store.schedule_get(
        "alice", "search:bike:demo"
    )
    assert again.schedule.due_time(key) > clock.now  # type: ignore[operator]
    again.close()

    # a changed item searches at once after a restart too
    source.set("alice", tenant_config("alice", search_interval=1200))
    changed = make_engine(source, store=store, clock=clock)
    changed.open()
    assert changed.schedule.due_time(key) == clock.now
    changed.close()


def test_start_at_and_digest_and_status_timers() -> None:
    clock = FakeClock(at(2026, 10, 8, 9, 0))
    base = base_config(
        notification={
            "phone": {"type": "demo", "demo_token": "t", "digest_at": "20:30"}
        }
    )
    source = MemorySource(
        base, {"alice": tenant_config("alice", start_at=["10:00", "*:45"])}
    )
    engine = make_engine(source, clock=clock, status_interval=3600)
    engine.open()
    names = sorted(t.name for t in engine.schedule.timers("alice"))
    assert names == ["digest:20:30", "search:bike:demo", "status"]
    assert engine.schedule.due_time(("alice", "status")) == clock.now + 3600
    engine.tick()
    assert engine.schedule.due_time(("alice", "search:bike:demo")) == at(
        2026, 10, 8, 9, 45
    )
    assert engine.schedule.due_time(("alice", "digest:20:30")) == at(
        2026, 10, 8, 20, 30
    )
    assert engine.store.queue_count("digest", tenant="alice") == 1
    # search now: at once, and only searches
    clock.advance(60)
    assert engine.search_now("alice") == ["search:bike:demo"]
    assert engine.schedule.due_time(("alice", "search:bike:demo")) == clock.now
    assert engine.search_now("alice", item="tv") == []
    engine.close()


def test_timers_of_a_paused_tenant_wait_for_resume() -> None:
    clock = FakeClock(at(2026, 10, 8, 9, 0))
    source = MemorySource(
        base_config(), {"alice": tenant_config("alice"), "bob": tenant_config("bob")}
    )
    engine = make_engine(source, clock=clock)
    engine.open()
    engine.pause("alice")
    engine.tick()
    assert engine.store.queue_count("search", tenant="alice") == 0
    assert engine.store.queue_count("search", tenant="bob") == 1
    clock.advance(3600)
    engine.resume("alice")
    engine.tick()
    assert engine.store.queue_count("search", tenant="alice") == 1
    engine.close()
