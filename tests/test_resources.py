"""Plugin resources: what providers share while aimm runs (plugins.Resource, ResourcePool)."""

from __future__ import annotations

import threading
from typing import Any, ClassVar, List, Sequence, Type
from unittest.mock import MagicMock

import pytest

from aimm_core import plugins
from aimm_core.plugins import RESOURCES_GROUP, Provider, Resource, ResourcePool
from tests.conftest import DemoMarketplace
from tests.engine_util import single

# what the resources of a test did, in order: "start <name>", "stop <name>"
EVENTS: List[str] = []


class Counter:
    """A resource that records when it starts and stops."""

    name: ClassVar[str] = "test.counter"

    def __init__(self) -> None:
        self.started = 0

    def start(self) -> None:
        self.started += 1
        EVENTS.append(f"start {self.name}")

    def stop(self) -> None:
        EVENTS.append(f"stop {self.name}")


class Other(Counter):
    name: ClassVar[str] = "test.other"


class Impostor(Counter):
    """Another class that claims the counter's name."""


class Unstoppable(Counter):
    name: ClassVar[str] = "test.unstoppable"

    def stop(self) -> None:
        raise RuntimeError("stuck")


class Unstartable(Counter):
    name: ClassVar[str] = "test.unstartable"
    attempts = 0

    def start(self) -> None:
        Unstartable.attempts += 1
        raise RuntimeError("cannot start")


@pytest.fixture(autouse=True)
def events(monkeypatch: pytest.MonkeyPatch) -> List[str]:
    monkeypatch.setattr(Unstartable, "attempts", 0)
    EVENTS.clear()
    return EVENTS


def test_a_resource_class_is_a_resource() -> None:
    assert isinstance(Counter(), Resource)
    assert not isinstance(object(), Resource)


def test_a_resource_is_started_when_first_asked_for() -> None:
    pool = ResourcePool()
    assert "test.counter" not in pool
    counter = pool.get(Counter)
    assert counter.started == 1 and EVENTS == ["start test.counter"]
    assert pool.get(Counter) is counter  # once
    assert counter.started == 1
    assert "test.counter" in pool


def test_pools_share_nothing() -> None:
    assert ResourcePool().get(Counter) is not ResourcePool().get(Counter)


def test_one_name_is_one_class() -> None:
    pool = ResourcePool()
    pool.get(Counter)
    with pytest.raises(TypeError, match=r"test\.counter was started as Counter, not Impostor"):
        pool.get(Impostor)


def test_threads_start_a_resource_once() -> None:
    pool = ResourcePool()
    found: List[Any] = []
    threads = [threading.Thread(target=lambda: found.append(pool.get(Counter))) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({id(x) for x in found}) == 1 and EVENTS == ["start test.counter"]


def test_a_resource_that_fails_to_start_is_tried_again() -> None:
    pool = ResourcePool()
    for _ in range(2):
        with pytest.raises(RuntimeError, match="cannot start"):
            pool.get(Unstartable)
    assert Unstartable.attempts == 2 and "test.unstartable" not in pool


def test_stop_all_stops_the_last_started_first() -> None:
    logger = MagicMock()
    pool = ResourcePool(logger)
    pool.get(Counter)
    pool.get(Unstoppable)
    pool.get(Other)
    pool.stop_all()
    # the one that fails is logged, and the others are still stopped
    assert EVENTS[-2:] == ["stop test.other", "stop test.counter"]
    assert "test.unstoppable did not stop cleanly: stuck" in str(logger.warning.call_args)
    assert "test.counter" not in pool
    pool.stop_all()  # nothing left
    assert EVENTS[-1] == "stop test.counter"


class _Needy(DemoMarketplace):
    """A marketplace that uses a resource, which it reads from the pool when it needs it."""

    market_type = "needy"

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.pool: ResourcePool | None = None

    @classmethod
    def resources(cls: Type[_Needy]) -> Sequence[Type[Resource]]:
        return (Counter,)

    def use_resources(self, pool: ResourcePool) -> None:
        self.pool = pool


def test_a_provider_declares_its_resources_and_is_handed_the_pool() -> None:
    pool = ResourcePool()
    marketplace = _Needy("needy")
    pool.provide(marketplace)
    assert marketplace.pool is pool and "test.counter" in pool
    # a provider that needs none is handed the pool too, and starts nothing
    plain = DemoMarketplace()
    pool.provide(plain)
    assert EVENTS == ["start test.counter"]


def test_providers_need_no_resources_and_add_no_pages() -> None:
    assert Provider.resources() == () and Provider.web_pages() == ()
    Provider().use_resources(ResourcePool())


# ----------------------------------------------------------- resources of installed packages


def _registered(monkeypatch: pytest.MonkeyPatch, *classes: Any) -> None:
    """Make these classes the resources that installed packages register."""
    entries = []
    for cls in classes:
        entry = MagicMock(value=f"pkg:{getattr(cls, '__name__', cls)}")
        entry.name = getattr(cls, "name", "broken")
        if isinstance(cls, Exception):
            entry.load.side_effect = cls
        else:
            entry.load.return_value = cls
        entries.append(entry)

    def entry_points(group: str) -> List[Any]:
        return entries if group == RESOURCES_GROUP else []

    monkeypatch.setattr(plugins, "entry_points", entry_points)


def test_installed_resources_start_without_any_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _registered(monkeypatch, Counter, Other)
    pool = ResourcePool()
    pool.start_installed()
    assert EVENTS == ["start test.counter", "start test.other"]
    # a provider that declares one later gets the one started, not another
    assert pool.get(Counter).started == 1


def test_an_installed_resource_that_fails_is_logged_and_the_others_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registered(monkeypatch, ImportError("no module"), Unstartable, Other)
    logger = MagicMock()
    pool = ResourcePool(logger)
    pool.start_installed()
    assert "test.other" in pool and "test.unstartable" not in pool
    messages = [str(call) for call in logger.warning.call_args_list]
    assert any("no module" in m for m in messages) and any("cannot start" in m for m in messages)


def test_the_engine_runs_installed_resources_for_as_long_as_it_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _registered(monkeypatch, Counter)
    engine = single()
    engine.open()
    assert EVENTS == ["start test.counter"]
    engine.open()  # already open: not started again
    assert EVENTS == ["start test.counter"]
    engine.close()
    assert EVENTS[-1] == "stop test.counter"
