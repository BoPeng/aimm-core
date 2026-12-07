"""Where the engine finds its tenants' configurations: a base config, and a file per tenant.

A tenant is one user, and its configuration is built from three layers, each over the one
before it (a table the next layer also has is refined key by key; any other value is
replaced):

1. the plugins' built-in sections (regions, presets: ``Provider.system_config_path``);
2. the **base config**, ``config.toml``: what every tenant shares, e.g. the engine's
   ``[monitor]`` settings, its ``[storage.*]`` section, and sections such as ``[ai.<name>]``
   or ``[notification.<name>]``;
3. the **tenant's file**: its items, and what it adds or refines.

Without tenant files, the base config is the configuration of one tenant, ``default``: a local
aimm is an engine with one tenant. That one user may have a file of their own over the base
(``--config``, a ``layer``): the two are one configuration, so the file has none of the limits
of a tenant's file, and may hold secrets and ``${VAR}`` values.

Several users each have a file in ``config.d``, beside the base config. Each ``*.toml`` there is
a user named after it, laid over the base without limits, as ``--config``; one that is wrong
is left out and the others run. Items of the base config stay its own (the ``default`` user):
the users of ``config.d`` get everything else.

A tenant's file is checked against the base's limits (``check_tenant_sections``):
``[monitor] tenant_sections`` lists the kinds of sections it may set (all, if it is unset),
and it never sets a secret (a password, key or token), an option the base locks
(``[monitor] locked_keys``), nor a ``"${VAR}"`` value: only the base config reads the
environment.

Sources:

- ``FileSource``: the base config, and the tenants' files, each named after its file
  (``alice.toml`` is tenant ``alice``).
- ``MemorySource``: the same layers given as data, for hosts and tests.

The engine reads a source's ``snapshot`` again and again (``Engine.sync``); a tenant whose
``version`` changed is rebuilt.
"""

from __future__ import annotations

import fnmatch
import json
import sys
from dataclasses import dataclass, field
from logging import Logger
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Sequence, Tuple

from ..config import over_system
from ..utils import MonitorConfig, hash_dict, hilight, is_sensitive_key

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

__all__ = [
    "DEFAULT_TENANT",
    "ConfigSource",
    "FileSource",
    "MemorySource",
    "Snapshot",
    "TenantData",
    "check_tenant_sections",
    "tenant_config_data",
]

# the tenant of a base config without tenant files
DEFAULT_TENANT = "default"


@dataclass
class TenantData:
    """A tenant's own sections, over the base config."""

    # the tenant's own sections, as in its file
    data: Dict[str, Any] = field(default_factory=dict)
    # why the tenant's file cannot be read, if it cannot
    error: str | None = None
    # where the tenant comes from, for messages
    where: str = ""
    # the file is its owner's own (config.d): no limits of a tenant's file
    own: bool = False


@dataclass
class Snapshot:
    """What a source has: the base config, and each tenant's sections."""

    base: Dict[str, Any] = field(default_factory=dict)
    tenants: Dict[str, TenantData] = field(default_factory=dict)
    # why the base config cannot be read, if it cannot: no tenant can be built
    error: str | None = None

    def version(self: "Snapshot", tenant: str) -> str:
        """A hash of everything a tenant's configuration is built from."""
        return hash_dict(
            json.loads(
                json.dumps(
                    {"base": self.base, "data": self.tenants[tenant].data},
                    default=str,
                    sort_keys=True,
                )
            )
        )


def monitor_settings(base: Mapping[str, Any]) -> MonitorConfig:
    """The engine's settings: the base config's ``[monitor]`` section.

    Raises ValueError if it is wrong.
    """
    values = base.get("monitor") or {}
    if not isinstance(values, dict):
        raise ValueError("The monitor section must be a table.")
    known = set(MonitorConfig.__dataclass_fields__) - {"name"}
    unknown = sorted(set(values) - known)
    if unknown:
        raise ValueError(f"The monitor section has no option {', '.join(unknown)}.")
    return MonitorConfig(name="monitor", **values)


