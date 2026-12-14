from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple, Type

from .utils import CacheType, hash_dict

if TYPE_CHECKING:
    from .store import StoreScope

# when the details were cached, kept with them
CACHED_AT = "_cached_at"


@dataclass
class Listing:
    marketplace: str
    name: str
    # unique identification
    id: str
    title: str
    image: str
    price: str
    post_url: str
    location: str
    seller: str
    condition: str
    description: str
    # the seller's id on the marketplace, and what aimm learned about them: a summary and
    # warning signs (see seller.py). Not part of the hash: they do not change the listing.
    seller_id: str = ""
    seller_info: Dict[str, Any] = field(default_factory=dict)
    # whether the page was read for seller information (an unavailable seller panel too)
    seller_parsed: bool = False
    # when it was posted (ISO 8601) and how it is delivered (the marketplace's own terms),
    # where the marketplace says; "" otherwise. Not part of the hash.
    post_date: str = ""
    delivery: str = ""
    # the URLs of the listing's photos, where the marketplace gives them (``image`` is the main
    # one, and may or may not be among them). Not part of the hash.
    images: List[str] = field(default_factory=list)

    @property
    def seller_state(self: "Listing") -> str:
        """How much is known about the seller: "", "listing" (the listing page) or "profile"."""
        seller = (self.seller_info or {}).get("seller") or {}
        if seller.get("profile_checked"):
            return "profile"
        return "listing" if self.seller_info else ""

    @property
    def content(self: "Listing") -> Tuple[str, str, str]:
        return (self.title, self.description, self.price)

    @property
    def hash(self: "Listing") -> str:
        # without the url (which differs between search pages) and the image
        return hash_dict(
            {
                x: (y.split("?")[0] if x == "post_url" else y)
                for x, y in asdict(self).items()
                if x
                not in (
                    "image",
                    "seller_id",
                    "seller_info",
                    "seller_parsed",
                    "post_date",
                    "delivery",
                    "images",
                )
            }
        )

    @classmethod
    def cache_key(cls: Type["Listing"], post_url: str) -> Tuple[str, str]:
        """The key of a listing's details in the store: its URL without the query."""
        return (CacheType.LISTING_DETAILS.value, post_url.split("?")[0])

    @classmethod
    def from_cache(
        cls: Type["Listing"],
        post_url: str,
        store: "StoreScope | None",
        max_age: float | None = None,
    ) -> Optional["Listing"]:
        """The cached details of a listing, or None (none, older than ``max_age`` seconds).

        Listing details are public: a marketplace keeps them in the shared area
        (``self.store``), where every tenant's search finds them.
        """
        if store is None:
            return None
        value = store.get(cls.cache_key(post_url))
        if not isinstance(value, dict):
            return None
        cached_at = value.pop(CACHED_AT, None)
        if max_age is not None and (
            not isinstance(cached_at, (int, float)) or store.now() - cached_at > max_age
        ):
            return None
        try:
            # a value that is not a listing's
            return cls(**value)
        except TypeError:
            return None

    @classmethod
    def forget(cls: Type["Listing"], post_url: str, store: "StoreScope | None") -> None:
        """Drop the cached details, so that the page is read again."""
        if store is not None:
            store.delete(cls.cache_key(post_url))

    def to_cache(
        self: "Listing",
        post_url: str,
        store: "StoreScope | None",
        expire: float | None = None,
    ) -> None:
        """Keep the details (for ``expire`` seconds, or until the data policy removes them)."""
        if store is None:
            return
        store.set(
            self.cache_key(post_url),
            {**asdict(self), CACHED_AT: store.now()},
            expire=expire,
            tag=CacheType.LISTING_DETAILS.value,
            # whose data it is, for its data policy
            owner=self.marketplace,
        )
