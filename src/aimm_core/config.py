"""The config: the user's TOML files over the plugins' built-in sections, parsed and checked.

The files have aimm's own kinds of sections (``CORE_SECTIONS``): ``[monitor]``,
``[marketplace.*]``, ``[item.*]``, ``[user]``, ``[ai.*]``, ``[notification.*]``,
``[region.*]`` and ``[storage.*]`` (the engine's store). Each marketplace, AI, notification and
storage section is parsed by the plugin that provides it (found as ``plugins.Registry.resolve`` says), with that
plugin's options. Besides, a plugin may own top-level tables of its own
(``plugins.Provider.owned_sections``), which aimm keeps as they are in ``Config.owned``.

Every installed provider class may ship built-in sections (``system_config_path``), e.g.
regions; they are read first, and the user's files win over them. ``${VAR}`` values are read
from the environment when a section is parsed, and are never written back expanded.
"""

import copy
import sys
import warnings
from itertools import chain
from logging import Logger
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple, Type, cast

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from .ai import AIConfig, ai_section
from .channels import channel_sections, email_section, notification_section, user_channels
from .marketplaces import (
    item_marketplaces,
    marketplace_class,
    marketplace_type,
    supported_marketplaces,
)
from .marketplaces.base import (
    ItemConfig,
    Marketplace,
    MarketplaceConfig,
    location_keys,
    location_value,
    option_names,
)
from .notification import NotificationConfig
from .plugins import Provider, provider_classes, registry
from .redact import hidden_errors
from .region import RegionConfig
from .store import StorageConfig, storage_section
from .user import UserConfig, user_section, user_tables
from .utils import MonitorConfig, hilight, merge_dicts

# aimm's own kinds of sections; "monitor" is one table, the others hold named sections
CORE_SECTIONS: Tuple[str, ...] = (
    "monitor",
    "marketplace",
    "item",
    "user",
    "ai",
    "notification",
    "email",
    "region",
    "storage",
)
# the account of a config read without a name
ACCOUNT = "default"
# the sections the monitor cannot run without
REQUIRED_SECTIONS: Tuple[str, ...] = ("marketplace", "item")


def system_config_files() -> List[Path]:
    """The built-in config files: each installed provider's (its regions, presets, ...)."""
    files = []
    for cls in provider_classes():
        path = cls.system_config_path()
        if path is not None and Path(path) not in files:
            files.append(Path(path))
    return files


def section_owners() -> Dict[str, List[Type[Provider]]]:
    """The installed provider classes that own each top-level table (``owned_sections``).

    Raises ValueError for a plugin that claims a kind of section that is aimm's own.
    """
    owners: Dict[str, List[Type[Provider]]] = {}
    for cls in provider_classes():
        for name in cls.owned_sections:
            if name in CORE_SECTIONS:
                raise ValueError(
                    f"The plugin class {cls.__module__}.{cls.__name__} claims the [{name}] "
                    "sections, which are aimm's own."
                )
            owners.setdefault(name, []).append(cls)
    return owners


def _load_toml(path: Path, logger: Logger | None = None) -> Dict[str, Any]:
    if logger:
        logger.debug(f"""{hilight("[Monitor]", "succ")} config file {hilight(str(path))}""")
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"Error parsing config file {path}: {e}") from e


def load_system_config(logger: Logger | None = None) -> Dict[str, Any]:
    """The installed providers' built-in sections, merged (``system_config_files``)."""
    return merge_dicts([_load_toml(f, logger) for f in system_config_files()])


