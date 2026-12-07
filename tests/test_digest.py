"""Daily digest: composing, rendering, sending and scheduling.

The digest goes through ``DemoChannel`` sections (tests/conftest.py), and ``FullChannel``
sections that send the full digest.
"""

import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, ClassVar, Dict, List, Tuple
from zoneinfo import ZoneInfo

import pytest

from aimm_core import digest as dg
from aimm_core.channels import notification_section
from aimm_core.evaluations import (
    EXCLUDED,
    NOTIFIED,
    REJECTED,
    EvaluationRecord,
    iter_evaluations,
    record_evaluation,
    record_seen,
)
from aimm_core.store import StoreScope
from aimm_core.testing import MemoryStore
from aimm_core.utils import (
    DAILY_COUNTER_EXPIRE,
    CacheType,
    Counter,
    CounterItem,
    counter_minute,
)
from tests.conftest import DemoChannel, DemoUser


@dataclass
class FullChannel(DemoChannel):
    """A channel that sends the full digest, as an email channel would."""

    notify_method = "full"
    full_digest_where: ClassVar[str] = " in the full digest"

    def send_digest(self: "FullChannel", digest: dg.Digest, logger: Any = None) -> bool:
        return self.send_message_with_retry(
            digest.title, dg.render_full_digest(digest), logger
        )


NOW = datetime(2026, 10, 8, 9, 30).timestamp()


def _store() -> StoreScope:
    """A tenant's part of a store of its own."""
    return MemoryStore().scope("me")


SINCE = NOW - dg.DIGEST_PERIOD


def rec(
    time: float,
    item: str,
    stage: str,
    listing_id: str = "1",
    url: str = "https://demo.example/item/1/?ref=search",
    title: str = "GoPro Hero 11",
    price: str = "$200",
    location: str = "Houston, TX",
    rating: int | None = None,
    ai_comment: str = "",
    reason: str = "",
) -> EvaluationRecord:
    return EvaluationRecord(
        time=time,
        item=item,
        marketplace="demo",
        id=listing_id,
        url=url,
        title=title,
        price=price,
        location=location,
        seller="",
        condition="",
        stage=stage,
        rating=rating,
        ai_comment=ai_comment,
        reason=reason,
    )


def records() -> List[EvaluationRecord]:
    return [
        rec(
            NOW - 100, "gopro", "notified", listing_id="1", rating=5, ai_comment="great"
        ),
        rec(
            NOW - 200,
            "gopro",
            "rejected",
            listing_id="2",
            rating=2,
            ai_comment="x" * 200,
        ),
        rec(NOW - 300, "gopro", "rejected", listing_id="3", rating=3, title="Hero 9"),
        rec(NOW - 400, "gopro", "excluded", listing_id="4", reason="keywords"),
        rec(NOW - 500, "gopro", "excluded", listing_id="5", reason="keywords"),
        rec(NOW - 600, "gopro", "excluded", listing_id="6", reason="out of area"),
        rec(
            NOW - 700, "ipad", "rejected", listing_id="7", rating=1, title="iPad <mini>"
        ),
        # evaluated again later: only the latest decision counts
        rec(NOW - 9000, "ipad", "rejected", listing_id="8", rating=1),
        rec(NOW - 800, "ipad", "notified", listing_id="8", rating=4),
        # older than 24 hours
        rec(SINCE - 10, "ipad", "notified", listing_id="9", rating=5),
    ]


COUNTERS: Dict[str, Dict[str, int]] = {
    "gopro": {CounterItem.SEARCH_PERFORMED.value: 10},
    "ipad": {CounterItem.SEARCH_PERFORMED.value: 5},
}


def test_build_digest_counts_and_groups() -> None:
    digest = dg.build_digest(records(), COUNTERS, SINCE, NOW)
    assert [x.name for x in digest.items] == ["gopro", "ipad"]
    gopro, ipad = digest.items
    assert (gopro.searches, gopro.evaluated) == (10, 6)
    assert [x.title for x in gopro.notified] == ["GoPro Hero 11"]
    # best ratings first, comment cut to about 80 characters, query string dropped
    assert [x.rating for x in gopro.rejected] == [3, 2]
    assert len(gopro.rejected[1].comment) == dg.MAX_COMMENT_LENGTH
    assert gopro.notified[0].url == "https://demo.example/item/1/"
    assert gopro.excluded == {"keywords": 2, "out of area": 1}
    assert (ipad.searches, ipad.evaluated) == (5, 2)
    assert [x.rating for x in ipad.notified] == [4]
    total = digest.total
    assert (
        total.searches,
        total.evaluated,
        len(total.notified),
        len(total.rejected),
    ) == (
        15,
        8,
        2,
        3,
    )
    assert total.n_excluded == 3
    assert digest.title.endswith("2 matches")


def test_no_matches_explains_silence() -> None:
    digest = dg.build_digest([], COUNTERS, SINCE, NOW)
    assert digest.title.endswith("no matches in 15 searches")
    for fmt in ("plain_text", "markdown", "html"):
        assert "No matches today; aimm ran 15 searches." in dg.render_phone_digest(
            digest, fmt
        )
    assert "No matches today" in dg.render_full_digest(digest)


