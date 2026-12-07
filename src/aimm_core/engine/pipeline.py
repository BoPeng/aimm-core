"""The stages of the pipeline: what happens to one search, and to each listing it finds.

Each stage is a core function that takes one job from its queue and puts jobs on the next
stage's queue (``Engine.enqueue``); the plugin is called only where noted:

1. ``search`` *(marketplace)*: ``search_pages``, then ``read_search_page`` for each page. A
   page another tenant read moments ago, through an identical marketplace section, is not read
   again (``read_search_page`` below).
2. ``seen``: a listing aimm decided on before updates its last-seen time and price, and stops
   here, unless its price dropped, a reminder is due, or the item changed since.
3. ``quick``: filters on what the search page shows (``Marketplace.exclusion_reason`` without
   the description).
4. ``details`` *(marketplace)*: ``get_listing_details``, from the shared cache if another
   tenant's search read it (``listing_details`` below).
5. ``full``: filters on the description, then the seller (``add_seller_info``, which reads the
   seller's profile at most once a month), then filters on the seller.
6. ``evaluate`` *(AI)*: the item's AI services in order, until one answers; answers are cached
   in the tenant's part of the store.
7. ``decide``: a rating at or above the item's ``rating`` goes on to notification; every
   decision (excluded, rejected or notified) is recorded with its reason.
8. ``notify`` *(channels)*: once a search's other jobs are done, its listings go to the user
   in one message (one per marketplace that is displayed separately). ``decide`` keeps each
   listing for the message in the tenant's store, and queues one job per search.

Timers start the other jobs: ``digest`` (the user's daily digest), ``status`` (whether notified
listings sold) and ``clean`` (the cache cleaner, under each marketplace's data policy).

A stage raises ``Postpone`` to try a job again later without counting a failure; any other
exception counts as a failed attempt (``Engine.process``).
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Iterable, List, Tuple

from ..ai import AIResponse
from ..digest import pending_digest_windows, send_due_digest
from ..evaluations import (
    EXCLUDED,
    NOTIFIED,
    REJECTED,
    SOLD,
    EvaluationRecord,
    get_evaluation,
    iter_evaluations,
    record_evaluation,
    record_seen,
    update_evaluation,
)
from ..listing import Listing
from ..marketplaces import supported_marketplaces
from ..marketplaces.base import (
    DEFAULT_RATING,
    DataPolicy,
    ItemConfig,
    Marketplace,
    MarketplaceConfig,
    SearchPage,
    resolve_option,
)
from ..notification import NotificationStatus
from ..store import FAILED, SHARED, QueueEntry
from ..user import User, price_dropped
from ..utils import CounterItem, hilight
from .providers import Handle

if TYPE_CHECKING:
    from .engine import Engine
    from .tenant import Tenant

__all__ = [
    "STAGES",
    "UPSTREAM",
    "CheckResult",
    "Postpone",
    "check_listing",
    "check_status",
    "status_candidates",
]

# the stages a search's listings go through before notification
UPSTREAM = ("search", "seen", "quick", "details", "full", "evaluate", "decide")

# before a digest, the pages of listings notified this recently are opened again to see whether
# they sold, at most this many per item, and not again within STATUS_RECHECK_AFTER
STATUS_LOOKBACK = 7 * 24 * 60 * 60
STATUS_RECHECK_AFTER = 20 * 60 * 60
STATUS_MAX_PER_ITEM = 10

# how long a listing waits in the store for its message, at most
PENDING_NOTIFY_SECONDS = 7 * 24 * 60 * 60

# what details a listing page adds to what the search page showed (title, price and so on
# are kept from the search page, which aimm trusts more)
DETAIL_FIELDS = (
    "condition",
    "seller",
    "description",
    "seller_id",
    "seller_info",
    "post_date",
    "delivery",
)


class Postpone(Exception):  # noqa: N818 (not an error: a job that waits)
    """Try the job again in ``delay`` seconds, without counting a failure."""

    def __init__(self: "Postpone", delay: float) -> None:
        super().__init__(f"postponed by {delay} seconds")
        self.delay = delay


def policy_of(market_type: str) -> DataPolicy:
    """The data policy of a marketplace type (a neutral one if it is not installed)."""
    cls = supported_marketplaces.get(market_type)
    return cls.data_policy() if cls is not None else DataPolicy()


def clean_url(url: str) -> str:
    return url.split("?")[0]


# --- plugin calls the tenants share --------------------------------------------------------------


async def _shared_call(
    engine: "Engine", key: Tuple[str, ...], make: Callable[[], Awaitable[Any]]
) -> Any:
    """Run ``make`` once for every caller that asks for the same key at the same time."""
    running = engine.inflight.get(key)
    if running is not None:
        return await asyncio.shield(running)
    future: asyncio.Future = asyncio.get_running_loop().create_future()
    engine.inflight[key] = future
    try:
        value = await make()
    except asyncio.CancelledError:
        future.cancel()
        raise
    except BaseException as e:
        future.set_exception(e)
        # nobody else may be waiting: do not warn that the exception was not retrieved
        future.add_done_callback(lambda f: f.exception())
        raise
    finally:
        engine.inflight.pop(key, None)
    future.set_result(value)
    return value


def _spend(engine: "Engine", handle: Handle, market_type: str, calls: int = 1) -> None:
    quota = engine.quota_of(handle)
    if quota is not None and calls:
        engine.quotas.spend(quota, market_type, engine.clock.time(), calls)


async def read_search_page(
    engine: "Engine", handle: Handle, market_type: str, page: SearchPage
) -> List[Listing]:
    """The listings of a search page, read once for identical searches of several tenants.

    Identical: the same marketplace section (``Handle.key``) and the same page URL. A page read
    in the last ``EngineOptions.search_reuse`` seconds is taken from the shared area.
    """
    key = ("search-results", handle.key, page.url)
    cached = engine.store.shared.get(key)
    if isinstance(cached, list):
        return [Listing(**x) for x in cached]
    instance: Marketplace = handle.instance

    def read() -> List[Dict[str, Any]]:
        listings = instance.read_search_page(page)
        time.sleep(instance.search_page_delay)
        return [asdict(x) for x in listings]

    async def make() -> List[Dict[str, Any]]:
        values = await handle.call(read)
        _spend(engine, handle, market_type)
        if engine.options.search_reuse > 0:
            engine.store.shared.set(
                key,
                values,
                expire=engine.options.search_reuse,
                tag="search-results",
                owner=market_type,
            )
        return values

    return [Listing(**x) for x in await _shared_call(engine, key, make)]


async def listing_details(
    engine: "Engine",
    handle: Handle,
    market_type: str,
    listing: Listing,
    item_config: ItemConfig,
) -> Tuple[Listing, bool]:
    """A listing's details, and whether they came from a cache, read once for every tenant.

    Details are kept in the shared area for the marketplace's ``retention``, and read again once
    older than its ``max_age``.
    """
    policy = policy_of(market_type)
    cached = Listing.from_cache(listing.post_url, engine.store.shared, max_age=policy.max_age)
    if cached is not None:
        return cached, True
    instance: Marketplace = handle.instance

    def read() -> Tuple[Listing, bool]:
        details, from_cache = instance.get_listing_details(
            listing.post_url, item_config, price=listing.price, title=listing.title
        )
        if not from_cache:
            time.sleep(instance.listing_page_delay)
        return details, from_cache

    async def make() -> Tuple[Listing, bool]:
        details, from_cache = await handle.call(read)
        if not from_cache:
            _spend(engine, handle, market_type)
        details.to_cache(listing.post_url, engine.store.shared, expire=policy.retention)
        return details, from_cache

    details, from_cache = await _shared_call(
        engine, ("details", market_type, clean_url(listing.post_url)), make
    )
    return Listing(**asdict(details)), from_cache


# --- the stages ----------------------------------------------------------------------------------


def _listing_job(entry: QueueEntry, listing: Listing, **values: Any) -> Dict[str, Any]:
    """The payload of the next job about a listing: this one's, with the listing as it is now."""
    return {**entry.payload, "listing": asdict(listing), **values}


