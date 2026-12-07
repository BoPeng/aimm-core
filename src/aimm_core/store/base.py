"""The store interface (``Store``), and a tenant's view of it (``StoreScope``)."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, fields
from typing import (
    Any,
    Callable,
    ClassVar,
    Dict,
    Iterator,
    List,
    Mapping,
    Tuple,
    Type,
)

from ..plugins import Provider
from ..utils import BaseConfig, hilight

# the tenant of the shared area: public listing data, quotas, plugins' own state
SHARED = "*"

# the states of a queue entry
READY = "ready"  # waiting to be claimed (from available_at)
CLAIMED = "claimed"  # a worker has it until lease_until; after that it is ready again
FAILED = "failed"  # given up: kept for inspection until the cleaner removes it


class StoreError(RuntimeError):
    """The store cannot be opened or used, with what to do about it."""


@dataclass
class QueueEntry:
    """A job on a stage's queue."""

    id: int
    queue: str
    tenant: str
    payload: Dict[str, Any]
    # tries that failed so far (a postponed job does not count)
    attempts: int = 0
    # the search run the job belongs to
    run: str = ""
    # a job with a key is not added again while one with the same key is unfinished
    key: str = ""
    state: str = READY
    available_at: float = 0.0
    error: str = ""


def key_text(key: Any) -> str:
    """A cache key as text: a string as it is, a tuple (or list) as JSON."""
    if isinstance(key, str):
        return key
    if isinstance(key, (tuple, list)):
        return json.dumps(list(key), separators=(",", ":"))
    raise TypeError(f"A cache key is a string or a tuple, not {type(key).__name__}.")


def key_prefix(prefix: Any) -> str:
    """The text every key starting with ``prefix`` starts with.

    A string prefix is itself; a tuple prefix matches the longer tuples that start with it,
    e.g. ``("counters",)`` matches ``("counters", "Search performed", "bike")``.
    """
    if isinstance(prefix, str):
        return prefix
    return key_text(prefix)[:-1] + ","


def key_value(text: str) -> Any:
    """A key as it was given: the tuple of a JSON key, else the string."""
    if text.startswith("["):
        try:
            value = json.loads(text)
        except ValueError:
            return text
        if isinstance(value, list):
            return tuple(value)
    return text


def dumps(value: Any) -> str:
    """A value as the store keeps it: JSON (tuples become lists)."""
    return json.dumps(value, separators=(",", ":"))


def loads(text: str | None) -> Any:
    return None if text is None else json.loads(text)


@dataclass
class StorageConfig(BaseConfig):
    """A ``[storage.<name>]`` section. A store adds its own options in a subclass."""

    # the store of the section (see plugins.Registry.resolve)
    provider: str | None = None

    def handle_provider(self: "StorageConfig") -> None:
        if self.provider is not None and not isinstance(self.provider, str):
            raise ValueError(f"Storage {hilight(self.name)} provider must be a string.")

    def options(self: "StorageConfig") -> Dict[str, Any]:
        """The store's own options: the fields a store's config class adds, set or not."""
        common = {f.name for f in fields(StorageConfig)}
        return {
            f.name: getattr(self, f.name) for f in fields(self) if f.name not in common
        }


