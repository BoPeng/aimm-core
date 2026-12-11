"""Plugins: the providers of each kind of config section, found through entry points.

aimm's core is vendor-neutral. Every kind (family) of section that names a service is
served by plugins, each a package that registers a class under the family's entry point
group, with the provider's name as the entry point's name::

    [project.entry-points."aimm_core.ai"]
    myai = "aimm_myai:MyAIBackend"

The families, each with its entry point group, the option naming a section's provider (its
type key) and the class a provider is:

- ``[marketplace.<name>]``: ``aimm_core.marketplaces``, ``market_type``,
  a ``Marketplace`` (``marketplaces.base``);
- ``[ai.<name>]``: ``aimm_core.ai``, ``provider``, an ``AIBackend`` (``ai``);
- ``[email.<name>]``: ``aimm_core.email``, ``type``, a channel (a ``NotificationConfig``)
  whose ``section_kind`` is ``"email"``;
- ``[notification.<name>]``: ``aimm_core.notification``, ``type``, a channel:
  a ``NotificationConfig`` subclass (``notification``);
- ``[storage.<name>]``: ``aimm_core.store``, ``provider``, a ``Store``
  (``store``): where the engine keeps its data (SQLite by default).

Every family finds the provider of a section the same way (``Registry.resolve``): the
section's type key if it sets one; otherwise the section's name, if that names an installed
provider; otherwise, where the family allows it, the provider the section's options belong to,
or the only (or default) installed provider. So ``[ai.myai]`` and ``[ai.mine] provider =
"myai"`` are both served by the ``myai`` plugin, and one plugin serves any number of sections.

Besides serving sections, every provider class (``Provider``, a base of each family's class) may
add to the config: built-in sections read before the user's files (``system_config_path``), and
top-level tables of its own (``owned_sections``), which aimm hands to it without interpreting
them (``check_owned``, ``section_defaults``).

The engine makes one instance of a provider for each identical section, shared by every
tenant whose config has it, and gives it the shared area of its store (``store``): a
``StoreScope`` with a synchronous API, for the provider's caches and state. It calls the
instance's methods in worker threads, one call at a time unless the class is ``thread_safe``.

A provider may also need something that lives as long as aimm runs rather than one section,
such as aimm-browser's shared Chromium: a resource (``Resource``). It declares the resources
it needs (``resources``), and is handed the pool they live in (``use_resources``); the pool
(``ResourcePool``) starts each the first time it is asked for, and stops them all at
shutdown. aimm knows nothing about what a resource is. A package can also register a resource
that needs no provider (entry point group ``aimm_core.resources``): the engine starts it when it
opens, so it runs whenever the package is installed, and providers use it through the pool as
any other. Pages a provider adds to the web UI are declared the same way (``web_pages``).

Plugins are loaded the first time a registry is read, never while aimm itself is imported, so a
plugin can import anything from aimm. A plugin that cannot be loaded is reported (``errors``)
and left out; it never stops aimm.
"""

import threading
import warnings
from importlib.metadata import entry_points
from logging import Logger
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    ClassVar,
    Dict,
    Iterator,
    List,
    Mapping,
    Protocol,
    Sequence,
    Tuple,
    Type,
    TypeVar,
    runtime_checkable,
)

from .utils import hilight

# the entry point group of resources that start with the engine, whatever providers are configured
RESOURCES_GROUP = "aimm_core.resources"

if TYPE_CHECKING:
    from .store import StoreScope

__all__ = [
    "RESOURCES_GROUP",
    "Provider",
    "Registry",
    "Resource",
    "ResourcePool",
    "provider_classes",
    "registries",
    "registry",
]

T = TypeVar("T")


@runtime_checkable
class Resource(Protocol):
    """Something providers share for as long as aimm runs, e.g. a browser.

    A resource class has a ``name``, unique among resources (e.g. "aimm-browser.chromium"),
    and can be made without arguments. ``start`` gets it ready; it may also wait until the
    resource is first used. ``stop`` releases it, and must not raise if it was never used.
    """

    name: ClassVar[str]

    def start(self: "Resource") -> None: ...

    def stop(self: "Resource") -> None: ...


