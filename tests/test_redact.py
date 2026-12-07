"""The value of an environment variable never shows in an error message or the log."""

from __future__ import annotations

import logging
from typing import Any, Dict

import pytest

from ai_marketplace_monitor.config import Config
from ai_marketplace_monitor.redact import HIDDEN

from .conftest import demo_listing
from .engine_util import base_config, run, stock, tenant_config
from .test_engine import two_tenants

SECRET = "CANARY-secret-value-0001"
CITY = "Canaryville-0002"


@pytest.fixture(autouse=True)
def variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOST_VALUE", SECRET)
    monkeypatch.setenv("HOST_CITY", CITY)


def config_of(**item: Any) -> Dict[str, Any]:
    return {**base_config(), **tenant_config(**item)}


@pytest.mark.parametrize("variable", ["HOST_VALUE", "HOST_CITY"])
def test_an_error_that_quotes_a_referenced_variable_hides_it(variable: str) -> None:
    with pytest.raises(ValueError) as caught:
        Config.from_dict(config_of(ai="${%s}" % variable))
    message = str(caught.value)
    assert SECRET not in message and CITY not in message
    assert HIDDEN in message and "does not exist" in message


def test_the_value_read_is_unchanged() -> None:
    config = Config.from_dict(config_of(description="${HOST_VALUE}"))
    assert config.item["bike"].description == SECRET


def test_the_log_hides_a_referenced_variable(caplog: pytest.LogCaptureFixture) -> None:
    Config.from_dict(config_of(description="${HOST_VALUE}"))
    log = logging.getLogger("aimm.test")
    log.warning(f"searching for {SECRET}")
    log.warning("searching for %s", SECRET)
    log.warning("%(what)s", {"what": [SECRET]})
    assert SECRET not in caplog.text
    assert caplog.text.count(HIDDEN) == 3


def test_a_secret_a_plugin_reads_itself_is_hidden_by_its_name(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("SHOP_CERT_ID", SECRET)  # never written as ${SHOP_CERT_ID}
    logging.getLogger("aimm.test").error(f"refused {SECRET}")
    assert SECRET not in caplog.text


def test_the_log_hides_it_in_a_traceback(caplog: pytest.LogCaptureFixture) -> None:
    Config.from_dict(config_of(description="${HOST_VALUE}"))
    try:
        raise RuntimeError(f"401 for {SECRET}")
    except RuntimeError:
        logging.getLogger("aimm.test").exception("the request failed")
    assert SECRET not in caplog.text
    assert "RuntimeError: 401 for" in caplog.text


def test_other_messages_are_left_as_they_are(caplog: pytest.LogCaptureFixture) -> None:
    logging.getLogger("aimm.test").warning("found %d listings", 3)
    (record,) = caplog.records
    assert record.msg == "found %d listings" and record.args == (3,)


async def test_a_job_s_stored_error_hides_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFY_TOKEN", SECRET)
    engine = two_tenants(max_attempts=2)
    engine.open()
    stock(engine, {"bike": [demo_listing("1")]})

    def broken(*args: Any, **kwargs: Any) -> bool:
        raise RuntimeError(f"channel refused {SECRET}")

    from ai_marketplace_monitor import user

    monkeypatch.setattr(user.User, "notify", broken)
    await run(engine)
    failed = engine.store.queue_entries("notify", state="failed")
    assert failed and all(SECRET not in e.error and HIDDEN in e.error for e in failed)
    await engine.stop()