class Store(Provider):
    """The base class of storage providers; see the module's documentation.

    Every method takes the tenant first (``SHARED`` for the shared area); where a method says
    that ``tenant`` may be None, None means every tenant. Values are anything JSON can hold.
    Times are epoch seconds, from ``clock``. A method that finds nothing returns None, an empty
    list or 0; only a store that cannot be used raises (``StoreError``).
    """

    # the name of the store, as a [storage.*] section's provider names it
    name: ClassVar[str] = ""
    # the options of its [storage.<name>] section
    config_class: ClassVar[Type[StorageConfig]] = StorageConfig
    # what to set for the engine to use this store without a [storage.*] section (e.g.
    # "AIMM_POSTGRES_URL"), for the warning when a store is installed but not set up
    environment_hint: ClassVar[str] = ""

    @classmethod
    def environment_options(cls: Type["Store"]) -> Dict[str, Any] | None:
        """The options of this store from the environment, if it should be used without a section.

        When the base config has no ``[storage.*]`` section, the engine uses the one installed
        store that returns options here (e.g. from ``AIMM_POSTGRES_URL``), else SQLite. None
        (the default) means it is used only through a section.
        """
        return None

    def __init__(self: "Store", **options: Any) -> None:
        """A store with the options of its ``[storage.<name>]`` section (``config_class``).

        Raises ValueError for an option the store does not have.
        """
        if options:
            raise ValueError(
                f"The {self.name} store has no option {', '.join(sorted(options))}."
            )
        # the time: the engine replaces it with its own clock (tests use a fake one)
        self.clock: Callable[[], float] = time.time

    def close(self: "Store") -> None:
        """Release the store; it is not used afterwards."""

    def recover(self: "Store") -> None:
        """Called when an engine starts, before it claims jobs.

        A store that one engine uses at a time puts back the jobs a previous run had claimed
        (it stopped before finishing them), so that they are done now rather than when their
        leases run out. A store shared by several engines does nothing: another engine may be
        working on them.
        """

    def scope(self: "Store", tenant: str) -> "StoreScope":
        """The store as one tenant (or the shared area) sees it."""
        return StoreScope(self, tenant)

    @property
    def shared(self: "Store") -> "StoreScope":
        """The shared area."""
        return self.scope(SHARED)

    # --- caches -------------------------------------------------------------------------------

    def cache_get(self: "Store", tenant: str, key: str) -> Any:
        """The value of a key, or None if there is none or it expired."""
        raise NotImplementedError

    def cache_set(
        self: "Store",
        tenant: str,
        key: str,
        value: Any,
        *,
        expire: float | None = None,
        tag: str = "",
        owner: str = "",
    ) -> None:
        """Set a key, kept ``expire`` seconds (forever if None).

        ``tag`` is the kind of entry, ``owner`` the marketplace type whose data it is.
        """
        raise NotImplementedError

    def cache_delete(self: "Store", tenant: str, key: str) -> bool:
        """Delete a key; whether it existed."""
        raise NotImplementedError

    def cache_incr(
        self: "Store",
        tenant: str,
        key: str,
        by: int = 1,
        *,
        expire: float | None = None,
        tag: str = "",
    ) -> int:
        """Add ``by`` to a number (0 if there is none) and return it.

        The expiry is set when the key is created and kept afterwards.
        """
        raise NotImplementedError

    def cache_items(
        self: "Store", tenant: str, *, prefix: str | None = None, tag: str | None = None
    ) -> List[Tuple[str, Any]]:
        """The keys and values that have not expired."""
        raise NotImplementedError

    def cache_evict(
        self: "Store",
        tenant: str | None,
        *,
        tag: str | None = None,
        prefix: str | None = None,
        owner: str | None = None,
        before: float | None = None,
    ) -> int:
        """Delete the entries that match every condition given; the number deleted.

        ``before`` matches entries set before that time; ``tenant`` None, every tenant's.
        """
        raise NotImplementedError

    def expire(self: "Store") -> int:
        """Delete every expired cache entry and evaluation; the number deleted."""
        raise NotImplementedError

    # --- evaluations --------------------------------------------------------------------------

    def evaluation_get(
        self: "Store", tenant: str, marketplace: str, listing_id: str, item: str
    ) -> Dict[str, Any] | None:
        """The record of a listing for an item, or None."""
        raise NotImplementedError

    def evaluation_put(
        self: "Store",
        tenant: str,
        record: Mapping[str, Any],
        *,
        expire_at: float | None = None,
    ) -> None:
        """Save a record, replacing the one of the same marketplace, id and item.

        The record has at least ``marketplace``, ``id``, ``item``, ``time`` and ``stage``.
        """
        raise NotImplementedError

    def evaluation_query(
        self: "Store",
        tenant: str | None,
        *,
        item: str | None = None,
        marketplace: str | None = None,
        stage: str | None = None,
        since: float | None = None,
    ) -> List[Dict[str, Any]]:
        """The records that have not expired and match every condition, oldest first.

        ``since`` matches records whose ``time`` is at least that. With ``tenant`` None, each
        record has the tenant it belongs to under ``"tenant"``.
        """
        raise NotImplementedError

    def evaluation_delete(
        self: "Store",
        tenant: str | None,
        *,
        marketplace: str | None = None,
        listing_id: str | None = None,
        item: str | None = None,
        before: float | None = None,
    ) -> int:
        """Delete the records that match every condition given; the number deleted."""
        raise NotImplementedError

    # --- queues -------------------------------------------------------------------------------

    def enqueue(
        self: "Store",
        queue: str,
        tenant: str,
        payload: Mapping[str, Any],
        *,
        key: str = "",
        run: str = "",
        delay: float = 0,
    ) -> int | None:
        """Add a job, claimable ``delay`` seconds from now; its id.

        None if it has a ``key`` and an unfinished job of the queue and tenant has it already.
        """
        raise NotImplementedError

    def claim(
        self: "Store",
        queue: str,
        *,
        lease: float,
        tenant: str | None = None,
    ) -> QueueEntry | None:
        """Take the oldest claimable job of a queue (of a tenant) for ``lease`` seconds.

        A job is claimable once it is available and not claimed, or its lease ran out. Two
        callers never get the same job while its lease lasts.
        """
        raise NotImplementedError

    def finish(self: "Store", entry_id: int) -> None:
        """Remove a job that is done."""
        raise NotImplementedError

    def retry(
        self: "Store",
        entry_id: int,
        *,
        delay: float,
        error: str = "",
        count: bool = True,
    ) -> None:
        """Put a job back, claimable ``delay`` seconds from now.

        ``count`` adds a failed attempt; a job that is only postponed does not count it.
        """
        raise NotImplementedError

    def give_up(self: "Store", entry_id: int, error: str = "") -> None:
        """Keep a job that failed for good, out of the queue."""
        raise NotImplementedError

    def queue_tenants(self: "Store", queue: str) -> List[str]:
        """The tenants with a claimable job in a queue, by name."""
        raise NotImplementedError

    def queue_count(
        self: "Store",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        run: str | None = None,
    ) -> int:
        """The number of unfinished (ready or claimed) jobs that match."""
        raise NotImplementedError

    def queue_next(self: "Store", queue: str) -> float | None:
        """When the next ready job of a queue becomes claimable (or a lease runs out)."""
        raise NotImplementedError

    def queue_entries(
        self: "Store",
        queue: str | None = None,
        *,
        tenant: str | None = None,
        state: str | None = None,
    ) -> List[QueueEntry]:
        """The jobs that match, in the order they would be claimed (for views and tests)."""
        raise NotImplementedError

    def queue_purge(
        self: "Store",
        tenant: str | None = None,
        *,
        queue: str | None = None,
        state: str | None = None,
    ) -> int:
        """Delete the jobs that match; the number deleted."""
        raise NotImplementedError

    # --- schedule -----------------------------------------------------------------------------

    def schedule_get(self: "Store", tenant: str, timer: str) -> float | None:
        """The next run of a timer, or None if it has none."""
        raise NotImplementedError

    def schedule_set(self: "Store", tenant: str, timer: str, next_run: float) -> None:
        raise NotImplementedError

    def schedule_delete(self: "Store", tenant: str, timer: str | None = None) -> None:
        """Forget a timer, or every timer of a tenant."""
        raise NotImplementedError

    # --- state --------------------------------------------------------------------------------

    def state_get(self: "Store", tenant: str, key: str) -> Any:
        raise NotImplementedError

    def state_set(self: "Store", tenant: str, key: str, value: Any) -> None:
        raise NotImplementedError

    def state_delete(self: "Store", tenant: str, key: str) -> None:
        raise NotImplementedError