R = TypeVar("R", bound=Resource)


class ResourcePool:
    """The resources of one aimm run, by name: each started when first asked for.

    The engine owns one and stops it at shutdown. There is no pool of the process: two pools
    never share a resource.
    """

    def __init__(self: "ResourcePool", logger: Logger | None = None) -> None:
        self.logger = logger
        # the started resources, in the order they were started
        self._started: Dict[str, Resource] = {}
        self._lock = threading.Lock()

    def get(self: "ResourcePool", cls: Type[R]) -> R:
        """The resource named ``cls.name``, made and started if this is the first time.

        Raises TypeError if a resource of another class was started under this name.
        """
        with self._lock:
            resource = self._started.get(cls.name)
            if resource is None:
                resource = cls()
                resource.start()  # not recorded if it fails: the next get tries again
                self._started[cls.name] = resource
        if not isinstance(resource, cls):
            raise TypeError(
                f"Resource {cls.name} was started as {type(resource).__name__}, not {cls.__name__}."
            )
        return resource

    def __contains__(self: "ResourcePool", name: object) -> bool:
        """Whether a resource of this name has been started."""
        with self._lock:
            return name in self._started

    def provide(self: "ResourcePool", provider: "Provider") -> None:
        """Start the resources a provider declares, and hand it the pool."""
        for cls in type(provider).resources():
            self.get(cls)
        provider.use_resources(self)

    def start_installed(self: "ResourcePool") -> None:
        """Start the resources that installed packages register (``RESOURCES_GROUP``).

        A resource that cannot be loaded or started is reported and left out: it never stops
        aimm. One that failed to start is tried again when a provider asks for it (``get``).
        """
        for entry in entry_points(group=RESOURCES_GROUP):
            try:
                self.get(entry.load())
            except Exception as e:
                message = f"The {entry.name} resource ({entry.value}) cannot be started: {e}"
                if self.logger:
                    self.logger.warning(message)
                else:
                    warnings.warn(message, stacklevel=2)

    def stop_all(self: "ResourcePool") -> None:
        """Stop every started resource, the last started first.

        One that fails to stop is logged, and the others are still stopped.
        """
        with self._lock:
            resources = list(self._started.values())
            self._started.clear()
        for resource in reversed(resources):
            try:
                resource.stop()
            except Exception as e:
                if self.logger:
                    self.logger.warning(f"Resource {resource.name} did not stop cleanly: {e}")


class Provider:
    """What a provider class of any family may add to the config besides its sections.

    A base class of ``Marketplace``, ``AIBackend`` and ``NotificationConfig``.
    Each hook has a neutral default; a plugin overrides the ones it needs.
    """

    # whether the engine may call an instance's methods from several threads at once; if not,
    # it calls them one at a time
    thread_safe: ClassVar[bool] = False
    # the shared area of the engine's store, set on each instance the engine makes: public
    # listing data and the plugin's own state. None outside an engine (nothing is cached).
    store: "StoreScope | None" = None

    # top-level tables of the config that belong to this provider's plugin, e.g. ("mine",) for
    # a [mine] table, or [mine.<name>] tables. aimm accepts them without interpreting them:
    # it checks them with ``check_owned`` and hands them to ``section_defaults``; the
    # parsed config keeps them as they are (``Config.owned``). Several classes of one plugin
    # may own the same table.
    owned_sections: ClassVar[Tuple[str, ...]] = ()

    @classmethod
    def system_config_path(cls: Type["Provider"]) -> "Path | None":
        """A TOML file of built-in sections (e.g. regions), read before the user's files.

        The user's sections win over them.
        """
        return None

    @classmethod
    def check_owned(cls: Type["Provider"], name: str, value: Any) -> None:
        """Check the owned table ``name`` (as in the files); raise ValueError if it is wrong.

        Called once for each owned table that the config has, for each distinct check.
        """

    @classmethod
    def section_defaults(
        cls: Type["Provider"], name: str, owned: Mapping[str, Any]
    ) -> Dict[str, Any]:
        """Values a section ``name`` of this provider has unless it sets them.

        ``owned`` are the config's owned tables by name (as in the files), e.g. a table of
        settings shared by every section of the plugin. A value is not used where the section
        sets the option.
        """
        return {}

    # --- what a provider needs, or adds, while aimm runs ----------------------------------------

    @classmethod
    def resources(cls: Type["Provider"]) -> "Sequence[Type[Resource]]":
        """The resources this provider uses, e.g. aimm-browser's shared Chromium.

        The pool of the run starts each when it is first needed (``ResourcePool.provide``),
        and stops them at shutdown.
        """
        return ()

    def use_resources(self: "Provider", pool: ResourcePool) -> None:
        """Receive the pool of this run, to ``get`` the resources it declares when needed.

        Called on a provider instance once it is created; nothing by default.
        """

    @classmethod
    def web_pages(cls: Type["Provider"]) -> Sequence[Any]:
        """Pages this provider adds to the web UI, e.g. aimm-browser's browser view.

        What a page is will be defined by aimm-webui, which reads them; aimm itself does not.
        None by default.
        """
        return ()


