import time
from dataclasses import asdict, dataclass, field, fields
from enum import Enum
from functools import lru_cache
from logging import Logger
from types import MappingProxyType
from typing import (
    Any,
    ClassVar,
    Dict,
    FrozenSet,
    Generic,
    List,
    Mapping,
    Tuple,
    Type,
    TypeVar,
    cast,
)

from ..evaluations import EvaluationRecord
from ..listing import Listing
from ..plugins import Provider
from ..seller import MIN_RATINGS_FOR_RATING, Seller, seller_status, seller_warnings
from ..utils import (
    BaseConfig,
    Currency,
    MonitorConfig,
    convert_to_seconds,
    hilight,
    is_substring,
)


class Fallback(Enum):
    """How an item option falls back to the marketplace option."""

    TRUTHY = "truthy"  # item.x or marketplace.x
    NOT_NONE = "not_none"  # item.x if item.x is not None else marketplace.x
    ITEM_ONLY = "item_only"  # marketplace value ignored


# dataclass metadata keys for options shared by marketplaces and items
FALLBACK = "fallback"  # Fallback rule: how an item value falls back to the marketplace
ITEM_ONLY_IN = "item_only_in"  # use sites that read only the item value
LOCATION = "location"  # option belongs to the search_region / search_city group

# notify listings the AI rates at least this, unless `rating` is set
DEFAULT_RATING = 4


def option(
    fallback: Fallback | None,
    *,
    item_only_in: Tuple[str, ...] = (),
    location: bool = False,
) -> Any:
    """Declare a common option (default None) together with its fallback facts."""
    return field(
        default=None,
        metadata={FALLBACK: fallback, ITEM_ONLY_IN: item_only_in, LOCATION: location},
    )


@lru_cache(maxsize=None)
def option_fallbacks(cls: type) -> Mapping[str, Fallback]:
    """Fallback rule of every common option declared on a config class."""
    return MappingProxyType(
        {f.name: f.metadata[FALLBACK] for f in fields(cls) if f.metadata.get(FALLBACK)}
    )


@lru_cache(maxsize=None)
def site_fallbacks(cls: type) -> Mapping[Tuple[str, str], Fallback]:
    """Use sites whose rule deviates from the option's own fallback rule."""
    return MappingProxyType(
        {
            (site, f.name): Fallback.ITEM_ONLY
            for f in fields(cls)
            for site in f.metadata.get(ITEM_ONLY_IN, ())
        }
    )


def option_names(cls: type) -> FrozenSet[str]:
    """The options a section of this config class can set (its fields, but its name)."""
    return _option_names(cast(Any, cls))


@lru_cache(maxsize=None)
def _option_names(cls: Any) -> FrozenSet[str]:
    return frozenset(
        f.name for f in fields(cls) if f.name not in ("name", "monitor_config")
    )


@lru_cache(maxsize=None)
def location_keys(cls: type) -> Tuple[str, ...]:
    """Options that make up the search location (region, cities, radius, currency)."""
    return tuple(f.name for f in fields(cls) if f.metadata.get(LOCATION))


def _as_text(value: Any) -> Any:
    """Whole numbers in a search_city entry (or its table) as text."""
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, dict):
        return {k: _as_text(v) for k, v in value.items()}
    return value


def is_location(value: Any) -> bool:
    """A search_city entry: a value, or a table of values by marketplace type."""
    if isinstance(value, str):
        return bool(value.strip())
    return (
        isinstance(value, dict)
        and bool(value)
        and all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in value.items()
        )
    )


def location_value(entry: Any, market_type: str) -> str | None:
    """The value of a search_city entry for a marketplace type; None if a table lacks it."""
    if isinstance(entry, str):
        return entry.strip()
    for key, value in entry.items():
        if key.lower() == market_type:
            return value.strip()
    return None


def resolve_option(key: str, item: Any, marketplace: Any, site: str = "search") -> Any:
    """Value of a common option for an item, falling back to its marketplace."""
    cls: Any = type(item)  # a dataclass type, hashable for the lru_cache lookups
    rule = site_fallbacks(cls).get((site, key), option_fallbacks(cls)[key])
    value = getattr(item, key)
    if rule is Fallback.ITEM_ONLY:
        return value
    if rule is Fallback.NOT_NONE:
        return value if value is not None else getattr(marketplace, key)
    return value or getattr(marketplace, key)


