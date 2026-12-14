"""The AI layer: prompts, photos, caching, rate limits, retries, and the provider interface.

Requests go to ``DemoAI`` (tests/conftest.py), which answers from a list.
"""

from __future__ import annotations

import base64
import io
import logging
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any, Dict, Tuple
from unittest.mock import MagicMock

import pytest
import requests  # type: ignore
from PIL import Image

from aimm_core import ai as ai_module
from aimm_core.ai import (
    EVALUATE_SYSTEM,
    IMAGE_MAX_SIDE,
    IMAGE_NOTE,
    IMAGES_NOTE,
    SUMMARY_RETRIES,
    SUMMARY_SYSTEM,
    SUMMARY_TIMEOUT,
    AIBackend,
    AIConfig,
    AIResponse,
    ListingImage,
    ai_backend_class,
    ai_section,
    fetch_listing_image,
    marketplace_context,
    parse_answer,
    supported_ai_backends,
)
from aimm_core.listing import Listing
from aimm_core.marketplaces.base import MarketplaceConfig
from aimm_core.store import StoreScope
from aimm_core.utils import CacheType, Counter, CounterItem
from tests.conftest import DemoAI, DemoAIConfig, DemoItemConfig, DemoMarketplaceConfig


@pytest.fixture
def listing() -> Listing:
    return Listing(
        marketplace="demo",
        name="bike",
        id="1",
        title="Trek road bike",
        image="",
        price="$300",
        post_url="https://demo.example/item/1",
        location="Houston, TX",
        seller="Alice",
        condition="used",
        description="A good bike, ridden twice.",
    )


@pytest.fixture
def item_config() -> DemoItemConfig:
    return DemoItemConfig(
        name="bike",
        search_phrases=["road bike"],
        description="a road bike for commuting",
        min_price="100",
        max_price="500",
    )


@pytest.fixture
def marketplace_config() -> DemoMarketplaceConfig:
    return DemoMarketplaceConfig(name="demo", market_type="demo")


def demo_ai(**kwargs: Any) -> DemoAI:
    return DemoAI(DemoAIConfig(name="demo", **kwargs))


# ------------------------------------------------------------------------------- prompts


def test_prompt(
    listing: Listing, item_config: DemoItemConfig, marketplace_config: DemoMarketplaceConfig
) -> None:
    prompt = demo_ai().get_prompt(listing, item_config, marketplace_config)
    assert "wants to buy a bike from Demo" in prompt  # the marketplace's ai_context
    assert "a road bike for commuting" in prompt
    assert "Price range: 100 to 500" in prompt
    for value in (listing.title, listing.condition, listing.price, listing.post_url):
        assert value in prompt
    assert "Beware of bait prices" in prompt


def test_extra_prompt(
    listing: Listing, item_config: DemoItemConfig, marketplace_config: DemoMarketplaceConfig
) -> None:
    ai = demo_ai()
    marketplace_config.extra_prompt = "This is an extra prompt"
    assert "extra prompt" in ai.get_prompt(listing, item_config, marketplace_config)
    item_config.extra_prompt = "This overrides marketplace prompt"
    prompt = ai.get_prompt(listing, item_config, marketplace_config)
    assert "extra prompt" not in prompt and "overrides marketplace prompt" in prompt
    assert "Great deal: Fully matches" in prompt
    item_config.rating_prompt = "something else"
    prompt = ai.get_prompt(listing, item_config, marketplace_config)
    assert "Great deal: Fully matches" not in prompt and "something else" in prompt
    assert "Evaluate how well this listing" in prompt
    marketplace_config.prompt = "myprompt"
    prompt = ai.get_prompt(listing, item_config, marketplace_config)
    assert "Evaluate how well this listing" not in prompt and "myprompt" in prompt


def test_seller_warnings_are_in_the_prompt(
    listing: Listing, item_config: DemoItemConfig, marketplace_config: DemoMarketplaceConfig
) -> None:
    listing.seller_info = {"summary": "new account", "warnings": ["no sales"]}
    prompt = demo_ai().get_prompt(listing, item_config, marketplace_config)
    assert "About the seller, Alice: new account" in prompt
    assert "Warning signs about the seller: no sales" in prompt
    assert "profile could not be read" in prompt


