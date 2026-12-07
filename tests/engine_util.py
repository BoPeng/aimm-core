"""What the engine tests share: configs of demo providers, and an engine to run them."""

from __future__ import annotations

from typing import Any, Dict, Iterable

from ai_marketplace_monitor.engine import Engine, EngineOptions, MemorySource
from ai_marketplace_monitor.listing import Listing
from ai_marketplace_monitor.seller import Seller
from ai_marketplace_monitor.store import Store
from ai_marketplace_monitor.testing import DemoMarketplace, FakeClock, MemoryStore, demo_listing

# fast: no polling, short waits
FAST: Dict[str, Any] = {
    "poll_interval": 0,
    "notify_settle": 0.005,
    "retry_delay": 0.005,
    "idle_wait": 0.02,
}


def base_config(**sections: Any) -> Dict[str, Any]:
    """A base config: a demo marketplace in Houston, the demo AI and a demo channel."""
    base: Dict[str, Any] = {
        "marketplace": {"demo": {"search_city": "houston"}},
        "ai": {"demo": {}},
        "notification": {"phone": {"type": "demo", "demo_token": "t"}},
    }
    base.update(sections)
    return base


def tenant_config(user: str = "me", **item: Any) -> Dict[str, Any]:
    """A tenant: an item "bike" (search phrase "bike" unless given), and its user's chat."""
    return {
        "item": {"bike": {"search_phrases": "bike", **item}},
        "user": {"demo_chat": user},
    }


def make_engine(
    source: Any,
    store: Store | None = None,
    clock: FakeClock | None = None,
    **options: Any,
) -> Engine:
    return Engine(
        source,
        EngineOptions(**{**FAST, **options}),
        store=store or MemoryStore(),
        clock=clock,
    )


def single(config: Dict[str, Any] | None = None, **kwargs: Any) -> Engine:
    """An engine of one tenant ("default"), all its sections in the base config."""
    return make_engine(MemorySource(config or {**base_config(), **tenant_config()}), **kwargs)


def detailed(listing_id: str, title: str = "", **values: Any) -> Listing:
    """A listing as its page shows it: a description and a seller."""
    values.setdefault("description", "Good condition.")
    values.setdefault("seller", f"Seller {listing_id}")
    values.setdefault("seller_id", f"s{listing_id}")
    return demo_listing(listing_id, title or f"listing {listing_id}", **values)


def stock(engine: Engine, results: Dict[str, Iterable[Listing]], **details: Listing) -> None:
    """Fill every demo marketplace instance of the engine with search results and pages.

    A listing of the results without a page of its own gets a page (``detailed``), and each
    seller a profile.
    """
    for marketplace in engine.instances(DemoMarketplace):
        marketplace.results = {phrase: list(found) for phrase, found in results.items()}
        for found in results.values():
            for listing in found:
                marketplace.details.setdefault(listing.id, detailed(listing.id))
        marketplace.details.update(details)
        for page in marketplace.details.values():
            if page.seller_id:
                marketplace.sellers.setdefault(
                    page.seller_id,
                    Seller(
                        id=page.seller_id,
                        name="Pat",
                        joined_year=2010,
                        rating=4.9,
                        rating_count=40,
                    ),
                )


async def run(engine: Engine, timeout: float = 10) -> None:
    """Start the engine (if needed) and wait until it has nothing left to do."""
    if not engine._workers:
        await engine.start()
    await engine.drain(timeout)
