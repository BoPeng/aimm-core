"""The engine's schedule: when each timer fires next, and the marketplaces' quotas.

A timer belongs to a tenant (or to the engine, under ``SHARED``) and has a name:

- ``search:<item>:<marketplace>``: search an item in a marketplace, every ``search_interval``
  to ``max_search_interval`` seconds, or at the times of ``start_at``;
- ``digest:<HH:MM>``: send the user's daily digest;
- ``status``: check whether the tenant's notified listings sold;
- ``clean``: the engine's cache cleaner, under each marketplace's data policy.

All timers are entries of one ``Schedule``, a priority queue by due time, so that an engine
holds many tenants without a task for each timer. The engine keeps each timer's next run in
the store, so a restart does not run everything again.

The functions that compute a timer's next run take the time as an argument, so that they can
be tested with any clock.
"""

from __future__ import annotations

import heapq
import itertools
import random
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Protocol, Tuple

from ..marketplaces.base import Quota
from ..store import StoreScope

__all__ = [
    "DEFAULT_SEARCH_INTERVAL",
    "Clock",
    "Quotas",
    "Schedule",
    "Timer",
    "next_daily",
    "next_interval",
    "next_start_at",
]

# seconds between searches of an item that sets no search_interval
DEFAULT_SEARCH_INTERVAL = 30 * 60
# a quota running low stretches intervals at most this many times
MAX_STRETCH = 10.0
# from this share of a quota left, intervals are stretched
STRETCH_FROM = 0.5


class TimeSource(Protocol):
    """Something that tells the time, in epoch seconds: a ``Clock``, or a test's fake one."""

    def time(self: "TimeSource") -> float: ...


class Clock:
    """The engine's time: the real one. Tests use a fake one (``testing.FakeClock``)."""

    def time(self: "Clock") -> float:
        return time.time()


@dataclass
class Timer:
    """One timer of the schedule; see the module's documentation."""

    tenant: str
    name: str
    # what the timer does when it fires: "search", "digest", "status" or "clean"
    kind: str
    # what the job it starts needs (item and marketplace, user, ...)
    payload: Dict[str, Any] = field(default_factory=dict)
    # computes the next run from the time it fired
    next_run: Callable[[float], float] = field(
        default=lambda now: now + 3600, repr=False
    )
    # a hash of what the timer depends on: a timer whose config changed fires at once
    config_hash: str = ""

    @property
    def key(self: "Timer") -> Tuple[str, str]:
        return (self.tenant, self.name)


def next_interval(
    now: float,
    search_interval: int | None,
    max_search_interval: int | None,
    rng: random.Random | None = None,
    stretch: float = 1.0,
) -> float:
    """The next search: a random time between the two intervals from now.

    Without ``max_search_interval``, the interval varies up to half again as long.
    ``stretch`` multiplies both (a quota running low).
    """
    low = max(search_interval or DEFAULT_SEARCH_INTERVAL, 1)
    high = max(max_search_interval or int(low * 1.5), low)
    return now + (rng or random).uniform(low, high) * stretch


def _start_at_times(pattern: str, start: datetime) -> Iterable[datetime]:
    """The times matching one start_at pattern from ``start`` on, for a day or two."""
    parts = pattern.split(":")
    hour, minute = parts[0], parts[1]
    second = parts[2] if len(parts) == 3 else "00"
    base = start.replace(microsecond=0)
    if hour != "*" and minute != "*":
        # HH:MM[:SS], every day
        for day in range(3):
            yield (base + timedelta(days=day)).replace(
                hour=int(hour), minute=int(minute), second=int(second)
            )
    elif hour == "*" and minute != "*":
        # *:MM[:SS], every hour
        first = base.replace(minute=int(minute), second=int(second))
        for n in range(-1, 26):
            yield first + timedelta(hours=n)
    else:
        # *:*:SS, every minute
        first = base.replace(second=int(second))
        for n in range(-1, 62):
            yield first + timedelta(minutes=n)


def next_start_at(now: float, patterns: List[str]) -> float:
    """The next local time after ``now`` that matches one of the start_at patterns.

    A pattern is ``HH:MM[:SS]`` (every day), ``*:MM[:SS]`` (every hour) or ``*:*:SS`` (every
    minute).
    """
    start = datetime.fromtimestamp(now)
    found = [
        t.timestamp()
        for pattern in patterns
        for t in _start_at_times(pattern, start)
        if t.timestamp() > now
    ]
    if not found:
        raise ValueError(f"No time matches start_at {patterns}.")
    return min(found)


def next_daily(now: float, at: str) -> float:
    """The next local time ``HH:MM`` after ``now``."""
    return next_start_at(now, [at])