def test_marketplace_context_of_a_marketplace_that_is_not_installed() -> None:
    assert marketplace_context(MarketplaceConfig(name="home", market_type="demo")) == "Demo"
    assert marketplace_context(MarketplaceConfig(name="x", market_type="nope")) == "nope"


# -------------------------------------------------------------------------------- photos


def _photo(size: Tuple[int, int] = (2000, 1000)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "red").save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture
def photo_get(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Downloads of listing photos return a 2000x1000 PNG."""
    get = MagicMock(return_value=SimpleNamespace(content=_photo(), raise_for_status=lambda: None))
    monkeypatch.setattr(ai_module.requests, "get", get)
    return get


def _decoded(image: ListingImage) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(image.data)))


def test_images_are_on_by_default() -> None:
    config = AIConfig(name="demo")
    assert config.use_images is True


def test_listing_photo_is_downloaded_and_shrunk(photo_get: MagicMock) -> None:
    image = fetch_listing_image("https://example.com/listing.jpg")
    photo_get.assert_called_once()
    assert image.media_type == "image/jpeg"
    assert image.data_url.startswith("data:image/jpeg;base64,")
    assert _decoded(image).size == (IMAGE_MAX_SIDE, IMAGE_MAX_SIDE // 2)


def test_small_listing_photo_keeps_its_size(monkeypatch: pytest.MonkeyPatch) -> None:
    get = MagicMock(
        return_value=SimpleNamespace(content=_photo((300, 200)), raise_for_status=lambda: None)
    )
    monkeypatch.setattr(ai_module.requests, "get", get)
    assert _decoded(fetch_listing_image("https://example.com/small.png")).size == (300, 200)


def test_a_provider_can_send_smaller_photos(listing: Listing, photo_get: MagicMock) -> None:
    class SmallPhotos(DemoAI):
        image_max_side = 400

    listing.image = "https://example.com/listing.jpg"
    image = SmallPhotos(DemoAIConfig(name="small")).listing_image(listing)
    assert image is not None and _decoded(image).size == (400, 200)


def test_no_photo_when_images_disabled(listing: Listing, photo_get: MagicMock) -> None:
    listing.image = "https://example.com/listing.jpg"
    assert demo_ai(use_images=False).listing_image(listing) is None
    photo_get.assert_not_called()


def test_failed_photo_download_evaluates_text_only(
    listing: Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing.image = "https://example.com/expired.jpg"
    monkeypatch.setattr(ai_module.requests, "get", MagicMock(side_effect=OSError("403")))
    assert demo_ai().listing_image(listing) is None


# ---------------------------------------------------------------------------- evaluation


def test_evaluate_sends_the_prompt_and_the_photo(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    listing.image = "https://example.com/listing.jpg"
    ai = demo_ai(timeout=30)
    res = ai.evaluate(listing, item_config, marketplace_config)
    assert (res.score, res.comment, res.name) == (4, "Good match.", "demo")
    (request,) = ai.requests
    assert request["system"] == EVALUATE_SYSTEM
    assert request["prompt"].endswith(f"\n{IMAGE_NOTE}")  # the prompt mentions the photo
    assert isinstance(request["image"], ListingImage)
    assert request["timeout"] == 30
    assert ai.connects == 1


def test_evaluate_without_a_photo(
    listing: Listing, item_config: DemoItemConfig, marketplace_config: DemoMarketplaceConfig
) -> None:
    ai = demo_ai()
    ai.evaluate(listing, item_config, marketplace_config)
    (request,) = ai.requests
    assert request["image"] is None and IMAGE_NOTE not in request["prompt"]


def photos(listing: Listing, n: int) -> None:
    listing.image = "https://example.com/1.jpg"
    listing.images = [f"https://example.com/{i}.jpg" for i in range(1, n + 1)]


def test_use_images_is_true_false_or_a_number() -> None:
    assert [AIConfig(name="a", use_images=v).image_count for v in (True, False, 0, 1, 3)] == [
        1,
        0,
        0,
        1,
        3,
    ]
    for bad in (-1, "3", 1.5, None):
        with pytest.raises(ValueError, match="use_images"):
            AIConfig(name="a", use_images=bad)  # type: ignore[arg-type]


def test_evaluate_sends_up_to_the_number_of_photos(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    photos(listing, 5)  # the first is also the main photo
    ai = demo_ai(use_images=3)
    ai.evaluate(listing, item_config, marketplace_config)
    (request,) = ai.requests
    assert request["prompt"].endswith(f"\n{IMAGES_NOTE}")
    assert isinstance(request["image"], ListingImage) and len(request["images"]) == 2
    assert photo_get.call_count == 3


def test_one_photo_sends_no_more(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    photos(listing, 5)
    for use_images in (True, 1):
        ai = demo_ai(use_images=use_images)
        ai.evaluate(listing, item_config, marketplace_config)
        assert ai.requests[0]["images"] == []
        assert ai.requests[0]["prompt"].endswith(f"\n{IMAGE_NOTE}")


def test_a_backend_that_takes_one_photo_is_sent_one(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    class OnePhoto(DemoAI):
        multiple_images = False

    photos(listing, 5)
    ai = OnePhoto(DemoAIConfig(name="one", use_images=3))
    ai.evaluate(listing, item_config, marketplace_config)
    assert ai.requests[0]["images"] == [] and photo_get.call_count == 1


def test_a_photo_that_cannot_be_downloaded_is_left_out(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    good = SimpleNamespace(content=_photo(), raise_for_status=lambda: None)

    def get(url: str, **kwargs: Any) -> Any:
        if url.endswith("/2.jpg"):
            raise OSError("403")
        return good

    monkeypatch.setattr(ai_module.requests, "get", get)
    photos(listing, 3)
    ai = demo_ai(use_images=3)
    ai.evaluate(listing, item_config, marketplace_config)
    assert len(ai.requests[0]["images"]) == 1  # photo 2 is missing, 3 is sent


def test_a_failed_request_is_tried_again_without_any_photo(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    photos(listing, 3)
    ai = demo_ai(use_images=3)
    ai.answers = [RuntimeError("no images"), "Rating 4: Fine."]
    ai.evaluate(listing, item_config, marketplace_config)
    assert ai.requests[1]["image"] is None and ai.requests[1]["images"] == []


def counted(store: StoreScope, item: CounterItem) -> int:
    """How often the item "bike" was counted."""
    return store.get((CacheType.COUNTERS.value, item.value, "bike"), 0)


def test_answers_are_cached_and_counted(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    tenant_store: StoreScope,
) -> None:
    ai = demo_ai()
    counter = Counter(tenant_store)
    first = ai.evaluate(listing, item_config, marketplace_config, tenant_store, counter)
    assert AIResponse.from_cache(listing, item_config, marketplace_config, tenant_store) == first
    # an evaluation from the cache sends no request
    assert ai.evaluate(listing, item_config, marketplace_config, tenant_store, counter) == first
    assert len(ai.requests) == 1
    assert counted(tenant_store, CounterItem.AI_QUERY) == 2
    assert counted(tenant_store, CounterItem.NEW_AI_QUERY) == 1
    AIResponse.forget(listing, item_config, marketplace_config, tenant_store)
    ai.evaluate(listing, item_config, marketplace_config, tenant_store)
    assert len(ai.requests) == 2
    # without a store, nothing is cached
    ai.evaluate(listing, item_config, marketplace_config)
    ai.evaluate(listing, item_config, marketplace_config)
    assert len(ai.requests) == 4


def test_an_answer_without_a_rating_is_an_error(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    tenant_store: StoreScope,
) -> None:
    ai = demo_ai()
    ai.answers = ["I cannot tell."]
    with pytest.raises(ValueError, match="Empty or invalid response from demo"):
        ai.evaluate(listing, item_config, marketplace_config, tenant_store, Counter(tenant_store))
    assert counted(tenant_store, CounterItem.FAILED_AI_QUERY) == 1
    assert AIResponse.from_cache(listing, item_config, marketplace_config, tenant_store) is None


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("Rating 4: Good match.", (4, "Good match.")),
        ("Some thoughts.\n**Rating**: 2 - too   expensive", (2, "- too expensive")),
        ("Rating 5:\nGreat price and condition.", (5, "Great price and condition.")),
        ("A fine bike at a fair price.\nRating: 3", (3, "A fine bike at a fair price.")),
        ("", None),
        ("No rating here", None),
        ("Rating 9: off the scale", None),
    ],
)
def test_parse_answer(answer: str, expected: Tuple[int, str] | None) -> None:
    assert parse_answer(answer) == expected


def test_a_photo_the_model_rejects_is_left_out(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
) -> None:
    listing.image = "https://example.com/listing.jpg"
    ai = demo_ai(max_retries=1)
    ai.answers = [RuntimeError("image not supported"), "Rating 4: Good match."]
    assert ai.evaluate(listing, item_config, marketplace_config).score == 4
    first, second = ai.requests
    assert first["image"] is not None and second["image"] is None
    assert IMAGE_NOTE not in second["prompt"]


def test_evaluate_raises_after_retries(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClock(monkeypatch)
    ai = demo_ai(max_retries=2)
    ai.answers = [RuntimeError("503"), RuntimeError("503")]
    with pytest.raises(RuntimeError, match=r"failed to evaluate .* after 2 retries"):
        ai.evaluate(listing, item_config, marketplace_config)
    assert len(ai.requests) == 2
    # a failed request drops the connection
    assert ai.connects == 2


def test_the_response_log_is_compact(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("aimm.test.ai-log")

    class Counting(DemoAI):
        def complete(self, *args: Any, **kwargs: Any) -> str:
            answer = super().complete(*args, **kwargs)
            self.last_usage = (120, 30)
            return answer

    ai = Counting(DemoAIConfig(name="demo"), logger=logger)
    ai.answers = ["Rating 2:\nPrice too high."]
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        ai.evaluate(listing, item_config, marketplace_config)
    logged = [r.getMessage() for r in caplog.records if "[AI-Response]" in r.getMessage()]
    assert len(logged) == 1
    assert "Rating 2: Price too high. (120 input / 30 output tokens)" in logged[0]


# ----------------------------------------------------------------------------- summaries


def test_summarize() -> None:
    ai = demo_ai()
    ai.answers = ["  The bike looks good.  "]
    assert ai.summarize("Summarize this") == "The bike looks good."
    (request,) = ai.requests
    assert request["system"] == SUMMARY_SYSTEM
    assert request["prompt"] == "Summarize this"
    assert request["timeout"] == SUMMARY_TIMEOUT and request["image"] is None


def test_summarize_gives_up_after_a_few_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeClock(monkeypatch)
    ai = demo_ai(max_retries=10)
    ai.answers = [RuntimeError("503")] * 5
    with pytest.raises(RuntimeError, match="demo failed to summarize"):
        ai.summarize("Summarize this")
    assert len(ai.requests) == SUMMARY_RETRIES


def test_summarize_rejects_an_empty_answer() -> None:
    ai = demo_ai()
    ai.answers = [""]
    with pytest.raises(RuntimeError, match="empty"):
        ai.summarize("Summarize this")


def test_rate_limited_summary_waits_as_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai()
    ai.answers = [RateLimitedError({"retry-after": "30"}), "Ok."]
    assert ai.summarize("Summarize this") == "Ok."
    assert clock.sleeps == [30]


# ---------------------------------------------------------------------- rate limits, retries


@pytest.mark.parametrize(
    "rate_limit, interval",
    [
        ("15/minute", 4),
        ("60/minute", 1),
        ("20 / minutes", 3),
        ("1000/hour", 3.6),
        ("1500/day", 57.6),
        ("2/second", 0.5),
        ("30/min", 2),
        ("0.5/s", 2),
    ],
)
def test_rate_limit_interval(rate_limit: str, interval: float) -> None:
    assert ai_module.rate_limit_interval(rate_limit) == pytest.approx(interval)


@pytest.mark.parametrize("rate_limit", ["15", "15/week", "0/minute", "/minute", "fast", 15])
def test_invalid_rate_limit_is_rejected(rate_limit: Any) -> None:
    with pytest.raises(ValueError, match="rate_limit"):
        AIConfig(name="demo", rate_limit=rate_limit)


class FakeClock:
    """time.monotonic and time.sleep for the AI module, without waiting."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []
        monkeypatch.setattr(ai_module.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(ai_module.time, "sleep", self.sleep)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class RateLimitedError(Exception):
    """A 429 error as SDKs raise it: ``status_code`` and a ``response`` with headers."""

    def __init__(self, headers: Dict[str, str]) -> None:
        super().__init__("rate limited")
        self.status_code = 429
        self.response = SimpleNamespace(headers=headers)


def test_requests_are_spaced_by_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai(rate_limit="15/minute")
    assert ai.min_interval == 4
    ai.wait_for_rate_limit()  # the first request does not wait
    clock.now += 1  # the request took a second
    ai.wait_for_rate_limit()
    clock.now += 10  # a slow request leaves no gap to wait for
    ai.wait_for_rate_limit()
    assert clock.sleeps == [pytest.approx(3)]


def test_no_rate_limit_never_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai()
    assert ai.min_interval == 0
    ai.wait_for_rate_limit()
    ai.wait_for_rate_limit()
    assert clock.sleeps == []


def test_evaluations_and_retries_are_rate_limited(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    monkeypatch: pytest.MonkeyPatch,
    tenant_store: StoreScope,
) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai(rate_limit="6/minute")
    ai.answers = [RuntimeError("503"), "Rating 4: Good."]
    ai.evaluate(listing, item_config, marketplace_config, tenant_store)
    # the retry waited 5 seconds after the error, then the rest of the 10-second gap
    assert clock.sleeps == [5, pytest.approx(5)]
    # an evaluation from the cache sends no request and does not wait
    ai.evaluate(listing, item_config, marketplace_config, tenant_store)
    assert len(ai.requests) == 2 and len(clock.sleeps) == 2


def _http_error(headers: Dict[str, str], status: int = 429) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    response.headers.update(headers)
    return requests.HTTPError(response=response)


def test_retry_after() -> None:
    assert ai_module.retry_after(RuntimeError("503")) is None
    assert ai_module.retry_after(RateLimitedError({"retry-after": "12"})) == 12
    assert ai_module.retry_after(RateLimitedError({"retry-after-ms": "1500"})) == 1.5
    assert ai_module.retry_after(RateLimitedError({})) == 5
    # an HTTP date, in the future, in the past or unreadable
    later = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=120), usegmt=True)
    assert ai_module.retry_after(RateLimitedError({"retry-after": later})) == pytest.approx(
        120, abs=2
    )
    earlier = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=120), usegmt=True)
    assert ai_module.retry_after(RateLimitedError({"retry-after": earlier})) == 5
    assert ai_module.retry_after(RateLimitedError({"retry-after": "soon"})) == 5
    # the status of the error's response, as requests raises it
    assert ai_module.retry_after(_http_error({"Retry-After": "7"})) == 7
    assert ai_module.retry_after(_http_error({}, status=500)) is None


