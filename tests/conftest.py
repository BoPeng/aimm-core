"""Fixtures for all tests, and the demo plugins they use.

The demo plugins are aimm's plugin SDK (``ai_marketplace_monitor.testing``): ``DemoMarketplace``
searches in-memory data, ``DemoAI`` answers from a list, ``DemoChannel`` records what it sends.
All three are installed as ``demo`` in every test. Each test has a store of its own, in
memory (``aimm_store``); ``aimm_cache`` is its shared area, and ``tenant_store`` a tenant's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List

import pytest

from ai_marketplace_monitor.store import StoreScope
from ai_marketplace_monitor.testing import (
    DemoAI,
    DemoAIConfig,
    DemoChannel,
    DemoItemConfig,
    DemoMarketItemCommonConfig,
    DemoMarketplace,
    DemoMarketplaceConfig,
    MemoryStore,
    demo_listing,
    install_demo_providers,
)

__all__ = [
    "DemoAI",
    "DemoAIConfig",
    "DemoChannel",
    "DemoItemConfig",
    "DemoMarketItemCommonConfig",
    "DemoMarketplace",
    "DemoMarketplaceConfig",
    "DemoUser",
    "demo_listing",
]


@pytest.fixture(autouse=True)
def demo_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The demo marketplace, AI service and channel are installed in every test."""
    install_demo_providers(monkeypatch)
    monkeypatch.delenv("DEMO_AI_KEY", raising=False)


@pytest.fixture
def aimm_store() -> Iterator[MemoryStore]:
    """A store of the test's own, in memory."""
    store = MemoryStore()
    yield store
    store.close()


@pytest.fixture
def aimm_cache(aimm_store: MemoryStore) -> StoreScope:
    """The shared area of the test's store: listings and sellers."""
    return aimm_store.shared


@pytest.fixture
def tenant_store(aimm_store: MemoryStore) -> StoreScope:
    """A tenant's part of the test's store: evaluations, counters, AI answers, digests."""
    return aimm_store.scope("me")


# --------------------------------------------------------------------------------- users


@dataclass
class DemoUser:
    """What channels and digests read of the [user] section: a stand-in for UserConfig.

    Who receives (``demo_chat``), the sections received (``notify_with``, all if None), and the
    delivery settings every channel shares. ``sections`` are the [notification.*] sections, by
    name.
    """

    name: str = "me"
    enabled: bool | None = None
    notify_with: List[str] | None = None
    demo_chat: str | None = None
    max_retries: int = 1
    retry_delay: int = 0
    rate_limit_enabled: bool = False
    instance_rate_limit: float = 1.0
    global_rate_limit: int = 10
    message_format: str | None = None
    with_description: int | None = None
    sections: Dict[str, Any] = field(default_factory=dict)

    def channels(self: "DemoUser") -> List[Any]:
        from ai_marketplace_monitor.channels import user_channels

        return user_channels(self, self.sections)