def test_full_digest_lists_are_capped() -> None:
    many = [
        rec(NOW - i, "gopro", "rejected", listing_id=str(i), rating=1, title=f"t{i}")
        for i in range(30)
    ]
    text = dg.render_full_digest(dg.build_digest(many, {}, SINCE, NOW))
    assert text.count("\n- [1] ") == dg.MAX_REJECTED
    assert "…and 25 more" in text


def test_full_digest() -> None:
    text = dg.render_full_digest(dg.build_digest(records(), COUNTERS, SINCE, NOW))
    assert text.startswith("Listings evaluated in the last 24 hours (")
    assert "Total: 15 searches, 8 listings evaluated" in text
    assert "3 excluded (keywords 2, out of area 1)" in text
    assert "- [5] GoPro Hero 11, $200\n  https://demo.example/item/1/" in text
    assert "- [3] Hero 9, $200" in text


def test_phone_digest() -> None:
    many = [
        rec(
            NOW - i,
            "gopro",
            "notified",
            listing_id=str(i),
            rating=i % 5,
            title="x" * 200,
        )
        for i in range(40)
    ]
    digest = dg.build_digest(many, COUNTERS, SINCE, NOW)
    plain = dg.render_phone_digest(digest)
    assert plain.startswith(
        "Last 24 h: 15 searches, 40 listings evaluated, 40 notified,"
    )
    assert plain.count("\n- [4] ") == dg.PHONE_ENTRIES
    assert "…and 37 more" in plain
    markdown = dg.render_phone_digest(digest, "markdown")
    assert "- [4] [" in markdown and "](https://demo.example/item/1/)" in markdown
    html = dg.render_phone_digest(digest, "html")
    assert "\n" not in html and "<a href=" in html
    for message in (plain, markdown, html):
        assert len(message) <= dg.PHONE_MAX_LENGTH < 1024
    # a listing with absurdly long values is cut to the limit
    huge = [rec(NOW, "gopro", "notified", rating=5, price="$" * 2000)]
    assert len(
        dg.render_phone_digest(dg.build_digest(huge, {}, SINCE, NOW), "html")
    ) == (dg.PHONE_MAX_LENGTH)


def test_daily_counters(aimm_store: MemoryStore, temp_cache: StoreScope) -> None:
    Counter(temp_cache).increment(CounterItem.SEARCH_PERFORMED, "gopro")
    Counter(temp_cache).increment(CounterItem.SEARCH_PERFORMED, "gopro", 2)
    # only the counters the digest uses are kept per minute
    Counter(temp_cache).increment(CounterItem.LISTING_EXAMINED, "gopro", 5)
    assert [k[2] for k, _ in temp_cache.items((CacheType.COUNTERS_DAILY.value,))] == [
        CounterItem.SEARCH_PERFORMED.value
    ]
    key = (
        CacheType.COUNTERS_DAILY.value,
        counter_minute(),
        CounterItem.SEARCH_PERFORMED.value,
        "gopro",
    )
    assert temp_cache.get(key) == 3
    # kept for a week
    now = time.time()
    aimm_store.clock = lambda: now + DAILY_COUNTER_EXPIRE - 60
    assert temp_cache.get(key) == 3
    aimm_store.clock = lambda: now + DAILY_COUNTER_EXPIRE + 60
    assert temp_cache.get(key) is None
    aimm_store.clock = time.time
    assert (
        temp_cache.get(
            (CacheType.COUNTERS.value, CounterItem.SEARCH_PERFORMED.value, "gopro")
        )
        == 3
    )
    # a minute older than 24 hours is not counted
    old = (
        CacheType.COUNTERS_DAILY.value,
        counter_minute(time.time() - 25 * 3600),
        *key[2:],
    )
    temp_cache.set(old, 100)
    assert Counter(temp_cache).since(time.time() - dg.DIGEST_PERIOD) == {
        "gopro": {CounterItem.SEARCH_PERFORMED.value: 3}
    }


def test_search_counts_cover_the_last_24_hours_to_the_minute(
    temp_cache: StoreScope,
) -> None:
    """A digest at 10:30:20 counts the searches from 10:30 the day before, not from 10:00."""
    since = datetime(2026, 10, 7, 10, 30, 20).timestamp()
    for when, n in (
        (datetime(2026, 10, 7, 10, 5), 100),  # in the same hour, before the window
        (datetime(2026, 10, 7, 10, 29, 59), 10),  # the minute before
        (datetime(2026, 10, 7, 10, 30, 5), 1),  # the minute of `since`: counted
        (datetime(2026, 10, 8, 10, 30), 2),
    ):
        key = (
            CacheType.COUNTERS_DAILY.value,
            counter_minute(when.timestamp()),
            CounterItem.SEARCH_PERFORMED.value,
            "gopro",
        )
        temp_cache.set(key, n)
    assert Counter(temp_cache).since(since) == {
        "gopro": {CounterItem.SEARCH_PERFORMED.value: 3}
    }
    # up to, not including, the minute of `until`: windows that meet do not overlap
    until = datetime(2026, 10, 8, 10, 30).timestamp()
    assert Counter(temp_cache).since(since, until) == {
        "gopro": {CounterItem.SEARCH_PERFORMED.value: 1}
    }


