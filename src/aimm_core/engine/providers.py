"""The provider instances of an engine: one per identical section, shared by its tenants.

Two tenants whose ``[marketplace.ebay]`` sections are the same (the same options, the same
proxy) share one ``Marketplace`` instance; a tenant whose section differs gets its own. An
instance lives while a tenant uses it, and is stopped when the last one stops using it.

Plugin code is synchronous. The engine calls it in worker threads (``Handle.call``), one call
at a time for each instance unless its class says that is safe (``thread_safe``).
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import asdict, dataclass, field
from logging import Logger
from typing import Any, Callable, Dict, List, Set, TypeVar

from ..plugins import ResourcePool
from ..store import StoreScope
from ..utils import hash_dict, hilight

__all__ = ["Handle", "ProviderPool", "section_hash"]

T = TypeVar("T")

# the options of [monitor] that a marketplace uses: its proxy
PROXY_OPTIONS = ("proxy_server", "proxy_bypass", "proxy_username", "proxy_password")


def section_hash(config: Any) -> str:
    """What makes two sections the same, for sharing an instance and searches.

    The section's options, without ``request`` (free text) and, of the ``[monitor]`` options a
    marketplace section carries, only the proxy.
    """
    values = asdict(config)
    values.pop("request", None)
    # how often an item was searched is not an option
    values.pop("searched_count", None)
    monitor = values.pop("monitor_config", None)
    if monitor:
        values["proxy"] = {k: monitor.get(k) for k in PROXY_OPTIONS}
    return hash_dict(values)


@dataclass
class Handle:
    """A provider instance, with its lock and the tenants that use it."""

    key: str
    instance: Any
    # the tenants that use it
    users: Set[str] = field(default_factory=set)
    # one call at a time, unless the class is thread_safe
    lock: threading.Lock | None = None

    def call_sync(self: "Handle", fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Call a method of the instance from the current thread, under its lock."""
        if self.lock is None:
            return fn(*args, **kwargs)
        with self.lock:
            return fn(*args, **kwargs)

    async def call(
        self: "Handle", fn: Callable[..., T], *args: Any, **kwargs: Any
    ) -> T:
        """Call a method of the instance in a worker thread, under its lock."""
        return await asyncio.to_thread(self.call_sync, fn, *args, **kwargs)


class ProviderPool:
    """The engine's provider instances, by kind, class and section."""

    def __init__(
        self: "ProviderPool",
        store: StoreScope,
        resources: ResourcePool,
        logger: Logger | None = None,
    ) -> None:
        # the shared area of the store, given to every instance
        self.store = store
        self.resources = resources
        self.logger = logger
        self._handles: Dict[str, Handle] = {}
        self._lock = threading.Lock()

    def get(
        self: "ProviderPool",
        kind: str,
        cls: type,
        config: Any,
        make: Callable[[], Any],
        tenant: str,
    ) -> Handle:
        """The instance of a section for a tenant: an existing one, or one ``make`` makes.

        A new instance gets the store's shared area and its resources.
        """
        key = f"{kind}:{cls.__module__}.{cls.__qualname__}:{section_hash(config)}"
        with self._lock:
            handle = self._handles.get(key)
            if handle is None:
                instance = make()
                instance.store = self.store
                self.resources.provide(instance)
                handle = Handle(
                    key,
                    instance,
                    lock=(
                        None if getattr(cls, "thread_safe", False) else threading.Lock()
                    ),
                )
                self._handles[key] = handle
            handle.users.add(tenant)
            return handle

    def release(
        self: "ProviderPool", tenant: str, keep: Set[str] | None = None
    ) -> None:
        """A tenant no longer uses its instances, but those in ``keep``.

        An instance no tenant uses is stopped.
        """
        doomed: List[Handle] = []
        with self._lock:
            for key, handle in list(self._handles.items()):
                if tenant in handle.users and key not in (keep or set()):
                    handle.users.discard(tenant)
                if not handle.users:
                    doomed.append(self._handles.pop(key))
        for handle in doomed:
            self._stop(handle)

    def _stop(self: "ProviderPool", handle: Handle) -> None:
        stop = getattr(handle.instance, "stop", None)
        if stop is None:
            return
        try:
            stop()
        except Exception as e:
            if self.logger:
                self.logger.warning(
                    f"""{hilight("[Engine]", "fail")} {handle.key} did not stop cleanly: {e}"""
                )

    def handles(self: "ProviderPool") -> List[Handle]:
        with self._lock:
            return list(self._handles.values())

    def instances(self: "ProviderPool", cls: type) -> List[Any]:
        """The instances of a class (for tests and views)."""
        return [h.instance for h in self.handles() if isinstance(h.instance, cls)]

    def stop_all(self: "ProviderPool") -> None:
        with self._lock:
            handles = list(self._handles.values())
            self._handles.clear()
        for handle in handles:
            self._stop(handle)
