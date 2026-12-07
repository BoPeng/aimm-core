"""Users of an account: any number of [user.NAME], or one added for the account."""

from __future__ import annotations

import sys
from typing import Any, Dict, List

import pytest

from aimm_core.config import Config
from aimm_core.engine import Engine, EngineOptions, MemorySource
from aimm_core.evaluations import iter_evaluations
from aimm_core.testing import DemoChannel, DemoMarketplace, MemoryStore, demo_listing
from aimm_core.utils import CacheType, CounterItem

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

BASE = """\
[marketplace.demo]
search_city = "houston"

[ai.demo]

[notification.phone]
type = "demo"
demo_token = "t"
"""
BIKE = '\n[item.bike]\nsearch_phrases = "bike"\n'


def load(text: str, account: str = "tom") -> Config:
    return Config.from_dict(tomllib.loads(BASE + BIKE + text), account=account)


def test_without_a_user_section_the_account_gets_one() -> None:
    # (the demo channel needs a recipient, so its section names one here)
    data = tomllib.loads(BASE + 'demo_chat = "x"\n' + BIKE)
    config = Config.from_dict(data, account="tom")
    assert list(config.users) == ["tom"]
    assert [c.name for c in config.users["tom"].channels()] == ["phone"]


def test_a_plain_user_section_is_the_accounts_user() -> None:
    config = load('[user]\ndemo_chat = "9"\n')
    assert list(config.users) == ["tom"] and config.users["tom"].demo_chat == "9"


def test_named_users_replace_the_added_one() -> None:
    config = load('[user.jen]\ndemo_chat = "1"\n[user.bob]\ndemo_chat = "2"\n')
    assert sorted(config.users) == ["bob", "jen"]


def test_the_accounts_user_is_added_when_an_item_names_it() -> None:
    text = '[user.jen]\ndemo_chat = "1"\n[item.tv]\nsearch_phrases="tv"\nnotify = ["tom"]\n'
    assert sorted(load(text).users) == ["jen", "tom"]


def test_notify_names_a_user_there_is() -> None:
    with pytest.raises(ValueError, match="notify names bob"):
        load('[item.tv]\nsearch_phrases="tv"\nnotify = "bob"\n')


USERS = """
[user.jen]
demo_chat = "jen"

[user.bob]
demo_chat = "bob"
"""


async def run(source: MemorySource, store: Any) -> None:
    engine = Engine(
        source,
        EngineOptions(poll_interval=0, notify_settle=0.005, retry_delay=0.005, idle_wait=0.02),
        store=store,
    )
    engine.open()
    assert engine.errors == {}
    for marketplace in engine.instances(DemoMarketplace):
        for number, word in (("1", "bike"), ("2", "tv")):
            marketplace.results[word] = [demo_listing(number, f"{word} for sale")]
            marketplace.details[number] = demo_listing(
                number, f"{word} for sale", description="good"
            )
    await engine.start()
    # a later run of the same store searches too, though its timer is not due
    engine.search_now("default")
    await engine.drain()
    await engine.stop()


def sent() -> List[tuple]:
    return sorted((who, "bike" if "bike" in title else "tv") for who, title in DemoChannel.sent_to)


async def test_each_user_is_told_what_is_theirs_once() -> None:
    data: Dict[str, Any] = tomllib.loads(
        BASE + USERS + BIKE + 'notify = ["jen"]\n[item.tv]\nsearch_phrases = "tv"\n'
    )
    store = MemoryStore()
    await run(MemorySource(data), store)
    # the bike is jen's; the tv has no notify, so it is everyone's
    assert sent() == [("bob", "tv"), ("jen", "bike"), ("jen", "tv")]
    DemoChannel.sent_to.clear()
    await run(MemorySource(data), store)
    assert sent() == []


ONE_ITEM = BASE + USERS + BIKE


def bike_records(store: Any) -> List[str]:
    return [r.stage for r in iter_evaluations(store.scope("default"), item="bike")]


def fail_for(monkeypatch: pytest.MonkeyPatch, who: str) -> None:
    send = DemoChannel.send_message

    def send_message(self: DemoChannel, title: str, message: str, logger: Any = None) -> bool:
        return False if self.demo_chat == who else send(self, title, message, logger)

    monkeypatch.setattr(DemoChannel, "send_message", send_message)


async def test_a_user_whose_delivery_failed_is_told_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source, store = MemorySource(tomllib.loads(ONE_ITEM)), MemoryStore()
    with monkeypatch.context() as broken:
        fail_for(broken, "bob")
        await run(source, store)
    assert sent() == [("jen", "bike")]
    DemoChannel.sent_to.clear()
    await run(source, store)
    assert sent() == [("bob", "bike")]
    DemoChannel.sent_to.clear()
    await run(source, store)
    assert sent() == []


async def test_a_new_user_is_told_of_what_others_were() -> None:
    store = MemoryStore()
    await run(MemorySource(tomllib.loads(BASE + '[user.jen]\ndemo_chat = "jen"\n' + BIKE)), store)
    DemoChannel.sent_to.clear()
    await run(MemorySource(tomllib.loads(ONE_ITEM)), store)
    assert sent() == [("bob", "bike")]


async def test_a_retry_keeps_the_threshold_the_listing_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the demo AI rates 4: enough on the first search only
    source, store = MemorySource(tomllib.loads(ONE_ITEM + "rating = [4, 5]\n")), MemoryStore()
    with monkeypatch.context() as broken:
        fail_for(broken, "bob")
        await run(source, store)
    DemoChannel.sent_to.clear()
    await run(source, store)
    assert sent() == [("bob", "bike")]
    assert bike_records(store) == ["notified"]


async def test_a_notification_stays_on_record_when_the_item_now_excludes_it() -> None:
    store = MemoryStore()
    await run(MemorySource(tomllib.loads(BASE + '[user.jen]\ndemo_chat = "jen"\n' + BIKE)), store)
    DemoChannel.sent_to.clear()
    await run(MemorySource(tomllib.loads(ONE_ITEM + 'antikeywords = "sale"\n')), store)
    assert sent() == []
    assert bike_records(store) == ["notified"]


@pytest.mark.parametrize("bob", ['demo_chat = "bob"\nenabled = false\n', ""])
async def test_a_user_who_cannot_be_told_does_not_bring_listings_back(bob: str) -> None:
    text = BASE + '[user.jen]\ndemo_chat = "jen"\n[user.bob]\n' + bob + BIKE
    source, store = MemorySource(tomllib.loads(text)), MemoryStore()
    await run(source, store)
    key = (CacheType.COUNTERS.value, CounterItem.NEW_VALIDATED_LISTING.value, "bike")
    await run(source, store)
    await run(source, store)
    assert store.scope("default").get(key) == 1