def _sections(kind: str, value: Any) -> List[Tuple[str, Mapping[str, Any]]]:
    """The sections of a kind, as (label, options): ``[kind.name]``, or ``[kind]``."""
    if not isinstance(value, dict):
        return []
    if kind in ("monitor", "user") or not all(isinstance(v, dict) for v in value.values()):
        return [(kind, value)]
    return [(f"{kind}.{name}", options) for name, options in value.items()]


def _environment_references(value: Any, path: str) -> Iterator[str]:
    """The paths in ``value``, at any depth, of the strings that read a variable (``${VAR}``)."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            yield from _environment_references(item, f"{path}.{key}" if path else str(key))
    elif isinstance(value, list):
        for item in value:
            yield from _environment_references(item, path)
    elif isinstance(value, str):
        # trimmed, as an option may be trimmed before its value is used
        text = value.strip()
        if text.startswith("${") and text.endswith("}"):
            yield path


def check_tenant_sections(tenant: str, data: Mapping[str, Any], settings: MonitorConfig) -> None:
    """Check a tenant's own sections against the base config's limits.

    Raises ValueError naming the first section or option a tenant may not set: a kind of
    section not in ``tenant_sections``, a secret, a ``locked_keys`` option, or a value read
    from the environment (``${VAR}``), with or without limits.
    """
    allowed = settings.tenant_sections
    for kind, value in data.items():
        if allowed is not None and kind not in allowed:
            names = ", ".join(f"[{label}]" for label, _ in _sections(kind, value)) or f"[{kind}]"
            raise ValueError(
                f"Tenant {hilight(tenant)} sets {names}, but a tenant may set only "
                f"{', '.join(allowed) or 'no'} sections; the rest comes from the base config."
            )
        for label, options in _sections(kind, value):
            for key in options:
                path = f"{label}.{key}"
                if is_sensitive_key(key):
                    raise ValueError(
                        f"Tenant {hilight(tenant)} sets {path}, a secret: secrets come from "
                        "the base config, never from a tenant's file."
                    )
                if any(
                    fnmatch.fnmatchcase(path, pattern) for pattern in settings.locked_keys or []
                ):
                    raise ValueError(
                        f"Tenant {hilight(tenant)} sets {path}, which the base config locks."
                    )
    for path in _environment_references(data, ""):
        raise ValueError(
            f"Tenant {hilight(tenant)} sets {path} to an environment variable: only the base "
            "config reads the environment. Write the value itself, or move the option to the "
            "base config."
        )


def tenant_config_data(base: Mapping[str, Any], layers: TenantData) -> Dict[str, Any]:
    """A tenant's configuration as data: its own sections over the base.

    The plugins' built-in sections go under it when the config is parsed
    (``Config.from_dict``). The base's items are not those of a user with a file of their own
    in ``config.d``.
    """
    if layers.own:
        base = {k: v for k, v in base.items() if k != "item"}
    return over_system(base, layers.data)


class ConfigSource:
    """Where an engine finds the base config and its tenants; see the module's documentation."""

    def snapshot(self: "ConfigSource") -> Snapshot:
        """The base config and each tenant's sections, as they are now."""
        raise NotImplementedError

    def describe(self: "ConfigSource") -> str:
        """Where the configurations are, for messages."""
        return type(self).__name__


def _default_tenant(base: Mapping[str, Any], where: str) -> Dict[str, TenantData]:
    """The one tenant of a base config without tenant files: none if it has no items."""
    return {DEFAULT_TENANT: TenantData(where=where)} if base.get("item") else {}