def test_search_counts_when_daylight_saving_time_ends(
    aimm_store: MemoryStore, temp_cache: StoreScope
) -> None:
    """01:30 happens twice in Chicago on 2026-11-01; the two are counted apart."""
    chicago = ZoneInfo("America/Chicago")
    first = datetime(2026, 11, 1, 1, 30, tzinfo=chicago).timestamp()  # CDT
    second = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=chicago).timestamp()  # CST
    assert second - first == 60 * 60
    for when, n in ((first, 1), (second, 2)):
        aimm_store.clock = lambda when=when: when  # type: ignore[misc]
        Counter(temp_cache).increment(CounterItem.SEARCH_PERFORMED, "gopro", n)
    # read just after the second 01:30: the counts expire by the store's clock
    aimm_store.clock = lambda: second
    searches = CounterItem.SEARCH_PERFORMED.value
    assert Counter(temp_cache).since(first) == {"gopro": {searches: 3}}
    assert Counter(temp_cache).since(first, second) == {"gopro": {searches: 1}}
    assert Counter(temp_cache).since(first + 30 * 60) == {"gopro": {searches: 2}}


HOUR = 60 * 60


def test_digest_from_recorded_evaluations(
    aimm_store: MemoryStore, temp_cache: StoreScope
) -> None:
    """The digest of records saved by record_evaluation, as aimm saves them."""
    now = time.time()
    # count at ``now``: a search counted in the next minute would fall after the digest
    aimm_store.clock = lambda: now
    saved = [
        # gopro: 2 notified, 2 rejected, 3 excluded (2 by keyword), 1 more than 24 hours ago
        rec(
            now - 1 * HOUR,
            "gopro",
            NOTIFIED,
            listing_id="g1",
            rating=5,
            ai_comment="Great deal",
        ),
        rec(
            now - 2 * HOUR,
            "gopro",
            NOTIFIED,
            listing_id="g2",
            title="GoPro 10",
            price="$180 | $250",
        ),
        rec(
            now - 3 * HOUR,
            "gopro",
            REJECTED,
            listing_id="g3",
            rating=2,
            ai_comment="Only the case is for sale.",
            reason="rating 2 < 3: Only the case is for sale.",
        ),
        rec(
            now - 4 * HOUR,
            "gopro",
            REJECTED,
            listing_id="g4",
            rating=1,
            ai_comment="Broken.",
        ),
        rec(
            now - 5 * HOUR,
            "gopro",
            EXCLUDED,
            listing_id="g5",
            reason="excluded keyword: broken",
        ),
        rec(
            now - 6 * HOUR,
            "gopro",
            EXCLUDED,
            listing_id="g6",
            reason="excluded keyword: parts, case",
        ),
        rec(
            now - 7 * HOUR,
            "gopro",
            EXCLUDED,
            listing_id="g7",
            reason="out of area: Austin, TX",
        ),
        rec(now - 30 * HOUR, "gopro", NOTIFIED, listing_id="g8", rating=5),
        # ipad: rejected, then notified when it was evaluated again (the record is replaced)
        rec(
            now - 10 * HOUR,
            "ipad",
            REJECTED,
            listing_id="i1",
            rating=2,
            ai_comment="Too old.",
        ),
        rec(
            now - 9 * HOUR,
            "ipad",
            NOTIFIED,
            listing_id="i1",
            rating=4,
            ai_comment="Price dropped.",
        ),
        rec(
            now - 8 * HOUR,
            "ipad",
            EXCLUDED,
            listing_id="i2",
            reason="banned seller: Bob",
        ),
        # bike: only an exclusion more than 24 hours ago
        rec(
            now - 25 * HOUR,
            "bike",
            EXCLUDED,
            listing_id="b1",
            reason="out of area: Dallas, TX",
        ),
    ]
    for record in saved:
        record_evaluation(temp_cache, record)
    Counter(temp_cache).increment(CounterItem.SEARCH_PERFORMED, "gopro", 12)
    # counted for each listing a search returns, repeats included: not in the digest
    Counter(temp_cache).increment(CounterItem.LISTING_EXAMINED, "gopro", 960)
    Counter(temp_cache).increment(CounterItem.SEARCH_PERFORMED, "ipad", 6)
    # searches more than 24 hours ago are not counted
    stale = (
        CacheType.COUNTERS_DAILY.value,
        counter_minute(now - 30 * HOUR),
        CounterItem.SEARCH_PERFORMED.value,
        "bike",
    )
    temp_cache.set(stale, 99)

    digest = dg.compose_digest(temp_cache, until=now)
    assert [item.name for item in digest.items] == ["gopro", "ipad"]
    gopro, ipad = digest.items
    assert (gopro.searches, gopro.evaluated) == (12, 7)
    assert [x.title for x in gopro.notified] == ["GoPro Hero 11", "GoPro 10"]
    assert gopro.notified[1].price == "$180 (was $250)"  # a price drop
    assert [x.rating for x in gopro.rejected] == [2, 1]
    assert gopro.rejected[0].comment == "Only the case is for sale."
    assert gopro.excluded == {"excluded keyword": 2, "out of area": 1}
    assert (ipad.searches, ipad.evaluated) == (6, 2)
    assert [x.comment for x in ipad.notified] == ["Price dropped."]
    assert ipad.rejected == [] and ipad.excluded == {"banned seller": 1}
    total = digest.total
    assert (
        total.searches,
        total.evaluated,
        len(total.notified),
        len(total.rejected),
    ) == (
        18,
        9,
        3,
        2,
    )
    assert total.n_excluded == 4

    phone = dg.render_phone_digest(digest)
    assert phone.startswith(
        "Last 24 h: 18 searches, 9 listings evaluated, 3 notified, 2 rejected by AI, "
        "4 excluded\nTop matches (3)\n- [5] GoPro Hero 11, $200\n"
    )
    text = dg.render_full_digest(digest)
    assert "excluded keyword 2, out of area 1" in text

    # records older than evaluation_history_days are ignored (and removed)
    digest = dg.compose_digest(temp_cache, until=now, days=(5 * HOUR - 1) / (24 * HOUR))
    assert len(digest.total.notified) == 2  # g1 and g2; i1 is 9 hours old
    assert [x.name for x in digest.items] == [
        "gopro",
        "ipad",
    ]  # ipad still has searches
    assert digest.items[1].notified == [] and digest.items[1].excluded == {}
    assert len(list(iter_evaluations(temp_cache))) == 4


