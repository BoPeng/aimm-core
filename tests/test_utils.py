import time
from typing import Any, Iterator, List

import pytest

from aimm_core import utils
from aimm_core.utils import convert_to_seconds, is_substring


@pytest.mark.parametrize(
    "var1,var2,res",
    [
        ["b1", "AB1", True],
        (["go pro", "gopro"], "gopro hero", True),
        ('"go pro" OR gopro', "gopro hero", True),
        ('"go pro" AND gopro', "gopro hero", False),
        (["go pro", "gopro"], "something", False),
        (["go pro", "gopro"], "go pro", True),
        (["go pro", "gopro"], "gopro", True),
        (["go pro", "gopro"], "gopro hero", True),
        # literal AND works
        ("AND", " AND Camera", True),
        ('AND OR "gopro', " AND Camera", True),
        ('"gopro" OR "AND"', " AND Camera", True),
        (['"go pro" AND 11', "gopro AND 12"], "gopro hero 12", True),
        ("DJI AND Drone AND NOT Camera", "dji drone", True),
        ("DJI AND Drone AND NOT Camera", "dji drone camera", False),
        ("DJI AND Drone AND NOT Camera", "dji  camera", False),
        ("DJI AND Drone AND NOT Camera", "drone", False),
        ("DJI AND Drone AND NOT Camera", "drone from somewhere else", False),
        ("DJI AND (Drone OR Camera)", "dji drone", True),
        ("DJI AND (Drone OR Camera)", "dji camera", True),
        ("DJI AND (Drone OR Camera)", "dji drone camera", True),
        ("DJI AND (Drone OR Camera)", "drone camera from somewhere else", False),
        ("DJI AND (Drone)", "drone camera from somewhere else", False),
        ("DJI AND (Drone)", "drone DJI from somewhere else", True),
        ("DJI AND (NOT Drone)", "drone DJI from somewhere else", False),
        ("DJI AND (Drone AND from)", "drone DJI from somewhere else", True),
        ("DJI AND (Drone AND something)", "drone DJI from somewhere else", False),
        ("DJI AND (Drone OR (camera AND bad))", "drone DJI from somewhere else", True),
        (
            "DJI AND (Drone OR (camera AND bad))",
            " DJI camera from somewhere else",
            False,
        ),
        (
            "DJI AND (Drone OR (camera AND bad))",
            " bad DJI camera from somewhere else",
            True,
        ),
    ],
)
def test_is_substring(var1: List[str] | str, var2: str, res: bool) -> None:
    assert is_substring(var1, var2) == res


def test_convert_to_seconds_is_not_affected_by_a_clock_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second ticking between parsing and subtracting must not turn 1d into 86399."""
    real_localtime = time.localtime
    ticks: Iterator[int] = iter(range(1_700_000_000, 1_700_000_100))

    def ticking_localtime(*args: Any) -> time.struct_time:
        # every argument-less call sees the clock one second later
        return real_localtime(*args) if args else real_localtime(next(ticks))

    monkeypatch.setattr(utils.time, "localtime", ticking_localtime)
    assert convert_to_seconds("1d") == 86400
    assert convert_to_seconds("1h 30m") == 5400


def test_aimm_home_overrides_the_data_directory(tmp_path: Any) -> None:
    """AIMM_HOME moves the config, database and log."""
    import os
    import subprocess
    import sys

    data = tmp_path / "data"
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from aimm_core.utils import amm_home; print(amm_home)",
        ],
        env={**os.environ, "AIMM_HOME": str(data)},
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == str(data)
    # importing aimm makes no directory; the command line makes it when it needs it
    assert not data.exists()
    assert utils.ensure_home(data) == data and data.is_dir()
    assert data.stat().st_mode & 0o777 == 0o700


# ------------------------------------------------------------------ config sections


def test_a_value_can_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AIMM_TEST_PROXY", "http://proxy.example:8080")
    config = utils.MonitorConfig(name="monitor", proxy_server="${AIMM_TEST_PROXY}")  # type: ignore[arg-type]
    assert config.proxy_server == ["http://proxy.example:8080"]


def test_an_unset_environment_variable_leaves_the_value_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AIMM_TEST_UNSET", raising=False)
    with pytest.warns(UserWarning, match="AIMM_TEST_UNSET is not set"):
        config = utils.MonitorConfig(
            name="monitor", proxy_username="${AIMM_TEST_UNSET}"
        )
    assert config.proxy_username is None


def test_request_is_neither_expanded_nor_hashed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AIMM_TEST_VAR", "expanded")
    config = utils.BaseConfig(name="x", request="${AIMM_TEST_VAR}")
    assert config.request == "${AIMM_TEST_VAR}"
    # editing the request keeps cached AI results
    assert config.hash == utils.BaseConfig(name="x", request="something else").hash
    assert config.hash != utils.BaseConfig(name="y").hash
    with pytest.raises(ValueError, match="enabled must be a boolean"):
        utils.BaseConfig(name="x", enabled="yes")  # type: ignore[arg-type]


def test_proxy_options() -> None:
    assert utils.MonitorConfig(name="monitor").get_proxy_options() is None
    config = utils.MonitorConfig(
        name="monitor",
        proxy_server=["http://a.example"],
        proxy_username="u",
        proxy_password="p",
        proxy_bypass="localhost",
    )
    assert config.get_proxy_options() == {
        "server": "http://a.example",
        "username": "u",
        "password": "p",
        "bypass": "localhost",
    }
    with pytest.raises(ValueError, match="must start with http"):
        utils.MonitorConfig(name="monitor", proxy_server=["socks5://a.example"])


@pytest.mark.parametrize(
    ("key", "sensitive"),
    [
        ("password", True),
        ("smtp_password", True),
        ("demo_token", True),
        ("API_KEY", True),
        ("username", True),
        ("email", False),
        ("search_city", False),
    ],
)
def test_sensitive_keys(key: str, sensitive: bool) -> None:
    assert utils.is_sensitive_key(key) is sensitive


def test_merge_dicts() -> None:
    merged = utils.merge_dicts(
        [{"a": {"x": 1}, "l": [1]}, {"a": {"y": 2}, "l": [2], "b": 3}, {"b": 4}]
    )
    assert merged == {"a": {"x": 1, "y": 2}, "l": [1, 2], "b": 4}


# ------------------------------------------------------------------ counters


def test_counters_add_up_by_item_and_by_minute(tenant_store: Any) -> None:
    aimm_cache = tenant_store
    counter = utils.Counter(tenant_store)
    start = time.time()
    counter.increment(utils.CounterItem.SEARCH_PERFORMED, "bike")
    counter.increment(utils.CounterItem.SEARCH_PERFORMED, "bike", by=2)
    counter.increment(utils.CounterItem.LISTING_EXAMINED, "bike")
    assert (
        aimm_cache.get((utils.CacheType.COUNTERS.value, "Search performed", "bike"))
        == 3
    )
    # only the counters of the daily digest are kept per minute
    assert counter.since(start - 60) == {"bike": {"Search performed": 3}}
    assert counter.since(start + 120) == {}
    assert (
        aimm_cache.get(
            (utils.CacheType.COUNTERS.value, "Total listing examined", "bike")
        )
        == 1
    )


# ------------------------------------------------------------------ images


def test_application_secrets_are_sensitive() -> None:
    assert utils.is_sensitive_key("cert_id") and utils.is_sensitive_key("client_secret")