def load_config_dicts(
    config_files: List[Path], logger: Logger | None = None
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Return (built-in system config, merged user config) as parsed, unprocessed dicts.

    The system config merges the installed providers' built-in sections
    (``Provider.system_config_path``); the user's sections win over them.
    """
    system = load_system_config(logger)
    user = merge_dicts([_load_toml(Path(f), logger) for f in config_files])
    return system, user


def over_system(system: Mapping[str, Any], user: Mapping[str, Any]) -> Dict[str, Any]:
    """The user's sections over the built-in ones: a value the user sets replaces the built-in.

    Tables are merged, so that a user's section changes only the options it sets; every
    other value, a list too, replaces the built-in one. Neither input is changed.
    """

    def over(base: Dict[str, Any], top: Mapping[str, Any]) -> Dict[str, Any]:
        for key, value in top.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                base[key] = over(base[key], value)
            else:
                base[key] = copy.deepcopy(value)
        return base

    return over(copy.deepcopy(dict(system)), user)


class Config:
    """The parsed config: every section, checked, by kind and name."""

    monitor: MonitorConfig
    ai: Dict[str, AIConfig]
    # who the tenant is, and how it is notified: the one [user] section
    users: Dict[str, UserConfig]
    user: UserConfig
    notification: Dict[str, NotificationConfig]
    marketplace: Dict[str, MarketplaceConfig]
    # each item's config, for the first marketplace it is searched in
    item: Dict[str, ItemConfig]
    # each item's config for each marketplace it is searched in: {item: {marketplace: config}}
    item_targets: Dict[str, Dict[str, ItemConfig]]
    region: Dict[str, RegionConfig]
    # where the engine keeps its data: the one [storage.*] section, None for the default
    storage: StorageConfig | None
    # the top-level tables plugins own, as in the files: {table: value}
    owned: Dict[str, Any]

    def __init__(
        self: "Config",
        config_files: List[Path],
        logger: Logger | None = None,
        account: str = ACCOUNT,
    ) -> None:
        """The config of the user's files, read in order (later files win)."""
        self.account = account
        system, user = load_config_dicts(config_files, logger)
        self._load(system, user, logger)

    @classmethod
    def from_dict(
        cls: Type["Config"],
        data: Mapping[str, Any],
        logger: Logger | None = None,
        *,
        partial: bool = False,
        account: str = ACCOUNT,
    ) -> "Config":
        """The config of sections given as data ({"item": {"bike": {...}}, ...}), not files.

        As for files, the installed providers' built-in sections are read first. ``data`` is
        not changed.
        """
        return cls.from_dicts(
            load_system_config(logger),
            copy.deepcopy(dict(data)),
            logger,
            partial=partial,
            account=account,
        )

    @classmethod
    def from_dicts(
        cls: Type["Config"],
        system: Dict[str, Any],
        user: Dict[str, Any],
        logger: Logger | None = None,
        *,
        partial: bool = False,
        account: str = ACCOUNT,
    ) -> "Config":
        """Build a Config from already-parsed dicts without mutating them.

        ``system`` are the built-in sections (``load_system_config``), ``user`` the user's
        sections (``load_config_dicts``). ``partial`` accepts a config that does not yet have every section the monitor needs
        (marketplace, user, item), as while it is being written.
        """
        obj = cls.__new__(cls)
        obj.account = account
        obj._load(system, user, logger, partial=partial)
        return obj

    def _load(
        self: "Config",
        system: Dict[str, Any],
        user: Dict[str, Any],
        logger: Logger | None,
        *,
        partial: bool = False,
    ) -> None:
        config = over_system(system, user)

        with hidden_errors():
            self._read_sections(config, logger, partial=partial)

    def _read_sections(
        self: "Config", config: Dict[str, Any], logger: Logger | None, *, partial: bool
    ) -> None:
        self.validate_sections(config, partial=partial)
        self.get_owned_config(config)
        self.get_monitor_config(config)
        self.get_ai_config(config)
        self.get_notification_config(config)
        self.get_email_config(config)
        self.get_marketplace_config(config)
        self.get_region_config(config)
        self.get_storage_config(config)
        self.get_item_config(config, logger)
        self.get_user_config(config)
        self.validate_ais()
        if not partial:
            self.validate_marketplaces()
        self.expand_notifications()
        self.expand_regions()
        self.validate_items()

    # --- the sections, kind by kind ----------------------------------------------------------

    def validate_sections(
        self: "Config", config: Dict[str, Any], *, partial: bool = False
    ) -> None:
        """Every kind of section is aimm's own or owned by a plugin, and has tables."""
        for required_section in [] if partial else REQUIRED_SECTIONS:
            if required_section not in config:
                raise ValueError(f"Config file does not contain a {required_section} section.")

        owners = section_owners()
        for key, value in config.items():
            if key in owners:
                continue
            if key not in CORE_SECTIONS:
                raise ValueError(
                    f"Config file contains an invalid section {key}: no installed plugin owns "
                    "it. Install the plugin that provides it, or remove the section."
                )
            if not isinstance(value, dict):
                raise ValueError(f"{key} section must be a dictionary.")
            if key == "monitor":
                continue
            if key == "user":
                continue
                continue
            for name, section in value.items():
                if not isinstance(section, dict):
                    raise ValueError(f"{key}.{name} must be a section of options (a table).")

    def get_owned_config(self: "Config", config: Dict[str, Any]) -> None:
        """The tables plugins own, as in the files, each checked by its owners."""
        owners = section_owners()
        self.owned = {name: copy.deepcopy(config[name]) for name in owners if name in config}
        checked = set()
        for name, value in self.owned.items():
            for cls in owners[name]:
                # classes of one plugin may share a check: it runs once
                check = getattr(cls.check_owned, "__func__", cls.check_owned)
                if (check, name) in checked:
                    continue
                checked.add((check, name))
                cls.check_owned(name, copy.deepcopy(value))

    def with_defaults(
        self: "Config", kind: str, name: str, values: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """A section's values, with what its provider gives it (``Provider.section_defaults``).

        A default is left out where the section sets the option, under any of its names.
        """
        reg = registry(kind)
        try:
            provider = reg.resolve(name, values)
        except ValueError:  # reported when the section is parsed
            return dict(values)
        if provider is None or provider not in reg:
            return dict(values)
        cls = reg[provider]
        defaults = cls.section_defaults(name, self.owned)
        if not defaults:
            return dict(values)
        return {**{k: v for k, v in defaults.items() if k not in values}, **values}

    def get_monitor_config(self: "Config", config: Dict[str, Any]) -> None:
        values = config.get("monitor", {})
        unknown = sorted(set(values) - option_names(MonitorConfig))
        if unknown:
            raise ValueError(f"The monitor section has no option {', '.join(unknown)}.")
        self.monitor = MonitorConfig(name="monitor", **values)

    def get_ai_config(self: "Config", config: Dict[str, Any]) -> None:
        self.ai = {
            key: ai_section(key, self.with_defaults("ai", key, value))
            for key, value in config.get("ai", {}).items()
        }

    def get_notification_config(self: "Config", config: Dict[str, Any]) -> None:
        self.notification = {
            key: notification_section(key, self.with_defaults("notification", key, value))
            for key, value in config.get("notification", {}).items()
        }

    def get_email_config(self: "Config", config: Dict[str, Any]) -> None:
        self.email = {
            key: email_section(key, self.with_defaults("email", key, value))
            for key, value in config.get("email", {}).items()
        }

    def get_marketplace_config(self: "Config", config: Dict[str, Any]) -> None:
        self.marketplace = {}
        for marketplace_name, values in config.get("marketplace", {}).items():
            market_type = marketplace_type(marketplace_name, values)
            if market_type not in supported_marketplaces:
                raise ValueError(
                    supported_marketplaces.unknown_message(marketplace_name, market_type)
                )
            market_class = supported_marketplaces[market_type]
            marketplace_config = self.with_defaults("marketplace", marketplace_name, values)
            unsupported = sorted(set(marketplace_config) - option_names(market_class.config_class))
            if unsupported:
                raise ValueError(
                    f"Marketplace {hilight(marketplace_name)} sets {', '.join(unsupported)}, which "
                    f"{market_type} marketplaces do not have."
                )
            if "search_region" in marketplace_config and not market_class.supports_regions:
                raise ValueError(
                    f"Marketplace {hilight(marketplace_name)} sets search_region, but "
                    f"{market_type} marketplaces cannot use [region.*] sections."
                )
            self.marketplace[marketplace_name] = market_class.get_config(
                name=marketplace_name,
                monitor_config=self.monitor,
                **{**marketplace_config, "market_type": market_type},
            )

    def get_user_config(self: "Config", config: Dict[str, Any]) -> None:
        """The users: [user.<name>], a plain [user], or one added for the account."""
        sections = [*self.marketplace.values(), *self.item.values()]
        named = {name for section in sections for name in section.notify or []}
        tables = user_tables(config.get("user", {}), self.account, named)
        self.users = {name: user_section(name, values) for name, values in tables.items()}
        # the account's own user, else the first: for what needs only one
        self.user = self.users.get(self.account) or next(iter(self.users.values()))
        unknown = sorted(named - set(self.users))
        if unknown:
            raise ValueError(
                f"notify names {', '.join(unknown)}: there is no [user.{unknown[0]}] section."
            )

    def get_region_config(self: "Config", config: Dict[str, Any]) -> None:
        self.region = {}
        for region_name, values in config.get("region", {}).items():
            unknown = sorted(set(values) - option_names(RegionConfig))
            if unknown:
                raise ValueError(
                    f"Region {hilight(region_name)} has no option {', '.join(unknown)}."
                )
            self.region[region_name] = RegionConfig(name=region_name, **values)

    def get_storage_config(self: "Config", config: Dict[str, Any]) -> None:
        """The [storage.*] section: one at most (several stores make no sense)."""
        sections = [
            storage_section(name, self.with_defaults("storage", name, values))
            for name, values in config.get("storage", {}).items()
        ]
        enabled = [s for s in sections if s.enabled is not False]
        if len(enabled) > 1:
            raise ValueError(
                f"The config has {len(enabled)} storage sections "
                f"({', '.join(s.name for s in enabled)}): the engine uses one store."
            )
        self.storage = enabled[0] if enabled else None

    @staticmethod
    def _check_item_options(
        item_name: str,
        values: Dict[str, Any],
        classes: Dict[str, Type[Marketplace]],
        logger: Logger | None,
    ) -> None:
        """Options no marketplace of the item has are errors; some of them, a warning.

        An option that only some of the item's marketplaces have is used where it exists and
        left out elsewhere.
        """
        if not classes:
            return
        missing = {
            m: set(values) - option_names(market_class.item_config_class)
            for m, market_class in classes.items()
        }
        nowhere = sorted(set.intersection(*missing.values()))
        if nowhere:
            types = sorted({c.market_type for c in classes.values()})
            raise ValueError(
                f"Item {hilight(item_name)} sets {', '.join(nowhere)}, which "
                f"{' and '.join(types)} marketplaces do not have."
            )
        for marketplace_name, keys in missing.items():
            if not keys:
                continue
            message = (
                f"Item {item_name}: {', '.join(sorted(keys))} not used in marketplace "
                f"{marketplace_name} ({classes[marketplace_name].market_type} marketplaces do "
                "not have it)."
            )
            if logger:
                logger.warning(f"""{hilight("[Config]", "fail")} {message}""")
            else:
                warnings.warn(message, stacklevel=2)
        if "search_region" in values:
            for marketplace_name, market_class in classes.items():
                if not market_class.supports_regions:
                    raise ValueError(
                        f"Item {hilight(item_name)} sets search_region, but marketplace "
                        f"{marketplace_name} cannot use [region.*] sections."
                    )

    def get_item_config(
        self: "Config", config: Dict[str, Any], logger: Logger | None = None
    ) -> None:
        self.item = {}
        self.item_targets = {}
        markets: Dict[str, Any] = config.get("marketplace", {})
        for item_name, item_config in config.get("item", {}).items():
            targets = item_marketplaces(item_name, item_config, markets)
            classes = {m: supported_marketplaces[marketplace_type(m, markets[m])] for m in targets}
            types = [c.market_type for c in classes.values()]
            # a location of its own is fine in sections of different types, each of which takes
            # its value (search_city tables), but not in two of one type: the same place twice
            if len(set(types)) < len(types):
                location = {
                    k
                    for c in classes.values()
                    for k in location_keys(cast(Any, c.item_config_class))
                }
                own = [key for key in item_config if key in location]
                if own:
                    raise ValueError(
                        f"Item {hilight(item_name)} sets {', '.join(own)} but is searched in "
                        f"marketplaces {', '.join(targets)}, which have their own locations. "
                        f"Set marketplace = {targets[0]!r} (or another one) in the item, or "
                        "move the location to the marketplace sections."
                    )
            values = {x: y for x, y in item_config.items() if x != "marketplace"}
            self._check_item_options(item_name, values, classes, logger)
            built: Dict[str, ItemConfig] = {}
            for marketplace_name, market_class in classes.items():
                allowed = option_names(market_class.item_config_class)
                built[marketplace_name] = market_class.get_item_config(
                    name=item_name,
                    marketplace=marketplace_name,
                    **{k: copy.deepcopy(v) for k, v in values.items() if k in allowed},
                )
            if built:
                self.item_targets[item_name] = built
                self.item[item_name] = next(iter(built.values()))

    # --- checks across sections ----------------------------------------------------------------

    def validate_ais(self: "Config") -> None:
        """The AI services that marketplaces and items name exist."""
        for config in chain(self.marketplace.values(), self.item_configs()):
            for ai in config.ai or []:
                if ai not in self.ai:
                    raise ValueError(
                        f"AI {hilight(ai)} specified in {hilight(config.name)} does not exist."
                    )

    def validate_marketplaces(self: "Config") -> None:
        """Each marketplace checks its enabled sections (e.g. their API keys)."""
        for marketplace in self.marketplace.values():
            if marketplace.enabled is False:
                continue
            marketplace_class(marketplace).validate_config(marketplace)

    def expand_notifications(self: "Config") -> None:
        """Set up each user's channels: one for each section the user receives."""
        sections = channel_sections(self.notification, self.email)
        for name, user in self.users.items():
            try:
                user._channels = user_channels(user, sections)
            except ValueError as e:
                raise ValueError(f"[user.{name}]: {e}") from e

    def item_configs(self: "Config") -> List[ItemConfig]:
        """Every item's config for every marketplace it is searched in."""
        return [config for targets in self.item_targets.values() for config in targets.values()]

    def expand_regions(self: "Config") -> None:
        """Sections that set search_region search the places of their regions.

        A section takes the values of its own marketplace type from places given as tables
        by type, and its regions replace its own cities, radii and currencies.
        """
        for config in chain(self.marketplace.values(), self.item_configs()):
            if config.search_region is None:
                continue
            config.city_name = []
            config.search_city = []
            config.radius = []
            config.currency = []

            for region in config.search_region:
                if region not in self.region:
                    raise ValueError(
                        f"Region {hilight(region)} specified in {hilight(config.name)} does not exist."
                    )
                region_config: RegionConfig = self.region[region]
                if region_config.enabled is False:
                    continue
                for entry, city_name, radius, currency in zip(
                    region_config.search_city or [],
                    region_config.city_name or [],
                    region_config.radius or [],
                    # a region without currency has none for each place: an empty list would
                    # make zip() yield no place at all
                    region_config.currency or [cast(Any, None)] * len(region_config.search_city),
                    strict=True,
                ):
                    # this section's value of the place (a region may list them by type)
                    search_city = location_value(entry, type(config).location_type)
                    if search_city is None:
                        raise ValueError(
                            f"Region {hilight(region)}, used by {hilight(config.name)}, has no "
                            f"{type(config).location_type} value for {entry}."
                        )
                    try:
                        config.check_search_city(search_city)
                    except ValueError as e:
                        raise ValueError(
                            f"Region {hilight(region)}, used by {hilight(config.name)}: {e}"
                        ) from e
                    # a place of two regions is searched once
                    if search_city not in config.search_city:
                        config.search_city.append(search_city)
                        config.city_name.append(city_name)
                        config.radius.append(radius)
                        config.currency.append(currency)

    def validate_items(self: "Config") -> None:
        """Each enabled item has a place to search in each enabled marketplace that needs one."""
        for marketplace_config in self.marketplace.values():
            if marketplace_config.enabled is False:
                continue
            market_type = marketplace_config.market_type or ""
            if market_type in supported_marketplaces and not (
                supported_marketplaces[market_type].requires_location
            ):
                continue
            for targets in self.item_targets.values():
                item_config = targets.get(marketplace_config.name)
                if item_config is None or item_config.enabled is False:
                    continue
                if not item_config.search_city and not marketplace_config.search_city:
                    raise ValueError(
                        f"No search_city or search_region is specified for {item_config.name} "
                        f"or market {marketplace_config.name}"
                    )