class Registry(Dict[str, Type[T]]):
    """The installed providers of a family by name, loaded from entry points when first read.

    Built-in providers (``builtins``) come first; a plugin of the same name is ignored. Tests
    add their own with ``monkeypatch.setitem``, which also comes before the plugins.
    """

    def __init__(
        self: "Registry",
        group: str,
        base: type,
        *,
        section: str,
        type_key: str,
        label: str,
        noun: str,
        nouns: str,
        builtins: Mapping[str, type] | None = None,
        detect: Callable[["Registry", Mapping[str, Any]], List[str]] | None = None,
        packages: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__()
        # the entry point group, and the class every provider must be a subclass of
        self.group = group
        self.base = base
        # the sections the family serves ("ai" for [ai.<name>]), and the option naming a
        # section's provider
        self.section = section
        self.type_key = type_key
        # how messages name a section ("AI service"), a provider and the providers
        self.label = label
        self.noun = noun
        self.nouns = nouns
        # the providers a section's options belong to, for a section that names none
        self.detect = detect
        # the packages of providers that are not in aimm-<provider>
        self.packages = dict(packages or {})
        # plugins that could not be loaded: name -> the error
        self.errors: Dict[str, str] = {}
        self._loaded = False
        for name, cls in (builtins or {}).items():
            dict.__setitem__(self, name, cls)

    def _load(self: "Registry") -> None:
        if self._loaded:
            return
        self._loaded = True
        for entry in entry_points(group=self.group):
            if dict.__contains__(self, entry.name):
                continue
            try:
                cls = entry.load()
            except Exception as e:  # a broken plugin must not stop aimm
                self.errors[entry.name] = f"{type(e).__name__}: {e}"
                warnings.warn(
                    f"The {entry.name} {self.noun} plugin ({entry.value}) cannot be loaded: {e}",
                    stacklevel=2,
                )
                continue
            if not (isinstance(cls, type) and issubclass(cls, self.base)):
                self.errors[entry.name] = f"{entry.value} is not a {self.base.__name__} class"
                continue
            dict.__setitem__(self, entry.name, cls)

    def __getitem__(self: "Registry", key: str) -> Type[T]:
        """The provider of a name, loading the plugins first."""
        self._load()
        return dict.__getitem__(self, key)

    def __contains__(self: "Registry", key: object) -> bool:
        """Whether a provider is installed, loading the plugins first."""
        self._load()
        return dict.__contains__(self, key)

    def __iter__(self: "Registry") -> Iterator[str]:
        """The names of the providers, loading the plugins first."""
        self._load()
        return dict.__iter__(self)

    def __len__(self: "Registry") -> int:
        """The number of providers, loading the plugins first."""
        self._load()
        return dict.__len__(self)

    def __repr__(self: "Registry") -> str:
        """The providers, loading the plugins first."""
        self._load()
        return dict.__repr__(self)

    def get(self: "Registry", key: str, default: Any = None) -> Any:
        self._load()
        return dict.get(self, key, default)

    def keys(self: "Registry") -> Any:
        self._load()
        return dict.keys(self)

    def values(self: "Registry") -> Any:
        self._load()
        return dict.values(self)

    def items(self: "Registry") -> Any:
        self._load()
        return dict.items(self)

    # --- which provider serves a section ------------------------------------------------------

    def default(self: "Registry") -> str | None:
        """The provider of a section that names none.

        The only installed provider, or the one that declares itself the default
        (``is_default``); None if neither is unique.
        """
        if len(self) == 1:
            return next(iter(self))
        defaults = [n for n, c in self.items() if getattr(c, "is_default", False)]
        return defaults[0] if len(defaults) == 1 else None

    def missing_message(self: "Registry") -> str:
        """What to tell a user whose aimm has no provider of this family."""
        broken = "".join(
            f" The {name} plugin failed to load: {e}." for name, e in self.errors.items()
        )
        return (
            f"No {self.noun} is installed. {self.nouns.capitalize()} are plugins: install one "
            f"(pip install aimm-<{self.noun.lower().replace(' ', '-')}>)." + broken
        )

    def unknown_message(self: "Registry", name: str, provider: str) -> str:
        """What to tell a user whose section names a provider that is not installed."""
        what = f"{self.label} {hilight(name)}: {self.type_key} {provider!r}"
        if provider in self.errors:
            return f"{what} could not be loaded: {self.errors[provider]}."
        if not len(self):
            return f"{what} is not installed. {self.missing_message()}"
        install = (
            f"Install its plugin (pip install {self.packages.get(provider, f'aimm-{provider}')})."
        )
        return (
            f"{what} is not installed; the installed {self.nouns} are {', '.join(self)}. {install}"
        )

    def resolve(
        self: "Registry", name: str, section: Mapping[str, Any], check: bool = True
    ) -> str | None:
        """The provider of a section ``name`` with the options ``section``, as in the file.

        Its type key if it sets one; otherwise its name, if that names an installed provider;
        otherwise the provider its options belong to (``detect``), if exactly one; otherwise
        the default provider (``default``).

        Raises ValueError if the section names a provider that is not installed (unless
        ``check`` is False), or if it has none.
        """
        provider = section.get(self.type_key)
        if provider is not None and provider != "":
            if not isinstance(provider, str):
                raise ValueError(f"{self.label} {hilight(name)} {self.type_key} must be a string.")
            provider = provider.strip().lower()
            if check and provider not in self:
                raise ValueError(self.unknown_message(name, provider))
            return provider
        if name in self:
            return name
        if name.lower() in self:
            return name.lower()
        if self.detect is not None:
            found = self.detect(self, section)
            if len(found) == 1:
                return found[0]
        default = self.default()
        if default is not None:
            return default
        if not len(self):
            raise ValueError(f"{self.label} {hilight(name)}: {self.missing_message()}")
        raise ValueError(
            f"{self.label} {hilight(name)} must set {self.type_key} to one of "
            f"{', '.join(self)}."
        )


def registries() -> Dict[str, Registry]:
    """The registry of each family, by the kind of section it serves ("ai", ...)."""
    # imported here: the families import this module
    from .ai import supported_ai_backends
    from .channels import supported_channels, supported_emails
    from .marketplaces import supported_marketplaces
    from .store import supported_stores

    found: List[Registry] = [
        supported_marketplaces,  # type: ignore[list-item]
        supported_ai_backends,
        supported_channels,
        supported_emails,
        supported_stores,
    ]
    return {r.section: r for r in found}


def registry(kind: str) -> Registry:
    """The registry of a kind of sections: "marketplace", "ai", "notification", "email" or "storage"."""
    found = registries()
    if kind not in found:
        raise ValueError(f"There are no {kind} plugins.")
    return found[kind]


def provider_classes() -> List[Type[Provider]]:
    """Every installed provider class of every family, each once, in registry order."""
    found: Dict[type, None] = {}
    for reg in registries().values():
        for cls in reg.values():
            found.setdefault(cls, None)
    return [cls for cls in found if issubclass(cls, Provider)]
