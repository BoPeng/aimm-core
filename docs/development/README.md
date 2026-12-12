# Writing plugins for aimm

aimm 1.0 is an engine with no marketplace, AI service or notification channel of its own. Each
of these is a plugin: a separate Python package that anyone can write and publish. This guide
is for people who want aimm to support another marketplace, AI service, notification channel
or email service.

| Guide | For |
| --- | --- |
| [marketplace.md](marketplace.md) | A marketplace: searching a website or an API, listings, sellers, locations. Start here; it has a complete example package. |
| [ai.md](ai.md) | An AI service that rates listings and writes the daily digest's summaries. |
| [notification.md](notification.md) | A push channel: a phone app, a chat service, a webhook. |
| [email.md](email.md) | An email channel: HTML messages and the full daily digest. |

The rest of this page covers what every plugin shares.

## What a plugin is

A plugin is a Python package that registers a class under an entry point group. aimm finds
the installed classes through the entry points, so a plugin never has to be listed anywhere in
aimm itself.

```toml
# pyproject.toml of the plugin
[project.entry-points."aimm_core.marketplaces"]
example = "aimm_example_marketplace:ExampleMarketplace"
```

The entry point's name (`example`) is the provider's name: the value a section uses to ask for
it (`market_type = "example"`), or the section's own name (`[marketplace.example]`).

