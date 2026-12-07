"""Importing aimm must not load heavy packages, nor the plugins.

aimm has no browser: Playwright belongs to aimm-browser, and no module of aimm imports it,
even for type checking. Plugins are loaded when the registry is first read, so that a plugin
can import anything from aimm.
"""

import subprocess
import sys
from pathlib import Path

import pytest

import ai_marketplace_monitor

HEAVY = ("playwright",)


@pytest.mark.parametrize(
    "module",
    [
        "ai_marketplace_monitor.utils",
        "ai_marketplace_monitor.plugins",
        "ai_marketplace_monitor.evaluations",
        "ai_marketplace_monitor.marketplaces",
        "ai_marketplace_monitor.marketplaces.base",
        "ai_marketplace_monitor.config",
        "ai_marketplace_monitor.ai",
        "ai_marketplace_monitor.channels",
        "ai_marketplace_monitor.digest",
        "ai_marketplace_monitor.digest_summary",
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
    package = Path(ai_marketplace_monitor.__file__).parent
    for path in package.rglob("*.py"):
        assert "playwright" not in path.read_text(encoding="utf-8").lower(), path


def test_import_does_not_load_the_plugins() -> None:
    code = (
        "from ai_marketplace_monitor.marketplaces import supported_marketplaces\n"
        "from ai_marketplace_monitor.ai import supported_ai_backends\n"
        "from ai_marketplace_monitor.channels import supported_channels\n"
        "import ai_marketplace_monitor.digest\n"
        "print([r._loaded for r in (supported_marketplaces, supported_ai_backends, "
        "supported_channels)])"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "[False, False, False]"