@dataclass
class MarketItemCommonConfig(BaseConfig):
    """Item options that can be specified in market (non-marketplace specifc)

    This class defines and processes options that can be specified
    in both marketplace and item sections, generic to all marketplaces
    """

    # the marketplace type whose value a section takes from a search_city table
    location_type: ClassVar[str] = ""

    ai: List[str] | None = option(Fallback.NOT_NONE)
    exclude_sellers: List[str] | None = option(Fallback.NOT_NONE)
    search_city: List[str] | None = option(Fallback.TRUTHY, location=True)
    city_name: List[str] | None = option(Fallback.TRUTHY, location=True)
    # radius must be processed after search_city
    radius: List[int] | None = option(Fallback.TRUTHY, location=True)
    currency: List[str] | None = option(Fallback.TRUTHY, location=True)
    search_interval: int | None = option(Fallback.TRUTHY)
    max_search_interval: int | None = option(Fallback.TRUTHY)
    start_at: List[str] | None = option(Fallback.TRUTHY)
    # never resolved at runtime: Config.expand_regions turns it into the location keys
    search_region: List[str] | None = option(None, location=True)
    # the AI prompt reads prices from the item only
    max_price: str | None = option(Fallback.TRUTHY, item_only_in=("ai_prompt",))
    min_price: str | None = option(Fallback.TRUTHY, item_only_in=("ai_prompt",))
    rating: List[int] | None = option(Fallback.TRUTHY)
    prompt: str | None = option(Fallback.NOT_NONE)
    extra_prompt: str | None = option(Fallback.NOT_NONE)
    rating_prompt: str | None = option(Fallback.NOT_NONE)
    # sellers: where they are, and the lowest rating aimm accepts
    seller_locations: List[str] | None = option(Fallback.NOT_NONE)
    seller_min_rating: float | None = option(Fallback.NOT_NONE)

    def handle_ai(self: "MarketItemCommonConfig") -> None:
        if self.ai is None:
            return

        if isinstance(self.ai, str):
            self.ai = [self.ai]
        if not all(isinstance(x, str) for x in self.ai):
            raise ValueError(f"Item {hilight(self.name)} ai must be a string or list.")

    def handle_exclude_sellers(self: "MarketItemCommonConfig") -> None:
        if self.exclude_sellers is None:
            return

        if isinstance(self.exclude_sellers, str):
            self.exclude_sellers = [self.exclude_sellers]
        if not isinstance(self.exclude_sellers, list) or not all(
            isinstance(x, str) for x in self.exclude_sellers
        ):
            raise ValueError(
                f"Item {hilight(self.name)} exclude_sellers must be a list."
            )

    def handle_max_search_interval(self: "MarketItemCommonConfig") -> None:
        if self.max_search_interval is None:
            return

        if isinstance(self.max_search_interval, str):
            try:
                self.max_search_interval = convert_to_seconds(self.max_search_interval)
            except Exception as e:
                raise ValueError(
                    f"Marketplace {self.name} max_search_interval {self.max_search_interval} is not recognized."
                ) from e
        if (
            not isinstance(self.max_search_interval, int)
            or self.max_search_interval < 1
        ):
            raise ValueError(
                f"Item {hilight(self.name)} max_search_interval must be at least 1 second."
            )

    def handle_radius(self: "MarketItemCommonConfig") -> None:
        if self.radius is None:
            return

        if self.search_city is None:
            raise ValueError(
                f"Item {hilight(self.name)} radius must be None if search_city is None."
            )

        if isinstance(self.radius, int):
            self.radius = [self.radius]

        if not all(isinstance(x, int) for x in self.radius):
            raise ValueError(
                f"Item {hilight(self.name)} radius must be one or a list of integers."
            )

        if len(self.radius) != len(self.search_city):
            raise ValueError(
                f"Item {hilight(self.name)} radius must be the same length as search_city."
            )

    def handle_search_city(self: "MarketItemCommonConfig") -> None:
        """A place, or a list of them; a place is a value or a table of values by type.

        A table (``{ ebay = "77002", other = "houston" }``) gives each marketplace type
        its own value; a section takes the one of its type (``location_type``).
        """
        if self.search_city is None:
            return
        entries = (
            self.search_city
            if isinstance(self.search_city, list)
            else [self.search_city]
        )
        # a code written as a number (a ZIP code, or a numeric location code) is its text
        entries = [_as_text(x) for x in entries]
        # an empty list is allowed: an item's falls back to its marketplace's
        if not all(is_location(x) for x in entries):
            raise ValueError(
                f"Item {hilight(self.name)} search_city must be a string, a table of strings "
                'by marketplace type (e.g. { ebay = "77002" }), or a list of them.'
            )
        cities = []
        for entry in entries:
            city = location_value(entry, self.location_type)
            if city is None:
                raise ValueError(
                    f"{hilight(self.name)} search_city {entry} has no value for "
                    f"{self.location_type or 'this'} marketplaces."
                )
            self.check_search_city(city)
            cities.append(city)
        self.search_city = cities

    def check_search_city(self: "MarketItemCommonConfig", city: str) -> None:
        """Check one place in this marketplace's format (none by default)."""

    def handle_city_name(self: "MarketItemCommonConfig") -> None:
        if self.city_name is None:
            if self.search_city is None:
                return
            self.city_name = [x.capitalize() for x in self.search_city]
            return

        if self.search_city is None:
            raise ValueError(
                f"Item {hilight(self.name)} city_name must be None if search_city is None."
            )
        if isinstance(self.city_name, str):
            self.city_name = [self.city_name]
        # check if city_name is a list of strings
        if not isinstance(self.city_name, list) or not all(
            isinstance(x, str) for x in self.city_name
        ):
            raise ValueError(f"Region {self.name} city_name must be a list of strings.")

        if len(self.city_name) != len(self.search_city):
            raise ValueError(
                f"Region {self.name} city_name ({self.city_name}) must be the same length as search_city ({self.search_city})."
            )

    def handle_currency(self: "MarketItemCommonConfig") -> None:
        if self.currency is None:
            return

        if self.search_city is None:
            raise ValueError(
                f"Item {hilight(self.name)} currency must be None if search_city is None."
            )

        if isinstance(self.currency, str):
            self.currency = [self.currency] * len(self.search_city)

        if not all(isinstance(x, str) for x in self.currency):
            raise ValueError(
                f"Item {hilight(self.name)} currency must be one or a list of strings."
            )

        for currency in self.currency:
            try:
                Currency(currency)
            except ValueError as e:
                raise ValueError(
                    f"Item {hilight(self.name)} currency {currency} is not recognized."
                ) from e

        if len(self.currency) != len(self.search_city):
            raise ValueError(
                f"Region {self.name} city_name ({self.city_name}) must be the same length as search_city ({self.search_city})."
            )

    def handle_search_interval(self: "MarketItemCommonConfig") -> None:
        if self.search_interval is None:
            return

        if isinstance(self.search_interval, str):
            try:
                self.search_interval = convert_to_seconds(self.search_interval)
            except Exception as e:
                raise ValueError(
                    f"Marketplace {self.name} search_interval {self.search_interval} is not recognized."
                ) from e
        if not isinstance(self.search_interval, int) or self.search_interval < 1:
            raise ValueError(
                f"Item {hilight(self.name)} search_interval must be at least 1 second."
            )

    def handle_search_region(self: "MarketItemCommonConfig") -> None:
        if self.search_region is None:
            return

        if isinstance(self.search_region, str):
            self.search_region = [self.search_region]

        if not isinstance(self.search_region, list) or not all(
            isinstance(x, str) for x in self.search_region
        ):
            raise ValueError(
                f"Item {hilight(self.name)} search_region must be one or a list of string."
            )

    def handle_max_price(self: "MarketItemCommonConfig") -> None:
        if self.max_price is None:
            return

        if isinstance(self.max_price, int):
            self.max_price = str(self.max_price)

        # the price should be a number followed by currency name (e.g. 100 USD)
        if not isinstance(self.max_price, str):
            raise ValueError(f"Item {hilight(self.name)} max_price must be a string.")

        if " " in self.max_price:
            price, currency = self.max_price.split(" ", 1)
            if not price.isdigit():
                raise ValueError(
                    f"Item {hilight(self.name)} max_price must be a number followed by currency name."
                )
            try:
                Currency(currency)
            except ValueError as e:
                raise ValueError(
                    f"Item {hilight(self.name)} max_price currency {currency} is not recognized."
                ) from e
        elif not self.max_price.isdigit():
            raise ValueError(
                f"Item {hilight(self.name)} max_price must be a number followed by currency name."
            )

    def handle_min_price(self: "MarketItemCommonConfig") -> None:
        if self.min_price is None:
            return

        if isinstance(self.min_price, int):
            self.min_price = str(self.min_price)

        # the price should be a number followed by currency name (e.g. 100 USD)
        if not isinstance(self.min_price, str):
            raise ValueError(f"Item {hilight(self.name)} min_price must be a string.")

        if " " in self.min_price:
            price, currency = self.min_price.split(" ", 1)
            if not price.isdigit():
                raise ValueError(
                    f"Item {hilight(self.name)} min_price must be a number followed by currency name."
                )
            try:
                Currency(currency)
            except ValueError as e:
                raise ValueError(
                    f"Item {hilight(self.name)} min_price currency {currency} is not recognized."
                ) from e
        elif not self.min_price.isdigit():
            raise ValueError(
                f"Item {hilight(self.name)} min_price must be a number followed by currency name."
            )

    def handle_start_at(self: "MarketItemCommonConfig") -> None:
        if self.start_at is None:
            return

        if isinstance(self.start_at, str):
            self.start_at = [self.start_at]

        if not isinstance(self.start_at, list) or not all(
            isinstance(x, str) for x in self.start_at
        ):
            raise ValueError(
                f"Item {hilight(self.name)} start_at must be a string or list of string."
            )

        # start_at should be in one of the format of
        # HH:MM:SS, HH:MM, *:MM:SS, or *:MM, or *:*:SS
        # where HH, MM, SS are hour, minutes and seconds
        # and * can be any number
        # if not, raise ValueError
        for val in self.start_at:
            if (
                val.count(":") not in (1, 2)
                or val.count("*") == 3
                or not all(
                    x == "*" or (x.isdigit() and len(x) == 2) for x in val.split(":")
                )
            ):
                raise ValueError(
                    f"Item {hilight(self.name)} start_at {val} is not recognized."
                )
            #
            acceptable = False
            for pattern in ["%H:%M:%S", "%H:%M", "*:%M:%S", "*:%M", "*:*:%S"]:
                try:
                    time.strptime(val, pattern)
                    acceptable = True
                    break
                except ValueError:
                    pass
            if not acceptable:
                raise ValueError(
                    f"Item {hilight(self.name)} start_at {val} is not recognized."
                )

    def handle_rating(self: "MarketItemCommonConfig") -> None:
        if self.rating is None:
            return
        if isinstance(self.rating, int):
            self.rating = [self.rating]

        if not all(isinstance(x, int) and x >= 1 and x <= 5 for x in self.rating):
            raise ValueError(
                f"Item {hilight(self.name)} rating must be one or a list of integers between 1 and 5 inclusive."
            )

    def handle_prompt(self: "MarketItemCommonConfig") -> None:
        if self.prompt is None:
            return
        if not isinstance(self.prompt, str):
            raise ValueError(
                f"Item {hilight(self.name)} requires a string prompt, if specified."
            )

    def handle_extra_prompt(self: "MarketItemCommonConfig") -> None:
        if self.extra_prompt is None:
            return
        if not isinstance(self.extra_prompt, str):
            raise ValueError(
                f"Item {hilight(self.name)} requires a string extra_prompt, if specified."
            )

    def handle_rating_prompt(self: "MarketItemCommonConfig") -> None:
        if self.rating_prompt is None:
            return
        if not isinstance(self.rating_prompt, str):
            raise ValueError(
                f"Item {hilight(self.name)} requires a string rating_prompt, if specified."
            )

    def handle_seller_min_rating(self: "MarketItemCommonConfig") -> None:
        value = self.seller_min_rating
        if value is None:
            return
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not 0 <= value <= 5
        ):
            raise ValueError(
                f"Item {hilight(self.name)} seller_min_rating must be a number from 0 to 5."
            )
        self.seller_min_rating = float(value)

    def handle_seller_locations(self: "MarketItemCommonConfig") -> None:
        if self.seller_locations is None:
            return

        if isinstance(self.seller_locations, str):
            self.seller_locations = [self.seller_locations]
        if not isinstance(self.seller_locations, list) or not all(
            isinstance(x, str) for x in self.seller_locations
        ):
            raise ValueError(
                f"Item {hilight(self.name)} seller_locations must be a list."
            )


