"""The default store: one SQLite database, on Python's own ``sqlite3``.

Options (``[storage.<name>]``): ``path``, the database file. A local aimm keeps it next to its
config (``aimm.db``); without a path, the database is in memory.

One connection is shared by every thread, behind a lock, so the database is used by one engine
process at a time.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Dict, List, Mapping, Sequence, Tuple

from ..utils import hilight
from .base import (
    CLAIMED,
    FAILED,
    READY,
    QueueEntry,
    StorageConfig,
    Store,
    StoreError,
    dumps,
    loads,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (
    tenant TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    expire_at REAL,
    tag TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    created REAL NOT NULL,
    PRIMARY KEY (tenant, key)
);
CREATE INDEX IF NOT EXISTS cache_tag ON cache (tag);
CREATE INDEX IF NOT EXISTS cache_owner ON cache (owner, created);
CREATE TABLE IF NOT EXISTS evaluations (
    tenant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    listing_id TEXT NOT NULL,
    item TEXT NOT NULL,
    time REAL NOT NULL,
    stage TEXT NOT NULL,
    expire_at REAL,
    record TEXT NOT NULL,
    PRIMARY KEY (tenant, marketplace, listing_id, item)
);
CREATE INDEX IF NOT EXISTS evaluations_time ON evaluations (tenant, time);
CREATE TABLE IF NOT EXISTS queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    queue TEXT NOT NULL,
    tenant TEXT NOT NULL,
    payload TEXT NOT NULL,
    key TEXT NOT NULL DEFAULT '',
    run TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    available_at REAL NOT NULL,
    lease_until REAL NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS queue_claim ON queue (queue, state, available_at);
CREATE INDEX IF NOT EXISTS queue_run ON queue (run);
CREATE TABLE IF NOT EXISTS schedule (
    tenant TEXT NOT NULL,
    timer TEXT NOT NULL,
    next_run REAL NOT NULL,
    PRIMARY KEY (tenant, timer)
);
CREATE TABLE IF NOT EXISTS state (
    tenant TEXT NOT NULL,
    key TEXT NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (tenant, key)
);
"""

# the columns of a queue entry, in QueueEntry's terms
_QUEUE_COLUMNS = (
    "id, queue, tenant, payload, attempts, run, key, state, available_at, error"
)
# the order in which jobs are claimed
_QUEUE_ORDER = "ORDER BY available_at, id"


def _where(conditions: Sequence[Tuple[str, Any]]) -> Tuple[str, List[Any]]:
    """A WHERE clause of the conditions whose value is not None, and its parameters."""
    used = [(sql, value) for sql, value in conditions if value is not None]
    if not used:
        return "", []
    return " WHERE " + " AND ".join(sql for sql, _ in used), [
        value for _, value in used
    ]


def _entry(row: Sequence[Any]) -> QueueEntry:
    return QueueEntry(
        id=row[0],
        queue=row[1],
        tenant=row[2],
        payload=loads(row[3]),
        attempts=row[4],
        run=row[5],
        key=row[6],
        state=row[7],
        available_at=row[8],
        error=row[9],
    )


@dataclass
class SqliteStorageConfig(StorageConfig):
    # the database file; relative to the base config
    path: str | None = None

    def handle_path(self: "SqliteStorageConfig") -> None:
        if self.path is not None and not isinstance(self.path, str):
            raise ValueError(f"Storage {hilight(self.name)} path must be a string.")


