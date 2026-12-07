"""Importing aimm must not load heavy packages, nor the plugins.

aimm has no browser: Playwright belongs to aimm-browser, and no module of aimm imports it,
even for type checking. Plugins are loaded when the registry is first read, so that a plugin
can import anything from aimm.
"""

import subprocess
import sys
from pathlib import Path

import pytest

import aimm_core

HEAVY = ("playwright",)


@pytest.mark.parametrize(
    "module",
    [
        "aimm_core.utils",
        "aimm_core.plugins",
        "aimm_core.evaluations",
        "aimm_core.marketplaces",
        "aimm_core.marketplaces.base",
        "aimm_core.config",
        "aimm_core.ai",
        "aimm_core.channels",
        "aimm_core.digest",
        "aimm_core.digest_summary",
    ],
)
def test_import_does_not_load_heavy_packages(module: str) -> None:
    code = (
        f"import sys, {module}\n"
        f"print(','.join(sorted({{m.split('.')[0] for m in sys.modules}} & set({HEAVY!r}))))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == "", f"{module} loads {loaded} at import time"


def test_no_module_mentions_playwright() -> None:
    package = Path(aimm_core.__file__).parent
    for path in package.rglob("*.py"):
        assert "playwright" not in path.read_text(encoding="utf-8").lower(), path


def test_import_does_not_load_the_plugins() -> None:
    code = (
        "from aimm_core.marketplaces import supported_marketplaces\n"
        "from aimm_core.ai import supported_ai_backends\n"
        "from aimm_core.channels import supported_channels\n"
        "import aimm_core.digest\n"
        "print([r._loaded for r in (supported_marketplaces, supported_ai_backends, "
        "supported_channels)])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[False, False, False]"
