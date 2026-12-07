"""Storage: where the engine keeps its caches, evaluations, queues, schedule and state.

A store is a provider, like a marketplace: a class that registers under the entry point group
``ai_marketplace_monitor.store``, with its name as the entry point's name::

    [project.entry-points."ai_marketplace_monitor.store"]
    postgres = "aimm_postgres:PostgresStore"

A ``[storage.<name>]`` section of the engine's base config chooses the store and sets its
options, found as every section's provider is (``plugins.Registry.resolve``): its
``provider``, else its name, else the default. aimm has one built in, ``sqlite`` (on Python's
``sqlite3``); a plugin can add others. Without a storage section, the engine uses the store the
environment sets up (``Store.environment_options``, e.g. a database URL in a variable), else
SQLite.

A store holds five areas (``Store``):

- **caches**: values by key, with an expiry, a tag (the kind of entry, e.g.
  "listing-details") and an owner (the marketplace whose data it is, for its data policy);
- **evaluations**: aimm's decision about each listing for each item (``evaluations.py``);
- **queues**: the jobs between the stages of the pipeline, claimed with a lease so that a job
  whose worker died is done again;
- **schedule**: the next run of each timer;
- **state**: small values, e.g. when a user last received a digest.

Everything belongs to a tenant (a user of the engine), except the shared area (``SHARED``),
which holds public listing data that tenants may share under the marketplace's data policy.
Code that works for one tenant uses a ``StoreScope``: the store with the tenant filled in, and
keys that may be tuples, as aimm's own are. A provider gets the shared scope as ``self.store``.

The interface is synchronous and thread safe: plugins call it from their worker threads.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..plugins import Registry
from ..utils import hilight
from .base import (
    CLAIMED,
    FAILED,
    READY,
    SHARED,
    QueueEntry,
    StorageConfig,
    Store,
    StoreError,
    StoreScope,
    key_prefix,
    key_text,
    key_value,
)
from .sqlite import SqliteStorageConfig, SqliteStore

__all__ = [
    "CLAIMED",
    "DEFAULT_STORE",
    "ENTRY_POINT_GROUP",
    "FAILED",
    "READY",
    "SHARED",
    "QueueEntry",
    "SqliteStorageConfig",
    "SqliteStore",
    "StorageConfig",
    "Store",
    "StoreError",
    "StoreScope",
    "environment_storage",
    "key_prefix",
    "key_text",
    "key_value",
    "open_storage",
    "storage_section",
    "supported_stores",
]

ENTRY_POINT_GROUP = "ai_marketplace_monitor.store"

# the installed stores by name: sqlite, and the plugins'
supported_stores: Registry[Store] = Registry(
    ENTRY_POINT_GROUP,
    Store,
    section="storage",
    type_key="provider",
    label="Storage",
    noun="store",
    nouns="stores",
    builtins={"sqlite": SqliteStore},
)

DEFAULT_STORE = "sqlite"


def storage_section(name: str, values: Mapping[str, Any]) -> StorageConfig:
    """A ``[storage.<name>]`` section: the options of its store's ``config_class``.

    Raises ValueError for a section whose store is not installed, or with an option its store
    does not have.
    """
    provider = supported_stores.resolve(name, values)
    assert provider is not None  # storage sections always have a store
    cls = supported_stores[provider]
    allowed = set(cls.config_class.__dataclass_fields__) - {"name"}
    unknown = sorted(k for k in values if k not in allowed)
    if unknown:
        raise ValueError(
            f"Storage {hilight(name)} has no option {', '.join(unknown)} (store {provider})."
        )
    return cls.config_class(name=name, **{**values, "provider": provider})


def environment_storage(logger: Any = None) -> StorageConfig | None:
    """The store the environment sets up, for a base config without a ``[storage.*]`` section.

    The one installed store whose ``environment_options`` gives options; None for SQLite. An
    installed store that is not set up is logged (``environment_hint``), as aimm then keeps its
    data in SQLite. Raises ValueError when several are set up.
    """
    chosen = []
    for name, cls in supported_stores.items():
        if name == DEFAULT_STORE:
            continue
        options = cls.environment_options()
        if options is not None:
            chosen.append((name, options))
        elif cls.environment_hint and logger is not None:
            logger.warning(
                f"{hilight('[Storage]', 'fail')} The {name} store is installed, but "
                f"{cls.environment_hint} is not set: aimm keeps its data in SQLite."
            )
    if len(chosen) > 1:
        raise ValueError(
            f"Several stores are set up in the environment ({', '.join(n for n, _ in chosen)}): "
            "choose one in a [storage.*] section of the base config."
        )
    if not chosen:
        return None
    name, options = chosen[0]
    return storage_section(name, {**options, "provider": name})


def open_storage(
    config: StorageConfig | None, *, defaults: Mapping[str, Any] | None = None
) -> Store:
    """Open the store of a ``[storage.*]`` section, or the default store if there is none.

    ``defaults`` are options used where the section does not set them and the store has them,
    e.g. the path of a local SQLite database.
    """
    if config is None:
        config = storage_section(DEFAULT_STORE, {})
    cls = supported_stores[config.provider or DEFAULT_STORE]
    options = {k: v for k, v in config.options().items() if v is not None}
    accepted = set(config.options())
    for key, value in (defaults or {}).items():
        if key in accepted and key not in options:
            options[key] = value
    return cls(**options)