@dataclass
class MarketplaceConfig(MarketItemCommonConfig):
    """Generic marketplace config"""

    # the marketplace plugin that searches the section (resolved by Config)
    market_type: str | None = None
    monitor_config: MonitorConfig | None = None

    def handle_market_type(self: "MarketplaceConfig") -> None:
        # which types exist is checked by Config (marketplaces.supported_marketplaces)
        if self.market_type is None:
            return
        if not isinstance(self.market_type, str):
            raise ValueError(
                f"Marketplace {hilight(self.market_type)} market must be a string."
            )


@dataclass
class ItemConfig(MarketItemCommonConfig):
    """This class defined options that can only be specified for items."""

    # the number of times that this item has been searched
    searched_count: int = 0

    # keywords is required, all others are optional
    search_phrases: List[str] = field(default_factory=list)
    keywords: List[str] | None = None
    title_keywords: List[str] | None = None
    antikeywords: List[str] | None = None
    description: str | None = None
    marketplace: str | None = None

    def handle_search_phrases(self: "ItemConfig") -> None:
        if isinstance(self.search_phrases, str):
            self.search_phrases = [self.search_phrases]

        if not isinstance(self.search_phrases, list) or not all(
            isinstance(x, str) for x in self.search_phrases
        ):
            raise ValueError(
                f"Item {hilight(self.name)} search_phrases must be a list."
            )
        if len(self.search_phrases) == 0:
            raise ValueError(f"Item {hilight(self.name)} search_phrases list is empty.")

    def handle_antikeywords(self: "ItemConfig") -> None:
        if self.antikeywords is None:
            return

        if isinstance(self.antikeywords, str):
            self.antikeywords = [self.antikeywords]

        if not isinstance(self.antikeywords, list) or not all(
            isinstance(x, str) for x in self.antikeywords
        ):
            raise ValueError(
                f"Item {hilight(self.name)} antikeywords must be a list of strings."
            )

    def handle_keywords(self: "ItemConfig") -> None:
        if self.keywords is None:
            return

        if isinstance(self.keywords, str):
            self.keywords = [self.keywords]

        if not isinstance(self.keywords, list) or not all(
            isinstance(x, str) for x in self.keywords
        ):
            raise ValueError(f"Item {hilight(self.name)} keywords must be a list.")

    def handle_title_keywords(self: "ItemConfig") -> None:
        if self.title_keywords is None:
            return

        if isinstance(self.title_keywords, str):
            self.title_keywords = [self.title_keywords]

        if not isinstance(self.title_keywords, list) or not all(
            isinstance(x, str) for x in self.title_keywords
        ):
            raise ValueError(
                f"Item {hilight(self.name)} title_keywords must be a list."
            )

    def handle_description(self: "ItemConfig") -> None:
        if self.description is None:
            return
        if not isinstance(self.description, str):
            raise ValueError(f"Item {hilight(self.name)} description must be a string.")