def digest_sections(**digest_at: str) -> Dict[str, Any]:
    """Three demo channels, one disabled; digest_at on the sections named."""

    def at(name: str) -> Dict[str, Any]:
        return {"digest_at": digest_at[name]} if name in digest_at else {}

    return {
        "tablet": notification_section("tablet", {"demo_token": "s", **at("tablet")}),
        "phone": notification_section("phone", {"demo_token": "t", **at("phone")}),
        "off": notification_section(
            "off", {"demo_token": "u", "enabled": False, "digest_at": "08:00"}
        ),
    }


def test_digest_channels_are_the_sections_with_digest_at() -> None:
    def me(**digest_at: str) -> DemoUser:
        return DemoUser(demo_chat="456", sections=digest_sections(**digest_at))

    assert dg.digest_channels(me()) == {}
    channels = dg.digest_channels(me(tablet="08:00", phone="20:30"))
    assert list(channels) == ["tablet", "phone"]
    # the recipient comes from the user
    assert channels["tablet"].demo_chat == "456"  # type: ignore[attr-defined]
    assert dg.digest_times(me(tablet="08:00", phone="20:30")) == ["08:00", "20:30"]


#
# sending, with fake channels
#
Sent = List[Tuple[str, str, str]]


@pytest.fixture
def temp_cache(tenant_store: StoreScope) -> StoreScope:
    return tenant_store


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    """Record the messages instead of sending them: (channel, title, message)."""
    messages: Sent = []

    def send_message(
        self: DemoChannel, title: str, message: str, logger: Any = None
    ) -> bool:
        messages.append((str(self.demo_token), title, message))
        return True

    monkeypatch.setattr(DemoChannel, "send_message", send_message)
    monkeypatch.setattr(
        dg, "load_evaluations", lambda store, since, days=None: records()
    )
    return messages


def user(
    full: bool = False,
    digest_at: str | None = "08:00",
    enabled: bool | None = None,
) -> DemoUser:
    """A user of two demo channels: "phone" (markdown) and "plain" (plain text).

    With ``full``, a channel "full" that sends the full digest too. A channel records its
    demo_token, which is its name.
    """
    common: Dict[str, Any] = {
        "digest_at": digest_at,
        "max_retries": 1,
        "retry_delay": 0,
    }
    sections: Dict[str, Any] = {
        "phone": DemoChannel(name="phone", demo_token="phone", **common),
        "plain": DemoChannel(
            name="plain", demo_token="plain", message_format="plain_text", **common
        ),
    }
    if full:
        sections["full"] = FullChannel(name="full", demo_token="full", **common)
    return DemoUser(demo_chat="456", enabled=enabled, sections=sections)


def test_send_digest_version_by_channel_type(sent: Sent) -> None:
    digest = dg.compose_digest(_store(), SINCE, NOW)
    config = user(full=True)
    assert dg.send_digest(config, digest) == {
        "full": True,
        "phone": True,
        "plain": True,
    }
    by_channel = {channel: (title, message) for channel, title, message in sent}
    assert all(title == digest.title for title, _ in by_channel.values())
    # the full digest where a channel sends it, the phone digest in each push channel's format
    assert by_channel["full"][1] == dg.render_full_digest(digest)
    assert by_channel["phone"][1] == dg.render_phone_digest(digest, "markdown")
    assert by_channel["plain"][1] == dg.render_phone_digest(digest, "plain_text")


