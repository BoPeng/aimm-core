"""The package installs and knows its version."""

import ai_marketplace_monitor


def test_the_package_has_a_version() -> None:
    assert ai_marketplace_monitor.__version__ != "0.0.0+unknown"
