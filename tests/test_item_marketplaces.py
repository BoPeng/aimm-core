"""The marketplaces an item is searched in: its `marketplace`, else every one."""

from __future__ import annotations

import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, List, Type

import pytest

from aimm_core.config import Config
from aimm_core.marketplaces import supported_marketplaces
from aimm_core.marketplaces.base import ItemConfig, MarketplaceConfig
from tests.conftest import DemoMarketplace

TWO_MARKETS = """
[marketplace.houston]
search_city = "houston"

[marketplace.dallas]
search_city = "dallas"

[user]
demo_chat = "1"
"""


def _config(tmp_path: Path, items: str) -> Config:
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(TWO_MARKETS + items), encoding="utf-8")
    return Config([path])


def test_an_item_without_marketplace_is_searched_in_every_marketplace(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, '[item.bike]\nsearch_phrases = "bike"\n')
    targets = config.item_targets["bike"]
    assert list(targets) == ["houston", "dallas"]
    # a config for each, with its own marketplace
    assert [t.marketplace for t in targets.values()] == ["houston", "dallas"]
    assert targets["houston"] is not targets["dallas"]
    assert config.item["bike"] is targets["houston"]


@pytest.mark.parametrize(
    ("marketplace", "expected"),
    [
        ('"dallas"', ["dallas"]),
        ('["dallas", "houston"]', ["dallas", "houston"]),
        ('["dallas", "dallas"]', ["dallas"]),
    ],
)
def test_an_item_names_its_marketplaces(
    tmp_path: Path, marketplace: str, expected: List[str]
) -> None:
    config = _config(
        tmp_path, f'[item.bike]\nsearch_phrases = "bike"\nmarketplace = {marketplace}\n'
    )
    assert list(config.item_targets["bike"]) == expected


@pytest.mark.parametrize(
    ("marketplace", "error"),
    [
        ('"austin"', "does not exist: .*austin"),
        ("[]", "a marketplace name or a list"),
        ("3", "a marketplace name or a list"),
    ],
)
def test_an_item_names_existing_marketplaces(
    tmp_path: Path, marketplace: str, error: str
) -> None:
    with pytest.raises(ValueError, match=error):
        _config(
            tmp_path,
            f'[item.bike]\nsearch_phrases = "bike"\nmarketplace = {marketplace}\n',
        )


def test_an_item_of_several_marketplaces_cannot_set_its_own_location(
    tmp_path: Path,
) -> None:
    with pytest.raises(
        ValueError, match="sets search_city but is searched in marketplaces"
    ):
        _config(
            tmp_path, '[item.bike]\nsearch_phrases = "bike"\nsearch_city = "austin"\n'
        )
    # with one marketplace it can
    config = _config(
        tmp_path,
        '[item.bike]\nsearch_phrases = "bike"\nsearch_city = "austin"\nmarketplace = "dallas"\n',
    )
    assert config.item_targets["bike"]["dallas"].search_city == ["austin"]


# ------------------------------------------------------------------ options per marketplace type


class PlainMarketplace(DemoMarketplace):
    """A marketplace type with only the shared options (no category)."""

    market_type = "plain"
    config_class = MarketplaceConfig  # type: ignore[assignment]
    item_config_class = ItemConfig  # type: ignore[assignment]

    @classmethod
    def get_config(cls: Type["PlainMarketplace"], **kwargs: Any) -> Any:
        return MarketplaceConfig(**kwargs)

    @classmethod
    def get_item_config(cls: Type["PlainMarketplace"], **kwargs: Any) -> Any:
        return ItemConfig(**kwargs)


MIXED = """
[marketplace.demo]
search_city = "houston"

[marketplace.plain]
market_type = "plain"
search_city = "houston"

[user]
demo_chat = "1"
"""


def _mixed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str) -> Config:
    monkeypatch.setitem(supported_marketplaces, "plain", PlainMarketplace)  # type: ignore[arg-type]
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(MIXED + extra), encoding="utf-8")
    return Config([path])


