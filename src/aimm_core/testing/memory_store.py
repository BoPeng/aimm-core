"""A store that keeps everything in memory, for tests: a fake of the SQLite store.

Values are copied in and out as JSON, so that it behaves like a store on disk: a value read
is never the object that was written.
"""

from __future__ import annotations

import itertools
import threading
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Mapping, Tuple

from ..store.base import CLAIMED, FAILED, READY, QueueEntry, Store, dumps, loads


@dataclass
class _Entry:
    value: str
    expire_at: float | None
    tag: str
    owner: str
    created: float


@dataclass
class _Job:
    entry: QueueEntry
    lease_until: float = 0.0
    created: float = 0.0


class MemoryStore(Store):
    name = "memory"

    def __init__(self: "MemoryStore", **options: Any) -> None:
        super().__init__(**options)
        self._lock = threading.RLock()
        # (tenant, key) -> entry
        self._cache: Dict[Tuple[str, str], _Entry] = {}
        # (tenant, marketplace, listing id, item) -> (record as JSON, expire_at)
        self._evaluations: Dict[Tuple[str, str, str, str], Tuple[str, float | None]] = (
            {}
        )
        self._jobs: Dict[int, _Job] = {}
        self._ids = itertools.count(1)
        self._schedule: Dict[Tuple[str, str], float] = {}
        self._state: Dict[Tuple[str, str], str] = {}

    # --- caches -------------------------------------------------------------------------------

    def _live(self: "MemoryStore", entry: _Entry) -> bool:
        return entry.expire_at is None or entry.expire_at > self.clock()

    def cache_get(self: "MemoryStore", tenant: str, key: str) -> Any:
        with self._lock:
            entry = self._cache.get((tenant, key))
            return (
                loads(entry.value) if entry is not None and self._live(entry) else None
            )

    def cache_set(
        self: "MemoryStore",
        tenant: str,
        key: str,
        value: Any,
        *,
        expire: float | None = None,
        tag: str = "",
        owner: str = "",
    ) -> None:
        now = self.clock()
        with self._lock:
            self._cache[(tenant, key)] = _Entry(
                dumps(value), None if expire is None else now + expire, tag, owner, now
            )

    def cache_delete(self: "MemoryStore", tenant: str, key: str) -> bool:
        with self._lock:
            entry = self._cache.pop((tenant, key), None)
            return entry is not None and self._live(entry)

    def cache_incr(
        self: "MemoryStore",
        tenant: str,
        key: str,
        by: int = 1,
        *,
        expire: float | None = None,
        tag: str = "",
    ) -> int:
        with self._lock:
            entry = self._cache.get((tenant, key))
            if entry is None or not self._live(entry):
                self.cache_set(tenant, key, by, expire=expire, tag=tag)
                return by
            value = int(loads(entry.value) or 0) + by
            entry.value = dumps(value)
            return value

    def _matches(
        self: "MemoryStore",
        key: str,
        entry: _Entry,
        prefix: str | None,
        tag: str | None,
        owner: str | None = None,
        before: float | None = None,
    ) -> bool:
        return (
            (prefix is None or key.startswith(prefix))
            and (tag is None or entry.tag == tag)
            and (owner is None or entry.owner == owner)
            and (before is None or entry.created < before)
        )

    def cache_items(
        self: "MemoryStore",
        tenant: str,
        *,
        prefix: str | None = None,
        tag: str | None = None,
    ) -> List[Tuple[str, Any]]:
        with self._lock:
            return sorted(
                (key, loads(entry.value))
                for (t, key), entry in self._cache.items()
                if t == tenant
                and self._live(entry)
                and self._matches(key, entry, prefix, tag)
            )

    def cache_evict(
        self: "MemoryStore",
        tenant: str | None,
        *,
        tag: str | None = None,
        prefix: str | None = None,
        owner: str | None = None,
        before: float | None = None,
    ) -> int:
        with self._lock:
            doomed = [
                (t, key)
                for (t, key), entry in self._cache.items()
                if (tenant is None or t == tenant)
                and self._matches(key, entry, prefix, tag, owner, before)
            ]
            for name in doomed:
                del self._cache[name]
            return len(doomed)

    def expire(self: "MemoryStore") -> int:
        now = self.clock()
        with self._lock:
            doomed = [k for k, e in self._cache.items() if not self._live(e)]
            for k in doomed:
                del self._cache[k]
            records = [
                k
                for k, (_, at) in self._evaluations.items()
                if at is not None and at <= now
            ]
            for r in records:
                del self._evaluations[r]
            return len(doomed) + len(records)

    # --- evaluations --------------------------------------------------------------------------

    def evaluation_get(
        self: "MemoryStore", tenant: str, marketplace: str, listing_id: str, item: str
    ) -> Dict[str, Any] | None:
        with self._lock:
            found = self._evaluations.get((tenant, marketplace, listing_id, item))
            if found is None or (found[1] is not None and found[1] <= self.clock()):
                return None
            return loads(found[0])

    def evaluation_put(
        self: "MemoryStore",
        tenant: str,
        record: Mapping[str, Any],
        *,
        expire_at: float | None = None,
    ) -> None:
        key = (
            tenant,
            str(record["marketplace"]),
            str(record["id"]),
            str(record["item"]),
        )
        with self._lock:
            self._evaluations[key] = (dumps(dict(record)), expire_at)

    def _records(
        self: "MemoryStore", tenant: str | None, conditions: Mapping[str, Any]
    ) -> List[Tuple[Tuple[str, str, str, str], Dict[str, Any], float | None]]:
        found = []
        for key, (text, expire_at) in self._evaluations.items():
            t, marketplace, listing_id, item = key
            if tenant is not None and t != tenant:
                continue
            record = loads(text)
            wanted = {
                "marketplace": marketplace,
                "listing_id": listing_id,
                "item": item,
                "stage": record.get("stage"),
            }
            if any(
                conditions.get(name) is not None and conditions[name] != value
                for name, value in wanted.items()
            ):
                continue
            found.append((key, record, expire_at))
        return found

    def evaluation_query(
        self: "MemoryStore",
        tenant: str | None,
        *,
        item: str | None = None,
        marketplace: str | None = None,
        stage: str | None = None,
        since: float | None = None,
    ) -> List[Dict[str, Any]]:
        now = self.clock()
        with self._lock:
            found = self._records(
                tenant, {"item": item, "marketplace": marketplace, "stage": stage}
            )
        records = []
        for key, record, expire_at in found:
            if expire_at is not None and expire_at <= now:
                continue
            if since is not None and float(record.get("time") or 0) < since:
                continue
            if tenant is None:
                record["tenant"] = key[0]
            records.append(record)
        records.sort(key=lambda r: float(r.get("time") or 0))
        return records

    def evaluation_delete(
        self: "MemoryStore",
        tenant: str | None,
        *,
        marketplace: str | None = None,
        listing_id: str | None = None,
        item: str | None = None,
        before: float | None = None,
    ) -> int:
        with self._lock:
            found = self._records(
                tenant,
                {"marketplace": marketplace, "listing_id": listing_id, "item": item},
            )
            doomed = [
                key
                for key, record, _ in found
                if before is None or float(record.get("time") or 0) < before
            ]
            for key in doomed:
                del self._evaluations[key]
            return len(doomed)

    # --- queues -------------------------------------------------------------------------------

    def _claimable(self: "MemoryStore", job: _Job, now: float) -> bool:
        entry = job.entry
        if entry.state == READY:
            return entry.available_at <= now
        return entry.state == CLAIMED and job.lease_until <= now

    def _unfinished(self: "MemoryStore", job: _Job) -> bool:
        return job.entry.state in (READY, CLAIMED)

    def enqueue(
        self: "MemoryStore",
        queue: str,
        tenant: str,
        payload: Mapping[str, Any],
        *,
        key: str = "",
        run: str = "",
        delay: float = 0,
    ) -> int | None:
        now = self.clock()
        with self._lock:
            if key and any(
                j.entry.queue == queue
                and j.entry.tenant == tenant
                and j.entry.key == key
                and self._unfinished(j)
                for j in self._jobs.values()
            ):
                return None
            entry_id = next(self._ids)
            self._jobs[entry_id] = _Job(
                QueueEntry(
                    id=entry_id,
                    queue=queue,
                    tenant=tenant,
                    payload=loads(dumps(dict(payload))),
                    run=run,
                    key=key,
                    available_at=now + delay,
                ),
                created=now,
            )
            return entry_id

    def _order(self: "MemoryStore", job: _Job) -> Tuple[float, int]:
        return (job.entry.available_at, job.entry.id)

    def claim(
        self: "MemoryStore",
        queue: str,
        *,
        lease: float,
        tenant: str | None = None,
    ) -> QueueEntry | None:
        now = self.clock()
        with self._lock:
            jobs = sorted(
                (
                    j
                    for j in self._jobs.values()
                    if j.entry.queue == queue
                    and (tenant is None or j.entry.tenant == tenant)
                    and self._claimable(j, now)
                ),
                key=self._order,
            )
            if not jobs:
                return None
            job = jobs[0]
            job.entry.state = CLAIMED
            job.lease_until = now + lease
            return replace(job.entry, payload=loads(dumps(job.entry.payload)))

    def finish(self: "MemoryStore", entry_id: int) -> None:
        with self._lock:
            self._jobs.pop(entry_id, None)

    def retry(
        self: "MemoryStore",
        entry_id: int,
        *,
        delay: float,
        error: str = "",
        count: bool = True,
    ) -> None:
        with self._lock:
            job = self._jobs.get(entry_id)
            if job is None:
                return
            job.entry.state = READY
            job.entry.available_at = self.clock() + delay
            job.entry.error = error or job.entry.error
            if count:
                job.entry.attempts += 1

    def give_up(self: "MemoryStore", entry_id: int, error: str = "") -> None:
        with self._lock:
            job = self._jobs.get(entry_id)
            if job is not None:
                job.entry.state = FAILED
                job.entry.error = error
                job.entry.attempts += 1

    def queue_tenants(self: "MemoryStore", queue: str) -> List[str]:
        now = self.clock()
        with self._lock:
            return sorted(
                {
                    j.entry.tenant
                    for j in self._jobs.values()
                    if j.entry.queue == queue and self._claimable(j, now)
                }
            )

    def queue_count(
        self: "MemoryStore",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        run: str | None = None,
    ) -> int:
        with self._lock:
            return sum(
                1
                for j in self._jobs.values()
                if self._unfinished(j)
                and (queue is None or j.entry.queue == queue)
                and (tenant is None or j.entry.tenant == tenant)
                and (run is None or j.entry.run == run)
            )

    def queue_next(self: "MemoryStore", queue: str) -> float | None:
        with self._lock:
            times = [
                j.entry.available_at if j.entry.state == READY else j.lease_until
                for j in self._jobs.values()
                if j.entry.queue == queue and self._unfinished(j)
            ]
            return min(times) if times else None

    def queue_entries(
        self: "MemoryStore",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        state: str | None = None,
    ) -> List[QueueEntry]:
        with self._lock:
            jobs = sorted(
                (
                    j
                    for j in self._jobs.values()
                    if (queue is None or j.entry.queue == queue)
                    and (tenant is None or j.entry.tenant == tenant)
                    and (state is None or j.entry.state == state)
                ),
                key=self._order,
            )
            return [
                replace(j.entry, payload=loads(dumps(j.entry.payload))) for j in jobs
            ]

    def queue_purge(
        self: "MemoryStore",
        tenant: str | None = None,
        *,
        queue: str | None = None,
        state: str | None = None,
    ) -> int:
        with self._lock:
            doomed = [
                i
                for i, j in self._jobs.items()
                if (tenant is None or j.entry.tenant == tenant)
                and (queue is None or j.entry.queue == queue)
                and (state is None or j.entry.state == state)
            ]
            for i in doomed:
                del self._jobs[i]
            return len(doomed)

    # --- schedule -----------------------------------------------------------------------------

    def schedule_get(self: "MemoryStore", tenant: str, timer: str) -> float | None:
        with self._lock:
            return self._schedule.get((tenant, timer))

    def schedule_set(
        self: "MemoryStore", tenant: str, timer: str, next_run: float
    ) -> None:
        with self._lock:
            self._schedule[(tenant, timer)] = float(next_run)

    def schedule_delete(
        self: "MemoryStore", tenant: str, timer: str | None = None
    ) -> None:
        with self._lock:
            for key in [
                k for k in self._schedule if k[0] == tenant and timer in (None, k[1])
            ]:
                del self._schedule[key]

    # --- state --------------------------------------------------------------------------------

    def state_get(self: "MemoryStore", tenant: str, key: str) -> Any:
        with self._lock:
            return loads(self._state.get((tenant, key)))

    def state_set(self: "MemoryStore", tenant: str, key: str, value: Any) -> None:
        with self._lock:
            self._state[(tenant, key)] = dumps(value)

    def state_delete(self: "MemoryStore", tenant: str, key: str) -> None:
        with self._lock:
            self._state.pop((tenant, key), None)