TMarketplaceConfig = TypeVar("TMarketplaceConfig", bound=MarketplaceConfig)
TItemConfig = TypeVar("TItemConfig", bound=ItemConfig)


@dataclass
class SearchPage:
    """One search of an item: a phrase in a city, with its URL."""

    city: str
    city_name: str | None
    radius: int | None
    phrase: str
    url: str


@dataclass(frozen=True)
class Quota:
    """The calls a marketplace allows in a period, e.g. 5,000 a day.

    Every search page, listing page and seller profile read counts as a call. Searches of
    every item of every tenant that use the same ``key`` (e.g. the same API keys) share one
    quota; the scheduler stretches their intervals as it runs low, and stops them for the
    rest of the period when it is used up.
    """

    calls: int
    # seconds; periods are counted from the epoch (a day starts at midnight UTC)
    period: float = 24 * 60 * 60
    # what shares the quota; by default, the marketplace type
    key: str = ""


@dataclass(frozen=True)
class DataPolicy:
    """How long aimm may keep and show a marketplace's data. The defaults impose nothing.

    The store's cleaner enforces it: listings and sellers (and decisions about them) older
    than ``retention`` are deleted, and so are listings no longer public where
    ``delete_when_gone``. A listing older than ``max_age`` is read again before it is shown.
    """

    # seconds a listing or a seller may be kept; None: as long as aimm likes
    retention: float | None = None
    # seconds a listing may be shown without being read again; None: no limit
    max_age: float | None = None
    # whether a listing that sold or ended must be deleted
    delete_when_gone: bool = False