def test_an_option_a_marketplace_does_not_have_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(
        ValueError, match="sets colour, which demo marketplaces do not have"
    ):
        _config(
            tmp_path,
            '[marketplace.austin]\nsearch_city = "austin"\ncolour = "red"\n'
            '[item.bike]\nsearch_phrases = "bike"\nmarketplace = "dallas"\n',
        )
    with pytest.raises(ValueError, match=r"Item .*bike.* sets colour, which demo"):
        _config(tmp_path, '[item.bike]\nsearch_phrases = "bike"\ncolour = "red"\n')


def test_an_option_only_some_marketplaces_have_is_used_where_it_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.warns(UserWarning, match="category not used in marketplace plain"):
        config = _mixed(
            tmp_path,
            monkeypatch,
            '[item.bike]\nsearch_phrases = "bike"\ncategory = "bikes"\n',
        )
    targets = config.item_targets["bike"]
    assert targets["demo"].category == "bikes"  # type: ignore[attr-defined]
    assert not hasattr(targets["plain"], "category")
    # a marketplace type without the option does not have it in its section either
    assert not hasattr(config.marketplace["plain"], "category")


def test_an_option_no_marketplace_of_the_item_has_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(
        ValueError, match="sets colour, which demo and plain marketplaces"
    ):
        _mixed(
            tmp_path,
            monkeypatch,
            '[item.bike]\nsearch_phrases = "bike"\ncolour = "red"\n',
        )


# ------------------------------------------------------------------ regions


@dataclass
class RegionalMarketplaceConfig(MarketplaceConfig):
    location_type: ClassVar[str] = "regional"


@dataclass
class RegionalItemConfig(ItemConfig):
    location_type: ClassVar[str] = "regional"


class RegionalMarketplace(DemoMarketplace):
    """A marketplace type that can search the places of [region.*] sections."""

    market_type = "regional"
    supports_regions = True
    config_class = RegionalMarketplaceConfig  # type: ignore[assignment]
    item_config_class = RegionalItemConfig  # type: ignore[assignment]

    @classmethod
    def get_config(cls: Type["RegionalMarketplace"], **kwargs: Any) -> Any:
        return RegionalMarketplaceConfig(**kwargs)

    @classmethod
    def get_item_config(cls: Type["RegionalMarketplace"], **kwargs: Any) -> Any:
        return RegionalItemConfig(**kwargs)


REGIONS = """
[region.texas]
search_city = ["houston", "dallas"]

[marketplace.regional]
market_type = "regional"
search_region = "texas"

[user]
demo_chat = "1"
"""


def _regional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str) -> Config:
    monkeypatch.setitem(
        supported_marketplaces, "regional", RegionalMarketplace  # type: ignore[arg-type]
    )
    path = tmp_path / "config.toml"
    path.write_text(textwrap.dedent(REGIONS + extra), encoding="utf-8")
    return Config([path])


def test_regions_are_for_marketplaces_that_support_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _regional(tmp_path, monkeypatch, '[item.bike]\nsearch_phrases = "bike"\n')
    assert config.marketplace["regional"].search_city == ["houston", "dallas"]
    # a marketplace that cannot use regions
    with pytest.raises(
        ValueError, match=r"demo marketplaces cannot use \[region\.\*\] sections"
    ):
        _regional(
            tmp_path,
            monkeypatch,
            '[marketplace.demo]\nsearch_region = "texas"\n'
            '[item.bike]\nsearch_phrases = "bike"\nmarketplace = "regional"\n',
        )
    # an item searched in one
    with pytest.raises(
        ValueError, match=r"marketplace demo cannot use \[region\.\*\] sections"
    ):
        _regional(
            tmp_path,
            monkeypatch,
            '[marketplace.demo]\nsearch_city = "houston"\n'
            '[item.bike]\nsearch_phrases = "bike"\nsearch_region = "texas"\n'
            'marketplace = ["regional", "demo"]\n',
        )
