"""The options of example marketplace and item sections.

Both kinds of sections have the options every marketplace shares (``MarketItemCommonConfig``:
search_city, max_price, rating, ...) and ``condition``, an option of this marketplace whose
item value falls back to the marketplace's. A marketplace section also names its feed.
"""

import re
from dataclasses import dataclass
from typing import ClassVar, List

from ai_marketplace_monitor.marketplaces.base import (
    Fallback,
    ItemConfig,
    MarketItemCommonConfig,
    MarketplaceConfig,
    option,
)
from ai_marketplace_monitor.utils import hilight

# the conditions the feed uses
CONDITIONS = ("new", "like_new", "good", "fair")
# a city code, as the feed and the marketplace's search URLs write it: "houston", "new-york"
CITY_CODE = re.compile(r"[a-z][a-z0-9-]*")


@dataclass
class ExampleCommonConfig(MarketItemCommonConfig):
    """Options of both [marketplace.*] and [item.*] sections of the example marketplace."""

    # the key of this marketplace in a search_city table: { example = "houston", ebay = "77002" }
    location_type: ClassVar[str] = "example"

    # the conditions to search; an item without it searches its marketplace's
    condition: List[str] | None = option(Fallback.TRUTHY)

    def handle_condition(self: "ExampleCommonConfig") -> None:
        if self.condition is None:
            return
        if isinstance(self.condition, str):
            self.condition = [self.condition]
        if not isinstance(self.condition, list) or not all(
            x in CONDITIONS for x in self.condition
        ):
            raise ValueError(
                f"{hilight(self.name)} condition must be one or more of {', '.join(CONDITIONS)}."
            )

    def check_search_city(self: "ExampleCommonConfig", city: str) -> None:
        """A search_city value is a city code."""
        if not CITY_CODE.fullmatch(city):
            raise ValueError(
                f'{hilight(self.name)} search_city "{city}" is not a city code of the example '
                'marketplace, e.g. "houston".'
            )


@dataclass
class ExampleMarketplaceConfig(MarketplaceConfig, ExampleCommonConfig):
    # where the listings are: a JSON file, or an http(s) URL
    feed: str | None = None
    # a bearer token for a feed URL that needs one; a secret, so only ever "${VAR}"
    feed_token: str | None = None

    def handle_feed(self: "ExampleMarketplaceConfig") -> None:
        if self.feed is None:
            return
        if not isinstance(self.feed, str) or not self.feed.strip():
            raise ValueError(f"Marketplace {hilight(self.name)} feed must be a path or a URL.")
        self.feed = self.feed.strip()

    def handle_feed_token(self: "ExampleMarketplaceConfig") -> None:
        if self.feed_token is None:
            return
        # never echo the value: it is a credential
        if not isinstance(self.feed_token, str) or not self.feed_token.strip():
            raise ValueError(f"Marketplace {hilight(self.name)} feed_token must be a string.")
        self.feed_token = self.feed_token.strip()


@dataclass
class ExampleItemConfig(ItemConfig, ExampleCommonConfig):
    pass
