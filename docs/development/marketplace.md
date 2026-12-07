# Writing a marketplace plugin

A marketplace plugin teaches aimm to search one more website or API. aimm does everything
around the search: it schedules searches, filters listings, asks the AI to rate them, decides
which to send, writes the messages and the daily digest, and remembers what it has seen. The
plugin turns an item's options into searches, reads the results, and reads a listing's page,
its seller's profile and whether it sold.

This guide follows a complete plugin, [aimm-example-marketplace](examples/aimm-example-marketplace/),
a toy marketplace whose listings come from a JSON feed (a local file or an http(s) URL). Its
tests run the whole engine: a search finds listings, the demo AI rates them, and the demo
channel receives the message. Every code block here is taken from that package, unless it
names another plugin.

For real marketplaces, read [aimm-ebay](https://github.com/unitysvc-labs/aimm-ebay) (an API:
eBay's Browse API). A website read in a browser uses aimm-browser, described below.

Read [README.md](README.md) first for what every plugin shares: entry points, how a section
finds its provider, secrets and testing.

- [The classes to write](#the-classes-to-write)
- [Options](#options)
- [The marketplace class](#the-marketplace-class)
- [How the engine searches](#how-the-engine-searches)
- [Searching: search_pages and read_search_page](#searching-search_pages-and-read_search_page)
- [Listings: what to fill in](#listings-what-to-fill-in)
- [The listing page: get_listing_details](#the-listing-page-get_listing_details)
- [Sellers](#sellers)
- [Whether listings sold: check_status](#whether-listings-sold-check_status)
- [URLs](#urls)
- [Locations](#locations)
- [Being polite: delays, quotas and caches](#being-polite-delays-quotas-and-caches)
- [The marketplace's rules for its data](#the-marketplaces-rules-for-its-data)
- [Errors and retries](#errors-and-retries)
- [The plugin's own state](#the-plugins-own-state)
- [API marketplaces and browser marketplaces](#api-marketplaces-and-browser-marketplaces)
- [The configure chat](#the-configure-chat)
- [Testing](#testing)
- [Checklist](#checklist)

## The classes to write

| Class | Base class | What it is |
| --- | --- | --- |
| options of both kinds of sections | `MarketItemCommonConfig` | Options that both `[marketplace.*]` and `[item.*]` sections may set; an item's value falls back to its marketplace's. |
| `[marketplace.<name>]` options | `MarketplaceConfig` and the class above | The section: the common options, plus what only a marketplace section sets (keys, a feed). |
| `[item.<name>]` options | `ItemConfig` and the class above | An item: the common options, plus what only an item sets. |
| the marketplace | `Marketplace` | The searches, the listing pages, the sellers. |

All four come from `ai_marketplace_monitor.marketplaces.base`. The package registers the
marketplace class under its `market_type`:

```toml
# the plugin: the marketplace type "example" is served by this class
[project.entry-points."ai_marketplace_monitor.marketplaces"]
example = "aimm_example_marketplace:ExampleMarketplace"
```

A section `[marketplace.example]`, or any `[marketplace.<name>]` with
`market_type = "example"`, is then searched by `ExampleMarketplace`.

## Options

### What every marketplace already has

`MarketItemCommonConfig` gives every marketplace and item section these options. Your plugin
reads them (`resolve_option`, below) and applies those that its site supports:

| Option | Meaning |
| --- | --- |
| `search_city`, `city_name`, `radius`, `currency` | Where to search: lists of the same length (see [Locations](#locations)). |
| `search_region` | `[region.*]` sections to search instead (only if `supports_regions`). |
| `min_price`, `max_price` | Strings: `"300"` or `"300 USD"`. |
| `search_interval`, `max_search_interval`, `start_at` | When to search; the engine's scheduler reads them. |
| `exclude_sellers`, `seller_locations`, `seller_min_rating` | Filters aimm applies itself. |
| `rating`, `ai`, `prompt`, `extra_prompt`, `rating_prompt` | For the AI and the decision; aimm's. |

`ItemConfig` adds the item's own options: `search_phrases` (required: a non-empty list of
strings), `description`, `keywords`, `title_keywords`, `antikeywords`, `marketplace`, and
`searched_count`, which aimm sets before each search (1 on the item's first search).

### Adding options

Declare an option that both kinds of sections may set with `option(fallback)`, in a subclass of
`MarketItemCommonConfig`, then combine it with `MarketplaceConfig` and `ItemConfig`. From
the example's `config.py`:

```python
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
        ...


@dataclass
class ExampleItemConfig(ItemConfig, ExampleCommonConfig):
    pass
```

- Every option is a dataclass field with a default (use `None` for "not set").
- `handle_<option>` checks and normalizes the value. It runs after the value is set, field by
  field in declaration order, so a check may read the fields declared before it. Accept the
  forms a user writes in TOML (a string for a list of one) and raise `ValueError` with a
  message that names the section and says what is expected.
- A string (or list of strings) that is `"${VAR}"` has been read from the environment before
  `handle_<option>` runs.
- Options on `ExampleMarketplaceConfig` only (`feed`, `feed_token`) can be set only in
  marketplace sections; options on the item class only, only in items.
- An item that sets an option none of its marketplaces has is an error; an option only some
  of them have is a warning, and is passed only to those that have it.
- Name secrets so that aimm recognizes them (`feed_token` contains `token`): see
  [README.md](README.md#secrets-are-var-references). A tenant's file can then never set it, and
  the configure chat only ever writes `"${VAR}"` for it.

### How an item's option falls back to its marketplace's

`option(fallback)` records how `resolve_option(key, item_config, marketplace_config)` finds the
value an item searches with:

| `Fallback` | The value |
| --- | --- |
| `TRUTHY` | the item's if it is truthy, else the marketplace's (`item.x or marketplace.x`) |
| `NOT_NONE` | the item's if it is not `None`, else the marketplace's: an item can set `[]` or `0` to override |
| `ITEM_ONLY` | the item's; the marketplace's is ignored |

`option(fallback, item_only_in=("ai_prompt",))` makes one use site read the item's value only
(`resolve_option(key, item, marketplace, site="ai_prompt")`); aimm does this for the prices in
the AI's prompt. Always read common options through `resolve_option`, never
`item_config.x` alone, or a value set on the marketplace section is lost:

```python
cities = resolve_option("search_city", item_config, self.config) or [""]
conditions = tuple(resolve_option("condition", item_config, self.config) or ())
```

An option with a first and a later value (aimm-ebay's `date_listed = [30, 1]`: the first search
looks a month back, later ones a day) reads `item_config.searched_count`:

```python
# from aimm-ebay
def _first_or_later(key: str, item_config: Any, marketplace_config: Any) -> Any:
    """An option with a first and a later value (date_listed, delivery_method)."""
    values = resolve_option(key, item_config, marketplace_config)
    if not values:
        return None
    # the search counts itself before its listings are checked
    return values[0 if item_config.searched_count <= 1 else -1]
```

## The marketplace class

```python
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
```

### Class attributes

| Attribute | Default | Meaning |
| --- | --- | --- |
| `market_type` | `""` | The type, the same as the entry point's name. It is also `Listing.marketplace`. |
| `config_class`, `item_config_class` | (required) | The option classes. aimm reads their fields to know which options exist. |
| `display_name` | `""` | How aimm names the marketplace to users and to the AI ("eBay"). |
| `type_description` | `""` | How the configure chat offers it for a new section. |
| `requires_location` | `True` | Whether every item needs a `search_city` (its own or its marketplace's). Set `False` if the site can search everywhere. |
| `supports_regions` | `False` | Whether sections may use `search_region` (`[region.*]` sections). |
| `strict_locations` | `False` | Whether a `search_city` value can only be looked up, never worked out from a place's name (see [Locations](#locations)). |
| `search_page_delay`, `listing_page_delay`, `profile_page_delay` | `5` | Seconds the engine waits after reading a search page, an uncached listing page and a seller's profile. Keep them for a website; set them to `0` where the plugin paces itself or nothing is fetched. |
| `display_separately` | `False` | Whether the marketplace's listings must never be mixed with other marketplaces' in one message (a marketplace's terms may require it). |
| `is_default` | `False` | The type of a section that names none when several marketplaces are installed. |
| `thread_safe` | `False` | Whether the engine may call one instance from several threads at once. Leave it `False` unless you are sure. |
| `owned_sections` | `()` | Top-level tables the plugin owns (see [README.md](README.md#built-in-sections-and-owned-tables)). |

### Methods the engine calls

| Method | When | Must |
| --- | --- | --- |
| `get_config(**kwargs)`, `get_item_config(**kwargs)` (class methods) | parsing the config | Return `config_class(**kwargs)` / `item_config_class(**kwargs)`. The base class raises `NotImplementedError`: you must define both. |
| `validate_config(config)` (class method) | after parsing, for each enabled section | Raise `ValueError` if the section cannot be searched (no keys, no feed). No network calls: it runs every time a configuration is loaded. |
| `__init__(name, logger)` | when a tenant first uses the section | Accept exactly `(name, logger=None)`: the engine calls `cls(name, logger)`. `logger` may be `None`. |
| `configure(config)` | right after `__init__` | Call `super().configure(config)` (it sets `self.config`), then set up clients. `self.store` is not set yet. |
| `prepare_search()` | before each search's `search_pages` | Get ready, e.g. log in. Optional. |
| `search_pages(item_config)` | each search | Return the `SearchPage`s to read. |
| `read_search_page(page)` | for each page | Return the `Listing`s it shows. |
| `get_listing_details(post_url, item_config, price, title)` | for each listing that passed the quick filters | Return `(listing, from_cache)`. |
| `read_seller_profile(seller_id, item_config)` | at most once a month per seller | Return a `Seller`. |
| `check_status(records, as_of)` | every 12 hours and before a digest | Set `state`, `price`, `checked` on each record; return how many were read. |
| `quota()` | once per instance | A `Quota`, or `None`. |
| `data_policy()` (class method) | when caching and cleaning | A `DataPolicy`. |
| `listing_url`, `listing_id`, `seller_url`, `seller_id_from_url` (class methods) | `aimm check`, the configure chat | See [URLs](#urls). |
| `ai_context()` (class method) | the AI prompt | Where the listing is, "a user wants to buy ... from <this>"; `display_name` by default. |
| `stop()` | when no tenant uses the instance, and at shutdown | Close sessions and pages. |

Two more are aimm's and rarely overridden: `exclusion_reason` (the keyword, area and seller
filters) and `add_seller_info` (which calls `read_seller_profile`).

### One instance, many tenants

The engine makes one instance per distinct `[marketplace.*]` section and shares it with every
tenant whose section is identical (same name and options, same proxy in `[monitor]`). A tenant
with a different `search_city` in its own section gets an instance of its own. Do not keep
anything about one tenant or one item in the instance; everything a method needs comes in
its arguments.

The instance is called from worker threads, one call at a time unless `thread_safe`. Keep
calls short and never wait forever: a call holds the instance while it runs.

## How the engine searches

Each step is a job on a queue; the plugin is called where the table says.

| Step | What happens | Plugin |
| --- | --- | --- |
| search | `prepare_search()`, `search_pages(item_config)`, then `read_search_page(page)` for each page. A listing that two pages show (another phrase, another city) goes on once, by its URL without the query. | yes |
| seen | A listing aimm decided on before stops here, with its last-seen time and price updated, unless its price dropped, a reminder is due, or the item changed since. | |
| quick | `exclusion_reason` on what the search page showed: `antikeywords`, `title_keywords`, `seller_locations` (against `location`), `exclude_sellers` (against `seller`), `seller_min_rating`. | |
| details | `get_listing_details(...)`, unless another tenant's search read it recently (the shared cache). | yes |
| full | The keyword filters again with the description; `add_seller_info`, which reads the seller's profile at most once a month per seller; the seller filters again. | yes (`read_seller_profile`) |
| evaluate | The item's AI services, in order, until one answers. | |
| decide | A rating at or above the item's `rating` (4 by default) is notified; every decision is recorded with its reason. | |
| notify | One message per search, through each of the user's channels. | |

Timers also run `check_status` (every 12 hours, and before each digest) and a cleaner that
applies the marketplace's `data_policy`.

## Searching: search_pages and read_search_page

`search_pages(item_config)` turns an item into the searches to run, one `SearchPage` each:

| `SearchPage` field | Meaning |
| --- | --- |
| `city` | The `search_city` value searched, or `""`. |
| `city_name` | A readable name for the log ("Houston"). |
| `radius` | The radius searched, or `None`. |
| `phrase` | The search phrase. |
| `url` | The search's identity, and a link a person could open. |

The engine reuses the results of a `url` for an identical search (the same section, the same
`url`) of another tenant within a minute, so **the URL must differ whenever the results would
differ**: put every filter in it. A search page that cannot be written as a website URL gets a
fragment that identifies it (aimm-ebay adds `#aimm=<hash of the request>`).

To carry more than the five fields to `read_search_page`, subclass `SearchPage`. The engine
hands `read_search_page` the same object that `search_pages` returned:

```python
@dataclass
class FeedSearch(SearchPage):
    """One search of an item, with the filters the feed applies."""

    min_price: float | None = None
    max_price: float | None = None
    conditions: Tuple[str, ...] = field(default_factory=tuple)
```

The example makes one search for each city and phrase, applying the price range and its
`condition` option:

```python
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
```

`read_search_page(page)` returns the listings the page shows, with what a results page has:
the id, title, price, place, photo and link. Filter on the site's side whatever the site can
filter (price, condition, place): every listing returned costs a listing page later.

```python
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
```

Return listings that are for sale only. A page with no results returns `[]` (the engine logs
that nothing was found); a page that cannot be read raises (see
[Errors and retries](#errors-and-retries)).

## Listings: what to fill in

`ai_marketplace_monitor.listing.Listing` is the one record of a listing that every stage reads.

| Field | Set from | Used for |
| --- | --- | --- |
| `marketplace` | always `self.market_type` (not the section's name) | finding the marketplace's data policy, `display_separately`, the status check, the message title ("Found 2 new bikes from example") |
| `name` | `""`: the engine sets the item's name | |
| `id` | the search page | the record of what aimm decided, per marketplace and id: stable, unique, the same as `listing_id(post_url)` |
| `title` | the search page | the title filters, the AI, messages |
| `price` | the search page | price filters, price drops, the AI, messages. Write it as people read it, with the currency: `"$350"`, `"85 EUR"`. A reduced price as `"$80 \| $100"` (current first) lets aimm see the drop. |
| `image` | the search page | the photo the AI looks at (aimm downloads and shrinks it) and the channels attach: an http(s) URL, or `""` |
| `post_url` | the search page | the link in messages; with its query removed, the key of the cached details and the listing's identity in one search |
| `location` | the search page | `seller_locations`, the AI, messages |
| `condition` | the listing page | the AI |
| `description` | the listing page | `keywords` and `antikeywords`, the AI, messages |
| `seller` | the listing page | `exclude_sellers`, the AI |
| `seller_id`, `seller_info` | the listing page | see [Sellers](#sellers) |
| `seller_parsed` | the listing page: `True` | whether the page was read for its seller |
| `post_date`, `delivery` | the listing page, where the site says | when it was posted (ISO 8601) and how it is delivered, in the site's words |

A listing's details replace what the search page showed **only** for `condition`, `seller`,
`description`, `seller_id`, `seller_info`, `post_date` and `delivery`: the title, price, photo,
place and link always come from the search page. So `read_search_page` must fill those, even if
the listing page has them too.

The example builds both from one feed entry:

```python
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
```

## The listing page: get_listing_details

`get_listing_details(post_url, item_config, price=None, title=None)` returns the listing as its
page shows it, and whether it came from a cache of the plugin's own:

```python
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
```

- Return a **complete** listing: title, price, photo and link as well as the details.
  `aimm check <url>` calls this method with only the URL (and `price=""`, `title=""`) and uses
  everything it returns.
- The engine caches the details for every tenant: it calls the method only when no tenant's
  search has read the page recently, and caches what it returns. You do not need a cache of
  your own. (aimm-ebay looks in the cache itself and compares `price` and
  `title` with what the search page showed, to read the page again when either changed.)
- Return `from_cache = True` only for details you did not fetch: the engine then neither waits
  `listing_page_delay` nor counts a call toward the quota.
- Raise if the listing is gone or cannot be read.

## Sellers

aimm judges the seller as well as the item: the AI is told what is known about the seller, and
`seller_min_rating` excludes sellers rated below it. A plugin supplies what the marketplace
shows, in two places.

**On the listing page:** set `seller_id`, and `seller_info = {"seller": {...}}` with the fields
of `ai_marketplace_monitor.seller.Seller` that the page shows (only those: aimm builds a
`Seller` from the dict, and any other key is an error):

| `Seller` field | Meaning |
| --- | --- |
| `id`, `name` | The seller's id (required) and name. |
| `platform` | The marketplace, for "joined <platform> in 2019". |
| `joined_year` | The year the account was created. |
| `rating`, `rating_count` | The average rating out of 5 and the number of ratings. A low rating from fewer than 3 ratings is not held against the seller. |
| `highly_rated` | A "highly rated" badge. |
| `active_listings`, `active_listings_capped` | Listings for sale; `capped` if the site shows "20+". |
| `sold_listings` | Listings sold. |
| `strengths`, `reviews` | What buyers say, and a few recent reviews. |
| `badges` | What the marketplace confirmed: "Verified ID". |
| `profile_checked`, `checked_at` | Whether, and when, the profile was read. |

**On the profile:** `read_seller_profile(seller_id, item_config)` returns a `Seller` with what
the profile adds. aimm merges it into what the listing page showed (a value the profile does
not give is kept), caches the seller by id for a month in a cache that every marketplace shares,
and writes `seller_info["summary"]` and `seller_info["warnings"]` (a new account, a low rating,
many listings and no sales) for the AI and the messages.

```python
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
```

- Sellers are cached by id across marketplaces, so give ids a prefix that no other
  marketplace uses (`example:s1`, aimm-ebay's `ebay:<username>`) unless the site's ids are
  unique on their own.
- A profile that cannot be read: raise. aimm logs it, marks the seller "not verified" in the
  messages, tells the AI so, and tries again the next time a listing of the seller gets this
  far.
- A marketplace without profiles: put everything the listing shows in `seller_info["seller"]`
  with `"profile_checked": True` and `"checked_at": time.time()`. aimm then takes the profile
  as read and does not call `read_seller_profile` (aimm-ebay does this; its
  `read_seller_profile` returns `Seller(id=seller_id, platform="eBay")`).
- A listing without a `seller_id` gets no seller check at all: messages say the seller is "not
  verified (no seller information)".

## Whether listings sold: check_status

Every 12 hours, and before each daily digest, aimm asks the marketplace about the listings it
notified in the last 7 days (at most 10 per item, and not those checked in the last 20 hours),
so that the digest can say which sold. `check_status(records, as_of)` gets
`ai_marketplace_monitor.evaluations.EvaluationRecord`s (with `id`, `url`, `title`, `price`,
`state`, ...), sets on each what it found, and returns how many it read; the engine saves the
changes.

```python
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
```

- `state` is `AVAILABLE`, `PENDING` or `SOLD` (from `ai_marketplace_monitor.evaluations`);
  leave a record you could not read as it is.
- The number returned counts toward the quota.
- A marketplace that cannot tell whether a listing sold keeps the default, which reads none and
  returns 0.
- Handle errors per record (skip the record, or stop on a rate limit as aimm-ebay does): an
  exception from the method only logs a warning, and the digest uses what was known.

## URLs

```python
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
```

`aimm check <url>` asks each marketplace of the item for `listing_id(url)` and checks the
listing with the first that answers, so **`listing_id` must return `""` for any URL that is not
one of yours**; check the host. `listing_url(listing_id(url))` must give a URL that
`get_listing_details` reads. `seller_url(seller_id)` is the seller's profile, and
`seller_id_from_url(text)` the seller id of a profile URL (or `""`).

## Locations

`search_city` is a list of place values in the marketplace's own form: a postal code (eBay), a
location code (such as `"houston"` or a numeric id), a city code (the example). With it go
lists of the same length: `city_name` (readable names; by default each value capitalized),
`radius` and `currency`. A whole number in `search_city` (a ZIP code written without quotes)
arrives as text.

| Hook | What it does |
| --- | --- |
| `check_search_city(city)` on the common option class | Checks one value; raise `ValueError` if it is not in your format. It is called for every value, including those from regions. |
| `location_type` (a `ClassVar` on the common option class) | The marketplace's key in a table of values by type: `search_city = { example = "houston", ebay = "77002" }` gives each marketplace of an item its own value. Set it to your `market_type`. |
| `requires_location` | `False` if a search without a place makes sense: then `search_pages` sees no `search_city` (the example searches every city; eBay the whole country). |
| `supports_regions` | `True` lets sections use `search_region`: aimm replaces their cities, radii and currencies with those of the `[region.*]` sections, taking your type's values. Ship regions of your codes with `system_config_path()`. |
| `find_location(place)` (class method) | For the configure chat: places matching what the user typed, best first, as `{"place": ..., "detail": ..., "search_city": ...}`; `None` if you cannot look places up. Raise `RuntimeError` or `OSError` if the lookup fails. |
| `location_from_url(text)` (class method) | The `search_city` value in a search URL the user pasted, or `None`. |
| `strict_locations` | `True` when a value cannot be worked out from a place's name (a site's own location ids): the configure chat then accepts only values from `find_location`, from a pasted URL, or already in the config, never one the AI guessed. |

The example's `find_location` searches a built-in table; a real marketplace asks its site:

```python
def find_location(place: str) -> List[Dict[str, Any]]:
    """The cities whose name has what the user typed, with their codes."""
    wanted = place.strip().lower()
    return [
        {"place": name, "detail": f"city code {code}", "search_city": code}
        for code, name in CITIES.items()
        if wanted and (wanted in name.lower() or wanted == code)
    ]
```

## Being polite: delays, quotas and caches

A monitor searches again and again; a marketplace that sees aimm as a burden blocks it. aimm
gives you these tools, and you should use them:

- **One call at a time.** An instance is called by one thread at a time (unless
  `thread_safe`), so one section never runs two requests to the site at once.
- **Delays.** The engine sleeps `search_page_delay`, `listing_page_delay` and
  `profile_page_delay` seconds (5 by default) after each search page, each uncached listing
  page and each profile. Keep them for a website. Set them to 0 only where the plugin paces
  itself (aimm-ebay's client) or fetches nothing (the example's cached feed).
- **Shared reads.** Identical searches of several tenants are read once, and a listing page
  read for one tenant serves every tenant (until the data policy's `max_age`). A seller's
  profile is read at most once a month.
- **Quotas.** `quota()` returns the calls the marketplace allows in a period, from
  `ai_marketplace_monitor.marketplaces.base.Quota`. The engine counts every search page,
  uncached listing page, seller profile and status check of every tenant against it, stretches
  the search intervals as it runs low, and stops searching for the rest of the period when it is
  used up, saying so once in the log. Searches that share `key` share the quota:

  ```python
  # from aimm-ebay: 5,000 calls a day, shared by every section that uses the same application
  def quota(self: "EbayMarketplace") -> Quota:
      app_id = getattr(getattr(self, "config", None), "app_id", None) or ""
      return Quota(DAILY_CALLS, 24 * 60 * 60, key=f"ebay:{app_id}")
  ```

  `Quota(calls, period=86400, key="")`: periods are counted from the epoch (a day is a UTC
  day), and an empty `key` shares the quota between every section of your type.
- **Your own caches.** Cache what several calls need (a token, a feed, a session) in the
  instance. The example reads its feed at most once a minute, however many phrases and cities
  an item has:

  ```python
  def feed(self: "ExampleMarketplace") -> Dict[str, Any]:
      """The feed, read again once it is FEED_TTL seconds old."""
      if self._feed is None or time.monotonic() - self._feed_read_at > FEED_TTL:
          assert self.config.feed is not None  # validate_config
          self._feed = load_feed(self.config.feed, self.config.feed_token)
          self._feed_read_at = time.monotonic()
      return self._feed
  ```

- **Proxies.** `self.config.monitor_config.get_proxy_options()` returns one of the `[monitor]`
  section's proxies as `{"server", "username", "password", "bypass"}` (or `None`); aimm-ebay
  passes it to `requests`, aimm-browser to Playwright.
- **Timeouts.** Give every request a timeout. A call that hangs holds the instance, and every
  tenant that shares it waits.

## The marketplace's rules for its data

A marketplace's terms may limit how long its data is kept and how it is shown. Declare the rules;
the engine enforces them, so that the plugin cannot forget.

| Hook | Meaning |
| --- | --- |
| `data_policy()` returns `DataPolicy(retention=None, max_age=None, delete_when_gone=False)` | `retention`: seconds listings, sellers and the decisions about them are kept. `max_age`: seconds a listing's cached details may be used before the page is read again. `delete_when_gone`: delete a listing (and the decisions about it) once the status check sets it `SOLD` (sold or gone). The defaults impose nothing. |
| `display_separately = True` | The marketplace's listings get messages, and digest sections, of their own. |

```python
# from aimm-ebay: read again after six hours, kept 30 days, deleted once sold or ended
@classmethod
def data_policy(cls: type["EbayMarketplace"]) -> DataPolicy:
    return DataPolicy(retention=RETENTION, max_age=MAX_AGE, delete_when_gone=True)
```

## Errors and retries

What happens to an exception depends on where it is raised:

| Raised in | What aimm does |
| --- | --- |
| `handle_<option>`, `validate_config` (`ValueError`) | The configuration is not valid: the tenant is not started (or keeps running its previous configuration), and the message is logged once. |
| `prepare_search`, `search_pages` | The search job fails, and is tried again after 60 seconds, then 120, and given up after 3 tries (the engine's defaults). |
| `read_search_page` | That page is skipped and the error logged; the other pages of the search go on. The next scheduled search tries again. |
| `get_listing_details` | The listing is left out of this search, with the error logged; it is not recorded, so the next search tries it again. |
| `read_seller_profile` | The seller is "not verified"; tried again with the seller's next listing. |
| `check_status` | A warning; the digest uses the status known so far. |

So:

- Raise on failure; never return an empty result for an error, except on purpose. aimm-ebay
  returns `[]` from `read_search_page` when eBay says the application is rate limited, with a
  warning instead of an error.
- Do not retry for minutes inside a method: the instance is held, and a long wait delays every
  tenant. A few quick retries of a flaky page are fine (aimm-browser's `goto_url` retries).
- Let `KeyboardInterrupt` through.
- Never put a credential in an exception message or the log; take it out of the errors your
  HTTP client raises.
- Log with `self.logger` (it may be `None`), with `hilight` markup:
  `self.logger.warning(f"{hilight('[Search]', 'fail')} {e}")`.

## The plugin's own state

`self.store` is a small key-value cache that aimm keeps for the plugin, set on each instance
by the engine after `configure` (and `None` outside an engine). It is shared by every tenant,
so keep only public data there, such as listing pages or a location table.

| Method | |
| --- | --- |
| `get(key, default=None)` | The value, or `default`. |
| `set(key, value, expire=None, tag=None, owner="")` | Keep a JSON-able `value` for `expire` seconds (forever without). `owner=self.market_type` puts it under your data policy. |
| `delete(key)` | Remove a value. |
| `now()` | The engine's time (a fake clock in tests). |
| `state_get(key, default=None)`, `state_set(key, value)` | Small values without expiry. |

Keys are strings or tuples of strings and numbers; start them with something of your own
(`("example-locations", place)`). `Listing.from_cache(post_url, self.store, max_age=...)` and
`listing.to_cache(post_url, self.store)` read and write a listing's cached details, as the
engine does.

## API marketplaces and browser marketplaces

**An API marketplace** (aimm-ebay) calls the marketplace's web API with `requests` or an SDK:

- make the client in `configure` (keep it when the keys did not change, so a token is kept)
  and close it in `stop`;
- read keys from the section, with environment variables as defaults, and check that they are
  there in `validate_config`;
- declare the API's `quota()` and the terms' `data_policy()` and `display_separately`;
- set the delays to 0 if the client paces itself.

**A browser marketplace** reads a website in Chromium. The core has no browser:
depend on `aimm-browser` and subclass `aimm_browser.BrowserMarketplace` instead of
`Marketplace`. It gives you:

| | |
| --- | --- |
| `__init__(name, logger=None, browser=None)` | The engine's `cls(name, logger)` works; a `browser` is given only by tests and the configure chat. |
| `resources()` | Declares aimm-browser's shared Chromium: the engine starts one for all browser marketplaces of a run, and stops it at shutdown. |
| `in_browser(fn, *args)` | Runs `fn` on the browser's thread. Playwright's sync API works only on the thread that made the browser, and the engine calls your methods from any worker thread, so **every method that touches a page must run through it**: `return self.in_browser(self._read_search_page, search)`. |
| `create_page()`, `self.page` | The page to use, in the shared browser (or the given one), with the `[monitor]` proxy. |
| `goto_url(url)` | Navigates, taking turns with the browser's other users, retrying a failed load. |
| `saved_session()`, `discard_session()`, `has_login_cookie(context)` | Hooks for keeping a login between runs: return the browser state saved by your last login. |
| `is_stopping()` | Whether the engine is stopping: end a wait (for a login) when it is. |
| `needs_browser`, `listing_needs_browser(post_url)` | Whether searching (or checking a listing) needs the browser. |
| `web_pages()` | Adds aimm-browser's browser view to the web UI, where a user can finish a login. |

A `read_search_page` that goes through it looks like this:

```python
def read_search_page(self: "ShopMarketplace", search: SearchPage) -> List[Listing]:
    return self.in_browser(self._read_search_page, search)
```

Use the browser only when there is no API: it is slower, heavier, and breaks when the site
changes its pages. Read pages defensively, keep the parsing in page classes that tests can run
on saved HTML (such as copies in `tests/*.html`, read offline), and keep the delays.

## The configure chat

aimm-configure writes configurations through a chat; a marketplace teaches it about itself with
class methods that return plain data (see [README.md](README.md#the-configure-chat-and-mcp)).
The example keeps them in `guidance.py`.

**`starter_config()`**: the marketplace's section in a new configuration, as TOML. Secrets as
references:

```python
STARTER_CONFIG = """\
[marketplace.example]
# the listings: a JSON file, or an http(s) URL
feed = "~/listings.json"
# feed_token = "${EXAMPLE_FEED_TOKEN}"   # for a feed URL that needs a token
"""
```

**`option_help()`**: help on your options, and additions to aimm's help on the common ones
(the `search_city` text below is added to what aimm says about `search_city`):

```python
OPTION_HELP: Dict[str, Any] = {
    "feed": {
        "determine": "Where the listings are: ask the user for the file or URL of their feed.",
        "format": 'a path or an http(s) URL, e.g. "~/listings.json"',
    },
    "feed_token": {
        "determine": "Only for a feed URL that needs a token; never ask for the token itself.",
        "format": 'a reference to an environment variable, e.g. "${EXAMPLE_FEED_TOKEN}"',
        "default": "no token",
        "secret": True,
    },
    # added to aimm's own help on search_city
    "search_city": (
        "Example Market: a city code, e.g. `houston`; use find_location. Without one, every "
        "city is searched."
    ),
    ...
}
```

**`playbook(name)`**: what the chat should know when it edits a kind of section. A
marketplace's playbook is read for every kind while the configuration has a section of it, so
`"item"` is where advice on writing items for your site goes:

```python
PLAYBOOKS: Dict[str, str] = {
    "marketplace": """\
**Example Market** (`market_type = "example"`) reads listings from a JSON feed. Name its
section `example`; `feed` is the path or URL of the feed. A feed URL that needs a token gets
`feed_token = "${EXAMPLE_FEED_TOKEN}"`; never ask the user to type the token. Run
`example.check_feed` to check that the feed can be read.
""",
    "item": """\
- Example Market matches every word of a search phrase in the title: keep phrases short.
""",
}
```

**`configure_tools(provider)`**: tools the chat offers as `<provider>.<name>`. They get the
section's values in effect (`${VAR}` read), may use the network, and never change the
configuration:

```python
def configure_tools(provider: str) -> List[Dict[str, Any]]:
    """The tools this marketplace adds to the configure chat, as ``<provider>.<name>``."""
    return [
        {
            "name": "check_feed",
            "help": (
                "Reads the section's feed, read-only: how many listings it has, and their "
                "cities (search_city values)."
            ),
            "args": {},
            "run": check_feed,
        }
    ]
```

Good tools for a marketplace check credentials (aimm-ebay's `ebay.check_credentials`), or turn a
URL the user pasted into options.

**`find_location`, `location_from_url`, `strict_locations`**: see [Locations](#locations).

The web UI reads `form_schema()` and `item_form_schema()` (lists of field descriptions, in the
format aimm-webui defines); without them it derives forms from the option classes.

## Testing

The example's tests (`tests/test_marketplace.py`) show what to test. Install the plugin in a
virtual environment first, so that its entry point exists:

```bash
uv venv .venv
uv pip install -p .venv/bin/python --no-sources -e ../ai-marketplace-monitor -e . pytest pytest-asyncio
.venv/bin/python -m pytest
```

**The entry point:**

```python
def test_the_entry_point_registers_the_marketplace() -> None:
    assert supported_marketplaces["example"] is ExampleMarketplace
```

**Options**, through `Config.from_dict`, aimm's own parser, with the demo AI and channel
registered for the other sections (an autouse fixture calls `install_demo_providers`):

```python
def test_item_options_fall_back_to_the_marketplace(feed: Path) -> None:
    data = config_of(feed)
    data["marketplace"]["example"]["condition"] = ["good", "like_new"]
    config = Config.from_dict(data)
    [page] = marketplace_of(config).search_pages(config.item["bike"])
    assert isinstance(page, FeedSearch)
    # the city and condition of the marketplace, the price of the item
    assert (page.city, page.conditions, page.max_price) == ("houston", ("good", "like_new"), 500)
```

**Secrets** a tenant's file must not set:

```python
def test_a_tenant_never_sets_the_feed_token(feed: Path) -> None:
    tenant = {"marketplace": {"example": {"feed_token": "abc"}}}
    with pytest.raises(ValueError, match="a secret"):
        check_tenant_sections("alice", tenant, monitor_settings({}))
```

**A run of the engine**: the search finds the listings, the demo AI rates them (4, "Good
match", by default), and the demo channel receives the message. The configuration:

```python
def config_of(feed: Path) -> Dict[str, Any]:
    """A configuration: the example marketplace in Houston, the demo AI and channel."""
    return {
        "marketplace": {"example": {"feed": str(feed), "search_city": "houston"}},
        # the demo AI rates every listing 4 ("Good match") unless told otherwise; the test
        # photos are not downloaded
        "ai": {"demo": {"use_images": False}},
        "notification": {"phone": {"type": "demo", "demo_token": "t"}},
        "item": {
            "bike": {"search_phrases": "road bike", "max_price": 500, "antikeywords": "parts"}
        },
        "user": {"demo_chat": "me"},
    }
```

and the test:

```python
async def test_the_engine_finds_rates_and_notifies(feed: Path) -> None:
    engine = Engine(MemorySource(config_of(feed)), EngineOptions(**FAST), store=MemoryStore())
    await engine.start()
    await engine.drain()
    assert engine.errors == {}
    tenant = engine.tenants["default"]
    records = {r.id: r for r in iter_evaluations(tenant.store)}
    # 101 rated and notified; 102 excluded before the AI; 103, 104 and 105 never found
    assert {k: r.stage for k, r in records.items()} == {"101": NOTIFIED, "102": EXCLUDED}
    [ai] = engine.instances(DemoAI)
    [request] = ai.requests
    # the AI read the listing's page and the seller's profile
    assert "Shimano 105" in request["prompt"] and "12 sold listings" in request["prompt"]
    assert DemoChannel.sent_to == [("me", "Found 1 new bike from example")]
    ...
    await engine.stop()
```

`engine.errors` holds why a tenant's configuration was refused: check it first when nothing
happens. To make the AI reject a listing, give `DemoAI` an answer: `ai.answers =
["Rating 2: Not what the user wants."]`. For a site, record real responses (pages, JSON) once,
and serve them from a fake in the tests, as aimm-ebay's `FakeBrowseAPI` does; never call the
live site in the test suite.

## Checklist

- [ ] `pyproject.toml` registers the class under `ai_marketplace_monitor.marketplaces`, with
      the `market_type` as the name, and depends on `ai-marketplace-monitor>=1.0.0.dev0,<2`.
- [ ] Option classes: a `MarketItemCommonConfig` subclass with `location_type`, your common
      options (`option(Fallback...)`) and `check_search_city`; `MarketplaceConfig` and
      `ItemConfig` subclasses; a `handle_<option>` for each option.
- [ ] Secrets named so that `is_sensitive_key` matches them, shown as `"${VAR}"` in
      `starter_config` and `option_help`; no secret in logs or errors.
- [ ] `get_config`, `get_item_config`, `validate_config` (no network).
- [ ] `__init__(name, logger=None)`; clients made in `configure`, closed in `stop`.
- [ ] `search_pages` reads every common option through `resolve_option`, and gives each
      distinct search a distinct `url`.
- [ ] `read_search_page` fills `marketplace` (your `market_type`), `id`, `title`, `price` (with
      its currency), `image`, `post_url` and `location`, and returns only listings for sale.
- [ ] `get_listing_details` returns a complete listing, with `description`, `condition`,
      `seller`, `seller_id`, `seller_info` and `seller_parsed = True`.
- [ ] Sellers: `read_seller_profile`, or `profile_checked` in `seller_info` if there are no
      profiles; seller ids that cannot collide with another marketplace's.
- [ ] `check_status`, if the site can tell that a listing sold.
- [ ] `listing_url`, `listing_id` (`""` for other sites' URLs), `seller_url`,
      `seller_id_from_url`.
- [ ] `requires_location`, `supports_regions`, `strict_locations` set to what the site does.
- [ ] Delays kept for a website; `quota()` and `data_policy()` if the site or its terms have
      limits; `display_separately` if the terms require it.
- [ ] Timeouts on every request; errors raised, not swallowed.
- [ ] `display_name`, `type_description`, `starter_config`, `option_help`, `playbook`, and the
      location hooks for the configure chat; `configure_tools` where a check helps.
- [ ] Tests: the entry point, the options, the searches on recorded data, and an engine run
      with `DemoAI` and `DemoChannel`.
