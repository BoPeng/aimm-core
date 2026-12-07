"""The package installs and knows its version."""

import aimm_core


def test_the_package_has_a_version() -> None:
    assert aimm_core.__version__ != "0.0.0+unknown"
