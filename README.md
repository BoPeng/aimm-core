# AI Marketplace Monitor

AI Marketplace Monitor (aimm) watches online marketplaces for the items you describe, has an AI
rate each listing it finds against what you want, and tells you about the good ones.

This package is the core: the AI evaluation workflow (searching, filtering, rating, deciding,
notifying, daily digests) and the interfaces its plugins implement. It has no marketplace, AI
service or notification channel of its own; those are plugins (below). It keeps its data in
SQLite.

## Install

Pick a bundle. Each one installs aimm with its web UI, configure chat and MCP server, and
the plugins in its column of the [table below](#packages):

| Bundle | Install | For |
| --- | --- | --- |
| **base** | `pip install "aimm-core[base]"` | the essentials: add the marketplaces, AI services and notification channels you want |
| **unitysvc** | `pip install "aimm-core[unitysvc]"` | AI, notifications and email through UnitySVC, with the key of the aimm-unitysvc app or one you made yourself |
| **community** | `pip install "aimm-core[community]"` | the AI services, email and notification channels that need only your own account or key |

Marketplaces are not part of a bundle. Add the ones you use, e.g. `pip install aimm-ebay`.
Any plugin can be added to any bundle the same way, and `aimm --version` lists what is
installed. (`aimm-core[ui]` is the earlier name of `base`.)

Or run it in Docker, with the web UI, where the web UI's **Settings > Plugins** installs and
removes plugins: see [aimm-docker](https://github.com/BoPeng/aimm-docker).

## Configuration files and accounts

- `~/.aimm/config.toml` is the configuration (`AIMM_HOME` sets another folder).
- `aimm run --config tom.toml` lays that file over it. The two are one configuration, of the
  **account** `tom`; without `--config` the account is `default`.
- Each account has its own database and log, `~/.aimm/tom.db` and `tom.log`, so
  `aimm run --config tom.toml` and `aimm run --config jen.toml` can run side by side.

## Users

An account notifies its users. None needs to be written: without a `[user]` section there is
one user, named after the account, who receives every email and notification section.

```toml
[user.jen]
email = "jen@example.com"

[user.bob]
telegram_chat_id = "123456"
notify_with = ["notification.telegram"]   # all sections if unset
remind = "3 days"                          # tell again if still for sale

[item.bike]
search_phrases = "road bike"
notify = ["jen"]                           # every user if unset
```

A plain `[user]` section holds the options of the account's own user. When there are
`[user.NAME]` sections, that user is added only if an item or marketplace names it in
`notify`.

## Email

aimm sends email through any SMTP server, with an `[email.<name>]` section:

```toml
[email.mail]
smtp_server = "smtp.example.com"
smtp_port = 587                       # the default; 465 for TLS from the start
smtp_username = "me@example.com"
smtp_password = "${SMTP_PASSWORD}"    # read from the environment
# digest_at = "08:00"                 # the daily digest by email

[user]
email = "me@example.com"              # or a list
```

Each alert is an HTML email with the listings and their photos, and a plain-text part. Plugins
add providers whose server and sign-in are known (below).

## Packages

A ✓ marks a package that a bundle installs (see [Install](#install)). The others are added by hand,
e.g. `pip install aimm-ebay`.

| Package | What it adds | base | unitysvc | community |
| --- | --- | :---: | :---: | :---: |
| **Interfaces** | | | | |
| [aimm-webui](https://github.com/BoPeng/aimm-webui) | `aimm webui`: the monitor with a web UI (listings, ratings, configuration, logs, plugins) | ✓ | ✓ | ✓ |
| [aimm-configure](https://github.com/BoPeng/aimm-configure) | `aimm configure`: edit the configuration in a chat with an AI, or by guided questions | ✓ | ✓ | ✓ |
| [aimm-mcp](https://github.com/BoPeng/aimm-mcp) | `aimm mcp`: an MCP server, so that Claude Code, Codex or another MCP client can configure aimm, read what it found and, at `/mcp` of the web UI, control the monitor | ✓ | ✓ | ✓ |
| **Marketplaces** | | | | |
| [aimm-ebay](https://github.com/unitysvc-labs/aimm-ebay) | eBay, through its Browse API (your own developer keys) |  |  |  |
| [aimm-browser](https://github.com/BoPeng/aimm-browser) | the shared browser that browser marketplaces use |  |  |  |
| **AI services** | | | | |
| [aimm-openai](https://github.com/BoPeng/aimm-openai) | OpenAI, DeepSeek, Gemini, and other OpenAI-compatible services |  |  | ✓ |
| [aimm-anthropic](https://github.com/BoPeng/aimm-anthropic) | Anthropic's Claude |  |  | ✓ |
| [aimm-ollama](https://github.com/BoPeng/aimm-ollama) | models you host yourself with Ollama: no account or key |  |  | ✓ |
| [aimm-ai-subscription](https://github.com/BoPeng/aimm-ai-subscription) | an AI command-line tool signed in with your subscription (e.g. Claude Code), instead of paying per token |  |  |  |
| [aimm-unitysvc](https://github.com/unitysvc-labs/aimm-unitysvc) | UnitySVC: AI (`balanced` and other tiers), notifications to many services, and email |  | ✓ |  |
| **Email** (`[email.*]` sections) | | | | |
| [aimm-email](https://github.com/BoPeng/aimm-email) | `[email.gmail]`, `[email.sohu]` and others: known providers' settings (any other SMTP server needs no plugin) |  |  | ✓ |
| **Notification channels** (`[notification.*]` sections) | | | | |
| [aimm-ntfy](https://github.com/BoPeng/aimm-ntfy) | ntfy push notifications, one per listing with its photo and buttons if you like |  |  | ✓ |
| [aimm-pushover](https://github.com/BoPeng/aimm-pushover) | Pushover |  |  | ✓ |
| [aimm-pushbullet](https://github.com/BoPeng/aimm-pushbullet) | Pushbullet |  |  | ✓ |
| [aimm-telegram](https://github.com/BoPeng/aimm-telegram) | Telegram |  |  | ✓ |

These are the plugins we know of. Anyone can write more: other marketplaces, AI services or
notification channels, or alternatives to the ones above. A plugin is a Python
package that registers its classes under aimm's entry points
(`aimm_core.marketplaces`, `.ai`, `.notification`, `.email`, `.commands`), so it
installs like any other, from PyPI (`pip install aimm-xxx`) or from GitHub (`pip install
git+https://github.com/someone/aimm-xxx`), and aimm finds it once it is installed.

To write one, start with the [plugin developer guide](docs/development/README.md): it explains
the plugin system, and has a guide for each kind, [marketplaces](docs/development/marketplace.md)
(with a small working example to copy), [AI services](docs/development/ai.md),
[notification channels](docs/development/notification.md) and [email](docs/development/email.md).

Each plugin also teaches the configure chat about itself: its options, what to do, and tools
that look values up for you (e.g. `ollama.list_models`, `telegram.find_chat_id`,
`ebay.check_credentials`).

## Use

```bash
aimm configure              # write ~/.aimm/config.toml in a chat
aimm run                    # monitor what it describes
aimm webui                  # the same, with a web UI
aimm run --config mine.toml   # config.toml with your own file over it
aimm check URL              # what aimm would decide about a listing
```

This repository is being built; see NOTICE.md for where it comes from.

## License

AGPL-3.0-or-later.