@dataclass
class StoreScope:
    """The store as one tenant sees it: the tenant filled in, and keys that may be tuples.

    A key is a string or a tuple such as ``("listing-details", url)``.
    """

    store: Store
    tenant: str

    def now(self: "StoreScope") -> float:
        return self.store.clock()

    # --- caches -------------------------------------------------------------------------------

    def get(self: "StoreScope", key: Any, default: Any = None) -> Any:
        value = self.store.cache_get(self.tenant, key_text(key))
        return default if value is None else value

    def set(
        self: "StoreScope",
        key: Any,
        value: Any,
        expire: float | None = None,
        tag: str | None = None,
        owner: str = "",
    ) -> None:
        self.store.cache_set(
            self.tenant, key_text(key), value, expire=expire, tag=tag or "", owner=owner
        )

    def delete(self: "StoreScope", key: Any) -> bool:
        return self.store.cache_delete(self.tenant, key_text(key))

    def incr(
        self: "StoreScope",
        key: Any,
        by: int = 1,
        expire: float | None = None,
        tag: str = "",
    ) -> int:
        return self.store.cache_incr(
            self.tenant, key_text(key), by, expire=expire, tag=tag
        )

    def items(
        self: "StoreScope", prefix: Any = None, tag: str | None = None
    ) -> Iterator[Any]:
        found = self.store.cache_items(
            self.tenant, prefix=None if prefix is None else key_prefix(prefix), tag=tag
        )
        for key, value in found:
            yield key_value(key), value

    def evict(
        self: "StoreScope",
        tag: str | None = None,
        prefix: Any = None,
        owner: str | None = None,
        before: float | None = None,
    ) -> int:
        return self.store.cache_evict(
            self.tenant,
            tag=tag,
            prefix=None if prefix is None else key_prefix(prefix),
            owner=owner,
            before=before,
        )

    # --- evaluations --------------------------------------------------------------------------

    def evaluation_get(
        self: "StoreScope", marketplace: str, listing_id: str, item: str
    ) -> Dict[str, Any] | None:
        return self.store.evaluation_get(self.tenant, marketplace, listing_id, item)

    def evaluation_put(
        self: "StoreScope", record: Mapping[str, Any], expire_at: float | None = None
    ) -> None:
        self.store.evaluation_put(self.tenant, record, expire_at=expire_at)

    def evaluation_query(self: "StoreScope", **conditions: Any) -> List[Dict[str, Any]]:
        return self.store.evaluation_query(self.tenant, **conditions)

    def evaluation_delete(self: "StoreScope", **conditions: Any) -> int:
        return self.store.evaluation_delete(self.tenant, **conditions)

    # --- state --------------------------------------------------------------------------------

    def state_get(self: "StoreScope", key: str, default: Any = None) -> Any:
        value = self.store.state_get(self.tenant, key)
        return default if value is None else value

    def state_set(self: "StoreScope", key: str, value: Any) -> None:
        self.store.state_set(self.tenant, key, value)

    def state_delete(self: "StoreScope", key: str) -> None:
        self.store.state_delete(self.tenant, key)