class Marketplace(Provider, Generic[TMarketplaceConfig, TItemConfig]):
    """The base class of marketplace plugins: the search, and hooks with neutral defaults.

    A marketplace reads its pages however it likes, e.g. from a web API. aimm has no browser:
    a marketplace that needs one gets it from a plugin (a ``Resource``).

    The engine runs the search, one step at a time (``pipeline.py``): it asks for the search
    pages of an item (``search_pages``), reads each (``read_search_page``), filters the
    listings (``exclusion_reason``), reads the details of those that pass
    (``get_listing_details``) and their sellers (``add_seller_info``). The methods are
    synchronous: the engine calls them in worker threads, one at a time for each instance
    unless the class says it is safe (``thread_safe``).
    """

    # the market_type of the marketplace sections this class searches
    market_type: ClassVar[str] = ""
    # the options of its marketplace and item sections (their dataclass fields)
    config_class: ClassVar[Type["MarketplaceConfig"]]
    item_config_class: ClassVar[Type["ItemConfig"]]
    # whether its sections can use [region.*] sections (search_region)
    supports_regions: ClassVar[bool] = False
    # seconds to wait after a search page, a listing page and a seller's profile
    search_page_delay: ClassVar[float] = 5
    listing_page_delay: ClassVar[float] = 5
    profile_page_delay: ClassVar[float] = 5
    # how aimm names the marketplace to users and to the AI ("eBay")
    display_name: ClassVar[str] = ""
    # how the marketplace is offered for a new section
    type_description: ClassVar[str] = ""
    # the type of a section that names none, when several marketplaces are installed
    is_default: ClassVar[bool] = False
    # whether its listings must not be mixed with other marketplaces' in one message
    display_separately: ClassVar[bool] = False
    # whether an item needs a place to search (search_city, from the item or the marketplace);
    # a marketplace that can search everywhere sets it to False
    requires_location: ClassVar[bool] = True

    # --- hooks: what a marketplace adds to aimm's own features --------------------------------
    # Each has a neutral default; a plugin overrides the ones it supports.

    @classmethod
    def validate_config(cls: Type["Marketplace"], config: "MarketplaceConfig") -> None:
        """Check an enabled marketplace section before searching (e.g. its API keys)."""

    def quota(self: "Marketplace") -> Quota | None:
        """The calls this marketplace section allows in a period (``Quota``); None: no limit.

        Called on a configured instance, so that the quota can depend on the section (e.g.
        its API keys, as ``Quota.key``).
        """
        return None

    @classmethod
    def data_policy(cls: Type["Marketplace"]) -> DataPolicy:
        """How long aimm may keep and show this marketplace's data (``DataPolicy``)."""
        return DataPolicy()

    # runtime: the monitor, the config and the AI (and the hooks of every provider: built-in
    # sections, owned tables; see plugins.Provider)
    @classmethod
    def starter_config(cls: Type["Marketplace"]) -> str:
        """The marketplace's part of the config aimm writes for a new user (TOML)."""
        return f"[marketplace.{cls.market_type}]\n"

    @classmethod
    def ai_context(cls: Type["Marketplace"]) -> str:
        """Where the listing is, for the AI prompt: "eBay"."""
        return cls.display_name or cls.market_type

    # web UI
    @classmethod
    def item_form_schema(cls: Type["Marketplace"]) -> "List[Dict[str, Any]] | None":
        """The web UI form fields of this marketplace's own item options (see form_schema)."""
        return None

    @classmethod
    def form_schema(cls: Type["Marketplace"]) -> "List[Dict[str, Any]] | None":
        """The web UI form of a marketplace section: fields as the web UI describes them."""
        return None

    # configure chat
    # whether a search_city value cannot be worked out from a place's name: the chat then
    # accepts only values from find_location, from a URL the user pasted (location_from_url)
    # or already in the config, never one the AI guessed
    strict_locations: ClassVar[bool] = False

    @classmethod
    def find_location(
        cls: Type["Marketplace"], place: str
    ) -> "List[Dict[str, Any]] | None":
        """Places matching what the user typed, best first.

        Each is a dict with ``place`` (a readable name), ``detail`` and ``search_city``; None
        if the marketplace cannot look places up. Raises RuntimeError or OSError if the
        lookup fails.
        """
        return None

    @classmethod
    def location_from_url(cls: Type["Marketplace"], text: str) -> str | None:
        """The search_city value in a search URL the user pasted, if any."""
        return None

    @classmethod
    def seller_id_from_url(cls: Type["Marketplace"], text: str) -> str:
        """The seller id of a seller URL (or of an id), or '' if it is not one of ours."""
        return ""

    @classmethod
    def option_help(cls: Type["Marketplace"]) -> Mapping[str, Any]:
        """Guidance for the configure chat on this marketplace's options, by option name.

        Each value is a string (how to determine the value), a mapping, or an object with
        ``determine``, ``format``, ``default`` and ``secret`` (as aimm-configure's
        ``FieldGuide``). For an option aimm describes itself (search_city, radius, ...), it is added
        to aimm's text; for an option of this marketplace only, it is the whole guide.
        """
        return {}

    @classmethod
    def playbook(cls: Type["Marketplace"], name: str) -> str:
        """Text the configure chat adds to its playbook ``name`` for this marketplace."""
        return ""

    # --- end of hooks ---------------------------------------------------------------------------

    def __init__(
        self: "Marketplace",
        name: str,
        logger: Logger | None = None,
    ) -> None:
        # the section's name: [marketplace.home] can be of any market_type
        self.name = name
        self.logger = logger

    @classmethod
    def get_config(cls: Type["Marketplace"], **kwargs: Any) -> TMarketplaceConfig:
        raise NotImplementedError(
            "get_config method must be implemented by subclasses."
        )

    @classmethod
    def get_item_config(cls: Type["Marketplace"], **kwargs: Any) -> TItemConfig:
        raise NotImplementedError(
            "get_config method must be implemented by subclasses."
        )

    def configure(self: "Marketplace", config: TMarketplaceConfig) -> None:
        self.config = config

    def stop(self: "Marketplace") -> None:
        """Let go of what the marketplace holds (connections, pages); nothing by default."""

    def prepare_search(self: "Marketplace") -> None:
        """Get ready to search, e.g. log in; nothing by default."""

    def search_pages(self: "Marketplace", item_config: TItemConfig) -> List[SearchPage]:
        """The search pages of an item, in search order."""
        raise NotImplementedError("search_pages must be implemented by subclasses.")

    def read_search_page(self: "Marketplace", search: SearchPage) -> List[Listing]:
        """The listings a search page shows (title, price, location, link)."""
        raise NotImplementedError("read_search_page must be implemented by subclasses.")

    def get_listing_details(
        self: "Marketplace",
        post_url: str,
        item_config: TItemConfig,
        price: str | None = None,
        title: str | None = None,
    ) -> Tuple[Listing, bool]:
        """A listing's details, and whether they came from the cache."""
        raise NotImplementedError(
            "get_listing_details must be implemented by subclasses."
        )

    def read_seller_profile(
        self: "Marketplace", seller_id: str, item_config: TItemConfig | None = None
    ) -> Seller:
        """What the seller's profile shows (counted as a listing query of ``item_config``)."""
        raise NotImplementedError(
            "read_seller_profile must be implemented by subclasses."
        )

    @classmethod
    def listing_url(cls: Type["Marketplace"], listing_id: str) -> str:
        """The URL of a listing."""
        raise NotImplementedError("listing_url must be implemented by subclasses.")

    @classmethod
    def listing_id(cls: Type["Marketplace"], listing: str) -> str:
        """The listing id of a listing URL (or of an id), or '' if it is not one of ours."""
        return ""

    @classmethod
    def seller_url(cls: Type["Marketplace"], seller_id: str) -> str:
        """The URL of a seller's profile."""
        raise NotImplementedError("seller_url must be implemented by subclasses.")

    def add_seller_info(
        self: "Marketplace",
        listing: Listing,
        item_config: TItemConfig,
        refresh: bool = False,
    ) -> bool:
        """Complete what the listing page showed about the seller, and list warning signs.

        The seller's profile (active and sold listings) is opened only for listings that
        passed the other filters, and at most once a month per seller (see Seller.to_cache,
        in the shared area of the store), unless ``refresh`` asks to read it again. Returns
        whether the profile was opened.
        """
        if not listing.seller_id:
            return False
        opened = False
        seller = Seller.from_cache(listing.seller_id, self.store) or Seller(
            id=listing.seller_id
        )
        seller.update(
            Seller(**(listing.seller_info.get("seller") or {"id": listing.seller_id}))
        )
        if refresh or seller.needs_profile():
            try:
                opened = True
                profile = self.read_seller_profile(seller.id, item_config)
                seller.update(profile)
                seller.profile_checked = True
                seller.checked_at = (
                    self.store.now() if self.store is not None else time.time()
                )
                time.sleep(self.profile_page_delay)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                if self.logger:
                    self.logger.info(
                        f"""{hilight("[Seller]", "fail")} Could not read the profile of seller {seller.id}, who is not verified: {e}"""
                    )
        seller.to_cache(self.store, owner=self.market_type)
        warnings = seller_warnings(seller)
        listing.seller_info = {
            "seller": asdict(seller),
            "summary": seller.summary(),
            "warnings": warnings,
        }
        if self.logger:
            self.logger.info(
                f"""{hilight("[Seller]", "fail" if warnings or not seller.profile_checked else "succ")} {hilight(listing.title)}, seller {seller_status(listing.seller_info)}"""
            )
        return opened

    def exclusion_reason(
        self: "Marketplace",
        item: Listing,
        item_config: TItemConfig,
        description_available: bool = True,
    ) -> str | None:
        """Why the listing is excluded before the AI sees it, or None if it is not."""
        # get antikeywords from both item_config or config
        antikeywords = item_config.antikeywords
        text = item.title + " " + item.description
        if antikeywords and (is_substring(antikeywords, text, logger=self.logger)):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight(item.title)} due to {hilight("excluded keywords", "fail")}: {", ".join(antikeywords)}"""
                )
            matched = [x for x in antikeywords if is_substring(x, text)] or antikeywords
            return f"excluded keyword: {', '.join(matched)}"

        # title_keywords need only the title, so they also apply before the listing is opened
        title_keywords = item_config.title_keywords
        if title_keywords and not is_substring(
            title_keywords, item.title, logger=self.logger
        ):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight(item.title)} {hilight("without required title keywords", "fail")}."""
                )
            return f"missing required title keywords: {', '.join(title_keywords)}"

        # if the return description does not contain any of the search keywords
        keywords = item_config.keywords
        if (
            description_available
            and keywords
            and not (
                is_substring(
                    keywords, item.title + "  " + item.description, logger=self.logger
                )
            )
        ):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight(item.title)} {hilight("without required keywords", "fail")} in title and description."""
                )
            return f"missing required keywords: {', '.join(keywords)}"

        # get locations from either marketplace config or item config
        allowed_locations = (
            resolve_option("seller_locations", item_config, self.config) or []
        )
        if allowed_locations and not is_substring(
            allowed_locations, item.location, logger=self.logger
        ):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight("out of area", "fail")} item {hilight(item.title)} from location {hilight(item.location)}"""
                )
            return f"out of area: {item.location}"

        # get exclude_sellers from both item_config or config
        exclude_sellers = (
            resolve_option("exclude_sellers", item_config, self.config) or []
        )
        if (
            item.seller
            and exclude_sellers
            and is_substring(exclude_sellers, item.seller, logger=self.logger)
        ):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight(item.title)} sold by {hilight("banned seller", "failed")} {hilight(item.seller)}"""
                )
            return f"banned seller: {item.seller}"

        # the listing page shows the seller's rating; one or two ratings are not held against them
        min_rating = resolve_option("seller_min_rating", item_config, self.config)
        seller = (item.seller_info or {}).get("seller") or {}
        rating, count = seller.get("rating"), seller.get("rating_count") or 0
        if (
            min_rating
            and rating is not None
            and count >= MIN_RATINGS_FOR_RATING
            and rating < min_rating
        ):
            if self.logger:
                self.logger.info(
                    f"""{hilight("[Skip]", "fail")} Exclude {hilight(item.title)} sold by {hilight(item.seller)}, {hilight("rated", "fail")} {rating:g} out of 5 by {count} buyers"""
                )
            return f"seller rated {rating:g} out of 5"

        return None

    def check_status(
        self: "Marketplace",
        records: List["EvaluationRecord"],
        as_of: float | None = None,
    ) -> int:
        """Open the pages of these listings to update their status; the number read.

        Set what the page says on each record: ``state`` (``evaluations.AVAILABLE``,
        ``PENDING``, ``SOLD``), ``price`` and ``checked`` (when it was read). The engine saves
        the changes in the tenant's evaluations, a change found after ``as_of`` (a digest
        cutoff) dated at it.

        Marketplaces that cannot tell whether a listing sold read none.
        """
        return 0
