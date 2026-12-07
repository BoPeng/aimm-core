"""Email through aimm's engine: two tenants rated by the demo AI, notified by a fake SMTP server.

The base config has the SMTP server and its password in ``[email.mail]``; each
tenant's file has its items and its ``[user]`` with its own address.
"""

from __future__ import annotations

from typing import Any, Dict

import pytest

from aimm_core.engine import Engine, EngineOptions, MemorySource
from aimm_core.evaluations import NOTIFIED, REJECTED, iter_evaluations
from aimm_core.seller import Seller
from aimm_core.testing import (
    DemoAI,
    DemoMarketplace,
    MemoryStore,
    demo_listing,
    install_demo_providers,
)
from tests.mail.conftest import PASSWORD, FakeSMTPServer, parts

FAST: Dict[str, Any] = {
    "poll_interval": 0,
    "notify_settle": 0.005,
    "retry_delay": 0.005,
    "idle_wait": 0.02,
}


@pytest.fixture(autouse=True)
def demo(monkeypatch: pytest.MonkeyPatch) -> None:
    install_demo_providers(monkeypatch)


def base() -> Dict[str, Any]:
    return {
        "monitor": {"tenant_sections": ["item", "user"]},
        "marketplace": {"demo": {"search_city": "houston"}},
        "ai": {"demo": {}},
        "email": {
            "mail": {
                "type": "smtp",
                "smtp_server": "smtp.example.com",
                "smtp_username": "aimm@example.com",
                "smtp_password": PASSWORD,
                "retry_delay": 0,
            }
        },
    }


def tenant(address: str, **sections: Any) -> Dict[str, Any]:
    return {
        "item": {"bike": {"search_phrases": "bike"}},
        "user": {"email": address},
        **sections,
    }


def stock(engine: Engine) -> None:
    for marketplace in engine.instances(DemoMarketplace):
        found = [demo_listing("1", "Trek road bike"), demo_listing("2", "Rusty bike")]
        marketplace.results = {"bike": found}
        for listing in found:
            marketplace.details[listing.id] = demo_listing(
                listing.id,
                listing.title,
                description="Good.",
                seller_id=f"s{listing.id}",
            )
            marketplace.sellers[f"s{listing.id}"] = Seller(
                id=f"s{listing.id}", name="Pat"
            )


async def test_each_tenant_is_emailed_its_matches(smtp: FakeSMTPServer) -> None:
    source = MemorySource(base())
    source.set("alice", tenant("alice@example.com"))
    source.set("bob", tenant("bob@example.com"))
    engine = Engine(source, EngineOptions(**FAST), store=MemoryStore())
    engine.open()
    assert engine.errors == {}
    stock(engine)
    for ai in engine.instances(DemoAI):
        # the Trek is a match, the rusty one is not (each tenant asks once per listing)
        ai.complete = lambda system, prompt, image=None, timeout=None: (  # type: ignore[method-assign]
            "Rating 5: Great deal." if "Trek" in prompt else "Rating 1: No."
        )
    await engine.start()
    await engine.drain()

    for user in ("alice", "bob"):
        records = {r.id: r.stage for r in iter_evaluations(engine.tenants[user].store)}
        assert records == {"1": NOTIFIED, "2": REJECTED}
    assert sorted(m["to"][0] for m in smtp.messages) == [
        "alice@example.com",
        "bob@example.com",
    ]
    for message in smtp.messages:
        msg = message["msg"]
        assert msg["Subject"] == "Found 1 new bike listing from demo"
        assert message["from"] == "aimm@example.com"
        found = parts(msg)
        assert "Trek road bike" in found["html"] and "Rusty" not in found["html"]
        assert "Great deal" in found["text"] and "Seller: Pat" in found["text"]
    assert {c["login"] for c in smtp.connections} == {("aimm@example.com", PASSWORD)}
    await engine.stop()


async def test_a_tenant_file_cannot_set_the_password(smtp: FakeSMTPServer) -> None:
    source = MemorySource({**base(), "monitor": {}})
    source.set("eve", tenant("eve@example.com", email={"mail": {"smtp_password": "x"}}))
    engine = Engine(source, EngineOptions(**FAST), store=MemoryStore())
    engine.open()
    assert "eve" not in engine.tenants
    assert "secret" in engine.errors["eve"][1]
    engine.close()