| Group | Serves | The class is a subclass of | Type key |
| --- | --- | --- | --- |
| `aimm_core.marketplaces` | `[marketplace.<name>]` | `aimm_core.marketplaces.base.Marketplace` | `market_type` |
| `aimm_core.ai` | `[ai.<name>]` | `aimm_core.ai.AIBackend` | `provider` |
| `aimm_core.notification` | `[notification.<name>]` | `aimm_core.notification.NotificationConfig` | `type` |
| `aimm_core.email` | `[email.<name>]` | `aimm_core.notification.NotificationConfig`, with `section_kind = "email"` | `type` |
| `aimm_core.commands` | `aimm <command>` | a function, see [Command plugins](#command-plugins) | |

One package may register several entry points. aimm-openai registers `openai` and `deepseek`
(two `AIBackend` classes); aimm-email registers `gmail`, a subclass of aimm's own `smtp`
email provider; aimm-unitysvc registers an AI service, a channel and an email provider under
the same name, `unitysvc`.

### How aimm loads plugins

- A registry loads its entry points the first time it is read, never while aimm itself is
  imported. A plugin can therefore import anything from `aimm_core` at module
  level.
- A plugin that fails to import, or whose class is not a subclass of the group's base class,
  is left out with a warning. aimm keeps running; a section whose type key names it gets an
  error that says the plugin could not be loaded and why.
- `aimm --version` lists the version of every installed package that registers one of these
  entry points.

Keep imports of heavy dependencies (an SDK, Playwright) inside the methods that need them, as
aimm-anthropic does with `anthropic` in `connect`: every `aimm` command loads every plugin.

### How a section finds its provider

Every kind of section resolves its provider by the same rule (`plugins.Registry.resolve`):

1. its **type key**, if it sets one (`market_type`, `provider` or `type`). An unknown value is
   an error that names the installed providers;
2. otherwise its **name**, if a provider has that name (also tried in lower case);
3. otherwise, for `[email.*]` and `[notification.*]` only, the channel whose own options the section sets
   (see [notification.md](notification.md#how-a-section-finds-its-channel));
4. otherwise the **only** installed provider of the kind, or the one whose class sets
   `is_default = True` (if exactly one does).

```toml
[ai.anthropic]              # by name
[ai.fast]
provider = "openai"         # by type key: one plugin serves any number of sections
model = "gpt-4o-mini"

[marketplace.home]          # no type key, no provider named "home": the only (or default)
search_city = "houston"     # installed marketplace
```

## The configuration a plugin works with

A plugin defines the options of its sections as a dataclass; aimm reads the TOML, finds the
provider, and builds the dataclass with the section's values. You never parse TOML yourself.

### Files and layers

A tenant is one user with one configuration file. `aimm run alice.toml bob.toml` runs two
tenants over the base config `~/.aimm/config.toml`; `aimm run` alone runs the
base config as the only tenant. A tenant's configuration is built from three layers, later ones
winning (a table the next layer also has is refined key by key):

1. the plugins' built-in sections (`system_config_path`, below);
2. the base config: shared sections, e.g. `[ai.*]` with the host's key, `[monitor]`;
3. the tenant's file: its items, and what it adds or refines.

The base's `[monitor]` section limits what a tenant's file may set: `tenant_sections` (the kinds
of sections it may set) and `locked_keys` (options it may not set, as
`"<kind>.<name>.<option>"` patterns). With or without these limits, a tenant's file never sets a
secret, and has no `"${NAME}"` values (below): only the base config reads the environment.

### Sections

| Section | Who defines its options |
| --- | --- |
| `[marketplace.<name>]` | the marketplace's `config_class` |
| `[item.<name>]` | the item config class of each marketplace it is searched in |
| `[ai.<name>]` | the AI service's `config_class` |
| `[email.<name>]`, `[notification.<name>]` | the channel class itself (a dataclass) |
| `[user]` | aimm, plus the recipient fields of every installed channel |
| `[region.<name>]`, `[monitor]` | aimm |
| a table a plugin owns | the plugin (`owned_sections`, below) |

Every section may set `enabled = false` (the section is skipped) and `request` (free text
about what the user wants, never used at run time). An option a section's class does not have
is an error naming the section.

Each option is a dataclass field. After the values are set, aimm calls a method
`handle_<option>` for each field, in the order the fields are declared, if the class has one.
That is where a plugin checks and normalizes a value (a string into a list, a number into
range) and raises `ValueError` with a message for the user. Use `hilight(name)` from
`aimm_core.utils` for section names in messages; the log renders its markup.

### Secrets are `${VAR}` references

A string option (or a list of strings) whose whole value is `"${NAME}"` is read from the
environment variable `NAME` when the section is parsed (`request` excepted). An unset variable
gives `None`, with a warning. The expanded value is never written back to a file. Only the base
config may use this: the engine refuses a tenant file with such a value anywhere in it, in a
plugin's own table too.

Secrets (API keys, passwords, tokens) must only ever be written this way. The reasons:

- The configure chat (aimm-configure) writes configuration files with an AI model in the loop.
  It refuses to write a secret's value: only a `${VAR}` reference, and only in the base config.
  The model never sees a secret: tool results and errors have them taken out.
- A tenant's file may be written by a user of a hosted aimm. The engine refuses a tenant file
  that sets any secret, so credentials come only from the base config that the host controls.
- Configuration files get shared, pasted into issues and backed up. References keep the
  secrets in the environment.

aimm recognizes a secret **by its option name** (`utils.is_sensitive_key`): a name that
contains `password`, `token`, `api_key` or `secret`, or is exactly `username`, `api_secret`,
`cert_id` or `client_secret`. Name your secret options so they match, for example
`mypush_token` or `smtp_password`. The `secret` flag of `option_help` (below) only changes the
help text; it does not make aimm-configure or the engine treat the option as a secret.

A plugin may also read a default from an environment variable itself when the option is unset
(aimm-ebay reads `EBAY_APP_ID`; `AIConfig.api_key_env` does this for AI keys).

### Built-in sections and owned tables

Every provider class inherits these hooks from `aimm_core.plugins.Provider`:

| Hook | What it does |
| --- | --- |
| `system_config_path()` | A TOML file of built-in sections read before the user's files, e.g. `[region.*]` sections with the marketplace's location codes (a plugin can ship its own tables this way too). The user's values win. |
| `owned_sections` | Top-level tables the plugin owns, e.g. `("unitysvc",)` for aimm-unitysvc's `[unitysvc]`, or `("translation",)` for `[translation.<name>]` tables. Without an owner, a top-level table aimm does not know is an error. A plugin may not claim aimm's own kinds (`marketplace`, `item`, `user`, `ai`, `notification`, `region`, `monitor`). |
| `check_owned(name, value)` | Checks an owned table as it is in the files; raise `ValueError` if it is wrong. |
| `section_defaults(name, owned)` | Values a section of this provider gets unless it sets them, computed from the owned tables. aimm-unitysvc gives every `[ai.*]` and `[notification.*]` section of type `unitysvc` the `api_key` and `base_url` of its `[unitysvc]` table. |

## Provider instances at run time

- The engine makes one instance for each distinct section and shares it between the tenants
  whose sections are identical (same name, same options). A changed section gets a new
  instance; an instance no tenant uses any more is stopped (`stop()` for a marketplace).
- The engine runs on one asyncio loop, but plugin methods are plain synchronous code. The
  engine calls them in worker threads, one call at a time per instance, unless the class sets
  `thread_safe = True`. Blocking I/O (`requests`, `smtplib`, Playwright's sync API) is fine.
- Each instance gets `self.store`, a small key-value cache that aimm keeps for the plugin
  (see [marketplace.md](marketplace.md#the-plugins-own-state)). It is `None` outside an
  engine, and not yet set while `__init__` and `configure` run.
- A provider that needs something that lives as long as aimm runs (aimm-browser's shared
  Chromium) declares it with `resources()`: classes with a `name` class attribute, a `start()`
  and a `stop()`. When the engine makes an instance, it starts the resources the class
  declares (once per run: later instances get the same ones), hands the instance the pool with
  `use_resources(pool)`, and stops them all at shutdown. `pool.get(cls)` returns the started
  resource.
- A package that offers something to run whenever it is installed, with no config section
  (aimm-browser's Chromium), registers its resource class in the entry point group
  `aimm_core.resources`. The engine starts it when it opens, before any provider, and a
  provider that declares or asks for it gets the same instance. A resource that cannot be
  loaded or started is logged and left out; it never stops aimm. `start` must return quickly:
  start slow work in the background.
- `web_pages()` lists pages a provider adds to the web UI (aimm-browser's browser view); what
  a page is is defined by aimm-webui.

## Package layout

Name the package `aimm-<name>` and its module `aimm_<name>`. A typical plugin:

```
aimm-example-marketplace/
  pyproject.toml          # the dependency on aimm-core, and the entry point
  src/aimm_example_marketplace/
    __init__.py           # exports the provider class(es)
    config.py             # the option dataclasses
    marketplace.py        # the provider class
    guidance.py           # what the configure chat is told: help, playbooks, tools
  tests/
    test_marketplace.py
```

The `pyproject.toml` of [the example](https://github.com/BoPeng/aimm-core/blob/main/docs/development/examples/aimm-example-marketplace/pyproject.toml):

```toml
[project]
name = "aimm-example-marketplace"
version = "0.1.0"
description = "A toy marketplace for AI Marketplace Monitor: listings read from a JSON feed"
requires-python = ">=3.10"
license = { text = "AGPL-3.0-or-later" }
keywords = ["aimm-core", "aimm"]
dependencies = ["aimm-core>=0.1.0,<1", "requests>=2.30.0"]

# the plugin: the marketplace type "example" is served by this class
[project.entry-points."aimm_core.marketplaces"]
example = "aimm_example_marketplace:ExampleMarketplace"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[dependency-groups]
dev = ["pytest>=8", "pytest-asyncio>=1.1.0"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
```

- Depend on `aimm-core` with an upper bound on the major version (`<2`), and
  declare every library you import, even one the core happens to install (`requests`).
- The core is AGPL-3.0-or-later. A plugin chooses its own license; several first-party plugins
  are Apache-2.0.
- Users install a plugin next to aimm: `pip install aimm-<name>` from PyPI, or straight from
  a repository, `pip install git+https://github.com/<you>/aimm-<name>`. Nothing has to be
  registered with aimm.

### Developing against a checkout of the core

```bash
uv venv .venv
uv pip install -p .venv/bin/python --no-sources -e ../aimm-core -e . pytest pytest-asyncio
.venv/bin/python -m pytest
```

Installing the plugin (editable is fine) is what creates its entry points: a plugin that is
only on `PYTHONPATH` is not found.

## Testing

`aimm_core.testing` is the plugin SDK. It has fake providers for the parts of
aimm your plugin does not provide, so that a test can run the whole engine offline:

| Helper | What it is |
| --- | --- |
| `install_demo_providers(monkeypatch)` | Registers the three fakes below as `demo` for one pytest test. |
| `DemoMarketplace` | A marketplace that searches in-memory data: fill `results` (by phrase), `details` (by listing id) and `sellers`; read `calls`. |
| `DemoAI` | An AI service that answers from `answers` (texts or exceptions to raise), then `default_answer` (`"Rating 4: Good match."`); every request is in `requests`. |
| `DemoChannel` | A push channel (`demo_token` in the section, `demo_chat` in `[user]`) that records `sent` as (section, title, message) and `sent_to` as (demo_chat, title). |
| `MemoryStore` | Keeps the engine's data in memory: pass `store=MemoryStore()` to `Engine`. |
| `FakeClock` | A clock that moves only when told to (`Engine(clock=...)`). |
| `demo_listing(id, title, **fields)` | A `Listing` of the demo marketplace. |

An engine run in a test (from the example's tests):

```python
from aimm_core.engine import Engine, EngineOptions, MemorySource
from aimm_core.testing import MemoryStore, install_demo_providers

# no polling, short waits: the engine runs until it has nothing left to do
FAST = {"poll_interval": 0, "notify_settle": 0.005, "retry_delay": 0.005, "idle_wait": 0.02}

engine = Engine(MemorySource(config), EngineOptions(**FAST), store=MemoryStore())
await engine.start()
await engine.drain()   # until no job is left; raises TimeoutError otherwise
assert engine.errors == {}   # why a tenant's config was refused, by tenant
...
await engine.stop()
```

`MemorySource(base)` runs the base config as the tenant `default`; `MemorySource(base,
{"alice": {...}})` adds tenants. `engine.instances(cls)` returns the provider instances of a
class, and `iter_evaluations(engine.tenants["default"].store)` (from
`aimm_core.evaluations`) what aimm decided about each listing. Set
`use_images = false` in the AI section of a test, or the core downloads each listing's photo.

Run the configuration through `Config.from_dict(data)` (from `aimm_core.config`)
to test validation; `partial=True` accepts a config without marketplaces, items or a user.

## The configure chat and MCP

aimm-configure creates and edits configurations through a chat with an AI model and a set of
tools; aimm-mcp serves the same tools over MCP. A plugin teaches them about itself with class
methods that return plain data, so a plugin never imports aimm-configure:

| Hook | Read by aimm-configure as |
| --- | --- |
| `option_help()` | Help on each option: a string, or a mapping with `determine` (how to find the value), `format`, `default` (what happens when unset) and `secret`. For an option aimm already describes (`search_city`, `model`), your text is added to aimm's. |
| `playbook(kind)` | Text added to the chat's playbook for a kind of section: `"marketplace"`, `"item"`, `"ai"`, `"notification"`, `"user"`, `"region"`. A marketplace's playbook is read for every kind while the config has a section of it (e.g. how to write items for it); an AI service's for `"ai"`; a channel's for `"notification"` and `"user"`. Return `""` for the others. |
| `starter_config(...)` | The provider's section in a new configuration, as TOML. |
| `configure_tools(provider)` | Tools the chat (and MCP) offers as `<provider>.<name>`, see below. |
| marketplace only: `find_location`, `location_from_url`, `strict_locations` | Looking up `search_city` values, see [marketplace.md](marketplace.md#locations). |

A tool is a dict:

```python
{
    "name": "list_models",           # offered as "<provider>.list_models"
    "help": "The models the section's key may use, for the model option.",
    "args": {"match": "(optional) part of a model name"},
    "run": list_models,              # run(section, **args) -> plain data (JSON-able)
    "confirm": "",                   # optional: asked of the user before it runs
}
```

- `run(section, **args)` gets the values in effect of the section it works for (with the
  draft change, `section_defaults`, `${VAR}` references read from the environment, and for a
  channel the `[user]` values under the section's), plus the arguments the model gives.
- It runs in a thread, so it may use the network. It must not change the configuration: it
  finds values (a model name, a chat id, a location code) that the model then sets.
- Raise an exception with a message that says what to do; the model reads it. Secrets are
  taken out of results and errors before the model sees them, but do not put them there.
- A tool with an effect outside aimm (sending a test message) has a `confirm` text; the user
  is asked first.
- Tool names are unique per provider name: a plugin that registers an AI service and a channel
  under one name gives their tools different names.

## Command plugins

A package can add a subcommand to `aimm` by registering a function under
`aimm_core.commands`. aimm calls it with the parser's subparsers when it builds its
parser; the function adds its own parser and sets `func`, which `aimm` calls with the parsed
arguments and whose return value is the exit status. From aimm-webui, shortened:

```toml
[project.entry-points."aimm_core.commands"]
webui = "aimm_webui.cli:add_command"
```

```python
from aimm_core.cli import config_options, tenant_files


def add_command(commands: Any) -> None:
    sub = commands.add_parser("webui", help="run the monitor with its web UI")
    tenant_files(sub)      # FILE... as args.tenants
    config_options(sub)    # --config (args.layer) and --verbose
    sub.add_argument("--port", type=int, default=8467, help="the port")
    sub.set_defaults(func=webui_command)


def webui_command(args: argparse.Namespace) -> int:
    from .run import run   # import the heavy parts only when the command runs

    return run(args)
```

`aimm_core.cli` also has what a command that runs the engine needs:
`setup_logging(verbose, log_dir)`, `open_engine(args.path, args.tenants, logger,
**engine_options)` (the engine of the base config and tenant files, its database next to the
base config), and `run_engine(engine, *also)`, which runs the engine until SIGINT or SIGTERM
with other awaitables (a web server) beside it. A command whose function raises while being
added is skipped with a message; the other commands still work.

## Documenting a plugin

The documentation site of aimm, [ai-marketplace-monitor.readthedocs.io](https://ai-marketplace-monitor.readthedocs.io),
is built from the `docs/` folders of the packages. When the site is built, it takes the latest
release (`vX.Y.Z` tag) of each package listed in `docs/modular-repos.txt` of the
[ai-marketplace-monitor repository](https://github.com/BoPeng/ai-marketplace-monitor), so a
plugin is documented by:

- `docs/index.md`: a general description of the package: what it is, how to install it, and a
  "What it provides" list linking to the pages below.
- one page for each kind of plugin it provides, named after the entry point group:
  `marketplaces.md`, `ai.md`, `notification.md`, `email.md`, `commands.md` or `resources.md`. It
  has the setup, the options and what the configure chat can do for that kind. A package that
  provides several kinds has several pages.
- a short `README.md`: the description, how to install it, and a link to its page of the site.
  Put `Documentation = "https://ai-marketplace-monitor.readthedocs.io/en/latest/modular/<package>/index.html"`
  in `[project.urls]` of `pyproject.toml`.

Write links to the repository's own files as absolute URLs, since the pages are copied into the
site. What a package provides is read from its `aimm_core.*` entry points, so the site lists it
by feature without any further step. To have a plugin listed, open a pull request that adds it
to `docs/modular-repos.txt`.

## Releasing

The first-party plugins publish to PyPI when a GitHub release is created, with PyPI's trusted
publishing (register the repository and workflow as a trusted publisher on PyPI first). Their
`.github/workflows/release.yml`, shortened:

```yaml
name: release
on:
  release:
    types: [created]
permissions:
  id-token: write
  contents: read
jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: actions/setup-python@v7.0.0
        with:
          python-version: 3.12
      - run: pip install uv
      - run: uv build
      - uses: pypa/gh-action-pypi-publish@v1.14.2
```

Bump `version` in `pyproject.toml`, run the tests against the aimm version you declare, then
create the release `vX.Y.Z`. Tell users the package name; once it is installed, aimm finds it.
