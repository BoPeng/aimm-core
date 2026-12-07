"""[region.<name>] sections: places searched together, used by sections that set search_region.

A region lists places (``search_city``), each a value or a table of values by marketplace type
(``{ demo = "77002", other = "houston" }``), with a radius, a readable name and a currency for
each. A marketplace or item section that sets ``search_region`` searches the places of its
regions, taking the values of its own marketplace type (``Config.expand_regions``). Plugins can
ship regions as built-in sections (``plugins.Provider.system_config_path``).
"""

from dataclasses import dataclass, field
from typing import Any, List

from .marketplaces.base import _as_text, is_location
from .utils import BaseConfig, Currency, hilight

# the radius of a place whose region sets none
DEFAULT_RADIUS = 500


def _label(entry: Any) -> str:
    """A place's default name: its value, or a table's first value."""
    return (
        entry if isinstance(entry, str) else next(iter(entry.values()))
    ).capitalize()


@dataclass
class RegionConfig(BaseConfig):
    # values, or tables of values by marketplace type ({ demo = "77002" }); each
    # section that uses the region takes the values of its type
    search_city: List[Any] = field(default_factory=list)
    full_name: str = ""
    radius: List[int] = field(default_factory=list)
    city_name: List[str] = field(default_factory=list)
    currency: List[str] = field(default_factory=list)

    def handle_search_city(self: "RegionConfig") -> None:
        if isinstance(self.search_city, (str, int, dict)):
            self.search_city = [self.search_city]
        if isinstance(self.search_city, list):
            self.search_city = [_as_text(x) for x in self.search_city]
        if not isinstance(self.search_city, list) or not all(
            is_location(x) for x in self.search_city
        ):
            raise ValueError(
                f"Region {self.name} search_city must be a list of strings or of tables of "
                'strings by marketplace type (e.g. { demo = "77002" }).'
            )

    def handle_radius(self: "RegionConfig") -> None:
        if isinstance(self.radius, int) and not isinstance(self.radius, bool):
            self.radius = [self.radius] * len(self.search_city)
        elif not self.radius:
            self.radius = [DEFAULT_RADIUS] * len(self.search_city)
        elif not isinstance(self.radius, list) or len(self.radius) != len(
            self.search_city
        ):
            raise ValueError(
                f"Region {self.name} radius {self.radius} must be an integer or a list of "
                f"integers with the same length as search_city {self.search_city}."
            )
        elif not all(
            isinstance(x, int) and not isinstance(x, bool) for x in self.radius
        ):
            raise ValueError(
                f"Region {self.name} radius must be an integer or a list of integers with the "
                "same length as search_city."
            )

    def handle_city_name(self: "RegionConfig") -> None:
        if isinstance(self.city_name, str):
            self.city_name = [self.city_name]
        if not self.city_name:
            self.city_name = [_label(x) for x in self.search_city]
            return

        if not isinstance(self.city_name, list) or not all(
            isinstance(x, str) for x in self.city_name
        ):
            raise ValueError(f"Region {self.name} city_name must be a list of strings.")

        if len(self.city_name) != len(self.search_city):
            raise ValueError(
                f"Region {self.name} city_name {self.city_name} must be the same length as "
                f"search_city {self.search_city}."
            )

    def handle_currency(self: "RegionConfig") -> None:
        if not self.currency:
            return

        if isinstance(self.currency, str):
            self.currency = [self.currency] * len(self.search_city)

        if not isinstance(self.currency, list) or not all(
            isinstance(x, str) for x in self.currency
        ):
            raise ValueError(
                f"Region {hilight(self.name)} currency must be one or a list of strings."
            )

        for currency in self.currency:
            try:
                Currency(currency)
            except ValueError as e:
                raise ValueError(
                    f"Region {hilight(self.name)} currency {currency} is not recognized."
                ) from e

        if len(self.currency) != len(self.search_city):
            raise ValueError(
                f"Region {self.name} currency ({self.currency}) must be the same length as "
                f"search_city ({self.search_city})."
            )