def _job(
    tenant: "Tenant", entry: QueueEntry
) -> Tuple[Listing, ItemConfig, MarketplaceConfig, Handle] | None:
    """The listing of a job, the item and marketplace it was found for, and the marketplace.

    None if the config no longer has the item in the marketplace.
    """
    target = tenant.target(entry.payload["item"], entry.payload["marketplace"])
    if target is None:
        return None
    item_config, marketplace_config, handle = target
    listing = Listing(**entry.payload["listing"])
    listing.name = item_config.name
    return listing, item_config, marketplace_config, handle


def notified_record(
    tenant: "Tenant", listing: Listing, item_config: ItemConfig
) -> EvaluationRecord | None:
    """The record of the listing's notification for the item; None if it was never notified."""
    record = get_evaluation(tenant.store, listing.marketplace, listing.id, item_config.name)
    return record if record is not None and record.stage == NOTIFIED else None


def recipients(
    tenant: "Tenant", item_config: ItemConfig, marketplace_config: MarketplaceConfig
) -> List[User]:
    """The users the item's matches can reach: enabled, with a channel to send through."""
    return [
        User(user, tenant.logger, tenant.store, account=tenant.name)
        for user in tenant.users_for(item_config, marketplace_config)
        if user.enabled is not False and user.channels()
    ]


