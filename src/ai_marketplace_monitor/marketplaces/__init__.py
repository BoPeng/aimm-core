"""The marketplaces aimm searches: the shared base class, and the plugins that implement it.

A marketplace is a plugin: a package that registers a ``Marketplace`` subclass under the
entry point group ``ai_marketplace_monitor.marketplaces``, with its ``market_type`` as the
name, e.g. in the plugin's ``pyproject.toml``::

    [project.entry-points."ai_marketplace_monitor.marketplaces"]
    mymarket = "aimm_mymarket:MyMarketplace"

``supported_marketplaces`` maps each installed ``market_type`` to its class. Plugins are
loaded the first time it is read, never while aimm itself is being imported, so a plugin can
import anything from aimm. A ``[marketplace.<name>]`` section's type is resolved by
``marketplace_type``.
"""

from typing import Any, List, Mapping, Type

from ..plugins import Registry
from ..utils import hilight
from .base import Marketplace

__all__ = [
    "ENTRY_POINT_GROUP",
    "item_marketplaces",
    "marketplace_class",
    "marketplace_type",
    "supported_marketplaces",
]

ENTRY_POINT_GROUP = "ai_marketplace_monitor.marketplaces"

supported_marketplaces: Registry[Marketplace] = Registry(
    ENTRY_POINT_GROUP,
    Marketplace,
    section="marketplace",
    type_key="market_type",
    label="Marketplace",
    noun="marketplace",
    nouns="marketplaces",
)


def marketplace_type(name: str, section: Mapping[str, Any]) -> str:
    """The type of a ``[marketplace.<name>]`` section, as given in the config file.

    Its ``market_type`` if it sets one; otherwise its name, if that names an installed
    marketplace (``[marketplace.ebay]``); otherwise the default type (``Registry.default``).
    Section names are free: ``[marketplace.home]`` is a marketplace of the default type
    unless it says otherwise. A ``market_type`` that is not installed is returned as it is:
    the config reports it.
    """
    market_type = supported_marketplaces.resolve(name, section, check=False)
    assert market_type is not None  # marketplace sections always have a type
    return market_type


def marketplace_class(marketplace_config: Any) -> Type[Marketplace]:
    """The class of a parsed marketplace section (its resolved ``market_type``)."""
    market_type = marketplace_config.market_type or supported_marketplaces.default()
    if market_type is None or market_type not in supported_marketplaces:
        raise ValueError(
            f"Marketplace {hilight(marketplace_config.name)}: the {market_type} marketplace is "
            "not installed."
        )
    return supported_marketplaces[market_type]


def item_marketplaces(
    name: str, section: Mapping[str, Any], marketplaces: Mapping[str, Any]
) -> List[str]:
    """The marketplace sections an ``[item.<name>]`` section is searched in.

    Its ``marketplace``, a section name or a list of them; without it, every marketplace
    section (including ones added later).
    """
    value = section.get("marketplace")
    if value is None or value == "":
        return list(marketplaces)
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names or not all(isinstance(x, str) for x in names):
        raise ValueError(
            f"Item {hilight(name)} marketplace must be a marketplace name or a list of them."
        )
    for marketplace in names:
        if marketplace not in marketplaces:
            raise ValueError(
                f"Item {hilight(name)} specifies a marketplace that does not exist: "
                f"{hilight(marketplace)}."
            )
    return list(dict.fromkeys(names))
