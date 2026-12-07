"""Seller information: caching it, the warning signs, and completing it from the profile."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any
from unittest.mock import MagicMock

import pytest

from aimm_core import seller as seller_module
from aimm_core.listing import Listing
from aimm_core.seller import seller_from_info, seller_status, seller_warnings
from aimm_core.store import StoreScope
from aimm_core.testing import MemoryStore
from tests.conftest import (
    DemoItemConfig,
    DemoMarketplace,
    DemoMarketplaceConfig,
    demo_listing,
)


@dataclass
class Seller(seller_module.Seller):
    """A seller of the demo marketplace."""

    platform: str = "Demo"


@pytest.mark.parametrize(
    "seller, expected",
    [
        (Seller(id="1", joined_year=2009, rating=4.6, rating_count=182), []),
        (Seller(id="1", joined_year=2025), ["new account (joined Demo in 2025)"]),
        (
            Seller(id="1", joined_year=2015, rating=3.2, rating_count=10),
            ["low rating (3.2 out of 5 from 10)"],
        ),
        # one bad rating is not enough
        (Seller(id="1", joined_year=2015, rating=1.0, rating_count=1), []),
        (
            Seller(
                id="1",
                joined_year=2015,
                active_listings=20,
                active_listings_capped=True,
                sold_listings=1,
            ),
            [
                "20+ active listings, likely a dealer or a shop",
                "20+ active listings but only 1 sold",
            ],
        ),
        (
            Seller(id="1", joined_year=2015, active_listings=6, sold_listings=0),
            ["6 active listings but none sold"],
        ),
        (
            Seller(id="1", joined_year=2026, active_listings=1),
            [
                "new account (joined Demo in 2026)",
                (
                    "a single listing on a new account, a pattern of bait listings: "
                    "check that the price is realistic"
                ),
            ],
        ),
    ],
)
def test_warning_signs(seller: Seller, expected: list) -> None:
    assert seller_warnings(seller, year=2026) == expected


def test_thresholds_can_be_changed_or_disabled() -> None:
    seller = Seller(
        id="1", joined_year=2025, rating=3.5, rating_count=5, active_listings=12
    )
    assert seller_warnings(seller, year=2026) == [
        "new account (joined Demo in 2025)",
        "low rating (3.5 out of 5 from 5)",
    ]
    assert seller_warnings(seller, 0, 0, 10, year=2026) == [
        "12 active listings, likely a dealer or a shop"
    ]


def test_the_summary_for_the_ai_and_the_buyer() -> None:
    seller = Seller(
        id="1",
        joined_year=2024,
        rating=4.6,
        rating_count=182,
        highly_rated=True,
        active_listings=20,
        active_listings_capped=True,
        sold_listings=1,
        strengths=["Item description (85)"],
        badges=["Confirmed phone"],
        reviews=["Great seller."],
        profile_checked=True,
    )
    assert seller.summary(reviews=False) == (
        "joined Demo in 2024, rated 4.6 out of 5 by 182 buyers, badge: highly rated, "
        "20+ active listings, 1 sold listing, buyers appreciate: Item description (85), "
        "badges: Confirmed phone"
    )
    assert seller.summary().endswith('. Recent reviews: "Great seller."')
    assert (
        Seller(id="2", joined_year=2025).summary() == "joined Demo in 2025, no ratings"
    )
    # without a platform
    assert (
        seller_module.Seller(id="3", joined_year=2020).summary()
        == "joined in 2020, no ratings"
    )


def test_sellers_are_cached() -> None:
    local = MemoryStore().shared
    Seller(
        id="7", name="Pat", joined_year=2020, profile_checked=True, checked_at=1.0
    ).to_cache(local, now=2.0)
    cached = Seller.from_cache("7", local)
    assert cached is not None and cached.joined_year == 2020 and cached.profile_checked
    assert Seller.from_cache("8", local) is None
    assert Seller.from_cache("", local) is None
    Seller(id="").to_cache(local)  # nothing to cache without an id
    assert len(list(local.items())) == 1
    Seller(id="9").to_cache(None)  # nor without a store
    assert Seller.from_cache("9", None) is None


def test_writing_a_seller_again_does_not_postpone_the_next_profile_visit() -> None:
    from aimm_core.seller import SELLER_CACHE_SECONDS, UNCHECKED_CACHE_SECONDS

    store = MemoryStore()
    local = store.shared
    day = 24 * 3600.0
    now = 1_000_000_000.0
    store.clock = lambda: now
    seller = Seller(id="7", profile_checked=True, checked_at=now - 20 * day)
    seller.to_cache(local)
    # it expires when the profile turns a month old, not a month from now
    store.clock = lambda: now + SELLER_CACHE_SECONDS - 20 * day - 5
    assert local.get(("seller-info", "7")) is not None
    store.clock = lambda: now + SELLER_CACHE_SECONDS - 20 * day + 5
    assert local.get(("seller-info", "7")) is None
    assert not seller.needs_profile(now)
    assert seller.needs_profile(now + 11 * day)
    # a profile that could not be read is tried again within a day
    store.clock = lambda: now
    Seller(id="8", joined_year=2020).to_cache(local)
    store.clock = lambda: now + UNCHECKED_CACHE_SECONDS - 5
    assert local.get(("seller-info", "8")) is not None
    store.clock = lambda: now + UNCHECKED_CACHE_SECONDS + 5
    assert local.get(("seller-info", "8")) is None
    assert Seller(id="8").needs_profile(now)


def test_a_later_reading_completes_an_earlier_one() -> None:
    seller = Seller(
        id="1", name="Pat", joined_year=2020, active_listings=4, profile_checked=True
    )
    seller.update(Seller(id="1", rating=4.9, rating_count=12))
    assert (seller.joined_year, seller.active_listings, seller.rating) == (2020, 4, 4.9)


def test_a_count_of_zero_is_kept() -> None:
    """0 == False in Python: a profile with nothing sold must still say so."""
    seller = Seller(id="1", joined_year=2015)
    seller.update(
        Seller(id="1", active_listings=8, sold_listings=0, profile_checked=True)
    )
    assert seller.sold_listings == 0
    assert seller_warnings(seller, year=2026) == ["8 active listings but none sold"]


def _listing(**kwargs: Any) -> Listing:
    values: dict[str, Any] = {
        "name": "ipad",
        "title": "iPad",
        "price": "$200",
        "post_url": "https://demo.example/item/1",
        "seller": "Sam Roe",
        "condition": "used",
        "description": "works",
    }
    values.update(kwargs)
    return demo_listing("1", **values)


def test_seller_information_does_not_change_the_listing_hash() -> None:
    """Cached AI answers and notifications stay valid."""
    plain = _listing()
    with_seller = _listing(seller_id="2", seller_info={"warnings": ["new account"]})
    assert plain.hash == with_seller.hash


def test_cached_listings_without_seller_fields_still_load() -> None:
    local = MemoryStore().shared
    old = asdict(_listing())
    del old["seller_id"], old["seller_info"]
    local.set(("listing-details", "https://demo.example/item/1"), old)
    loaded = Listing.from_cache("https://demo.example/item/1", local)
    assert loaded is not None and loaded.seller_info == {}


# --- the marketplace: the rating filter, completing seller information
def _marketplace(store: StoreScope | None = None, **kwargs: Any) -> DemoMarketplace:
    mp = DemoMarketplace()
    mp.configure(DemoMarketplaceConfig(name="demo", search_city=["houston"], **kwargs))
    # the shared area of a store, as the engine gives it
    mp.store = MemoryStore().shared if store is None else store
    return mp


def _item_config(**kwargs: Any) -> DemoItemConfig:
    return DemoItemConfig(name="ipad", search_phrases=["ipad"], **kwargs)


def _rated(rating: float, count: int) -> Listing:
    return _listing(
        seller_id="1",
        seller_info={"seller": {"id": "1", "rating": rating, "rating_count": count}},
    )


def test_seller_min_rating_excludes_low_rated_sellers() -> None:
    mp = _marketplace(seller_min_rating=4)
    item = _item_config()
    assert mp.exclusion_reason(_rated(3.5, 10), item) == "seller rated 3.5 out of 5"
    assert mp.exclusion_reason(_rated(4.5, 10), item) is None
    assert mp.exclusion_reason(_rated(1.0, 2), item) is None  # too few ratings
    assert mp.exclusion_reason(_listing(), item) is None  # no ratings
    # the item can turn it off
    assert (
        mp.exclusion_reason(_rated(3.5, 10), _item_config(seller_min_rating=0)) is None
    )


@pytest.mark.parametrize("value", [6, -1, "four", True])
def test_seller_min_rating_must_be_0_to_5(value: Any) -> None:
    with pytest.raises(ValueError, match="seller_min_rating"):
        _item_config(seller_min_rating=value)


def test_an_unread_profile_is_logged() -> None:
    mp = _marketplace()  # no profiles: reading one fails
    mp.logger = MagicMock()
    listing = _listing(
        seller_id="9",
        seller_info={"seller": {"id": "9", "platform": "Demo", "joined_year": 2015}},
    )
    mp.add_seller_info(listing, _item_config())
    assert mp.exclusion_reason(listing, _item_config()) is None
    logged = " ".join(str(c) for c in mp.logger.info.call_args_list)
    assert "Could not read the profile of seller 9" in logged
    assert "not verified (profile could not be read)" in logged


def test_seller_information_is_completed_from_the_profile_once() -> None:
    mp = _marketplace()
    mp.sellers["9"] = Seller(
        id="9", active_listings=1, profile_checked=True, reviews=["No show."]
    )
    listing = _listing(
        seller_id="9",
        seller_info={
            "seller": {
                "id": "9",
                "name": "Sam Roe",
                "platform": "Demo",
                "joined_year": 2026,
            }
        },
    )
    assert mp.add_seller_info(listing, _item_config()) is True  # the profile was opened
    assert mp.calls == ["seller 9"]
    assert listing.seller_info["summary"] == (
        'joined Demo in 2026, no ratings, 1 active listing. Recent reviews: "No show."'
    )
    assert listing.seller_info["warnings"][0] == "new account (joined Demo in 2026)"
    # the next listing of the same seller uses the cached profile
    again = _listing(
        seller_id="9",
        seller_info={"seller": {"id": "9", "platform": "Demo", "joined_year": 2026}},
    )
    assert mp.add_seller_info(again, _item_config()) is False
    assert (
        mp.calls == ["seller 9"] and again.seller_info["seller"]["active_listings"] == 1
    )
    # unless asked to read it again
    mp.add_seller_info(again, _item_config(), refresh=True)
    assert mp.calls == ["seller 9", "seller 9"]


def test_a_month_old_profile_is_read_again(aimm_cache: StoreScope) -> None:
    mp = _marketplace(aimm_cache)
    mp.sellers["9"] = Seller(id="9", active_listings=3, profile_checked=True)
    old = time.time() - 31 * 24 * 3600
    aimm_cache.set(
        ("seller-info", "9"),
        {"id": "9", "active_listings": 1, "profile_checked": True, "checked_at": old},
    )
    listing = _listing(seller_id="9", seller_info={"seller": {"id": "9"}})
    mp.add_seller_info(listing, _item_config())
    assert (
        mp.calls == ["seller 9"]
        and listing.seller_info["seller"]["active_listings"] == 3
    )
    assert listing.seller_info["seller"]["checked_at"] > old


def test_a_profile_rating_can_exclude_the_seller() -> None:
    """A rating known only from the profile (or the cache) is checked after enrichment."""
    mp = _marketplace(seller_min_rating=4)
    mp.sellers["9"] = Seller(id="9", rating=2.5, rating_count=12, profile_checked=True)
    listing = _listing(
        seller_id="9",
        seller_info={"seller": {"id": "9", "platform": "Demo", "joined_year": 2015}},
    )
    item = _item_config()
    assert (
        mp.exclusion_reason(listing, item) is None
    )  # the listing page showed no rating
    mp.add_seller_info(listing, item)
    assert mp.exclusion_reason(listing, item) == "seller rated 2.5 out of 5"


def test_a_failed_profile_keeps_what_the_listing_showed() -> None:
    mp = _marketplace()
    listing = _listing(
        seller_id="9",
        seller_info={"seller": {"id": "9", "platform": "Demo", "joined_year": 2015}},
    )
    mp.add_seller_info(listing, _item_config())
    assert listing.seller_info["summary"] == "joined Demo in 2015, no ratings"
    # nothing to do without a seller id
    plain = _listing()
    mp.add_seller_info(plain, _item_config())
    assert plain.seller_info == {}


_NEW_SELLER = {
    "seller": {"id": "9", "name": "Sam Roe", "platform": "Demo", "joined_year": 2026},
    "warnings": ["new account (joined Demo in 2026)"],
}
_STATUS = (
    "Sam Roe: joined Demo in 2026, no ratings; not verified (profile could not be read). "
    "Warning signs: new account (joined Demo in 2026)"
)


def test_the_seller_status_always_says_something() -> None:
    checked_at = time.mktime((2026, 10, 1, 12, 0, 0, 0, 0, -1))
    checked = {
        "seller": {
            "id": "1",
            "name": "Pat Doe",
            "platform": "Demo",
            "joined_year": 2009,
            "rating": 4.6,
            "rating_count": 182,
            "active_listings": 3,
            "sold_listings": 40,
            "reviews": ["Great seller."],
            "profile_checked": True,
            "checked_at": checked_at,
        },
        "warnings": [],
    }
    # reviews are left to the AI
    assert seller_status(checked) == (
        "Pat Doe: joined Demo in 2009, rated 4.6 out of 5 by 182 buyers, 3 active "
        "listings, 40 sold listings, profile checked 2026-10-01"
    )
    assert seller_status(_NEW_SELLER) == _STATUS
    # not logged in, or a listing from before seller information
    assert seller_status({}) == "not verified (no seller information)"
    assert seller_status({"warnings": ["new account"]}) == (
        "not verified (no seller information). Warning signs: new account"
    )


def test_the_seller_stored_on_a_listing() -> None:
    seller = seller_from_info(
        {"seller": {"id": "9", "joined_year": 2015, "unknown": 1}}
    )
    assert seller is not None and (seller.id, seller.joined_year) == ("9", 2015)
    assert seller_from_info(None) is None
    assert seller_from_info({"seller": {"name": "no id"}}) is None