def test_rate_limited_evaluation_waits_as_asked(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai()
    ai.answers = [RateLimitedError({"retry-after": "30"}), "Rating 4: Good."]
    assert ai.evaluate(listing, item_config, marketplace_config).score == 4
    assert clock.sleeps == [30]


def test_long_rate_limit_gives_up_on_the_ai(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock(monkeypatch)
    ai = demo_ai()
    ai.answers = [RateLimitedError({"retry-after": "3600"})]
    with pytest.raises(RuntimeError, match="rate limited for another 3600 seconds"):
        ai.evaluate(listing, item_config, marketplace_config)
    assert len(ai.requests) == 1 and clock.sleeps == []


def test_rate_limited_request_keeps_the_photo(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock(monkeypatch)
    listing.image = "https://example.com/listing.jpg"
    ai = demo_ai()
    ai.answers = [RateLimitedError({"retry-after": "30"}), "Rating 4: Good."]
    assert ai.evaluate(listing, item_config, marketplace_config).score == 4
    # the 429 is not taken for a model that cannot read images
    assert clock.sleeps == [30]
    assert all(request["image"] is not None for request in ai.requests)


def test_long_rate_limit_with_a_photo_gives_up_at_once(
    listing: Listing,
    item_config: DemoItemConfig,
    marketplace_config: DemoMarketplaceConfig,
    photo_get: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    FakeClock(monkeypatch)
    listing.image = "https://example.com/listing.jpg"
    ai = demo_ai()
    ai.answers = [RateLimitedError({"retry-after": "3600"})]
    with pytest.raises(RuntimeError, match="rate limited"):
        ai.evaluate(listing, item_config, marketplace_config)
    assert len(ai.requests) == 1


# ------------------------------------------------------------- sections and the provider


def test_the_provider_is_one_that_is_installed() -> None:
    assert AIConfig(name="mine", provider=" Demo ").provider == "demo"
    with pytest.raises(ValueError, match="provider 'nope' is not installed"):
        AIConfig(name="mine", provider="nope")


def test_ai_sections_use_their_providers_options() -> None:
    config = ai_section("demo", {"temperature": 0.5})
    assert isinstance(config, DemoAIConfig)
    assert (config.name, config.provider, config.temperature) == ("demo", "demo", 0.5)
    assert ai_section("mymodel", {"provider": "demo"}).provider == "demo"
    with pytest.raises(ValueError, match="has no option colour"):
        ai_section("demo", {"colour": "red"})


def test_the_class_of_an_ai_section(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ai_backend_class(ai_section("mymodel", {})) is DemoAI
    assert ai_backend_class(AIConfig(name="demo")) is DemoAI  # by its name
    config = AIConfig(name="demo", provider="demo")
    monkeypatch.delitem(supported_ai_backends, "demo")
    with pytest.raises(ValueError, match="not installed"):
        ai_backend_class(config)


def test_api_key_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    assert DemoAIConfig(name="demo").api_key is None
    monkeypatch.setenv("DEMO_AI_KEY", "  key-from-env ")
    assert DemoAIConfig(name="demo").api_key == "key-from-env"
    assert DemoAIConfig(name="demo", api_key="own").api_key == "own"  # a section's own key


def test_a_required_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DemoAIConfig, "requires_api_key", True)
    with pytest.raises(ValueError, match=r'api_key = "\$\{DEMO_AI_KEY\}".*DEMO_AI_KEY'):
        DemoAIConfig(name="demo")
    # a disabled section may leave it out
    assert DemoAIConfig(name="demo", enabled=False).api_key is None


def test_the_model_is_the_sections_or_the_providers_default() -> None:
    assert demo_ai().model == "demo-model"
    assert demo_ai(model="big").model == "big"


def test_hooks_have_neutral_defaults() -> None:
    assert DemoAI.starter_config("demo") == "[ai.demo]\n"
    assert DemoAI.form_schema() is None and DemoAI.option_help() == {}
    with pytest.raises(NotImplementedError):
        AIBackend(AIConfig(name="none")).complete("system", "prompt")


def test_an_answer_is_kept_when_only_what_decides_on_it_changes(tenant_store: StoreScope) -> None:
    from dataclasses import replace

    from aimm_core.testing import demo_listing

    listing = demo_listing("1")
    item = DemoItemConfig(name="bike", search_phrases=["bike"], description="carbon")
    market = DemoMarketplaceConfig(name="demo", search_city=["houston"])
    AIResponse(5, "Great.").to_cache(listing, item, market, tenant_store)
    # the rating threshold and the schedule do not change what the AI is asked
    for changed in (
        replace(item, rating=[1]),
        replace(item, search_interval=60),
        replace(item, start_at=["10:00"]),
    ):
        assert AIResponse.from_cache(listing, changed, market, tenant_store) is not None
    # the description does
    other = replace(item, description="steel")
    assert AIResponse.from_cache(listing, other, market, tenant_store) is None
