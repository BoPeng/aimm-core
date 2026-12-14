"""The AI services that rate listings and summarize the daily digest.

An AI service is a plugin: a package that registers an ``AIBackend`` subclass under the entry
point group ``aimm_core.ai``, with its provider name as the name::

    [project.entry-points."aimm_core.ai"]
    myai = "aimm_myai:MyAIBackend"

An ``[ai.<name>]`` section is served by the provider its ``provider`` names, else by the
provider its name names, else by the only (or default) installed provider (see
``plugins.Registry.resolve``).

aimm does everything that is the same for every service: it writes the prompt, downloads and
shrinks the listing's photo, caches answers, spaces requests by ``rate_limit``, retries
failures (and a request with a photo without it), waits as long as a rate-limited service
asks, and reads the rating from the answer. A provider only connects to its service
(``connect``) and sends one request (``complete``).
"""

import base64
import io
import os
import re
import time
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from logging import Logger
from typing import (
    TYPE_CHECKING,
    Any,
    ClassVar,
    Dict,
    Generic,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
    TypeVar,
)

import requests  # type: ignore
from PIL import Image

from .listing import Listing
from .marketplaces import marketplace_class
from .marketplaces.base import TItemConfig, TMarketplaceConfig, resolve_option
from .plugins import Provider, Registry
from .utils import BaseConfig, CacheType, Counter, CounterItem, hash_dict, hilight

if TYPE_CHECKING:
    from .store import StoreScope

ENTRY_POINT_GROUP = "aimm_core.ai"


def marketplace_context(marketplace_config: Any) -> str:
    """Where a listing is, for the AI prompt: its marketplace's ``ai_context``."""
    try:
        return marketplace_class(marketplace_config).ai_context()
    except ValueError:  # its marketplace is not installed
        return marketplace_config.market_type or "an online marketplace"


# options that do not change what the AI is asked: changing them keeps its answers
NOT_ASKED = ("enabled", "rating", "search_interval", "max_search_interval", "start_at")


def _asked(config: Any) -> str:
    """A hash of a section's options that the AI's prompt may depend on."""
    values = asdict(config)
    for key in ("request", "searched_count", *NOT_ASKED):
        values.pop(key, None)
    return hash_dict(values)


def _answer_key(listing: Listing, item_config: Any, marketplace_config: Any) -> Tuple[Any, ...]:
    """The cache key of an AI answer.

    The options of the item and its marketplace that the prompt may depend on (not, e.g., the
    rating that decides what is notified), and how much was known about the seller, so that an
    answer given before the seller's profile could be read is not reused once it has been;
    later changes to a profile keep the answer.
    """
    key: Tuple[Any, ...] = (
        CacheType.AI_INQUIRY.value,
        _asked(item_config),
        _asked(marketplace_config),
        listing.hash,
    )
    return (*key, listing.seller_state) if listing.seller_state else key


@dataclass
class AIResponse:
    score: int
    comment: str
    name: str = ""

    NOT_EVALUATED: ClassVar = "Not evaluated by AI"

    @property
    def conclusion(self: "AIResponse") -> str:
        return {
            1: "No match",
            2: "Potential match",
            3: "Poor match",
            4: "Good match",
            5: "Great deal",
        }[self.score]

    @property
    def style(self: "AIResponse") -> str:
        if self.comment == self.NOT_EVALUATED:
            return "dim"
        if self.score < 3:
            return "fail"
        if self.score > 3:
            return "succ"
        return "name"

    @classmethod
    def from_cache(
        cls: Type["AIResponse"],
        listing: Listing,
        item_config: TItemConfig,
        marketplace_config: TMarketplaceConfig,
        store: "StoreScope | None",
    ) -> Optional["AIResponse"]:
        """The cached answer about a listing for an item, from the tenant's store."""
        if store is None:
            return None
        res = store.get(_answer_key(listing, item_config, marketplace_config))
        if not isinstance(res, dict):
            return None
        return AIResponse(**res)

    @classmethod
    def forget(
        cls: Type["AIResponse"],
        listing: Listing,
        item_config: TItemConfig,
        marketplace_config: TMarketplaceConfig,
        store: "StoreScope | None",
    ) -> None:
        """Drop the cached answer, so that the AI is asked again."""
        if store is not None:
            store.delete(_answer_key(listing, item_config, marketplace_config))

    def to_cache(
        self: "AIResponse",
        listing: Listing,
        item_config: TItemConfig,
        marketplace_config: TMarketplaceConfig,
        store: "StoreScope | None",
    ) -> None:
        if store is not None:
            store.set(
                _answer_key(listing, item_config, marketplace_config),
                asdict(self),
                tag=CacheType.AI_INQUIRY.value,
            )


