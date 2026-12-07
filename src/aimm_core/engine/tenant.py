"""A tenant of the engine: one user's configuration, with what it runs and what it owns.

A tenant owns its configuration, timers, evaluations, decisions, notifications, digests and
log (a child of the engine's logger, named after the tenant). It shares the engine's provider
instances with the tenants whose sections are the same.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from logging import Logger
from typing import Any, Dict, List, Tuple

from ..ai import ai_backend_class
from ..config import Config
from ..control import MonitorControl
from ..marketplaces import marketplace_class
from ..marketplaces.base import (
    ItemConfig,
    Marketplace,
    MarketplaceConfig,
    resolve_option,
)
from ..store import StoreScope
from ..user import UserConfig
from ..utils import Counter, hash_dict, hilight
from .providers import Handle, section_hash

__all__ = ["Tenant"]


@dataclass
class Tenant:
    name: str
    config: Config
    # a hash of the layers the config was built from (see sources.Snapshot.version)
    version: str
    store: StoreScope
    logger: Logger
    control: MonitorControl = field(default_factory=MonitorControl)
    # the enabled marketplace sections by name, and the enabled AI sections in order
    marketplaces: Dict[str, Handle] = field(default_factory=dict)
    ais: List[Tuple[str, Handle]] = field(default_factory=list)

    @property
    def counter(self: "Tenant") -> Counter:
        return Counter(self.store)

    @property
    def days(self: "Tenant") -> float | None:
        """How many days evaluations are kept (``evaluation_history_days``)."""
        return self.config.monitor.evaluation_history_days

    def handle_keys(self: "Tenant") -> set:
        return {h.key for h in self.marketplaces.values()} | {
            h.key for _, h in self.ais
        }

    # --- what the tenant searches -------------------------------------------------------------

    def targets(self: "Tenant") -> List[Tuple[ItemConfig, MarketplaceConfig]]:
        """Each enabled item in each enabled marketplace it is searched in."""
        found = []
        for targets in self.config.item_targets.values():
            for marketplace_name, item_config in targets.items():
                marketplace_config = self.config.marketplace.get(marketplace_name)
                if (
                    item_config.enabled is False
                    or marketplace_config is None
                    or marketplace_name not in self.marketplaces
                ):
                    continue
                found.append((item_config, marketplace_config))
        return found

    def target(
        self: "Tenant", item: str, marketplace: str
    ) -> Tuple[ItemConfig, MarketplaceConfig, Handle] | None:
        """An item as searched in a marketplace, and the marketplace's instance.

        None if the config no longer has it (it changed since the job was queued).
        """
        item_config = self.config.item_targets.get(item, {}).get(marketplace)
        marketplace_config = self.config.marketplace.get(marketplace)
        handle = self.marketplaces.get(marketplace)
        if item_config is None or marketplace_config is None or handle is None:
            return None
        return item_config, marketplace_config, handle

    def marketplace_for(self: "Tenant", market_type: str) -> Handle | None:
        """An instance of the tenant's marketplaces of a type (to check listings' status)."""
        for name, handle in self.marketplaces.items():
            if self.config.marketplace[name].market_type == market_type:
                return handle
        return None

    @staticmethod
    def target_hash(
        item_config: ItemConfig, marketplace_config: MarketplaceConfig
    ) -> str:
        """What an item's search depends on: a change makes its timer fire at once."""
        return hash_dict(
            {
                "item": section_hash(item_config),
                "marketplace": section_hash(marketplace_config),
            }
        )

    def agents(
        self: "Tenant", item_config: ItemConfig, marketplace_config: MarketplaceConfig
    ) -> List[Tuple[str, Handle]]:
        """The AI services that rate the item's listings, in the order they are tried.

        The item's (or marketplace's) ``ai``, else every enabled AI section in order.
        """
        names = resolve_option("ai", item_config, marketplace_config)
        if names is None:
            return list(self.ais)
        by_name = dict(self.ais)
        return [(name, by_name[name]) for name in names if name in by_name]

    @property
    def user(self: "Tenant") -> UserConfig | None:
        """The tenant's user, None if disabled (nothing is sent)."""
        return None if self.config.user.enabled is False else self.config.user

    # --- the tenant's providers ---------------------------------------------------------------

    def attach(self: "Tenant", pool: Any, logger: Logger | None) -> None:
        """Get the instances of the tenant's enabled marketplace and AI sections."""
        for name, marketplace_config in self.config.marketplace.items():
            if marketplace_config.enabled is False:
                continue
            cls = marketplace_class(marketplace_config)

            def make_marketplace(
                cls: type = cls,
                name: str = name,
                config: MarketplaceConfig = marketplace_config,
            ) -> Marketplace:
                instance = cls(name, logger)
                instance.configure(config)
                return instance

            self.marketplaces[name] = pool.get(
                "marketplace", cls, marketplace_config, make_marketplace, self.name
            )
        for name, ai_config in self.config.ai.items():
            if ai_config.enabled is False:
                continue
            ai_cls = ai_backend_class(ai_config)
            try:
                handle = pool.get(
                    "ai",
                    ai_cls,
                    ai_config,
                    lambda cls=ai_cls, config=ai_config: cls(
                        config=config, logger=logger
                    ),
                    self.name,
                )
            except Exception as e:
                self.logger.error(
                    f"""{hilight("[AI]", "fail")} Failed to set up {hilight(name, "fail")}: {e}"""
                )
                continue
            self.ais.append((name, handle))
