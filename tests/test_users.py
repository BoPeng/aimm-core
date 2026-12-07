"""Users of an account: any number of [user.NAME], or one added for the account."""

from __future__ import annotations

import sys
from typing import Any, Dict, List

import pytest

from aimm_core.config import Config
from aimm_core.engine import Engine, EngineOptions, MemorySource
from aimm_core.testing import DemoChannel, DemoMarketplace, MemoryStore, demo_listing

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