def test_a_channel_may_have_a_digest_format_of_its_own(
    sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(DemoChannel, "digest_format", "html")
    digest = dg.compose_digest(_store(), SINCE, NOW)
    dg.send_digest(user(), digest)
    assert {message for _, _, message in sent} == {
        dg.render_phone_digest(digest, "html")
    }


Window = Tuple[float, float]


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> List[Window]:
    """The (since, until) of each digest composed for sending."""
    composed: List[Window] = []
    compose = dg.compose_digest

    def record(
        store: StoreScope, since: float, until: float, **kwargs: Any
    ) -> dg.Digest:
        composed.append((since, until))
        return compose(store, since, until, **kwargs)

    monkeypatch.setattr(dg, "compose_digest", record)
    return composed


DAY1 = datetime(2026, 10, 8, 8, 0)
CUTOFF1 = DAY1.timestamp()
CUTOFF2 = (DAY1 + timedelta(days=1)).timestamp()
CUTOFF0 = (DAY1 - timedelta(days=1)).timestamp()


def add_digest(
    config: DemoUser, temp_cache: StoreScope, now: datetime, **kwargs: Any
) -> None:
    """The first time aimm sees the user's digest channels: nothing is sent yet."""
    assert not dg.send_due_digest(temp_cache, config, now=now, **kwargs)


def test_first_digest_at_the_next_digest_at(
    sent: Sent, windows: List[Window], temp_cache: StoreScope
) -> None:
    config = user()
    # added at 07:00: nothing until 08:00, then a normal 24-hour digest
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    assert not dg.send_due_digest(temp_cache, config, now=DAY1 - timedelta(minutes=1))
    assert sent == []
    assert dg.send_due_digest(temp_cache, config, now=DAY1)
    assert windows == [(CUTOFF0, CUTOFF1)] and len(sent) == 2


def test_first_digest_the_next_day_when_added_after_digest_at(
    sent: Sent, windows: List[Window], temp_cache: StoreScope
) -> None:
    config = user()
    # added at 09:00: nothing until 08:00 the next day
    add_digest(config, temp_cache, DAY1.replace(hour=9))
    for later in (DAY1.replace(hour=12), DAY1 + timedelta(hours=23, minutes=59)):
        assert not dg.send_due_digest(temp_cache, config, now=later)
    assert sent == []
    assert dg.send_due_digest(temp_cache, config, now=DAY1 + timedelta(days=1))
    assert windows == [(CUTOFF1, CUTOFF2)] and len(sent) == 2


def test_send_due_digest_once(
    sent: Sent, windows: List[Window], temp_cache: StoreScope
) -> None:
    config = user()
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    # due at 08:00: both channels get the 24 hours up to 08:00
    assert dg.send_due_digest(temp_cache, config, now=DAY1)
    assert sorted(channel for channel, _, _ in sent) == ["phone", "plain"]
    assert windows == [(CUTOFF0, CUTOFF1)]
    assert temp_cache.state_get(dg.digest_key("phone")) == CUTOFF1
    # a restart or a config change runs the job again: not sent again
    for later in (DAY1.replace(hour=11), DAY1 + timedelta(hours=23, minutes=59)):
        assert not dg.send_due_digest(temp_cache, config, now=later)
    assert len(sent) == 2
    # missed while aimm was down the next morning: sent once on the next start, with the
    # window of that day's digest
    next_day = DAY1 + timedelta(days=1, hours=5)
    assert dg.send_due_digest(temp_cache, config, now=next_day)
    assert not dg.send_due_digest(temp_cache, config, now=next_day)
    assert len(sent) == 4
    assert windows == [(CUTOFF0, CUTOFF1), (CUTOFF1, CUTOFF2)]


def test_send_due_digest_from_the_sections_with_digest_at(
    sent: Sent, temp_cache: StoreScope
) -> None:
    config = DemoUser(demo_chat="456", sections=digest_sections(phone="08:00"))
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    now = datetime(2026, 10, 8, 9)
    assert dg.send_due_digest(temp_cache, config, now=now)
    assert [channel for channel, _, _ in sent] == ["t"]


def fail_plain(monkeypatch: pytest.MonkeyPatch, failing: bool, sent: Sent) -> None:
    """Make the "plain" channel fail, or send again."""

    def send_message(
        self: DemoChannel, title: str, message: str, logger: Any = None
    ) -> bool:
        if failing and self.demo_token == "plain":
            raise RuntimeError("plain is down")
        sent.append((str(self.demo_token), title, message))
        return True

    monkeypatch.setattr(DemoChannel, "send_message", send_message)


def pending_channels(store: StoreScope, user_config: Any, now: datetime) -> List[str]:
    """The user's digest channels that have not received the latest scheduled digest."""
    windows = dg.pending_digest_windows(store, user_config, now)
    return [name for names in windows.values() for name in names]


def test_failed_channel_is_retried_alone(
    monkeypatch: pytest.MonkeyPatch,
    sent: Sent,
    windows: List[Window],
    temp_cache: StoreScope,
) -> None:
    config = user()
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    now = DAY1.replace(hour=9)
    # phone succeeds, plain fails: only phone has today's digest
    fail_plain(monkeypatch, True, sent)
    assert dg.send_due_digest(temp_cache, config, now=now)
    assert [channel for channel, _, _ in sent] == ["phone"]
    assert temp_cache.state_get(dg.digest_key("plain")) == CUTOFF0
    assert pending_channels(temp_cache, config, now=now) == ["plain"]
    # retried later the same day: only plain, with the same window (not up to now)
    fail_plain(monkeypatch, False, sent)
    later = now + timedelta(hours=3)
    assert dg.send_due_digest(temp_cache, config, now=later)
    assert [channel for channel, _, _ in sent] == ["phone", "plain"]
    assert windows == [(CUTOFF0, CUTOFF1), (CUTOFF0, CUTOFF1)]
    # all channels have it: nothing is sent again
    assert not dg.send_due_digest(temp_cache, config, now=later)
    assert len(sent) == 2


def test_channel_behind_gets_one_catch_up_digest(
    monkeypatch: pytest.MonkeyPatch,
    sent: Sent,
    windows: List[Window],
    temp_cache: StoreScope,
) -> None:
    config = user()
    add_digest(config, temp_cache, DAY1 - timedelta(days=1, hours=1))
    # both channels received the digest of the day before
    assert dg.send_due_digest(temp_cache, config, now=DAY1 - timedelta(days=1))
    fail_plain(monkeypatch, True, sent)
    assert dg.send_due_digest(temp_cache, config, now=DAY1)
    fail_plain(monkeypatch, False, sent)
    # retried only after the next day's digest time: phone gets the new day, plain one
    # digest covering both days
    next_day = DAY1 + timedelta(days=1, hours=1)
    assert dg.send_due_digest(temp_cache, config, now=next_day)
    assert windows[2:] == [(CUTOFF1, CUTOFF2), (CUTOFF0, CUTOFF2)]
    messages = {channel: message for channel, _, message in sent[3:]}
    assert messages["phone"].startswith("Last 24 h: ")
    since = datetime.fromtimestamp(CUTOFF0)
    assert messages["plain"].startswith(f"Since {since:%a %b} {since.day} 08:00: ")
    assert not dg.send_due_digest(temp_cache, config, now=next_day)
    assert len(sent) == 5


def test_digest_after_an_outage_covers_at_most_7_days(
    sent: Sent, windows: List[Window], temp_cache: StoreScope
) -> None:
    config = user()
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    assert dg.send_due_digest(temp_cache, config, now=DAY1)
    # aimm was down for 10 days: one digest per channel, of the last 7 days
    back = DAY1 + timedelta(days=10, hours=2)
    assert dg.send_due_digest(temp_cache, config, now=back)
    cutoff = (DAY1 + timedelta(days=10)).timestamp()
    assert windows[1:] == [(cutoff - dg.MAX_CATCH_UP, cutoff)]
    assert len(sent) == 4
    text = dg.render_full_digest(
        dg.compose_digest(_store(), cutoff - dg.MAX_CATCH_UP, cutoff)
    )
    assert text.startswith("Listings evaluated since ") and "No matches since " in text
    assert not dg.send_due_digest(temp_cache, config, now=back)
    assert len(sent) == 4


def test_failed_digest_is_retried(
    monkeypatch: pytest.MonkeyPatch, sent: Sent, temp_cache: StoreScope
) -> None:
    monkeypatch.setattr(
        dg, "send_digest", lambda *args, **kwargs: {"phone": False, "plain": False}
    )
    add_digest(user(), temp_cache, DAY1.replace(hour=7))
    now = DAY1.replace(hour=9)
    assert not dg.send_due_digest(temp_cache, user(), now=now)
    assert sorted(pending_channels(temp_cache, user(), now=now)) == [
        "phone",
        "plain",
    ]


def test_no_digest_without_option(sent: Sent, temp_cache: StoreScope) -> None:
    config = user(digest_at=None)
    assert not dg.send_due_digest(temp_cache, config, now=datetime(2026, 10, 8, 9))
    config = user(enabled=False)
    assert not dg.send_due_digest(temp_cache, config, now=datetime(2026, 10, 8, 9))
    assert sent == []


def test_digest_listing_status() -> None:
    sold = rec(NOW - 100, "gopro", "notified", listing_id="1", rating=5)
    sold.state, sold.state_changed = "sold", NOW - 50
    cheaper = rec(
        NOW - 200, "gopro", "rejected", listing_id="2", rating=2, price="$150"
    )
    cheaper.previous_price, cheaper.price_changed = "$200", NOW - 300
    # notified 3 days ago, then sold and reduced in this window: updates
    earlier = rec(
        NOW - 3 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="3", rating=4
    )
    earlier.state, earlier.state_changed = "pending", NOW - 60
    reduced = rec(
        NOW - 2 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="4", price="$90"
    )
    reduced.previous_price, reduced.price_changed = "$120", NOW - 60
    # changed before this window: not an update
    stale = rec(NOW - 3 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="5")
    stale.state, stale.state_changed = "sold", SINCE - 60

    digest = dg.build_digest(
        [sold, cheaper, earlier, reduced, stale], COUNTERS, SINCE, NOW
    )
    gopro, ipad = digest.items
    assert gopro.notified[0].state == "sold"
    assert gopro.rejected[0].price == "$150 (was $200)"
    assert [(u.title, u.state, u.price) for u in ipad.updates] == [
        ("GoPro Hero 11", "pending", "$200"),
        ("GoPro Hero 11", "", "$90 (was $120)"),
    ]
    assert len(digest.total.updates) == 2
    assert ipad.evaluated == 0  # updates are not evaluations

    text = dg.render_full_digest(digest)
    assert "Updates (2)" in text and "· Pending" in text and "· Sold" in text
    phone = dg.render_phone_digest(digest)
    assert "· Sold" in phone and "Updates (2)" in phone


@pytest.fixture
def at_now(aimm_store: MemoryStore) -> None:
    """Records dated around NOW expire by the store's clock, so it reads NOW too."""
    aimm_store.clock = lambda: NOW


@pytest.mark.usefixtures("at_now")
def test_compose_digest_reads_earlier_records_for_updates(
    temp_cache: StoreScope,
) -> None:
    record = rec(NOW - 3 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="3")
    record.state, record.state_changed = "sold", NOW - 60
    record_evaluation(temp_cache, record)
    digest = dg.compose_digest(temp_cache, SINCE, NOW)
    assert [u.state for u in digest.total.updates] == ["sold"]


@pytest.mark.usefixtures("at_now")
def test_unchanged_reduced_listing_is_not_an_update(temp_cache: StoreScope) -> None:
    record = rec(
        NOW - 3 * dg.DIGEST_PERIOD,
        "ipad",
        "notified",
        listing_id="3",
        price="$80 | $100",
    )
    record_evaluation(temp_cache, record)
    record_seen(temp_cache, "demo", "3", "ipad", "$80 | $100", now=NOW - 60)
    assert temp_cache.evaluation_get(
        "demo", "3", "ipad"
    )  # there is a record to leave out
    digest = dg.compose_digest(temp_cache, SINCE, NOW)
    assert digest.total.updates == []


def test_send_due_digest_with_summaries(sent: Sent, temp_cache: StoreScope) -> None:
    asked: List[str] = []

    def summarize(item: str, prompt: str) -> str:
        asked.append(item)
        return "Looks good."

    config = user()
    add_digest(config, temp_cache, DAY1.replace(hour=7))
    assert dg.send_due_digest(temp_cache, config, now=DAY1, summarize=summarize)
    # records() has "ipad" listings in the window ending at DAY1; one AI call for it
    assert asked == ["ipad"]


def summarized_digest() -> dg.Digest:
    digest = dg.build_digest(records(), COUNTERS, SINCE, NOW)
    gopro, ipad = digest.items
    gopro.summary = "The Hero 11 looks promising; best bet is the Hero 11."
    ipad.summary = "Nothing stands out."
    return digest


def test_phone_digest_with_summaries() -> None:
    digest = summarized_digest()
    message = dg.render_phone_digest(digest)
    lines = message.split("\n")
    assert lines[0].startswith("Last 24 h:")
    assert lines[1] == "gopro: The Hero 11 looks promising; best bet is the Hero 11."
    assert lines[2] == "https://demo.example/item/1/"
    assert "ipad: Nothing stands out." in lines
    assert "Top matches" not in message


def test_phone_digest_drops_items_that_do_not_fit() -> None:
    digest = summarized_digest()
    for item in digest.items:
        item.summary = "x" * 600
    digest.more_where = " in the email digest"
    message = dg.render_phone_digest(digest)
    assert len(message) <= dg.PHONE_MAX_LENGTH
    assert message.endswith("…and 1 more item in the email digest")


def test_phone_digest_without_summaries_is_unchanged() -> None:
    digest = dg.build_digest(records(), COUNTERS, SINCE, NOW)
    assert "Top matches" in dg.render_phone_digest(digest)


def test_full_digest_per_item_with_summary() -> None:
    digest = summarized_digest()
    text = dg.render_full_digest(digest)
    gopro_at = text.index("gopro")
    assert text.index("The Hero 11 looks promising") > gopro_at
    assert text.index("The Hero 11 looks promising") < text.index("Notified (1)")


def test_full_digest_rejected_list_is_short() -> None:
    many = [
        rec(NOW - i, "gopro", "rejected", listing_id=str(100 + i), rating=2)
        for i in range(8)
    ]
    digest = dg.build_digest(many, COUNTERS, SINCE, NOW)
    text = dg.render_full_digest(digest)
    assert "Rejected by AI (8)" in text and "…and 3 more" in text


def test_phone_summary_is_escaped() -> None:
    digest = summarized_digest()
    digest.items[0].summary = "<b>bad</b> *x* [y]"
    assert "<b>bad</b>" not in dg.render_phone_digest(digest, "html")
    assert "&lt;b&gt;bad" in dg.render_phone_digest(digest, "html")
    assert "\\*x\\* \\[y\\]" in dg.render_phone_digest(digest, "markdown")


def test_update_at_the_cutoff_is_in_this_digest_only() -> None:
    # found sold by the check right before this digest, stamped at its cutoff
    earlier = rec(NOW - 3 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="3")
    earlier.state, earlier.state_changed = "sold", NOW
    today = dg.build_digest([earlier], COUNTERS, SINCE, NOW)
    tomorrow = dg.build_digest([earlier], COUNTERS, NOW, NOW + dg.DIGEST_PERIOD)
    assert len(today.total.updates) == 1
    assert tomorrow.total.updates == []


def quiet_digest() -> dg.Digest:
    """Gopro and ipad have activity; bike and camera are quiet (listed first and between)."""
    digest = summarized_digest()
    bike = dg.ItemDigest(name="bike", searches=3, summary="Nothing new (3 searches).")
    camera = dg.ItemDigest(name="camera", searches=1, summary="Nothing new (1 search).")
    digest.items = [bike, digest.items[0], camera, digest.items[1]]
    return digest


QUIET_LINE = "Nothing new in the last 24 hours: bike (3 searches), camera (1 search)."


def test_split_quiet() -> None:
    active, quiet = dg.split_quiet(quiet_digest())
    assert [x.name for x in active] == ["gopro", "ipad"]
    assert [x.name for x in quiet] == ["bike", "camera"]


def test_full_digest_collapses_quiet_items() -> None:
    text = dg.render_full_digest(quiet_digest())
    assert text.index("gopro") < text.index("ipad") < text.index(QUIET_LINE)
    assert text.endswith(QUIET_LINE)
    assert "bike\n" not in text and "camera\n" not in text
    assert text.count("Nothing new") == 1


def test_phone_digest_ends_with_the_quiet_line() -> None:
    lines = dg.render_phone_digest(quiet_digest()).split("\n")
    assert lines[-1] == QUIET_LINE
    assert [x for x in lines if x.startswith("bike")] == []
    assert lines.index("ipad: Nothing stands out.") < len(lines) - 1


def test_phone_digest_counts_quiet_items_as_more_items() -> None:
    digest = quiet_digest()
    digest.items[1].summary = "x" * 600
    digest.items[3].summary = "y" * 300
    digest.more_where = " in the email digest"
    message = dg.render_phone_digest(digest)
    assert len(message) <= dg.PHONE_MAX_LENGTH
    assert QUIET_LINE not in message
    # ipad did not fit; the two quiet items it leaves out are counted with it
    assert message.endswith("…and 3 more items in the email digest")


def test_phone_best_bet_title_is_shortened() -> None:
    digest = summarized_digest()
    digest.items[0].notified[0].title = "T" * 200
    message = dg.render_phone_digest(digest, "html")
    assert "T" * 200 not in message and "T" * 59 + "…" in message
    assert len(message) <= dg.PHONE_MAX_LENGTH


def test_phone_quiet_line_is_escaped() -> None:
    digest = quiet_digest()
    digest.items[0].name = "<b>bike</b>"
    message = dg.render_phone_digest(digest, "html")
    assert "<b>bike</b>" not in message and "&lt;b&gt;bike" in message


def test_phone_digest_shows_listings_of_an_item_without_a_summary() -> None:
    # the AI failed for "ipad", while the quiet "gopro" got its fixed summary
    notified = rec(
        NOW - 100, "ipad", "notified", listing_id="1", rating=5, title="iPad Air"
    )
    earlier = rec(
        NOW - 3 * dg.DIGEST_PERIOD, "ipad", "notified", listing_id="2", title="Bike"
    )
    earlier.state, earlier.state_changed = "sold", NOW - 60
    digest = dg.build_digest([notified, earlier], COUNTERS, SINCE, NOW)
    gopro, ipad = digest.items
    gopro.summary = "Nothing new in the last 24 hours (10 searches)."
    assert ipad.summary == ""

    message = dg.render_phone_digest(digest)
    assert "iPad Air" in message  # its match
    assert "Bike" in message and "Sold" in message  # and its update are still there
    assert len(message) <= dg.PHONE_MAX_LENGTH


def test_phone_digest_points_to_the_full_one_only_when_it_was_sent(
    sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = dg.compose_digest(_store(), SINCE, NOW)
    config = user(full=True)
    # this window is due on the push channels only (the full channel already has it)
    dg.send_digest(config, digest, channels=["phone"])
    assert digest.more_where == ""
    # the full digest was sent too: the phone digest can point to it
    dg.send_digest(config, digest)
    assert digest.more_where == " in the full digest"
    # the full digest failed: it cannot
    monkeypatch.setattr(FullChannel, "send_digest", lambda *a, **k: False)
    dg.send_digest(config, digest)
    assert digest.more_where == ""


def test_listings_of_a_marketplace_displayed_separately_have_sections_of_their_own() -> (
    None
):
    other = rec(
        NOW - 50, "gopro", NOTIFIED, listing_id="9", rating=5, title="GoPro elsewhere"
    )
    other.marketplace = "other"
    mixed = [rec(NOW - 100, "gopro", NOTIFIED, listing_id="1", rating=4), other]
    digest = dg.build_digest(mixed, {}, SINCE, NOW, separate=["other"])
    assert [(x.name, x.separate) for x in digest.items] == [
        ("gopro", False),
        ("gopro on other", True),
    ]
    assert [x.title for x in digest.items[1].notified] == ["GoPro elsewhere"]
    # counted in the total, but listed apart in the phone digest
    assert len(digest.total.notified) == 2
    phone = dg.render_phone_digest(digest)
    assert "Top matches (1)\n- [4] GoPro Hero 11" in phone
    assert "gopro on other (1)\n- [5] GoPro elsewhere" in phone
    # without the option, one section
    assert [x.name for x in dg.build_digest(mixed, {}, SINCE, NOW).items] == ["gopro"]