def exclude(tenant: "Tenant", listing: Listing, item_config: ItemConfig, reason: str) -> None:
    """Record that a listing is excluded before the AI, and count it.

    A listing already notified keeps that on record.
    """
    if notified_record(tenant, listing, item_config) is not None:
        return
    tenant.counter.increment(CounterItem.EXCLUDED_LISTING, item_config.name)
    record_evaluation(
        tenant.store,
        EvaluationRecord.from_listing(
            listing, item=item_config.name, stage=EXCLUDED, reason=reason, now=tenant.store.now()
        ),
        days=tenant.days,
    )


async def search(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Read the search pages of an item, and queue each listing found once."""
    target = tenant.target(entry.payload["item"], entry.payload["marketplace"])
    if target is None:
        return
    item_config, marketplace_config, handle = target
    instance: Marketplace = handle.instance
    market_type = str(marketplace_config.market_type)
    quota = engine.quota_of(handle)
    if quota is not None and engine.quotas.exhausted(quota, market_type, engine.clock.time()):
        tenant.logger.info(
            f"""{hilight("[Search]", "fail")} The {market_type} quota is used up: {item_config.name} is searched when it is renewed."""
        )
        return
    # the first search of an item may use a lower rating (rating = [first, later])
    searches = f"searches/{item_config.name}/{marketplace_config.name}"
    count = int(tenant.store.state_get(searches, 0))
    tenant.store.state_set(searches, count + 1)
    # what a marketplace reads for its options with a first and a later value: this search
    # counts itself
    item_config.searched_count = count + 1

    def pages() -> List[SearchPage]:
        instance.prepare_search()
        return instance.search_pages(item_config)

    found = set()
    for page in await handle.call(pages):
        if engine.is_paused(tenant):
            return
        tenant.logger.info(
            f"""{hilight("[Search]", "info")} Searching {marketplace_config.name} for """
            f"""{hilight(item_config.name)} from {hilight(page.city_name or page.city)}"""
            + (f" with radius={page.radius}" if page.radius else " with default radius")
        )
        try:
            listings = await read_search_page(engine, handle, market_type, page)
        except Exception as e:
            tenant.logger.error(
                f"""{hilight("[Search]", "fail")} Failed to search {page.phrase} from {page.city}: {e}"""
            )
            continue
        if not listings:
            tenant.logger.warning(
                f"""{hilight("[Search]", "fail")} No search results for {page.phrase} from {page.city}"""
            )
        tenant.counter.increment(CounterItem.SEARCH_PERFORMED, item_config.name)
        for listing in listings:
            # a listing may show up for several phrases and places
            url = clean_url(listing.post_url)
            if url in found:
                continue
            found.add(url)
            tenant.counter.increment(CounterItem.LISTING_EXAMINED, item_config.name)
            listing.name = item_config.name
            engine.enqueue(
                "seen", tenant, _listing_job(entry, listing, first=count == 0), run=entry.run
            )


def reconsider(
    tenant: "Tenant",
    record: EvaluationRecord,
    listing: Listing,
    item_config: ItemConfig,
    marketplace_config: MarketplaceConfig,
    now: float,
) -> bool:
    """Whether a listing aimm decided on before is decided on again.

    When the item changed since the decision (and it was not notified), the listing's price
    dropped just now, or it was notified and a user has yet to receive it (a failed delivery,
    a new user) or is due a reminder.
    """
    # decided again under a changed config, unless already notified (not sent twice, and the
    # notification stays on record)
    if record.stage != NOTIFIED and record.time < float(
        tenant.store.state_get(f"changed/{record.item}", 0)
    ):
        return True
    if (
        record.previous_price
        and record.price_changed >= now
        and price_dropped(record.previous_price, record.price)
    ):
        return True
    if record.stage != NOTIFIED:
        return False
    due = (
        NotificationStatus.NOT_NOTIFIED,
        NotificationStatus.EXPIRED,
        NotificationStatus.LISTING_DISCOUNTED,
    )
    return any(
        user.notification_status(listing, compare_hash=False) in due
        for user in recipients(tenant, item_config, marketplace_config)
    )


async def seen(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Update a listing aimm decided on before; it stops here unless it is reconsidered."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, marketplace_config, _ = job
    now = tenant.store.now()
    record = record_seen(
        tenant.store,
        listing.marketplace,
        listing.id,
        item_config.name,
        listing.price,
        now=now,
        days=tenant.days,
    )
    if record is not None and not reconsider(
        tenant, record, listing, item_config, marketplace_config, now
    ):
        tenant.logger.debug(
            f"""{hilight("[Skip]", "info")} {hilight(listing.title)} was {record.stage} before."""
        )
        return
    engine.enqueue("quick", tenant, entry.payload, run=entry.run)


async def quick(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Filter on what the search page shows: title keywords, area, sellers."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, _, handle = job
    reason = handle.instance.exclusion_reason(listing, item_config, description_available=False)
    if reason is not None:
        exclude(tenant, listing, item_config, reason)
        return
    engine.enqueue("details", tenant, entry.payload, run=entry.run)


async def details(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Read the listing's page (or the shared cache) for its description and seller."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, marketplace_config, handle = job
    try:
        found, _ = await listing_details(
            engine, handle, str(marketplace_config.market_type), listing, item_config
        )
    except Exception as e:
        tenant.logger.error(
            f"""{hilight("[Retrieve]", "fail")} Failed to get item details of {listing.post_url}: {e}"""
        )
        return
    for name in DETAIL_FIELDS:
        setattr(listing, name, getattr(found, name))
    tenant.logger.debug(
        f"""{hilight("[Retrieve]", "succ")} New item "{listing.title}" from {listing.post_url} is sold by "{listing.seller}" and with description "{listing.description[:100]}..." """
    )
    if not listing.description.strip() and item_config.keywords:
        tenant.logger.debug(
            f"""{hilight("[Error]", "fail")} Failed to extract description for {hilight(listing.title)} at {listing.post_url}. Keyword filtering will only apply to title."""
        )
    engine.enqueue("full", tenant, _listing_job(entry, listing), run=entry.run)


async def full(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Filter on the description, complete the seller's information, filter on the seller."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, marketplace_config, handle = job
    instance: Marketplace = handle.instance
    reason = instance.exclusion_reason(listing, item_config)
    if reason is None:
        if await handle.call(instance.add_seller_info, listing, item_config):
            _spend(engine, handle, str(marketplace_config.market_type))
        # the cached or profile rating may exclude the seller (seller_min_rating)
        reason = instance.exclusion_reason(listing, item_config)
    if reason is not None:
        exclude(tenant, listing, item_config, reason)
        return
    engine.enqueue("evaluate", tenant, _listing_job(entry, listing), run=entry.run)


def log_rating(tenant: "Tenant", listing: Listing, item: str, res: AIResponse) -> None:
    if res.comment == AIResponse.NOT_EVALUATED:
        who = f"{res.name or 'AI'} did not evaluate" if res.name else "No AI available to evaluate"
        tenant.logger.info(f"""{hilight("[AI]", res.style)} {who} {hilight(listing.title)}.""")
        return
    tenant.logger.info(
        f"""{hilight("[AI]", res.style)} {res.name or "AI"} concludes {hilight(f"{res.conclusion} ({res.score}): {res.comment}", res.style)} for listing {hilight(listing.title)}."""
    )


async def rate(
    tenant: "Tenant",
    listing: Listing,
    item_config: ItemConfig,
    marketplace_config: MarketplaceConfig,
) -> AIResponse:
    """The rating of the first of the item's AI services that answers (cached per tenant)."""
    for name, handle in tenant.agents(item_config, marketplace_config):
        try:
            return await handle.call(
                handle.instance.evaluate,
                listing,
                item_config,
                marketplace_config,
                tenant.store,
                tenant.counter,
            )
        except Exception as e:
            tenant.logger.error(
                f"""{hilight("[AI]", "fail")} Failed to get an answer from {name}: {e}"""
            )
    return AIResponse(5, AIResponse.NOT_EVALUATED)


async def evaluate(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Rate the listing with the item's AI services."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, marketplace_config, _ = job
    res = await rate(tenant, listing, item_config, marketplace_config)
    log_rating(tenant, listing, item_config.name, res)
    engine.enqueue("decide", tenant, {**entry.payload, "rating": asdict(res)}, run=entry.run)


def threshold(item_config: ItemConfig, marketplace_config: MarketplaceConfig, first: bool) -> int:
    """The lowest rating notified: the item's first ``rating`` on its first search, then its last."""
    values = resolve_option("rating", item_config, marketplace_config)
    return values[0 if first else -1] if values else DEFAULT_RATING


async def decide(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Reject a listing rated below the item's threshold; queue the rest for the user."""
    job = _job(tenant, entry)
    if job is None:
        return
    listing, item_config, marketplace_config, _ = job
    res = AIResponse(**entry.payload["rating"])
    acceptable = threshold(item_config, marketplace_config, bool(entry.payload.get("first")))
    sent = notified_record(tenant, listing, item_config)
    if sent is not None and sent.rating is not None:
        # a user yet to receive it is told by the threshold it passed when others were
        if any(
            user.notification_status(listing) == NotificationStatus.NOT_NOTIFIED
            for user in recipients(tenant, item_config, marketplace_config)
        ):
            acceptable = min(acceptable, sent.rating)
    if res.score < acceptable:
        tenant.logger.info(
            f"""{hilight("[Skip]", "fail")} Rating {hilight(f"{res.conclusion} ({res.score})")} for {listing.title} is below threshold {acceptable}."""
        )
        if sent is not None:
            return
        record_evaluation(
            tenant.store,
            EvaluationRecord.from_listing(
                listing,
                item=item_config.name,
                stage=REJECTED,
                rating=res.score,
                ai_comment=res.comment,
                reason=f"rating {res.score} < {acceptable}: {res.comment}",
                now=tenant.store.now(),
            ),
            days=tenant.days,
        )
        tenant.counter.increment(CounterItem.EXCLUDED_LISTING, item_config.name)
        return
    if sent is None:
        tenant.counter.increment(CounterItem.NEW_VALIDATED_LISTING, item_config.name)
    if not tenant.users_for(item_config, marketplace_config):
        return
    group = entry.run
    # the listing waits for its message; one message (job) per search
    tenant.store.set(
        ("pending-notify", group, f"{listing.marketplace}:{listing.id}"),
        {"listing": asdict(listing), "rating": entry.payload["rating"]},
        expire=PENDING_NOTIFY_SECONDS,
        tag="pending-notify",
    )
    engine.enqueue(
        "notify",
        tenant,
        {"item": item_config.name, "marketplace": marketplace_config.name, "group": group},
        run=entry.run,
        key=group,
    )


def message_groups(
    listings: List[Listing], ratings: List[AIResponse]
) -> List[Tuple[List[Listing], List[AIResponse]]]:
    """The messages to send: the listings of each marketplace displayed separately apart.

    A marketplace with ``display_separately`` has its listings in a message of their own; the
    others share one.
    """
    groups: Dict[str, Tuple[List[Listing], List[AIResponse]]] = {}
    for listing, rating in zip(listings, ratings, strict=True):
        cls = supported_marketplaces.get(listing.marketplace)
        key = listing.marketplace if cls is not None and cls.display_separately else ""
        group = groups.setdefault(key, ([], []))
        group[0].append(listing)
        group[1].append(rating)
    return list(groups.values())


async def notify(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Send a search's listings to the user, once the search's other jobs are done."""
    pending = sum(
        engine.store.queue_count(stage, tenant=tenant.name, run=entry.run) for stage in UPSTREAM
    )
    if pending:
        raise Postpone(engine.options.notify_settle)
    group = entry.payload["group"]
    waiting = [value for _, value in tenant.store.items(("pending-notify", group))]
    await _send(tenant, entry.payload, waiting)
    tenant.store.evict(prefix=("pending-notify", group))


async def _send(tenant: "Tenant", payload: Dict[str, Any], waiting: List[Dict[str, Any]]) -> None:
    target = tenant.target(payload["item"], payload["marketplace"])
    if target is None or not waiting:
        return
    users = tenant.users_for(target[0], target[1])
    if not users:
        return
    item_config = target[0]
    listings: List[Listing] = []
    ratings: List[AIResponse] = []
    for value in waiting:
        listing = Listing(**value["listing"])
        listing.name = item_config.name
        # sellers may repost a listing, under another id or another name
        if any(x.id == listing.id or x.content == listing.content for x in listings):
            tenant.logger.debug(f"Found duplicated result for {listing}")
            continue
        listings.append(listing)
        ratings.append(AIResponse(**value["rating"]))
    for user_config in users:
        user = User(user_config, tenant.logger, tenant.store, account=tenant.name)
        for group, group_ratings in message_groups(listings, ratings):
            await asyncio.to_thread(
                user.notify, group, group_ratings, item_config, days=tenant.days
            )
    tenant.logger.info(
        f"""{hilight("[Search]", "succ")} {hilight(str(len(listings)))} new listing(s) of {item_config.name}."""
    )


# --- jobs of the timers --------------------------------------------------------------------------


def status_candidates(
    records: Iterable[EvaluationRecord], now: float
) -> Dict[str, List[EvaluationRecord]]:
    """The notified listings whose status to check, by marketplace type."""
    by_item: Dict[str, List[EvaluationRecord]] = {}
    for record in records:
        if record.stage != NOTIFIED or record.time < now - STATUS_LOOKBACK:
            continue
        if record.state == SOLD or record.checked > now - STATUS_RECHECK_AFTER:
            continue
        by_item.setdefault(record.item, []).append(record)
    picked: Dict[str, List[EvaluationRecord]] = {}
    for item_records in by_item.values():
        item_records.sort(key=lambda r: -r.time)
        for record in item_records[:STATUS_MAX_PER_ITEM]:
            picked.setdefault(record.marketplace, []).append(record)
    return picked


async def check_status(engine: "Engine", tenant: "Tenant", as_of: float | None = None) -> int:
    """Check whether the tenant's recently notified listings sold; the number checked.

    The marketplace sets what it finds on the records (``Marketplace.check_status``), and the
    changes are saved, a change found after ``as_of`` (a digest's cutoff) dated at it. Best
    effort: a failure only means the digest uses the status known so far.
    """
    now = tenant.store.now()
    when = now if as_of is None else min(now, as_of)
    checked = 0
    try:
        candidates = status_candidates(
            iter_evaluations(tenant.store, since=now - STATUS_LOOKBACK, days=tenant.days), now
        )
        for market_type, records in candidates.items():
            handle = tenant.marketplace_for(market_type)
            if handle is None:
                continue
            before = [(r.state, r.price, r.checked) for r in records]
            read = await handle.call(handle.instance.check_status, records, as_of)
            _spend(engine, handle, market_type, read)
            checked += read
            for record, (state, price, was_checked) in zip(records, before, strict=True):
                if (record.state, record.price, record.checked) == (state, price, was_checked):
                    continue
                update_evaluation(
                    tenant.store,
                    record.marketplace,
                    record.id,
                    record.item,
                    state=record.state,
                    price=record.price,
                    checked=record.checked or now,
                    now=when,
                    days=tenant.days,
                )
            if read:
                tenant.logger.info(
                    f"""{hilight("[Status]", "succ")} Checked {read} notified {market_type} listing(s)."""
                )
    except Exception as e:
        tenant.logger.warning(
            f"""{hilight("[Status]", "fail")} Could not check the status of notified listings: {e}"""
        )
    return checked


async def status(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    await check_status(engine, tenant)


def summarizer(tenant: "Tenant") -> Callable[[str, str], "str | None"] | None:
    """The digest's AI summaries: from the item's AI services in order (None without any)."""
    if not tenant.ais:
        return None

    def summarize(item_name: str, prompt: str) -> str | None:
        targets = tenant.config.item_targets.get(item_name) or {}
        agents = list(tenant.ais)
        for marketplace, item_config in targets.items():
            marketplace_config = tenant.config.marketplace.get(marketplace)
            if marketplace_config is not None:
                agents = tenant.agents(item_config, marketplace_config)
            break
        for name, handle in agents:
            try:
                return handle.call_sync(handle.instance.summarize, prompt)
            except Exception as e:
                tenant.logger.debug(
                    f"""{hilight("[AI]", "fail")} {name} could not summarize {item_name} for the digest: {e}"""
                )
        return None

    return summarize


def separate_types(tenant: "Tenant") -> List[str]:
    """The tenant's marketplace types whose listings are displayed separately."""
    types = {str(c.market_type) for c in tenant.config.marketplace.values()}
    return sorted(
        t
        for t in types
        if t in supported_marketplaces and supported_marketplaces[t].display_separately
    )


async def digest(engine: "Engine", tenant: "Tenant", entry: QueueEntry) -> None:
    """Send the account's daily digest if it is due, after checking which listings sold."""
    audience = tenant.audience()
    if not audience.channels():
        return
    user_config = audience
    windows = pending_digest_windows(tenant.store, user_config)
    if windows:
        # the check runs just after the cutoff; its findings belong to this digest
        await check_status(engine, tenant, as_of=max(until for _, until in windows))
    await asyncio.to_thread(
        send_due_digest,
        tenant.store,
        user_config,
        tenant.logger,
        None,
        summarizer(tenant),
        tenant.config.item,
        tenant.days,
        separate_types(tenant),
    )


async def clean(engine: "Engine", tenant: "Tenant | None", entry: QueueEntry) -> None:
    """Delete what expired, and what each marketplace's data policy says must go."""
    store = engine.store
    now = engine.clock.time()
    removed = store.expire()
    # jobs given up are kept for a cleaning interval, for inspection
    removed += store.queue_purge(state=FAILED)
    # jobs of tenants the engine no longer has (removed while aimm was stopped); a tenant
    # whose config is broken keeps its jobs for when it is fixed
    known = set(engine.tenants) | set(engine.errors) | {SHARED}
    for name in {e.tenant for e in store.queue_entries()} - known:
        removed += store.queue_purge(name)
    for market_type, cls in supported_marketplaces.items():
        policy = cls.data_policy()
        if policy.retention is not None:
            removed += store.cache_evict(None, owner=market_type, before=now - policy.retention)
            removed += store.evaluation_delete(
                None, marketplace=market_type, before=now - policy.retention
            )
        if policy.delete_when_gone:
            for record in store.evaluation_query(None, marketplace=market_type):
                if record.get("state") != SOLD:
                    continue
                removed += store.evaluation_delete(
                    record["tenant"],
                    marketplace=market_type,
                    listing_id=str(record["id"]),
                    item=str(record["item"]),
                )
                store.shared.delete(Listing.cache_key(str(record.get("url") or "")))
    if removed:
        engine.logger.debug(f"""{hilight("[Clean]", "succ")} Removed {removed} stored entries.""")


StageFunction = Callable[["Engine", Any, QueueEntry], Awaitable[None]]

# each stage's function, by the name of its queue
STAGES: Dict[str, StageFunction] = {
    "search": search,
    "seen": seen,
    "quick": quick,
    "details": details,
    "full": full,
    "evaluate": evaluate,
    "decide": decide,
    "notify": notify,
    "digest": digest,
    "status": status,
    "clean": clean,
}


# --- aimm check ----------------------------------------------------------------------------------


class CheckResult:
    """What ``aimm check`` found about one listing for one item."""

    def __init__(
        self: "CheckResult",
        listing: Listing,
        item: ItemConfig,
        marketplace: MarketplaceConfig,
        from_cache: bool,
        excluded: str | None,
        rating: AIResponse,
        threshold: int,
    ) -> None:
        self.listing = listing
        self.item = item
        self.marketplace = marketplace
        self.from_cache = from_cache
        # why a search would exclude it before the AI; None if it would not
        self.excluded = excluded
        self.rating = rating
        self.threshold = threshold

    @property
    def decision(self: "CheckResult") -> str:
        """What a search would decide: excluded, rejected or notified."""
        if self.excluded is not None:
            return EXCLUDED
        return REJECTED if self.rating.score < self.threshold else NOTIFIED


async def check_listing(
    engine: "Engine",
    tenant: "Tenant",
    url: str,
    item: str,
    marketplace: str,
    refresh: bool = False,
) -> CheckResult:
    """Run the pipeline for one listing, as a search would, without recording anything.

    ``refresh`` reads the page and the seller's profile again, and asks the AI again, instead of
    using the caches.
    """
    target = tenant.target(item, marketplace)
    if target is None:
        raise ValueError(f"Item {item} is not searched in marketplace {marketplace}.")
    item_config, marketplace_config, handle = target
    market_type = str(marketplace_config.market_type)
    if refresh:
        Listing.forget(url, engine.store.shared)
    seed = Listing(
        marketplace=market_type,
        name=item,
        id=handle.instance.listing_id(url),
        title="",
        image="",
        price="",
        post_url=url,
        location="",
        seller="",
        condition="",
        description="",
    )
    listing, from_cache = await listing_details(engine, handle, market_type, seed, item_config)
    listing.name = item
    await handle.call(handle.instance.add_seller_info, listing, item_config, refresh)
    excluded = handle.instance.exclusion_reason(listing, item_config)
    if refresh:
        AIResponse.forget(listing, item_config, marketplace_config, tenant.store)
    rating = await rate(tenant, listing, item_config, marketplace_config)
    return CheckResult(
        listing,
        item_config,
        marketplace_config,
        from_cache,
        excluded,
        rating,
        threshold(item_config, marketplace_config, first=False),
    )
