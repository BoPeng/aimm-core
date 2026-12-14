"""Fake providers for testing aimm and its plugins: a marketplace, an AI service, a channel.

They are aimm's plugin SDK (with ``store_contract``, the contract tests of stores): aimm's
tests and the first-party plugins use them.

``DemoMarketplace`` is a marketplace plugin as small as one can be: it searches in-memory data.
Tests fill in what it finds (``results``, ``details``, ``sellers``) and read what it was asked
(``calls``). ``DemoAI`` is an AI service that answers from ``answers`` (a rating by default) and
records each request. ``DemoChannel`` is a notification channel that records the messages it
sends in ``DemoChannel.sent``. ``install_demo_providers`` registers the three as ``demo``.
``FakeClock`` is a clock for the engine (and its store) that moves only when told to, and
``MemoryStore`` a store that keeps everything in memory.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from logging import Logger
from typing import Any, ClassVar, Dict, List, Sequence, Tuple, Type

from ..ai import AIBackend, AIConfig, ListingImage, supported_ai_backends
from ..channels import supported_channels
from ..listing import Listing
from ..marketplaces import supported_marketplaces
from ..marketplaces.base import (
    Fallback,
    ItemConfig,
    MarketItemCommonConfig,
    Marketplace,
    MarketplaceConfig,
    SearchPage,
    option,
    resolve_option,
)
from ..notification import CHANNEL, RECIPIENT, PushNotificationConfig, notification_field
from ..seller import Seller
from .memory_store import MemoryStore

__all__ = [
    "DEMO_URL",
    "DemoAI",
    "DemoAIConfig",
    "DemoChannel",
    "DemoItemConfig",
    "DemoMarketItemCommonConfig",
    "DemoMarketplace",
    "DemoMarketplaceConfig",
    "FakeClock",
    "MemoryStore",
    "demo_listing",
    "install_demo_providers",
]

DEMO_URL = "https://demo.example"


@dataclass
class DemoMarketItemCommonConfig(MarketItemCommonConfig):
    """An option of demo marketplaces only, in both marketplace and item sections."""

    location_type: ClassVar[str] = "demo"

    category: str | None = option(Fallback.TRUTHY)

    def handle_category(self: "DemoMarketItemCommonConfig") -> None:
        if self.category is not None and not isinstance(self.category, str):
            raise ValueError(f"Item {self.name} category must be a string.")


@dataclass
class DemoMarketplaceConfig(MarketplaceConfig, DemoMarketItemCommonConfig):
    pass


@dataclass
class DemoItemConfig(ItemConfig, DemoMarketItemCommonConfig):
    pass


def demo_listing(listing_id: str, title: str = "Road bike", **kwargs: Any) -> Listing:
    """A listing of the demo marketplace, as its search page shows it."""
    values: Dict[str, Any] = {
        "marketplace": "demo",
        "name": "",
        "id": listing_id,
        "title": title,
        "image": "",
        "price": "$100",
        "post_url": f"{DEMO_URL}/item/{listing_id}?ref=search",
        "location": "Houston, TX",
        "seller": "",
        "condition": "",
        "description": "",
    }
    values.update(kwargs)
    return Listing(**values)


class DemoMarketplace(Marketplace[DemoMarketplaceConfig, DemoItemConfig]):
    """A marketplace that searches in-memory data."""

    market_type = "demo"
    display_name = "Demo"
    type_description = "a marketplace for tests"
    config_class = DemoMarketplaceConfig
    item_config_class = DemoItemConfig
    search_page_delay = listing_page_delay = profile_page_delay = 0

    def __init__(self: "DemoMarketplace", name: str = "demo", *args: Any) -> None:
        super().__init__(name, *args)
        # what a search for a phrase shows, the listing pages by id, the seller profiles by id
        self.results: Dict[str, List[Listing]] = {}
        self.details: Dict[str, Listing] = {}
        self.sellers: Dict[str, Seller] = {}
        self.calls: List[str] = []

    @classmethod
    def get_config(cls: Type["DemoMarketplace"], **kwargs: Any) -> DemoMarketplaceConfig:
        return DemoMarketplaceConfig(**kwargs)

    @classmethod
    def get_item_config(cls: Type["DemoMarketplace"], **kwargs: Any) -> DemoItemConfig:
        return DemoItemConfig(**kwargs)

    def search_pages(self: "DemoMarketplace", item_config: DemoItemConfig) -> List[SearchPage]:
        cities = resolve_option("search_city", item_config, self.config) or [""]
        return [
            SearchPage(
                city=city,
                city_name=city.capitalize() or None,
                radius=None,
                phrase=phrase,
                url=f"{DEMO_URL}/search?city={city}&q={phrase}",
            )
            for city in cities
            for phrase in item_config.search_phrases
        ]

    def read_search_page(self: "DemoMarketplace", search: SearchPage) -> List[Listing]:
        self.calls.append(f"search {search.phrase}")
        return copy.deepcopy(self.results.get(search.phrase, []))

    def get_listing_details(
        self: "DemoMarketplace",
        post_url: str,
        item_config: DemoItemConfig,
        price: str | None = None,
        title: str | None = None,
    ) -> Tuple[Listing, bool]:
        cached = Listing.from_cache(post_url, self.store)
        if cached is not None and cached.seller_parsed:
            return cached, True
        listing_id = self.listing_id(post_url)
        self.calls.append(f"listing {listing_id}")
        if listing_id not in self.details:
            raise ValueError(f"No listing {listing_id}")
        details = copy.deepcopy(self.details[listing_id])
        details.seller_parsed = True
        details.to_cache(post_url, self.store)
        return details, False

    def read_seller_profile(
        self: "DemoMarketplace", seller_id: str, item_config: DemoItemConfig | None = None
    ) -> Seller:
        self.calls.append(f"seller {seller_id}")
        if seller_id not in self.sellers:
            raise ValueError("No seller profile found")
        return copy.deepcopy(self.sellers[seller_id])

    @classmethod
    def listing_url(cls: Type["DemoMarketplace"], listing_id: str) -> str:
        return f"{DEMO_URL}/item/{listing_id}"

    @classmethod
    def listing_id(cls: Type["DemoMarketplace"], listing: str) -> str:
        if listing.isdigit():
            return listing
        matched = re.match(re.escape(DEMO_URL) + r"/item/(\d+)", listing)
        return matched.group(1) if matched else ""

    @classmethod
    def seller_url(cls: Type["DemoMarketplace"], seller_id: str) -> str:
        return f"{DEMO_URL}/seller/{seller_id}"


@dataclass
class DemoAIConfig(AIConfig):
    """An AI section of the demo service: its key may come from DEMO_AI_KEY."""

    api_key_env: ClassVar[str | None] = "DEMO_AI_KEY"

    temperature: float | None = None


class DemoAI(AIBackend):
    """An AI service that answers from a list, without a network."""

    display_name = "Demo AI"
    type_description = "an AI service for tests"
    config_class = DemoAIConfig
    default_model = "demo-model"
    multiple_images = True

    def __init__(self: "DemoAI", config: AIConfig, logger: Logger | None = None) -> None:
        super().__init__(config, logger)
        # what the service answers, in order: a text, or an exception to raise; then the
        # default answer
        self.answers: List[Any] = []
        self.default_answer = "Rating 4: Good match."
        # each request: system, prompt, image, timeout, further images
        self.requests: List[Dict[str, Any]] = []
        self.connects = 0

    def connect(self: "DemoAI") -> None:
        if self.client is None:
            self.client = object()
            self.connects += 1

    def complete(
        self: "DemoAI",
        system: str,
        prompt: str,
        image: ListingImage | None = None,
        timeout: float | None = None,
        images: Sequence[ListingImage] = (),
    ) -> str:
        self.requests.append(
            {
                "system": system,
                "prompt": prompt,
                "image": image,
                "timeout": timeout,
                "images": list(images),
            }
        )
        answer = self.answers.pop(0) if self.answers else self.default_answer
        if isinstance(answer, Exception):
            raise answer
        return answer


@dataclass
class DemoChannel(PushNotificationConfig):
    """A push channel that records what it sends: (section name, title, message)."""

    notify_method = "demo"
    display_name = "Demo"
    required_fields: ClassVar[List[str]] = ["demo_token", "demo_chat"]
    sent: ClassVar[List[Tuple[str, str, str]]] = []
    # who received each message: (demo_chat, title)
    sent_to: ClassVar[List[Tuple[str | None, str]]] = []

    demo_token: str | None = notification_field(CHANNEL)
    demo_chat: str | None = notification_field(RECIPIENT)

    def send_message(
        self: "DemoChannel", title: str, message: str, logger: Logger | None = None
    ) -> bool:
        DemoChannel.sent.append((self.name, title, message))
        DemoChannel.sent_to.append((self.demo_chat, title))
        return True


class FakeClock:
    """A clock that moves only when told to: ``Engine(clock=...)``, or a store's ``clock``."""

    def __init__(self: "FakeClock", now: float = 1_800_000_000.0) -> None:
        self.now = now

    def time(self: "FakeClock") -> float:
        return self.now

    def __call__(self: "FakeClock") -> float:
        return self.now

    def advance(self: "FakeClock", seconds: float) -> None:
        self.now += seconds


def install_demo_providers(monkeypatch: Any) -> None:
    """Register the demo marketplace, AI service and channel as ``demo`` for one test.

    ``monkeypatch`` is pytest's fixture: the registries are restored after the test.
    """
    monkeypatch.setitem(supported_marketplaces, "demo", DemoMarketplace)
    monkeypatch.setitem(supported_ai_backends, "demo", DemoAI)
    monkeypatch.setitem(supported_channels, "demo", DemoChannel)
    monkeypatch.setattr(DemoChannel, "sent", [])
    monkeypatch.setattr(DemoChannel, "sent_to", [])
