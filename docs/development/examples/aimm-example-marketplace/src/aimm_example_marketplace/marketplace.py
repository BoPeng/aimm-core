"""The example marketplace: listings read from a JSON feed, a local file or an http(s) URL.

The feed stands for a marketplace's search API::

    {
      "listings": [
        {"id": "101", "title": "Trek road bike", "price": 350, "currency": "USD",
         "city": "houston", "location": "Houston, TX", "image": "https://...",
         "condition": "good", "description": "...", "seller": "s1",
         "posted": "2026-10-01T12:00:00Z", "delivery": "local pickup",
         "status": "available"}
      ],
      "sellers": {
        "s1": {"name": "Pat", "joined_year": 2015, "rating": 4.8, "rating_count": 25,
               "active_listings": 3, "sold_listings": 12}
      }
    }

A search reads what a search page would show (title, price, place, photo, link); the
listing's page adds the description, the condition and what it shows about the seller; the
seller's profile adds their listings and sales. The listings live at
``https://market.example/item/<id>``.
"""

import json
import re
import time
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple, Type
from urllib.parse import urlencode

import requests  # type: ignore
from ai_marketplace_monitor.evaluations import AVAILABLE, PENDING, SOLD, EvaluationRecord
from ai_marketplace_monitor.listing import Listing
from ai_marketplace_monitor.marketplaces.base import (
    Marketplace,
    MarketplaceConfig,
    SearchPage,
    resolve_option,
)
from ai_marketplace_monitor.seller import Seller
from ai_marketplace_monitor.utils import hilight

from . import guidance
from .config import ExampleItemConfig, ExampleMarketplaceConfig

# the marketplace's website: its listing, seller and search pages
SITE = "https://market.example"
# seconds a feed is used before it is read again: one read serves every phrase and city
FEED_TTL = 60
# seconds a feed URL may take to answer
TIMEOUT = 30
# aimm keeps sellers by id for every marketplace: ours get a prefix
SELLER_PREFIX = "example:"

_LISTING_URL = re.compile(re.escape(SITE) + r"/item/(\d+)/?(?:[?#].*)?")
_SELLER_URL = re.compile(re.escape(SITE) + r"/seller/([A-Za-z0-9_-]+)")
_SEARCH_URL = re.compile(re.escape(SITE) + r"/([a-z][a-z0-9-]*)/search")


def load_feed(feed: str, token: str | None = None) -> Dict[str, Any]:
    """The feed as data: a JSON file, or the JSON of an http(s) URL.

    Raises OSError, ValueError or requests' errors if it cannot be read; an HTTP error keeps
    its response, so its ``status_code`` tells why.
    """
    if feed.startswith(("https://", "http://")):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = requests.get(feed, headers=headers, timeout=TIMEOUT)
        response.raise_for_status()
        data = response.json()
    else:
        data = json.loads(Path(feed).expanduser().read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("listings"), list):
        raise ValueError(f"{feed} is not a feed: it has no list of listings.")
    return data


def price_text(amount: Any, currency: str = "USD") -> str:
    """A price as aimm shows prices: "$350", "$12.50", or "85 EUR"."""
    value = float(amount)
    number = f"{value:,.0f}" if value == int(value) else f"{value:,.2f}"
    return f"${number}" if currency in ("", "USD") else f"{number} {currency}"


def amount(price: str | None) -> float | None:
    """A price option ("300" or "300 USD") as a number."""
    if not price:
        return None
    try:
        return float(str(price).split(" ", 1)[0].replace(",", ""))
    except ValueError:
        return None


@dataclass
class FeedSearch(SearchPage):
    """One search of an item, with the filters the feed applies."""

    min_price: float | None = None
    max_price: float | None = None
    conditions: Tuple[str, ...] = field(default_factory=tuple)