class MemorySource(ConfigSource):
    """Configurations given as data: a host's store, or a test.

    Without tenants, a base config that has items is one tenant (``default``), as for files.
    """

    def __init__(
        self: "MemorySource",
        base: Mapping[str, Any] | None = None,
        tenants: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self.base: Dict[str, Any] = dict(base or {})
        self.tenants: Dict[str, TenantData] = {
            name: TenantData(dict(data), where=f"tenant {name}")
            for name, data in (tenants or {}).items()
        }

    def set(self: "MemorySource", tenant: str, data: Mapping[str, Any]) -> None:
        """Add or replace a tenant's own sections."""
        self.tenants[tenant] = TenantData(dict(data), where=f"tenant {tenant}")

    def remove(self: "MemorySource", tenant: str) -> None:
        self.tenants.pop(tenant, None)

    def snapshot(self: "MemorySource") -> Snapshot:
        tenants = {
            name: TenantData(json.loads(json.dumps(t.data)), where=t.where)
            for name, t in self.tenants.items()
        }
        base = json.loads(json.dumps(self.base))
        return Snapshot(base=base, tenants=tenants or _default_tenant(base, "the base config"))

    def describe(self: "MemorySource") -> str:
        return "configurations given as data"


class FileSource(ConfigSource):
    """A base config file and the tenants' files; see the module's documentation.

    Files are read again only when they change (their modification time or size).
    """

    def __init__(
        self: "FileSource",
        base: Path | None,
        tenants: Sequence[Path] = (),
        logger: Logger | None = None,
        layer: Path | None = None,
        directory: Path | None = None,
    ) -> None:
        if layer is not None and tenants:
            raise ValueError("Give either your own file (layer) or tenants' files, not both.")
        # the base config; None or a missing file: the base is empty
        self.base_path = base
        # the one user's own file over the base; a missing one adds nothing
        self.layer_path = layer
        # a folder with a file for each user (config.d); ignored with a layer or tenants
        self.directory = None if layer is not None or tenants else directory
        self.tenant_paths = list(tenants)
        self.logger = logger
        # path -> ((mtime, size), parsed, error)
        self._files: Dict[Path, Tuple[Tuple[int, int], Dict[str, Any], str | None]] = {}

    def _read(self: "FileSource", path: Path) -> Tuple[Dict[str, Any], str | None]:
        """A TOML file as data (and why it cannot be read), from the cache if unchanged."""
        try:
            stat = path.stat()
        except OSError as e:
            return {}, f"{path} cannot be read: {e}"
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._files.get(path)
        if cached is not None and cached[0] == stamp:
            return cached[1], cached[2]
        error = None
        data: Dict[str, Any] = {}
        try:
            data = tomllib.loads(path.read_text("utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as e:
            error = f"Error parsing config file {path}: {e}"
        self._files[path] = (stamp, data, error)
        return data, error

    def snapshot(self: "FileSource") -> Snapshot:
        base: Dict[str, Any] = {}
        if self.base_path is not None and self.base_path.exists():
            base, error = self._read(self.base_path)
            if error is not None:
                return Snapshot(error=error)
        if self.layer_path is not None and self.layer_path.exists():
            layer, error = self._read(self.layer_path)
            if error is not None:
                return Snapshot(error=error)
            base = over_system(base, layer)
        users = self.user_files()
        if users:
            return self._users(base, users)
        if not self.tenant_paths:
            return Snapshot(base=base, tenants=_default_tenant(base, self.describe()))
        tenants: Dict[str, TenantData] = {}
        for path in self.tenant_paths:
            name = path.stem
            if name in tenants:
                tenants[name].error = (
                    f"{tenants[name].where} and {path} are both tenant {name}: rename one."
                )
                continue
            data, error = self._read(path)
            tenants[name] = TenantData(data, error, where=str(path))
        return Snapshot(base=base, tenants=tenants)

    def user_files(self: "FileSource") -> List[Path]:
        """The users' files of the folder, by name; [] without one."""
        if self.directory is None or not self.directory.is_dir():
            return []
        found = sorted(self.directory.glob("*.toml"))
        return [p for p in found if p.is_file() and not p.name.startswith(".")]

    def _users(self: "FileSource", base: Dict[str, Any], files: Sequence[Path]) -> Snapshot:
        """The users of the folder, and ``default`` for the base's own items."""
        tenants = _default_tenant(base, str(self.base_path))
        for path in files:
            name = path.stem
            if name in tenants:
                tenants[name].error = (
                    f"{path} is a user {name}, as the items of {self.base_path} are: rename it."
                )
                continue
            data, error = self._read(path)
            tenants[name] = TenantData(data, error, where=str(path), own=True)
        return Snapshot(base=base, tenants=tenants)

    def describe(self: "FileSource") -> str:
        paths = [p for p in (self.base_path, self.layer_path, self.directory) if p is not None]
        paths += self.tenant_paths
        return ", ".join(str(p) for p in paths)