# seconds in each unit of rate_limit, e.g. "15/minute"
RATE_UNITS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}
RATE_UNIT_ALIASES = {"s": "second", "sec": "second", "min": "minute", "h": "hour", "hr": "hour"}
# the longest wait for a rate-limited request before aimm gives up on the AI
MAX_RETRY_AFTER = 300


def rate_limit_interval(rate_limit: str) -> float:
    """Seconds between requests for a rate such as ``"15/minute"`` or ``"1000/hour"``."""
    matched = re.fullmatch(r"\s*(\d+(?:\.\d*)?)\s*/\s*([a-z]+?)s?\s*", rate_limit.lower())
    if matched is None:
        raise ValueError(f"Invalid rate_limit {rate_limit!r}")
    count, unit = float(matched.group(1)), matched.group(2)
    unit = RATE_UNIT_ALIASES.get(unit, unit)
    if unit not in RATE_UNITS or count <= 0:
        raise ValueError(f"Invalid rate_limit {rate_limit!r}")
    return RATE_UNITS[unit] / count


def retry_after(error: Exception) -> float | None:
    """Seconds a rate-limited (HTTP 429) request asks to wait, or None for other errors.

    The error is rate limited if it, or its ``response``, has the ``status_code`` 429, as the
    errors of most HTTP clients and SDKs do (``requests.HTTPError`` among them); the wait is
    read from the response's ``retry-after-ms`` or ``retry-after`` header.
    """
    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(response, "status_code", None)
    if status != 429:
        return None
    headers = getattr(response, "headers", None) or {}
    # some services also send milliseconds
    if headers.get("retry-after-ms") is not None:
        try:
            return float(headers["retry-after-ms"]) / 1000
        except ValueError:
            pass
    value = headers.get("retry-after")
    if value is not None:
        try:
            return float(value)
        except ValueError:
            pass
        # retry-after may also be an HTTP date
        try:
            delay = (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            delay = 0
        if delay > 0:
            return delay
    return 5


@dataclass
class AIConfig(BaseConfig):
    """An ``[ai.<name>]`` section. A provider adds its own options in a subclass."""

    # the environment variable an unset api_key is read from, e.g. "MYAI_API_KEY"
    api_key_env: ClassVar[str | None] = None
    # whether the service needs an api_key
    requires_api_key: ClassVar[bool] = False

    api_key: str | None = None
    # the provider of the section (see plugins.Registry.resolve)
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    max_retries: int = 10
    timeout: int | None = None
    # whether to send the listing's photo: True (or 1) sends the first one, False (or 0) none,
    # and a number sends up to that many
    use_images: bool | int = True
    # the most requests the service accepts, e.g. "15/minute"; sent evenly spaced
    rate_limit: str | None = None

    def handle_provider(self: "AIConfig") -> None:
        if self.provider is None:
            return
        if not isinstance(self.provider, str):
            raise ValueError(f"AI service {hilight(self.name)} provider must be a string.")
        provider = self.provider.strip().lower()
        if provider not in supported_ai_backends:
            raise ValueError(supported_ai_backends.unknown_message(self.name, provider))
        self.provider = provider

    def handle_api_key(self: "AIConfig") -> None:
        if self.api_key is None and self.api_key_env:
            self.api_key = os.environ.get(self.api_key_env) or None
        if self.api_key is None:
            if self.requires_api_key and self.enabled is not False:
                example = f'"${{{self.api_key_env}}}"' if self.api_key_env else '"..."'
                where = (
                    f", or set the environment variable {self.api_key_env}"
                    if self.api_key_env
                    else ""
                )
                raise ValueError(
                    f"AI service {hilight(self.name)} requires a string api_key, e.g. "
                    f"api_key = {example}{where}."
                )
            return
        if not isinstance(self.api_key, str):
            raise ValueError("AIConfig requires a string api_key.")
        self.api_key = self.api_key.strip()

    def handle_max_retries(self: "AIConfig") -> None:
        if not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError("AIConfig requires a positive integer max_retries.")

    def handle_timeout(self: "AIConfig") -> None:
        if self.timeout is None:
            return
        if not isinstance(self.timeout, int) or self.timeout < 0:
            raise ValueError("AIConfig requires a positive integer timeout.")

    def handle_rate_limit(self: "AIConfig") -> None:
        if self.rate_limit is None:
            return
        try:
            if not isinstance(self.rate_limit, str):
                raise ValueError
            rate_limit_interval(self.rate_limit)
        except ValueError:
            raise ValueError(
                f"AIConfig rate_limit {self.rate_limit!r} should be a number of requests per "
                'second, minute, hour or day, such as "15/minute", "1000/hour" or "1500/day".'
            ) from None

    def handle_use_images(self: "AIConfig") -> None:
        if isinstance(self.use_images, bool):
            return
        if not isinstance(self.use_images, int) or self.use_images < 0:
            raise ValueError(
                "AIConfig requires use_images to be true, false or a number of photos (0 or more)."
            )

    @property
    def image_count(self: "AIConfig") -> int:
        """How many photos of a listing to send: 0 for none, 1 for the first one."""
        return int(self.use_images)


TAIConfig = TypeVar("TAIConfig", bound=AIConfig)

# what the AI is told it is, when it rates a listing
EVALUATE_SYSTEM = (
    "You are a helpful assistant that can confirm if a user's search criteria matches the item "
    "he is interested in."
)
# told to the AI along with the photo, so it checks what is actually for sale
IMAGE_NOTE = (
    "The listing's main photo is attached. Use it to check what is actually being sold "
    "(for example a case, cover or accessory instead of the device) and its visible condition."
)
IMAGES_NOTE = (
    "The listing's photos are attached, the first being its main photo. Use them to check what "
    "is actually being sold (for example a case, cover or accessory instead of the device) and "
    "its visible condition."
)


@dataclass
class ListingImage:
    """A listing photo downloaded by aimm, ready to embed in an AI request."""

    media_type: str
    data: str  # base64

    @property
    def data_url(self: "ListingImage") -> str:
        return f"data:{self.media_type};base64,{self.data}"


# longest side of a photo sent to the AI; enough to tell what is for sale, and few tokens
IMAGE_MAX_SIDE = 800

# the daily digest asks the AI for a short summary of each item; a few quick tries are enough,
# because a missing summary only leaves it out of the digest
SUMMARY_SYSTEM = (
    "You summarize a day of marketplace searches for the person who set them up. "
    "Be brief, concrete and plain: no markdown, no links, no greetings."
)
SUMMARY_RETRIES = 2
# seconds a single summary request may take, so that an AI outage cannot hold up the digest
SUMMARY_TIMEOUT = 60


def fetch_listing_image(
    url: str, max_side: int = IMAGE_MAX_SIDE, timeout: int = 15
) -> ListingImage:
    """Download a listing photo and shrink it so its longest side is at most ``max_side``.

    The photo is sent to the AI as data rather than as its URL: marketplace photo URLs may
    expire, and not every AI service fetches image URLs.
    """
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()
    with Image.open(io.BytesIO(response.content)) as img:
        img.thumbnail((max_side, max_side))
        buffer = io.BytesIO()
        img.convert("RGB").save(buffer, format="JPEG", quality=85)
    return ListingImage("image/jpeg", base64.b64encode(buffer.getvalue()).decode("ascii"))


def parse_answer(answer: str) -> Tuple[int, str] | None:
    """The rating (1 to 5) and the comment of an AI's answer; None if it has no rating.

    The answer ends with "Rating <1-5>: <summary>"; lines after the rating line are part of
    the comment, and a rating line without a comment takes the line before it.
    """
    if not answer or not answer.strip() or re.search(r"Rating[^1-5]*[1-5]", answer) is None:
        return None
    lines = answer.split("\n")
    score: int = 1
    comment = ""
    rating_line = None
    for idx, line in enumerate(lines):
        matched = re.match(r".*Rating[^1-5]*([1-5])[:\s]*(.*)", line)
        if matched:
            score = int(matched.group(1))
            comment = matched.group(2).strip()
            rating_line = idx
            continue
        if rating_line is not None:
            # if the AI puts comment after Rating, we need to include them
            comment += " " + line
    # if the AI puts the rating at the end, let us try to use the line before the Rating line
    if len(comment.strip()) < 5 and rating_line is not None and rating_line > 0:
        comment = lines[rating_line - 1]
    # remove multiple spaces
    return score, " ".join([x for x in comment.split() if x.strip()]).strip()


class AIBackend(Provider, Generic[TAIConfig]):
    """An AI service: the base class of AI plugins.

    A provider sets ``config_class`` (if it has options of its own) and implements
    ``complete``, and usually ``connect``; everything else is aimm's.
    """

    # how aimm names the service to users ("My AI")
    display_name: ClassVar[str] = ""
    # how the service is offered for a new section
    type_description: ClassVar[str] = ""
    # the provider of a section that names none, when several are installed
    is_default: ClassVar[bool] = False
    # the options of its [ai.<name>] sections
    config_class: ClassVar[Type[AIConfig]] = AIConfig
    # the model used when the section names none
    default_model: ClassVar[str | None] = None
    # longest side of the listing photo this backend sends
    image_max_side: ClassVar[int] = IMAGE_MAX_SIDE
    # whether ``complete`` takes more photos in ``images``; without it only the first photo of
    # a listing is sent, whatever ``use_images`` says
    multiple_images: ClassVar[bool] = False

    # --- hooks: guidance other packages read, as data ----------------------------------------
    # Each has a neutral default; a plugin overrides the ones it supports.

    @classmethod
    def starter_config(cls: Type["AIBackend"], provider: str = "") -> str:
        """The service's part of the config aimm writes for a new user (TOML)."""
        return f"[ai.{provider}]\n" if provider else ""

    @classmethod
    def form_schema(cls: Type["AIBackend"]) -> "List[Dict[str, Any]] | None":
        """The web UI form of an AI section: fields as the web UI describes them."""
        return None

    @classmethod
    def option_help(cls: Type["AIBackend"]) -> Mapping[str, Any]:
        """Guidance for the configure chat on this service's options, by option name."""
        return {}

    # --- end of hooks ---------------------------------------------------------------------------

    def __init__(self: "AIBackend", config: AIConfig, logger: Logger | None = None) -> None:
        self.config = config
        self.logger = logger
        # the provider's connection (an SDK client, a requests session); dropped after a
        # failed request, so that connect() makes a new one
        self.client: Any = None
        # time.monotonic() when the last request was sent, for rate_limit
        self.last_request: float | None = None
        # (input, output) tokens of the last request, if the provider reports them
        self.last_usage: Tuple[int, int] | None = None

    @classmethod
    def get_config(cls: Type["AIBackend"], **kwargs: Any) -> AIConfig:
        return cls.config_class(**kwargs)

    @property
    def model(self: "AIBackend") -> str | None:
        """The model to ask: the section's, else the provider's default."""
        return self.config.model or self.default_model

    # --- what a provider implements -------------------------------------------------------------

    def connect(self: "AIBackend") -> None:
        """Set up ``client`` if it is None; called before every request.

        Do not retry in the client (e.g. ``max_retries=0`` for an SDK): every request must go
        through aimm's rate limiting and retries.
        """

    def complete(
        self: "AIBackend",
        system: str,
        prompt: str,
        image: ListingImage | None = None,
        timeout: float | None = None,
        images: Sequence[ListingImage] = (),
    ) -> str:
        """Send one request and return the AI's answer, as text.

        ``system`` is the system prompt and ``prompt`` the user's message; ``image``, if any,
        is the listing photo to attach (the prompt already mentions it). ``timeout`` is the
        longest the request may take in seconds (None: the provider's default). Set
        ``last_usage`` to the tokens used, if the service reports them.

        ``images`` are further photos of the listing, to attach after ``image``. They are sent
        only to a backend with ``multiple_images = True``, and only when ``use_images`` asks
        for more than one photo; other backends need not take the argument.

        Raise an exception if the request fails: one with ``status_code`` 429 (on itself or
        its ``response``) is rate limited, and retried after the wait the response asks for.
        A failed request with an image is tried again without it.
        """
        raise NotImplementedError("complete must be implemented by AI plugins.")

    # --- aimm's side ----------------------------------------------------------------------------

    @property
    def min_interval(self: "AIBackend") -> float:
        """Seconds to wait between two requests, from rate_limit; 0 if there is none."""
        if not self.config.rate_limit:
            return 0
        return rate_limit_interval(self.config.rate_limit)

    def wait_for_rate_limit(self: "AIBackend") -> None:
        """Wait until min_interval has passed since the last request, then count this one.

        Called right before each request to the service, retries included.
        """
        if self.last_request is not None and self.min_interval:
            wait = self.last_request + self.min_interval - time.monotonic()
            if wait > 0:
                if self.logger:
                    self.logger.debug(
                        f"""{hilight("[AI]", "info")} Waiting {wait:.1f} seconds for the rate_limit {self.config.rate_limit} of {self.config.name}."""
                    )
                time.sleep(wait)
        self.last_request = time.monotonic()

    def retry_delay(self: "AIBackend", error: Exception) -> float:
        """Seconds to wait before retrying a failed request.

        A rate-limited request waits as long as the service asks, unless that is more than
        MAX_RETRY_AFTER (for example a used-up daily quota): then aimm gives up on this AI.
        """
        delay = retry_after(error)
        if delay is None:
            return 5
        if delay > MAX_RETRY_AFTER:
            raise RuntimeError(
                f"{self.config.name} is rate limited for another {delay:.0f} seconds"
            ) from error
        return delay

    def usage_note(self: "AIBackend") -> str:
        """The token usage of the last request, for the log: " (10 input / 5 output tokens)"."""
        if self.last_usage is None:
            return ""
        sent, received = self.last_usage
        return f" ({sent} input / {received} output tokens)"

    def summarize(self: "AIBackend", prompt: str) -> str:
        """A short free-form answer to ``prompt``, for the daily digest.

        Tried up to SUMMARY_RETRIES times, each request at most SUMMARY_TIMEOUT seconds.
        """
        last_error: Exception | None = None
        delay: float = 5
        for attempt in range(SUMMARY_RETRIES):
            if attempt:
                time.sleep(delay)
            try:
                self.connect()
                self.wait_for_rate_limit()
                answer = (
                    self.complete(SUMMARY_SYSTEM, prompt, timeout=SUMMARY_TIMEOUT) or ""
                ).strip()
            except KeyboardInterrupt:
                raise
            except Exception as e:
                last_error = e
                self.client = None
                delay = self.retry_delay(e)
                continue
            if not answer:
                raise RuntimeError(f"{self.config.name} gave an empty summary")
            return answer
        raise RuntimeError(
            f"{self.config.name} failed to summarize after {SUMMARY_RETRIES} tries"
        ) from last_error

    def listing_image(self: "AIBackend", listing: Listing) -> ListingImage | None:
        """The listing's main photo for the AI, or None if not wanted or not available."""
        if not self.config.use_images or not listing.image:
            return None
        try:
            return fetch_listing_image(listing.image, self.image_max_side)
        except Exception as e:
            if self.logger:
                self.logger.warning(
                    f"""{hilight("[AI-Error]", "fail")} Could not download the photo of {hilight(listing.title)}, evaluating its text only: {e}"""
                )
            return None

    def listing_more_images(self: "AIBackend", listing: Listing) -> List[ListingImage]:
        """The listing's photos after the first, as many as ``use_images`` asks for.

        None unless the backend takes several photos. A photo that cannot be downloaded is
        left out.
        """
        count = self.config.image_count
        if count < 2 or not self.multiple_images:
            return []
        urls = [u for u in dict.fromkeys(listing.images) if u and u != listing.image]
        images: List[ListingImage] = []
        for url in urls[: count - 1]:
            try:
                images.append(fetch_listing_image(url, self.image_max_side))
            except Exception as e:
                if self.logger:
                    self.logger.warning(
                        f"""{hilight("[AI-Error]", "fail")} Could not download a photo of {hilight(listing.title)}, leaving it out: {e}"""
                    )
        return images

    def get_prompt(
        self: "AIBackend",
        listing: Listing,
        item_config: TItemConfig,
        marketplace_config: TMarketplaceConfig,
    ) -> str:
        where = marketplace_context(marketplace_config)
        prompt = (
            f"""A user wants to buy a {item_config.name} from {where}. """
            f"""Search phrases: "{'" and "'.join(item_config.search_phrases)}", """
        )
        if item_config.description:
            prompt += f"""Description: "{item_config.description}", """
        #
        max_price = (
            resolve_option("max_price", item_config, marketplace_config, site="ai_prompt") or 0
        )
        min_price = (
            resolve_option("min_price", item_config, marketplace_config, site="ai_prompt") or 0
        )
        if max_price and min_price:
            prompt += f"""Price range: {min_price} to {max_price}. """
        elif max_price:
            prompt += f"""Max price {max_price}. """
        elif min_price:
            prompt += f"""Min price {min_price}. """
        #
        if item_config.antikeywords:
            prompt += f"""Exclude keywords "{'" and "'.join(item_config.antikeywords)}" in title or description."""
        #
        prompt += (
            f"""\n\nThe user found a listing titled "{listing.title}" in {listing.condition} condition, """
            f"""priced at {listing.price}, located in {listing.location}, """
            f"""posted at {listing.post_url} with description "{listing.description}"\n\n"""
        )
        # bait prices: in every prompt, with or without seller information or a custom prompt
        prompt += (
            "Beware of bait prices: a price far below the item's market value together with "
            '"financing available", "payment plans", "no credit check", "rent to own", '
            '"layaway" or the like means that the listed price is a down payment or a monthly '
            "payment, not the price of the item. Rate such a listing 1, however well it "
            "matches. Financing or layaway at a realistic price is typical of a pawnshop or a "
            "dealer rather than a private seller: say so in your summary, and lower the rating "
            "if the user did not ask for a business.\n\n"
        )
        seller = listing.seller_info.get("summary") if listing.seller_info else ""
        warnings = listing.seller_info.get("warnings") if listing.seller_info else []
        if seller or warnings:
            prompt += (
                f"""About the seller, {listing.seller}: {seller or "nothing more is known"}.\n"""
            )
            if not (listing.seller_info.get("seller") or {}).get("profile_checked"):
                prompt += (
                    "The seller's profile could not be read, so their listings and sales are "
                    "unknown: treat the seller as not verified.\n"
                )
            if warnings:
                prompt += f"""Warning signs about the seller: {"; ".join(warnings)}.\n"""
            prompt += (
                "The seller matters as much as the item: a listing that matches perfectly is "
                "still a bad deal from a scammer, a dealer posing as a private seller, or "
                "someone who does not show up. Judge whether the seller is legitimate and "
                "reliable from everything known together, not from any one sign: many "
                "sellers never mark items as sold, a new account with many listings and none "
                "sold may be someone's moving sale, and a dealer with dozens of listings may "
                "be reputable, especially with good ratings. Be suspicious when the signs add "
                "up, for example a new or unrated account with many listings and no sales "
                "offering this item well below its market price, a single unusually cheap "
                "listing on a new account, a description that is vague or pushes for "
                f"shipping, deposits or contact off {where}, or reviews that mention "
                "no-shows, no responses or fraud. Rate a listing from a likely scammer no "
                "higher than 2, however well the item matches, and lower the rating for an "
                "unreliable or unverified seller. Always say in your summary what you "
                "concluded about the seller.\n\n"
            )
        # prompt
        custom_prompt = resolve_option("prompt", item_config, marketplace_config)
        if custom_prompt is not None:
            prompt += custom_prompt
        else:
            prompt += (
                "Evaluate how well this listing matches the user's criteria. Assess the description, MSRP, model year, "
                "condition, and seller's credibility."
            )
        # extra_prompt
        prompt += "\n"
        extra_prompt = resolve_option("extra_prompt", item_config, marketplace_config)
        if extra_prompt is not None:
            prompt += f"\n{extra_prompt.strip()}\n"
        # rating_prompt
        rating_prompt = resolve_option("rating_prompt", item_config, marketplace_config)
        if rating_prompt is not None:
            prompt += f"\n{rating_prompt.strip()}\n"
        else:
            prompt += (
                "\nRate from 1 to 5 based on the following: \n"
                "1 - No match: Missing key details, wrong category/brand, suspicious activity (e.g., external links), a bait price, or a likely scam seller.\n"
                "2 - Potential match: Lacks essential info (e.g., condition, brand, or model); needs clarification.\n"
                "3 - Poor match: Some mismatches or missing details; acceptable but not ideal.\n"
                "4 - Good match: Mostly meets criteria with clear, relevant details.\n"
                "5 - Great deal: Fully matches criteria, with excellent condition or price.\n"
                "Conclude with:\n"
                '"Rating <1-5>: <summary>"\n'
                "where <1-5> is the rating and <summary> is a brief recommendation (max 30 words)."
            )
        if self.logger:
            self.logger.debug(f"""{hilight("[AI-Prompt]", "info")} {prompt}""")
        return prompt

    def ask(self: "AIBackend", listing: Listing, prompt: str) -> str:
        """The AI's answer to the prompt about a listing, with its photo if there is one.

        Up to ``max_retries`` tries. A failed request with the photo is tried again without
        it (the model may not read images), unless it was rate limited.
        """
        retries = 0
        last_error: Exception | None = None
        image = self.listing_image(listing)
        more = self.listing_more_images(listing) if image is not None else []
        while retries < self.config.max_retries:
            self.connect()
            self.wait_for_rate_limit()
            self.last_usage = None
            try:
                if image is None:
                    return self.complete(
                        EVALUATE_SYSTEM, prompt, image, timeout=self.config.timeout
                    )
                if not more:
                    return self.complete(
                        EVALUATE_SYSTEM,
                        f"{prompt}\n{IMAGE_NOTE}",
                        image,
                        timeout=self.config.timeout,
                    )
                return self.complete(
                    EVALUATE_SYSTEM,
                    f"{prompt}\n{IMAGES_NOTE}",
                    image,
                    timeout=self.config.timeout,
                    images=more,
                )
            except KeyboardInterrupt:
                raise
            except Exception as e:
                last_error = e
                # a rate-limited request is retried as it was, after the wait below
                if image is not None and retry_after(e) is None:
                    # the model may not support images, so fall back to text-only
                    if self.logger:
                        self.logger.warning(
                            f"""{hilight("[AI-Error]", "fail")} {self.config.name} failed to evaluate {hilight(listing.title)} with image, retrying without image: {e}"""
                        )
                    image = None
                    more = []
                    continue
                if self.logger:
                    self.logger.error(
                        f"""{hilight("[AI-Error]", "fail")} {self.config.name} failed to evaluate {hilight(listing.title)}: {e}"""
                    )
                retries += 1
                delay = self.retry_delay(e)
                # connect again for the next try
                self.client = None
                time.sleep(delay)
        raise RuntimeError(
            f"{self.config.name} failed to evaluate {listing.title} after {retries} retries"
        ) from last_error

    def evaluate(
        self: "AIBackend",
        listing: Listing,
        item_config: TItemConfig,
        marketplace_config: TMarketplaceConfig,
        store: "StoreScope | None" = None,
        counter: Counter | None = None,
    ) -> AIResponse:
        """Rate how well a listing matches an item: from the cache, or by asking the AI.

        Answers are cached in ``store``, the tenant's part of the store (not cached without
        one), and counted by ``counter``.
        """
        if counter is not None:
            counter.increment(CounterItem.AI_QUERY, item_config.name)
        prompt = self.get_prompt(listing, item_config, marketplace_config)
        res: AIResponse | None = AIResponse.from_cache(
            listing, item_config, marketplace_config, store
        )
        if res is not None:
            if self.logger:
                self.logger.debug(
                    f"""{hilight("[AI]", res.style)} {self.config.name} previously concluded {hilight(f"{res.conclusion} ({res.score}): {res.comment}", res.style)} for listing {hilight(listing.title)}."""
                )
            return res

        answer = self.ask(listing, prompt) or ""
        # log the answer only, on one line: a provider's whole response would repeat every
        # field and the model's reasoning, flooding the logs
        if self.logger:
            self.logger.debug(
                f"""{hilight("[AI-Response]", "info")} {" ".join(answer.split())}{self.usage_note()}"""
            )
        parsed = parse_answer(answer)
        if parsed is None:
            if counter is not None:
                counter.increment(CounterItem.FAILED_AI_QUERY, item_config.name)
            raise ValueError(f"Empty or invalid response from {self.config.name}: {answer}")
        score, comment = parsed
        res = AIResponse(name=self.config.name, score=score, comment=comment)
        res.to_cache(listing, item_config, marketplace_config, store)
        if counter is not None:
            counter.increment(CounterItem.NEW_AI_QUERY, item_config.name)
        return res


supported_ai_backends: Registry[AIBackend] = Registry(
    ENTRY_POINT_GROUP,
    AIBackend,
    section="ai",
    type_key="provider",
    label="AI service",
    noun="AI service",
    nouns="AI services",
)


def ai_section(name: str, values: Mapping[str, Any]) -> AIConfig:
    """An ``[ai.<name>]`` section: the options of its provider's ``config_class``.

    Raises ValueError for a section whose provider is not installed or cannot be told.
    """
    provider = supported_ai_backends.resolve(name, values)
    assert provider is not None  # AI sections always have a provider
    backend = supported_ai_backends[provider]
    allowed = {f.name for f in fields(backend.config_class)} - {"name"}
    unknown = sorted(k for k in values if k not in allowed)
    if unknown:
        raise ValueError(
            f"AI service {hilight(name)} has no option {', '.join(unknown)} "
            f"(provider {provider})."
        )
    return backend.get_config(name=name, **{**values, "provider": provider})


def ai_backend_class(config: AIConfig) -> Type[AIBackend]:
    """The class of the provider of a parsed AI section."""
    provider = config.provider or supported_ai_backends.resolve(config.name, {})
    assert provider is not None
    if provider not in supported_ai_backends:
        raise ValueError(supported_ai_backends.unknown_message(config.name, provider))
    return supported_ai_backends[provider]