class SqliteStore(Store):
    name = "sqlite"
    config_class = SqliteStorageConfig
    # the store of a [storage.*] section that names none
    is_default: ClassVar[bool] = True

    def __init__(
        self: "SqliteStore", path: str | Path | None = None, **options: Any
    ) -> None:
        super().__init__(**options)
        self.path = str(Path(path).expanduser()) if path else ":memory:"
        self._lock = threading.RLock()
        try:
            if self.path != ":memory:":
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(
                self.path, check_same_thread=False, isolation_level=None
            )
            if self.path != ":memory:":
                self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
        except sqlite3.DatabaseError as e:
            raise StoreError(
                f"The aimm database {self.path} cannot be read ({e}). Move it away or delete "
                "it, then start aimm again: aimm starts with an empty database."
            ) from e

    def close(self: "SqliteStore") -> None:
        with self._lock:
            self._db.close()

    def recover(self: "SqliteStore") -> None:
        # one engine uses the database at a time: the jobs it claimed were left unfinished
        self._execute(f"UPDATE queue SET state = '{READY}' WHERE state = '{CLAIMED}'")

    def _execute(
        self: "SqliteStore", sql: str, params: Sequence[Any] = ()
    ) -> sqlite3.Cursor:
        with self._lock:
            return self._db.execute(sql, params)

    def _all(self: "SqliteStore", sql: str, params: Sequence[Any] = ()) -> List[Any]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    # --- caches -------------------------------------------------------------------------------

    def _live(self: "SqliteStore") -> Tuple[str, float]:
        return "(expire_at IS NULL OR expire_at > ?)", self.clock()

    def cache_get(self: "SqliteStore", tenant: str, key: str) -> Any:
        live, now = self._live()
        rows = self._all(
            f"SELECT value FROM cache WHERE tenant = ? AND key = ? AND {live}",
            (tenant, key, now),
        )
        return loads(rows[0][0]) if rows else None

    def cache_set(
        self: "SqliteStore",
        tenant: str,
        key: str,
        value: Any,
        *,
        expire: float | None = None,
        tag: str = "",
        owner: str = "",
    ) -> None:
        now = self.clock()
        self._execute(
            "INSERT OR REPLACE INTO cache (tenant, key, value, expire_at, tag, owner, created) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                tenant,
                key,
                dumps(value),
                None if expire is None else now + expire,
                tag,
                owner,
                now,
            ),
        )

    def cache_delete(self: "SqliteStore", tenant: str, key: str) -> bool:
        live, now = self._live()
        with self._lock:
            existed = bool(
                self._all(
                    f"SELECT 1 FROM cache WHERE tenant = ? AND key = ? AND {live}",
                    (tenant, key, now),
                )
            )
            self._execute(
                "DELETE FROM cache WHERE tenant = ? AND key = ?", (tenant, key)
            )
            return existed

    def cache_incr(
        self: "SqliteStore",
        tenant: str,
        key: str,
        by: int = 1,
        *,
        expire: float | None = None,
        tag: str = "",
    ) -> int:
        with self._lock:
            value = self.cache_get(tenant, key)
            if value is None:
                self.cache_set(tenant, key, by, expire=expire, tag=tag)
                return by
            value = int(value) + by
            self._execute(
                "UPDATE cache SET value = ? WHERE tenant = ? AND key = ?",
                (dumps(value), tenant, key),
            )
            return value

    def _cache_where(
        self: "SqliteStore",
        tenant: str | None,
        prefix: str | None,
        tag: str | None,
        owner: str | None = None,
        before: float | None = None,
    ) -> Tuple[str, List[Any]]:
        return _where(
            [
                ("tenant = ?", tenant),
                ("tag = ?", tag),
                ("owner = ?", owner),
                ("created < ?", before),
                ("substr(key, 1, ?) = ?", None if prefix is None else len(prefix)),
            ]
        )

    def cache_items(
        self: "SqliteStore",
        tenant: str,
        *,
        prefix: str | None = None,
        tag: str | None = None,
    ) -> List[Tuple[str, Any]]:
        where, params = self._cache_where(tenant, prefix, tag)
        if prefix is not None:
            params.append(prefix)
        live, now = self._live()
        rows = self._all(
            f"SELECT key, value FROM cache{where} AND {live} ORDER BY key",
            [*params, now],
        )
        return [(key, loads(value)) for key, value in rows]

    def cache_evict(
        self: "SqliteStore",
        tenant: str | None,
        *,
        tag: str | None = None,
        prefix: str | None = None,
        owner: str | None = None,
        before: float | None = None,
    ) -> int:
        where, params = self._cache_where(tenant, prefix, tag, owner, before)
        if prefix is not None:
            params.append(prefix)
        return self._execute(f"DELETE FROM cache{where}", params).rowcount

    def expire(self: "SqliteStore") -> int:
        now = self.clock()
        with self._lock:
            n = self._execute("DELETE FROM cache WHERE expire_at <= ?", (now,)).rowcount
            n += self._execute(
                "DELETE FROM evaluations WHERE expire_at <= ?", (now,)
            ).rowcount
            return n

    # --- evaluations --------------------------------------------------------------------------

    def evaluation_get(
        self: "SqliteStore", tenant: str, marketplace: str, listing_id: str, item: str
    ) -> Dict[str, Any] | None:
        live, now = self._live()
        rows = self._all(
            "SELECT record FROM evaluations WHERE tenant = ? AND marketplace = ? AND "
            f"listing_id = ? AND item = ? AND {live}",
            (tenant, marketplace, listing_id, item, now),
        )
        return loads(rows[0][0]) if rows else None

    def evaluation_put(
        self: "SqliteStore",
        tenant: str,
        record: Mapping[str, Any],
        *,
        expire_at: float | None = None,
    ) -> None:
        self._execute(
            "INSERT OR REPLACE INTO evaluations (tenant, marketplace, listing_id, item, time, "
            "stage, expire_at, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                tenant,
                str(record["marketplace"]),
                str(record["id"]),
                str(record["item"]),
                float(record.get("time") or 0),
                str(record.get("stage") or ""),
                expire_at,
                dumps(dict(record)),
            ),
        )

    def evaluation_query(
        self: "SqliteStore",
        tenant: str | None,
        *,
        item: str | None = None,
        marketplace: str | None = None,
        stage: str | None = None,
        since: float | None = None,
    ) -> List[Dict[str, Any]]:
        live, now = self._live()
        where, params = _where(
            [
                ("tenant = ?", tenant),
                ("item = ?", item),
                ("marketplace = ?", marketplace),
                ("stage = ?", stage),
                ("time >= ?", since),
            ]
        )
        clause = f"{where} AND {live}" if where else f" WHERE {live}"
        rows = self._all(
            f"SELECT tenant, record FROM evaluations{clause} ORDER BY time",
            [*params, now],
        )
        records = []
        for owner, text in rows:
            record = loads(text)
            if tenant is None:
                record["tenant"] = owner
            records.append(record)
        return records

    def evaluation_delete(
        self: "SqliteStore",
        tenant: str | None,
        *,
        marketplace: str | None = None,
        listing_id: str | None = None,
        item: str | None = None,
        before: float | None = None,
    ) -> int:
        where, params = _where(
            [
                ("tenant = ?", tenant),
                ("marketplace = ?", marketplace),
                ("listing_id = ?", listing_id),
                ("item = ?", item),
                ("time < ?", before),
            ]
        )
        return self._execute(f"DELETE FROM evaluations{where}", params).rowcount

    # --- queues -------------------------------------------------------------------------------

    def _claimable(self: "SqliteStore") -> str:
        return (
            f"((state = '{READY}' AND available_at <= ?) OR "
            f"(state = '{CLAIMED}' AND lease_until <= ?))"
        )

    def enqueue(
        self: "SqliteStore",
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
            if key and self._all(
                "SELECT 1 FROM queue WHERE queue = ? AND tenant = ? AND key = ? AND state IN "
                f"('{READY}', '{CLAIMED}')",
                (queue, tenant, key),
            ):
                return None
            cursor = self._execute(
                "INSERT INTO queue (queue, tenant, payload, key, run, state, available_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (queue, tenant, dumps(dict(payload)), key, run, READY, now + delay),
            )
            return cursor.lastrowid

    def claim(
        self: "SqliteStore",
        queue: str,
        *,
        lease: float,
        tenant: str | None = None,
    ) -> QueueEntry | None:
        now = self.clock()
        where, params = _where([("queue = ?", queue), ("tenant = ?", tenant)])
        with self._lock:
            rows = self._all(
                f"SELECT {_QUEUE_COLUMNS} FROM queue{where} AND {self._claimable()} "
                f"{_QUEUE_ORDER} LIMIT 1",
                [*params, now, now],
            )
            if not rows:
                return None
            entry = _entry(rows[0])
            self._execute(
                f"UPDATE queue SET state = '{CLAIMED}', lease_until = ? WHERE id = ?",
                (now + lease, entry.id),
            )
            entry.state = CLAIMED
            return entry

    def finish(self: "SqliteStore", entry_id: int) -> None:
        self._execute("DELETE FROM queue WHERE id = ?", (entry_id,))

    def retry(
        self: "SqliteStore",
        entry_id: int,
        *,
        delay: float,
        error: str = "",
        count: bool = True,
    ) -> None:
        self._execute(
            f"UPDATE queue SET state = '{READY}', available_at = ?, attempts = attempts + ?, "
            "error = CASE WHEN ? = '' THEN error ELSE ? END WHERE id = ?",
            (self.clock() + delay, 1 if count else 0, error, error, entry_id),
        )

    def give_up(self: "SqliteStore", entry_id: int, error: str = "") -> None:
        self._execute(
            f"UPDATE queue SET state = '{FAILED}', error = ?, attempts = attempts + 1 "
            "WHERE id = ?",
            (error, entry_id),
        )

    def queue_tenants(self: "SqliteStore", queue: str) -> List[str]:
        now = self.clock()
        rows = self._all(
            f"SELECT DISTINCT tenant FROM queue WHERE queue = ? AND {self._claimable()} "
            "ORDER BY tenant",
            (queue, now, now),
        )
        return [row[0] for row in rows]

    def queue_count(
        self: "SqliteStore",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        run: str | None = None,
    ) -> int:
        where, params = _where(
            [
                ("queue = ?", queue),
                ("tenant = ?", tenant),
                ("run = ?", run),
                (f"state IN ('{READY}', '{CLAIMED}') AND 1 = ?", 1),
            ]
        )
        return int(self._all(f"SELECT count(*) FROM queue{where}", params)[0][0])

    def queue_next(self: "SqliteStore", queue: str) -> float | None:
        rows = self._all(
            f"SELECT min(CASE WHEN state = '{READY}' THEN available_at ELSE lease_until END) "
            f"FROM queue WHERE queue = ? AND state IN ('{READY}', '{CLAIMED}')",
            (queue,),
        )
        return rows[0][0]

    def queue_entries(
        self: "SqliteStore",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        state: str | None = None,
    ) -> List[QueueEntry]:
        where, params = _where(
            [("queue = ?", queue), ("tenant = ?", tenant), ("state = ?", state)]
        )
        rows = self._all(
            f"SELECT {_QUEUE_COLUMNS} FROM queue{where} {_QUEUE_ORDER}", params
        )
        return [_entry(row) for row in rows]

    def queue_purge(
        self: "SqliteStore",
        tenant: str | None = None,
        *,
        queue: str | None = None,
        state: str | None = None,
    ) -> int:
        where, params = _where(
            [("tenant = ?", tenant), ("queue = ?", queue), ("state = ?", state)]
        )
        return self._execute(f"DELETE FROM queue{where}", params).rowcount

    # --- schedule -----------------------------------------------------------------------------

    def schedule_get(self: "SqliteStore", tenant: str, timer: str) -> float | None:
        rows = self._all(
            "SELECT next_run FROM schedule WHERE tenant = ? AND timer = ?",
            (tenant, timer),
        )
        return rows[0][0] if rows else None

    def schedule_set(
        self: "SqliteStore", tenant: str, timer: str, next_run: float
    ) -> None:
        self._execute(
            "INSERT OR REPLACE INTO schedule (tenant, timer, next_run) VALUES (?, ?, ?)",
            (tenant, timer, float(next_run)),
        )

    def schedule_delete(
        self: "SqliteStore", tenant: str, timer: str | None = None
    ) -> None:
        where, params = _where([("tenant = ?", tenant), ("timer = ?", timer)])
        self._execute(f"DELETE FROM schedule{where}", params)

    # --- state --------------------------------------------------------------------------------

    def state_get(self: "SqliteStore", tenant: str, key: str) -> Any:
        rows = self._all(
            "SELECT value FROM state WHERE tenant = ? AND key = ?", (tenant, key)
        )
        return loads(rows[0][0]) if rows else None

    def state_set(self: "SqliteStore", tenant: str, key: str, value: Any) -> None:
        self._execute(
            "INSERT OR REPLACE INTO state (tenant, key, value) VALUES (?, ?, ?)",
            (tenant, key, dumps(value)),
        )

    def state_delete(self: "SqliteStore", tenant: str, key: str) -> None:
        self._execute("DELETE FROM state WHERE tenant = ? AND key = ?", (tenant, key))
