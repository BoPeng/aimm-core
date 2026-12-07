"""Listings: what identifies one, and its cache."""

from __future__ import annotations

from aimm_core.listing import Listing
from aimm_core.store import StoreScope
from aimm_core.testing import MemoryStore
from tests.conftest import demo_listing


def test_the_hash_ignores_what_changes_between_searches() -> None:
    listing = demo_listing("1")
    same = demo_listing(
        "1",
        post_url="https://demo.example/item/1?ref=another-search",
        image="https://demo.example/photo.jpg",
        post_date="2026-10-01T10:00:00",
        delivery="shipping",
        seller_parsed=True,
    )
    assert listing.hash == same.hash
    assert listing.hash != demo_listing("1", price="$90").hash
    assert listing.content == ("Road bike", "", "$100")


def test_how_much_is_known_about_the_seller() -> None:
    assert demo_listing("1").seller_state == ""
    assert (
        demo_listing("1", seller_info={"seller": {"id": "9"}}).seller_state == "listing"
    )
    checked = {"seller": {"id": "9", "profile_checked": True}}
    assert demo_listing("1", seller_info=checked).seller_state == "profile"


def test_listings_are_cached_by_their_url(aimm_cache: StoreScope) -> None:
    listing = demo_listing("1", description="a fine bike")
    listing.to_cache("https://demo.example/item/1?ref=search", aimm_cache)
    cached = Listing.from_cache("https://demo.example/item/1?ref=other", aimm_cache)
    assert cached == listing
    # owned by its marketplace, for its data policy
    assert aimm_cache.evict(owner="demo") == 1
    listing.to_cache("https://demo.example/item/1?ref=search", aimm_cache)
    Listing.forget("https://demo.example/item/1", aimm_cache)
    assert Listing.from_cache("https://demo.example/item/1", aimm_cache) is None
    # nothing is cached without a store
    listing.to_cache("https://demo.example/item/1", None)
    assert Listing.from_cache("https://demo.example/item/1", None) is None


def test_cached_details_older_than_a_max_age_are_not_used() -> None:
    store = MemoryStore()
    store.clock = lambda: 1000.0
    demo_listing("1").to_cache("https://demo.example/item/1", store.shared)
    store.clock = lambda: 1100.0
    assert Listing.from_cache("https://demo.example/item/1", store.shared, max_age=200)
    assert (
        Listing.from_cache("https://demo.example/item/1", store.shared, max_age=50)
        is None
    )


def test_a_cached_value_of_another_shape_is_not_a_listing(
    aimm_cache: StoreScope,
) -> None:
    aimm_cache.set(
        ("listing-details", "https://demo.example/item/2"), {"title": "only"}
    )
    assert Listing.from_cache("https://demo.example/item/2", aimm_cache) is None
    assert Listing.from_cache("https://demo.example/item/3", aimm_cache) is None
