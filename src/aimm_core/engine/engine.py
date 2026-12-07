"""The engine: one asyncio loop that runs the searches, evaluations and notifications of tenants.

The engine owns what tenants can share: the registries' provider instances (one per identical
section, ``ProviderPool``), the plugins' resources (``ResourcePool``), the store and its shared
area of public listing data, the marketplaces' quotas, and one schedule of every tenant's
timers. Each tenant owns its configuration, timers, evaluations, notifications and log.

How work flows:

- A ``ConfigSource`` gives the base config and the tenants' layers; ``sync`` builds each tenant
  that is new or changed and removes those that are gone, and the watcher calls it every
  ``poll_interval`` seconds. Only what changed is rescheduled or rebuilt: a timer whose
  sections did not change keeps its next run, and identical sections keep their instances.
- The scheduler (``tick``) fires the timers that are due; a timer puts a job on a stage's
  queue in the store. Each stage has its own workers (``EngineOptions.concurrency``), which
  claim jobs from the tenants in turn (``next_job``), so that one large configuration cannot
  starve the others. Jobs are kept in the store: a restart resumes them.
- Plugin calls run in worker threads, one at a time for each instance unless it is
  ``thread_safe`` (``providers.Handle``).

``pause`` and ``resume`` apply to the engine or to one tenant; ``stop`` lets the jobs being
done finish, then stops the instances, the resources and the store.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Tuple

from ..config import Config
from ..control import MonitorControl
from ..marketplaces.base import ItemConfig, MarketplaceConfig, Quota, resolve_option
from ..plugins import ResourcePool
from ..redact import redact
from ..store import (
    SHARED,
    QueueEntry,
    Store,
    StoreError,
    environment_storage,
    open_storage,
    storage_section,
)
from ..utils import hash_dict, hilight
from . import pipeline
from .providers import Handle, ProviderPool
from .schedule import (
    Clock,
    Quotas,
    Schedule,
    Timer,
    TimeSource,
    next_daily,
    next_interval,
    next_start_at,
)
from .sources import (
    ConfigSource,
    Snapshot,
    check_tenant_sections,
    monitor_settings,
    tenant_config_data,
)
from .tenant import Tenant

__all__ = ["DEFAULT_CONCURRENCY", "Engine", "EngineOptions"]

# workers of each stage
DEFAULT_CONCURRENCY: Dict[str, int] = {
    "search": 2,
    "seen": 2,
    "quick": 2,
    "details": 4,
    "full": 4,
    "evaluate": 4,
    "decide": 2,
    "notify": 2,
    "digest": 1,
    "status": 1,
    "clean": 1,
}


@dataclass
class EngineOptions:
    """How an engine runs; the host's choices, not the tenants'."""

    # workers of each stage, over DEFAULT_CONCURRENCY; 0 stops a stage
    concurrency: Dict[str, int] = field(default_factory=dict)
    # seconds a worker has a job before another may take it (a worker that died)
    lease: float = 600.0
    # tries of a job before it is given up, and the wait before the first retry (doubled after)
    max_attempts: int = 3
    retry_delay: float = 60.0
    # seconds a search page's results are reused by identical searches of other tenants
    search_reuse: float = 60.0
    # seconds a notification waits for the rest of its search before looking again
    notify_settle: float = 2.0
    # seconds between reads of the configuration source; 0: only when sync is called
    poll_interval: float = 2.0
    # seconds between status checks of each tenant's notified listings, and cache cleanings
    status_interval: float = 12 * 60 * 60
    clean_interval: float = 60 * 60
    # the longest a worker or the scheduler sleeps before looking again
    idle_wait: float = 1.0
    # seconds stop waits for the jobs being done
    stop_timeout: float = 30.0
    # options of the store used where its [storage.*] section does not set them, e.g. the
    # path of the local SQLite database
    store_defaults: Dict[str, Any] = field(default_factory=dict)
    # open even when the base config cannot be read, with the default store (its
    # [storage.*] section is unknown) and the error in ``errors``, so that a web UI can show
    # and fix it; the store stays the default until the engine is opened again
    open_broken_base: bool = False

    def workers(self: "EngineOptions", stage: str) -> int:
        return self.concurrency.get(stage, DEFAULT_CONCURRENCY.get(stage, 1))


class Engine:
    """See the module's documentation."""

    def __init__(
        self: "Engine",
        source: ConfigSource,
        options: EngineOptions | None = None,
        *,
        store: Store | None = None,
        clock: TimeSource | None = None,
        logger: Logger | None = None,
    ) -> None:
        self.source = source
        self.options = options or EngineOptions()
        self.clock = clock or Clock()
        self.logger = logger or logging.getLogger("aimm")
        # the store: given, or opened from the base config's [storage.*] section by open()
        self._store = store
        self._owns_store = store is None
        self.control = MonitorControl()
        self.tenants: Dict[str, Tenant] = {}
        # why each tenant could not be built, by tenant (with the version that failed)
        self.errors: Dict[str, Tuple[str, str]] = {}
        self.schedule = Schedule()
        self.resources = ResourcePool(self.logger)
        # searches and listing pages being read, shared by the tenants that ask at once
        self.inflight: Dict[Tuple[str, ...], asyncio.Future] = {}
        self.quotas: Quotas
        self.pool: ProviderPool
        self._opened = False
        self._stopping = False
        self._tasks: List[asyncio.Task] = []
        self._workers: List[asyncio.Task] = []
        self._events: Dict[str, asyncio.Event] = {}
        self._wake = asyncio.Event()
        self._stopped = asyncio.Event()
        # the tenant each stage served last (see next_job)
        self._turn: Dict[str, str] = {}
        # jobs being done
        self._busy = 0
        self._quota_cache: Dict[str, Quota | None] = {}

    @property
    def store(self: "Engine") -> Store:
        if self._store is None:
            raise RuntimeError("The engine is not open.")
        return self._store

    # --- starting and stopping ----------------------------------------------------------------

    def _open_store(self: "Engine", snapshot: Snapshot) -> Store:
        """The store of the base config's [storage.*] section, else the environment's, else SQLite."""
        sections = snapshot.base.get("storage") or {}
        configs = [storage_section(name, values) for name, values in sections.items()]
        configs = [c for c in configs if c.enabled is not False]
        if len(configs) > 1:
            raise ValueError(
                "The base config has several storage sections: the engine uses one."
            )
        config = configs[0] if configs else environment_storage(self.logger)
        defaults = dict(self.options.store_defaults)
        path = getattr(config, "path", None)
        base = getattr(self.source, "base_path", None)
        if isinstance(path, str) and not Path(path).expanduser().is_absolute() and base:
            # a relative database path is next to the base config
            config.path = str(Path(base).parent / path)  # type: ignore[union-attr]
        return open_storage(config, defaults=defaults)

    def open(self: "Engine", recover: bool = True) -> None:
        """Open the store and build the tenants, without running anything (``start`` does).

        ``recover`` puts back the jobs a previous run left claimed (``Store.recover``); a
        command that runs beside an engine (``aimm check``) does not.
        """
        if self._opened:
            return
        if self._store is None:
            snapshot = self.source.snapshot()
            if snapshot.error is not None:
                if not self.options.open_broken_base:
                    raise ValueError(snapshot.error)
                self.logger.warning(
                    f"""{hilight("[Config]", "fail")} The base config cannot be read: the default store is used until aimm restarts."""
                )
                snapshot = Snapshot()
            self._store = self._open_store(snapshot)
        self.store.clock = self.clock.time
        if recover:
            self.store.recover()
        self.quotas = Quotas(self.store.shared)
        self.pool = ProviderPool(self.store.shared, self.resources, self.logger)
        self._opened = True
        self._add_engine_timers()
        self.sync()

    async def start(self: "Engine") -> None:
        """Open the engine, and start its workers, scheduler and watcher."""
        self.open()
        self._stopping = False
        self._stopped.clear()
        for stage in pipeline.STAGES:
            self._events[stage] = asyncio.Event()
            for _ in range(self.options.workers(stage)):
                self._workers.append(asyncio.create_task(self._worker(stage)))
        self._tasks.append(asyncio.create_task(self._scheduler()))
        if self.options.poll_interval > 0:
            self._tasks.append(asyncio.create_task(self._watcher()))

    def request_stop(self: "Engine") -> None:
        """Ask ``run`` to stop (e.g. on a signal)."""
        self._stopped.set()

    async def run(self: "Engine") -> None:
        """Start, and run until ``request_stop``; then stop."""
        await self.start()
        try:
            await self._stopped.wait()
        finally:
            await self.stop()

    async def stop(self: "Engine") -> None:
        """Stop: let the jobs being done finish, then release everything.

        Jobs that do not finish within ``stop_timeout`` are cancelled; they are claimed in the
        store, and done again when the engine starts next.
        """
        self._stopping = True
        self._stopped.set()
        for task in self._tasks:
            task.cancel()
        self._wake.set()
        for event in self._events.values():
            event.set()
        if self._workers:
            _, pending = await asyncio.wait(
                self._workers, timeout=self.options.stop_timeout
            )
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._workers.clear()
        self.close()

    def close(self: "Engine") -> None:
        """Release the instances, the resources and the store (``stop`` does it)."""
        if not self._opened:
            return
        self._opened = False
        self.pool.stop_all()
        self.resources.stop_all()
        if self._owns_store and self._store is not None:
            self._store.close()
            self._store = None

    # --- tenants ------------------------------------------------------------------------------

    def sync(self: "Engine") -> List[str]:
        """Read the configuration source; build new and changed tenants, remove the gone ones.

        Returns the tenants that were added, changed or removed. A tenant whose new config is
        not valid keeps running its previous one (the error is logged once, and kept in
        ``errors``).
        """
        snapshot = self.source.snapshot()
        if snapshot.error is not None:
            self._report("base", snapshot.error, snapshot.error)
            return []
        try:
            settings = monitor_settings(snapshot.base)
        except ValueError as e:
            self._report("base", str(e), str(e))
            return []
        self.errors.pop("base", None)
        changed = []
        for name in snapshot.tenants:
            version = snapshot.version(name)
            current = self.tenants.get(name)
            if current is not None and current.version == version:
                # e.g. a broken config was put back as it was: the error is gone
                self.errors.pop(name, None)
                continue
            if self.errors.get(name, ("", ""))[0] == version:
                continue  # still the config that failed
            try:
                tenant = self._build(name, snapshot, settings, version)
            except Exception as e:
                self._report(name, str(e), version)
                continue
            self.errors.pop(name, None)
            self._install(tenant, current)
            changed.append(name)
        for name in [n for n in self.tenants if n not in snapshot.tenants]:
            self.remove_tenant(name)
            changed.append(name)
        for name in [
            n for n in self.errors if n != "base" and n not in snapshot.tenants
        ]:
            del self.errors[name]
        return changed

    def _report(self: "Engine", name: str, error: str, version: str) -> None:
        if self.errors.get(name, ("", ""))[0] == version:
            return
        self.errors[name] = (version, error)
        what = (
            "The base config"
            if name == "base"
            else f"The config of tenant {hilight(name)}"
        )
        self.logger.error(
            f"""{hilight("[Config]", "fail")} {what} is not valid:\n\n{hilight(error, "fail")}\n\nPlease fix it; aimm reads it again as soon as it changes."""
        )

    def _build(
        self: "Engine", name: str, snapshot: Snapshot, settings: Any, version: str
    ) -> Tenant:
        """A tenant from its layers, checked; raises ValueError if it is not valid."""
        layers = snapshot.tenants[name]
        if layers.error is not None:
            raise ValueError(layers.error)
        check_tenant_sections(name, layers.data, settings)
        logger = self.logger.getChild(name)
        config = Config.from_dict(tenant_config_data(snapshot.base, layers), logger)
        tenant = Tenant(name, config, version, self.store.scope(name), logger)
        old = self.tenants.get(name)
        if old is not None:
            tenant.control = old.control
        tenant.attach(self.pool, self.logger)
        return tenant

    def _install(self: "Engine", tenant: Tenant, old: Tenant | None) -> None:
        """Run a new or changed tenant: its timers, and its instances replacing the old."""
        self.tenants[tenant.name] = tenant
        if old is not None:
            self.pool.release(tenant.name, keep=tenant.handle_keys())
        self._quota_cache.clear()
        now = self.clock.time()
        timers = {t.name: t for t in self._tenant_timers(tenant)}
        for timer in self.schedule.timers(tenant.name):
            if timer.name not in timers:
                self.schedule.remove(tenant.name, timer.name)
                self.store.schedule_delete(tenant.name, timer.name)
                tenant.store.state_delete(f"timer/{timer.name}")
        for timer in timers.values():
            self._add_timer(timer, tenant.store.state_get(f"timer/{timer.name}"), now)
        self.logger.info(
            f"""{hilight("[Engine]", "succ")} {"Updated" if old else "Added"} tenant {hilight(tenant.name)}: {len(tenant.targets())} search(es)."""
        )
        self._wake.set()

    def _add_timer(self: "Engine", timer: Timer, stored_hash: Any, now: float) -> None:
        """Schedule a timer: at its stored next run, or now if it is new or changed."""
        scope = self.store.scope(timer.tenant)
        stored = self.store.schedule_get(timer.tenant, timer.name)
        if stored_hash == timer.config_hash and stored is not None:
            due = self.schedule.due_time(timer.key) or stored
        else:
            if stored_hash is not None and timer.kind == "search":
                # decisions made under the old config are made again (pipeline.reconsider)
                scope.state_set(f"changed/{timer.payload['item']}", now)
            scope.state_set(f"timer/{timer.name}", timer.config_hash)
            due = (
                now
                if timer.kind in ("search", "digest", "clean")
                else timer.next_run(now)
            )
            self.store.schedule_set(timer.tenant, timer.name, due)
        if timer.key in self.schedule.held:
            self.schedule.hold(timer)
        else:
            self.schedule.add(timer, due)

    def remove_tenant(self: "Engine", name: str) -> None:
        """Stop running a tenant; its data stays in the store (its jobs are dropped)."""
        tenant = self.tenants.pop(name, None)
        if tenant is None:
            return
        self.schedule.remove(name)
        self.store.queue_purge(name)
        self.pool.release(name)
        self.logger.info(
            f"""{hilight("[Engine]", "info")} Removed tenant {hilight(name)}."""
        )

    # --- timers -------------------------------------------------------------------------------

    def quota_of(self: "Engine", handle: Handle) -> Quota | None:
        """The quota of a marketplace instance (``Marketplace.quota``), asked once."""
        if handle.key not in self._quota_cache:
            quota = getattr(handle.instance, "quota", None)
            self._quota_cache[handle.key] = quota() if callable(quota) else None
        return self._quota_cache[handle.key]

    def _search_next(
        self: "Engine",
        item_config: ItemConfig,
        marketplace_config: MarketplaceConfig,
        handle: Handle,
    ) -> Any:
        """The function computing a search timer's next run, the quota stretching it."""
        market_type = str(marketplace_config.market_type)

        def next_run(now: float) -> float:
            start_at = resolve_option("start_at", item_config, marketplace_config)
            if start_at:
                return next_start_at(now, start_at)
            quota = self.quota_of(handle)
            stretch = 1.0
            if quota is not None:
                if self.quotas.exhausted(quota, market_type, now):
                    return self.quotas.period_end(quota, now)
                stretch = self.quotas.stretch(quota, market_type, now)
            return next_interval(
                now,
                resolve_option("search_interval", item_config, marketplace_config),
                resolve_option("max_search_interval", item_config, marketplace_config),
                stretch=stretch,
            )

        return next_run

    def _tenant_timers(self: "Engine", tenant: Tenant) -> List[Timer]:
        """The timers of a tenant: its searches, its user's digests and its status check."""
        timers = []
        for item_config, marketplace_config in tenant.targets():
            handle = tenant.marketplaces[marketplace_config.name]
            timers.append(
                Timer(
                    tenant.name,
                    f"search:{item_config.name}:{marketplace_config.name}",
                    "search",
                    {"item": item_config.name, "marketplace": marketplace_config.name},
                    self._search_next(item_config, marketplace_config, handle),
                    Tenant.target_hash(item_config, marketplace_config),
                )
            )
        from ..digest import digest_times

        def daily(at: str) -> Callable[[float], float]:
            return lambda now: next_daily(now, at)

        if tenant.user is not None:
            for at in digest_times(tenant.user):
                timers.append(
                    Timer(
                        tenant.name,
                        f"digest:{at}",
                        "digest",
                        {},
                        daily(at),
                        hash_dict({"at": at}),
                    )
                )
        if tenant.marketplaces:
            interval = self.options.status_interval
            timers.append(
                Timer(
                    tenant.name,
                    "status",
                    "status",
                    {},
                    lambda now: now + interval,
                    "status",
                )
            )
        return timers

    def _add_engine_timers(self: "Engine") -> None:
        interval = self.options.clean_interval
        timer = Timer(SHARED, "clean", "clean", {}, lambda now: now + interval, "clean")
        self._add_timer(
            timer, self.store.state_get(SHARED, "timer/clean"), self.clock.time()
        )

    def tick(self: "Engine", now: float | None = None) -> List[Timer]:
        """Fire the timers that are due; the timers fired."""
        now = self.clock.time() if now is None else now
        fired = self.schedule.pop_due(now)
        for timer in fired:
            try:
                self._fire(timer, now)
            except Exception as e:
                # never lose a timer: try again later
                self.schedule.add(timer, now + self.options.retry_delay)
                self.logger.error(
                    f"""{hilight("[Schedule]", "fail")} Timer {timer.name} of {timer.tenant} failed: {e}"""
                )
        return fired

    def _fire(self: "Engine", timer: Timer, now: float) -> None:
        tenant = self.tenants.get(timer.tenant)
        if timer.tenant != SHARED and tenant is None:
            return
        if self.is_paused(tenant):
            # fired on resume
            self.schedule.hold(timer)
            return
        if timer.kind == "search" and tenant is not None:
            run = uuid.uuid4().hex
            self.enqueue("search", tenant, timer.payload, key=timer.name, run=run)
        elif timer.kind == "clean":
            self.enqueue("clean", SHARED, timer.payload, key=timer.name)
        else:
            self.enqueue(timer.kind, timer.tenant, timer.payload, key=timer.name)
        due = timer.next_run(now)
        self.schedule.add(timer, due)
        self.store.schedule_set(timer.tenant, timer.name, due)
        if timer.kind == "search" and tenant is not None:
            self._quota_notice(tenant, timer, now, due)

    def _quota_notice(
        self: "Engine", tenant: Tenant, timer: Timer, now: float, due: float
    ) -> None:
        """Say once per period that a marketplace's quota is used up."""
        handle = tenant.marketplaces.get(timer.payload["marketplace"])
        quota = self.quota_of(handle) if handle is not None else None
        if quota is None:
            return
        market_type = str(
            tenant.config.marketplace[timer.payload["marketplace"]].market_type
        )
        if not self.quotas.exhausted(quota, market_type, now):
            return
        window = int(now // quota.period)
        notice = f"quota-notice/{self.quotas.key(quota, market_type)}/{window}"
        if tenant.store.state_get(notice):
            return
        tenant.store.state_set(notice, True)
        tenant.logger.warning(
            f"""{hilight("[Schedule]", "fail")} The {market_type} quota of {quota.calls} calls is used up: searches wait until it is renewed."""
        )

    def search_now(
        self: "Engine",
        tenant: str,
        item: str | None = None,
        marketplace: str | None = None,
    ) -> List[str]:
        """Run a tenant's searches (of an item, in a marketplace) now; the timers fired."""
        now = self.clock.time()
        fired = []
        for timer in self.schedule.timers(tenant):
            if timer.kind != "search":
                continue
            if item is not None and timer.payload["item"] != item:
                continue
            if marketplace is not None and timer.payload["marketplace"] != marketplace:
                continue
            self.schedule.add(timer, now)
            fired.append(timer.name)
        self._wake.set()
        return fired

    # --- pausing ------------------------------------------------------------------------------

    def is_paused(self: "Engine", tenant: Tenant | str | None = None) -> bool:
        """Whether the engine, or a tenant, is paused."""
        if self.control.is_paused():
            return True
        if isinstance(tenant, str):
            tenant = self.tenants.get(tenant)
        return tenant is not None and tenant.control.is_paused()

    def pause(self: "Engine", tenant: str | None = None) -> None:
        """Pause the engine, or one tenant: no timer fires, no job starts."""
        (self.control if tenant is None else self.tenants[tenant].control).pause()

    def resume(self: "Engine", tenant: str | None = None) -> None:
        """Resume; the timers that came due while paused fire now."""
        (self.control if tenant is None else self.tenants[tenant].control).resume()
        now = self.clock.time()
        for timer in self.schedule.release(now, tenant):
            if self.is_paused(timer.tenant):
                self.schedule.hold(timer)
        self._wake.set()
        for event in self._events.values():
            event.set()

    # --- queues and workers -------------------------------------------------------------------

    def enqueue(
        self: "Engine",
        stage: str,
        tenant: Tenant | str,
        payload: Mapping[str, Any],
        *,
        run: str = "",
        key: str = "",
        delay: float = 0,
    ) -> int | None:
        """Put a job on a stage's queue, and wake its workers."""
        name = tenant if isinstance(tenant, str) else tenant.name
        if name != SHARED and name not in self.tenants:
            return None  # removed while one of its jobs was being done
        entry_id = self.store.enqueue(
            stage, name, payload, key=key, run=run, delay=delay
        )
        event = self._events.get(stage)
        if event is not None:
            event.set()
        return entry_id

    def next_job(self: "Engine", stage: str) -> QueueEntry | None:
        """Claim the next job of a stage, from the tenants in turn.

        The tenant after the one served last, of those with a claimable job (the engine's own
        jobs count as a tenant); paused tenants wait.
        """
        if self.control.is_paused():
            return None
        tenants = [
            t
            for t in self.store.queue_tenants(stage)
            if t == SHARED
            or (t in self.tenants and not self.tenants[t].control.is_paused())
        ]
        if not tenants:
            return None
        last = self._turn.get(stage)
        ordered = [t for t in tenants if last is None or t > last] + [
            t for t in tenants if last is not None and t <= last
        ]
        for name in ordered:
            entry = self.store.claim(stage, lease=self.options.lease, tenant=name)
            if entry is not None:
                self._turn[stage] = name
                return entry
        return None

    async def process(self: "Engine", stage: str, entry: QueueEntry) -> None:
        """Do one job: finish it, postpone it, or count a failed attempt."""
        self._busy += 1
        try:
            tenant = self.tenants.get(entry.tenant)
            if entry.tenant != SHARED and tenant is None:
                self.store.finish(entry.id)  # its tenant is gone
                return
            await pipeline.STAGES[stage](self, tenant, entry)
            self.store.finish(entry.id)
        except pipeline.Postpone as e:
            self.store.retry(entry.id, delay=e.delay, count=False)
        except StoreError:
            raise  # the store itself fails: nothing to record the failure in
        except Exception as e:
            attempts = entry.attempts + 1
            message = redact(f"{type(e).__name__}: {e}")
            log = self.logger if tenant is None else tenant.logger
            if attempts >= self.options.max_attempts:
                self.store.give_up(entry.id, message)
                log.error(
                    f"""{hilight("[Engine]", "fail")} Gave up the {stage} job {entry.payload} after {attempts} tries: {message}"""
                )
            else:
                delay = self.options.retry_delay * 2 ** (attempts - 1)
                self.store.retry(entry.id, delay=delay, error=message)
                log.warning(
                    f"""{hilight("[Engine]", "fail")} The {stage} job {entry.payload} failed ({message}); trying again in {delay:g} seconds."""
                )
        finally:
            self._busy -= 1

    async def _worker(self: "Engine", stage: str) -> None:
        event = self._events[stage]
        while not self._stopping:
            event.clear()
            try:
                entry = self.next_job(stage)
                if entry is not None:
                    await self.process(stage, entry)
                    continue
                timeout = self.options.idle_wait
                following = self.store.queue_next(stage)
                # a job that becomes claimable soon; one claimable now is a paused tenant's
                if following is not None and following > self.clock.time():
                    timeout = min(timeout, max(following - self.clock.time(), 0.005))
            except Exception as e:
                # the store failed: say so, and try again in a while (a job it could not
                # finish is claimed again when its lease runs out)
                self.logger.error(
                    f"""{hilight("[Engine]", "fail")} The {stage} stage failed: {e}"""
                )
                timeout = self.options.retry_delay
            try:
                await asyncio.wait_for(event.wait(), timeout)
            except asyncio.TimeoutError:
                pass

    async def _scheduler(self: "Engine") -> None:
        while not self._stopping:
            self._wake.clear()
            try:
                self.tick()
            except Exception as e:
                self.logger.error(f"""{hilight("[Schedule]", "fail")} {e}""")
            due = self.schedule.next_due()
            wait = 60.0 if due is None else max(due - self.clock.time(), 0)
            try:
                await asyncio.wait_for(self._wake.wait(), min(wait, 60.0))
            except asyncio.TimeoutError:
                pass

    async def _watcher(self: "Engine") -> None:
        while not self._stopping:
            await asyncio.sleep(self.options.poll_interval)
            try:
                self.sync()
            except Exception as e:
                self.logger.error(f"""{hilight("[Config]", "fail")} {e}""")

    # --- for hosts and tests ------------------------------------------------------------------

    async def drain(self: "Engine", timeout: float = 10.0) -> None:
        """Wait until no timer is due, every queue is empty and no job is being done.

        Raises TimeoutError, naming the jobs left, if that takes longer than ``timeout``.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        def due() -> bool:
            when = self.schedule.next_due()
            return (
                when is not None and when <= self.clock.time() and not self.is_paused()
            )

        while due() or self.store.queue_count() or self._busy:
            if loop.time() > deadline:
                left = [
                    (e.queue, e.tenant, e.state) for e in self.store.queue_entries()
                ]
                raise TimeoutError(f"The engine did not finish its jobs: {left}")
            await asyncio.sleep(0.005)

    def instances(self: "Engine", cls: type) -> List[Any]:
        """The provider instances of a class."""
        return self.pool.instances(cls)