class Schedule:
    """The timers, in a priority queue by due time.

    A timer is replaced by adding it again under its key (tenant and name); the old entry is
    left in the heap and skipped when it comes up.
    """

    def __init__(self: "Schedule") -> None:
        self._heap: List[Tuple[float, int, Tuple[str, str]]] = []
        self._seq = itertools.count()
        # key -> (due, timer)
        self._timers: Dict[Tuple[str, str], Tuple[float, Timer]] = {}
        # timers that came due while their tenant (or the engine) was paused
        self.held: Dict[Tuple[str, str], Timer] = {}

    def __len__(self: "Schedule") -> int:
        """The number of timers scheduled (not those held)."""
        return len(self._timers)

    def __contains__(self: "Schedule", key: object) -> bool:
        """Whether a timer (by its key) is scheduled."""
        return key in self._timers

    def add(self: "Schedule", timer: Timer, due: float) -> None:
        """Schedule a timer (again) to fire at ``due``."""
        self.held.pop(timer.key, None)
        self._timers[timer.key] = (due, timer)
        heapq.heappush(self._heap, (due, next(self._seq), timer.key))

    def get(self: "Schedule", key: Tuple[str, str]) -> Timer | None:
        found = self._timers.get(key) or (None, self.held.get(key))
        return found[1]

    def due_time(self: "Schedule", key: Tuple[str, str]) -> float | None:
        found = self._timers.get(key)
        return None if found is None else found[0]

    def remove(self: "Schedule", tenant: str, name: str | None = None) -> List[Timer]:
        """Remove a timer, or every timer of a tenant; the timers removed."""
        keys = [
            k
            for k in [*self._timers, *self.held]
            if k[0] == tenant and (name is None or k[1] == name)
        ]
        removed = []
        for key in dict.fromkeys(keys):
            found = self._timers.pop(key, None)
            held = self.held.pop(key, None)
            timer = found[1] if found is not None else held
            if timer is not None:
                removed.append(timer)
        return removed

    def timers(self: "Schedule", tenant: str | None = None) -> List[Timer]:
        found = [t for _, t in self._timers.values()] + list(self.held.values())
        return [t for t in found if tenant is None or t.tenant == tenant]

    def next_due(self: "Schedule") -> float | None:
        """When the next timer is due; None if there is none."""
        while self._heap:
            due, _, key = self._heap[0]
            current = self._timers.get(key)
            if current is not None and current[0] == due:
                return due
            heapq.heappop(self._heap)
        return None

    def pop_due(self: "Schedule", now: float) -> List[Timer]:
        """The timers due at ``now``, earliest first, taken off the schedule."""
        fired: List[Timer] = []
        while True:
            due = self.next_due()
            if due is None or due > now:
                return fired
            _, _, key = heapq.heappop(self._heap)
            fired.append(self._timers.pop(key)[1])

    def hold(self: "Schedule", timer: Timer) -> None:
        """Keep a timer that came due while paused, to fire it on resume."""
        self.held[timer.key] = timer

    def release(self: "Schedule", now: float, tenant: str | None = None) -> List[Timer]:
        """Make the held timers (of a tenant) due at ``now``; the timers released."""
        released = [
            t for t in self.held.values() if tenant is None or t.tenant == tenant
        ]
        for timer in released:
            self.add(timer, now)
        return released


class Quotas:
    """How much of each marketplace quota is used, counted in the store's shared area.

    Periods are counted from the epoch: a day's quota is that of the UTC day. Every engine
    that shares the store shares the counts.
    """

    def __init__(self: "Quotas", store: StoreScope) -> None:
        self.store = store

    @staticmethod
    def key(quota: Quota, market_type: str) -> str:
        return quota.key or market_type

    def _window(self: "Quotas", quota: Quota, now: float) -> int:
        return int(now // quota.period)

    def used(self: "Quotas", quota: Quota, market_type: str, now: float) -> int:
        value = self.store.get(
            ("quota", self.key(quota, market_type), self._window(quota, now))
        )
        return int(value or 0)

    def spend(
        self: "Quotas", quota: Quota, market_type: str, now: float, calls: int = 1
    ) -> int:
        """Count calls; the number used in the period so far."""
        return self.store.incr(
            ("quota", self.key(quota, market_type), self._window(quota, now)),
            calls,
            expire=quota.period * 2,
            tag="quota",
        )

    def period_end(self: "Quotas", quota: Quota, now: float) -> float:
        return (self._window(quota, now) + 1) * quota.period

    def exhausted(self: "Quotas", quota: Quota, market_type: str, now: float) -> bool:
        return self.used(quota, market_type, now) >= quota.calls

    def stretch(self: "Quotas", quota: Quota, market_type: str, now: float) -> float:
        """How many times longer intervals are, as the quota runs low.

        1 while at least half of it is left; then up to MAX_STRETCH times, as what is left
        shrinks.
        """
        left = 1 - self.used(quota, market_type, now) / max(quota.calls, 1)
        if left >= STRETCH_FROM:
            return 1.0
        if left <= 0:
            return MAX_STRETCH
        return min(MAX_STRETCH, STRETCH_FROM / left)