class ExampleMarketplace(Marketplace[ExampleMarketplaceConfig, ExampleItemConfig]):
    market_type = "example"
    display_name = "Example Market"
    type_description = "a toy marketplace that reads listings from a JSON feed"
    config_class = ExampleMarketplaceConfig
    item_config_class = ExampleItemConfig
    # without a search_city, an item is searched in every city
    requires_location = False
    # the feed is read at most once a FEED_TTL, so the pages need no waits
    search_page_delay = listing_page_delay = profile_page_delay = 0

    def __init__(self: "ExampleMarketplace", name: str, logger: Logger | None = None) -> None:
        # the engine makes a marketplace as cls(name, logger), then calls configure
        super().__init__(name, logger)
        self._feed: Dict[str, Any] | None = None
        self._feed_read_at = 0.0

    @classmethod
    def get_config(cls: Type["ExampleMarketplace"], **kwargs: Any) -> ExampleMarketplaceConfig:
        return ExampleMarketplaceConfig(**kwargs)

    @classmethod
    def get_item_config(cls: Type["ExampleMarketplace"], **kwargs: Any) -> ExampleItemConfig:
        return ExampleItemConfig(**kwargs)

    @classmethod
    def validate_config(cls: Type["ExampleMarketplace"], config: MarketplaceConfig) -> None:
        if not getattr(config, "feed", None):
            raise ValueError(
                f"Marketplace {hilight(config.name)} needs a feed: the path or URL of its "
                f'listings, e.g. feed = "~/listings.json".'
            )

    def configure(self: "ExampleMarketplace", config: ExampleMarketplaceConfig) -> None:
        super().configure(config)
        self._feed = None

    # --- guidance for the configure chat (guidance.py) -----------------------------------------
    @classmethod
    def starter_config(cls: Type["ExampleMarketplace"]) -> str:
        return guidance.STARTER_CONFIG

    @classmethod
    def option_help(cls: Type["ExampleMarketplace"]) -> Mapping[str, Any]:
        return dict(guidance.OPTION_HELP)

    @classmethod
    def playbook(cls: Type["ExampleMarketplace"], name: str) -> str:
        return guidance.PLAYBOOKS.get(name, "")

    @classmethod
    def configure_tools(cls: Type["ExampleMarketplace"], provider: str) -> List[Dict[str, Any]]:
        return guidance.configure_tools(provider)

    @classmethod
    def find_location(cls: Type["ExampleMarketplace"], place: str) -> List[Dict[str, Any]]:
        return guidance.find_location(place)

    @classmethod
    def location_from_url(cls: Type["ExampleMarketplace"], text: str) -> str | None:
        """The city of a search URL: https://market.example/<city>/search?q=..."""
        match = _SEARCH_URL.search(text)
        return match.group(1) if match and match.group(1) != "all" else None

    # --- URLs ----------------------------------------------------------------------------------
    @classmethod
    def listing_url(cls: Type["ExampleMarketplace"], listing_id: str) -> str:
        return f"{SITE}/item/{listing_id}"

    @classmethod
    def listing_id(cls: Type["ExampleMarketplace"], listing: str) -> str:
        """The id of a listing URL of this marketplace (or of an id); '' for anything else."""
        listing = listing.strip()
        if listing.isdigit():
            return listing
        match = _LISTING_URL.fullmatch(listing)
        return match.group(1) if match else ""

    @classmethod
    def seller_url(cls: Type["ExampleMarketplace"], seller_id: str) -> str:
        return f"{SITE}/seller/{seller_id.removeprefix(SELLER_PREFIX)}"

    @classmethod
    def seller_id_from_url(cls: Type["ExampleMarketplace"], text: str) -> str:
        match = _SELLER_URL.search(text)
        return f"{SELLER_PREFIX}{match.group(1)}" if match else ""

    # --- reading the feed ----------------------------------------------------------------------
    def feed(self: "ExampleMarketplace") -> Dict[str, Any]:
        """The feed, read again once it is FEED_TTL seconds old."""
        if self._feed is None or time.monotonic() - self._feed_read_at > FEED_TTL:
            assert self.config.feed is not None  # validate_config
            self._feed = load_feed(self.config.feed, self.config.feed_token)
            self._feed_read_at = time.monotonic()
        return self._feed

    def entry(self: "ExampleMarketplace", listing_id: str) -> Dict[str, Any] | None:
        for entry in self.feed()["listings"]:
            if str(entry.get("id")) == listing_id:
                return entry
        return None

    def to_listing(self: "ExampleMarketplace", entry: Mapping[str, Any], page: bool) -> Listing:
        """A listing as a search page shows it, or (``page``) as its own page shows it."""
        listing_id = str(entry["id"])
        listing = Listing(
            # the marketplace type, not the section's name
            marketplace=self.market_type,
            # the item's name: the engine sets it
            name="",
            id=listing_id,
            title=str(entry.get("title", "")),
            image=str(entry.get("image", "")),
            price=price_text(entry.get("price", 0), str(entry.get("currency", "USD"))),
            post_url=self.listing_url(listing_id),
            location=str(entry.get("location", "")),
            seller="",
            condition="",
            description="",
        )
        if not page:
            return listing
        feed_seller = str(entry.get("seller") or "")
        seller = (self.feed().get("sellers") or {}).get(feed_seller) or {}
        listing.condition = str(entry.get("condition", ""))
        listing.description = str(entry.get("description", ""))
        listing.post_date = str(entry.get("posted", ""))
        listing.delivery = str(entry.get("delivery", ""))
        listing.seller = str(seller.get("name") or feed_seller)
        # what the listing's page shows about the seller; the profile adds the rest
        if feed_seller:
            listing.seller_id = f"{SELLER_PREFIX}{feed_seller}"
            listing.seller_info = {
                "seller": {
                    "id": listing.seller_id,
                    "name": listing.seller,
                    "platform": self.display_name,
                    "joined_year": seller.get("joined_year"),
                    "rating": seller.get("rating"),
                    "rating_count": seller.get("rating_count"),
                }
            }
        # the page was read for the seller, so that a cached copy is complete
        listing.seller_parsed = True
        return listing

    # --- searching -----------------------------------------------------------------------------
    def search_pages(
        self: "ExampleMarketplace", item_config: ExampleItemConfig
    ) -> List[SearchPage]:
        """One search for each city (or one everywhere) and search phrase."""
        cities = resolve_option("search_city", item_config, self.config) or [""]
        names = resolve_option("city_name", item_config, self.config) or []
        conditions = tuple(resolve_option("condition", item_config, self.config) or ())
        low = amount(resolve_option("min_price", item_config, self.config))
        high = amount(resolve_option("max_price", item_config, self.config))
        pages: List[SearchPage] = []
        for i, city in enumerate(cities):
            for phrase in item_config.search_phrases:
                query = {"q": phrase, "min": low, "max": high, "condition": ",".join(conditions)}
                pages.append(
                    FeedSearch(
                        city=city,
                        city_name=(names[i] if i < len(names) else None) or city or "everywhere",
                        radius=None,
                        phrase=phrase,
                        # the search's identity: the engine reuses the results of a URL for
                        # an identical search of another tenant
                        url=f"{SITE}/{city or 'all'}/search?"
                        + urlencode({k: v for k, v in query.items() if v not in (None, "")}),
                        min_price=low,
                        max_price=high,
                        conditions=conditions,
                    )
                )
        return pages

    def read_search_page(self: "ExampleMarketplace", search: SearchPage) -> List[Listing]:
        """The available listings whose title has every word of the phrase."""
        assert isinstance(search, FeedSearch)
        words = search.phrase.lower().split()
        found = []
        for entry in self.feed()["listings"]:
            title = str(entry.get("title", "")).lower()
            price = float(entry.get("price", 0))
            if (
                entry.get("status", "available") != "available"
                or not all(word in title for word in words)
                or (search.city and entry.get("city") != search.city)
                or (search.min_price is not None and price < search.min_price)
                or (search.max_price is not None and price > search.max_price)
                or (search.conditions and entry.get("condition") not in search.conditions)
            ):
                continue
            found.append(self.to_listing(entry, page=False))
        return found

    def get_listing_details(
        self: "ExampleMarketplace",
        post_url: str,
        item_config: ExampleItemConfig,
        price: str | None = None,
        title: str | None = None,
    ) -> Tuple[Listing, bool]:
        """The listing as its page shows it; the engine caches it for every tenant."""
        listing_id = self.listing_id(post_url)
        entry = self.entry(listing_id) if listing_id else None
        if entry is None:
            raise ValueError(f"{post_url} is not a listing of {self.display_name}.")
        return self.to_listing(entry, page=True), False

    def read_seller_profile(
        self: "ExampleMarketplace",
        seller_id: str,
        item_config: ExampleItemConfig | None = None,
    ) -> Seller:
        """What the seller's profile shows: their listings and sales."""
        seller = (self.feed().get("sellers") or {}).get(seller_id.removeprefix(SELLER_PREFIX))
        if seller is None:
            raise ValueError(f"{self.display_name} has no seller {seller_id}.")
        return Seller(
            id=seller_id,
            name=str(seller.get("name", "")),
            platform=self.display_name,
            active_listings=seller.get("active_listings"),
            sold_listings=seller.get("sold_listings"),
        )

    # --- whether listings sold -----------------------------------------------------------------
    def check_status(
        self: "ExampleMarketplace", records: List[EvaluationRecord], as_of: float | None = None
    ) -> int:
        """Set each record's state, price and the time it was checked; the number read."""
        states = {"available": AVAILABLE, "pending": PENDING, "sold": SOLD}
        read = 0
        for record in records:
            entry = self.entry(record.id)
            # a listing gone from the feed sold or ended
            record.state = (
                SOLD if entry is None else states.get(str(entry.get("status")), AVAILABLE)
            )
            if entry is not None:
                record.price = price_text(entry.get("price", 0), entry.get("currency", "USD"))
            record.checked = self.store.now() if self.store is not None else time.time()
            read += 1
        return read
