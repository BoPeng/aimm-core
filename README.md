# AI Marketplace Monitor

AI Marketplace Monitor (aimm) watches online marketplaces for the items you describe, has an AI
rate each listing it finds against what you want, and tells you about the good ones.

This package is the core: the AI evaluation workflow (searching, filtering, rating, deciding,
notifying, daily digests) and the interfaces its plugins implement. It has no marketplace, AI
service or notification channel of its own; those are plugins (below). It keeps its data in
SQLite.

## Install

Install the core with a bundle of plugins:

```bash
pip install "ai-marketplace-monitor[community]"
```

| Bundle | What it installs |
| --- | --- |
| `[community]` | `[ui]`, eBay, the AI services (OpenAI, DeepSeek, Gemini, Anthropic, Ollama, a CLI on a subscription) and the channels (email, ntfy, Pushover, Pushbullet, Telegram) |
| `[unitysvc]` | `[ui]`, eBay, and UnitySVC for the AI, notifications and email |
| `[ui]` | the web UI, the configure chat and the MCP server |

Bundles combine (`"ai-marketplace-monitor[community,unitysvc]"`), and any plugin installs on
its own (`pip install aimm-telegram`); aimm finds the plugins that are installed. `aimm
--version` lists them.

Or run it in Docker, with the web UI, where the web UI's **Settings > Plugins** installs and
removes plugins: see [aimm-docker](https://github.com/BoPeng/aimm-docker).

## Packages

| Package | What it adds | Bundles |
| --- | --- | --- |
| **Interfaces** | | |
| [aimm-webui](https://github.com/BoPeng/aimm-webui) | `aimm webui`: the monitor with a web UI (listings, ratings, configuration, logs, plugins) | all |
| [aimm-configure](https://github.com/BoPeng/aimm-configure) | `aimm configure`: edit the configuration in a chat with an AI, or by guided questions | all |
| [aimm-mcp](https://github.com/BoPeng/aimm-mcp) | `aimm mcp`: an MCP server, so that Claude Code, Codex or another MCP client can configure aimm, read what it found and, at `/mcp` of the web UI, control the monitor | all |
| **Marketplaces** | | |
| [aimm-ebay](https://github.com/unitysvc-labs/aimm-ebay) | eBay, through its Browse API (your own developer keys) | community, unitysvc |
| [aimm-browser](https://github.com/BoPeng/aimm-browser) | the shared browser that browser marketplaces use | installed with them |
| **AI services** | | |
| [aimm-openai](https://github.com/BoPeng/aimm-openai) | OpenAI, DeepSeek, Gemini, and other OpenAI-compatible services | community |
| [aimm-anthropic](https://github.com/BoPeng/aimm-anthropic) | Anthropic's Claude | community |
| [aimm-ollama](https://github.com/BoPeng/aimm-ollama) | models you host yourself with Ollama: no account or key | community |
| [aimm-subscription](https://github.com/BoPeng/aimm-subscription) | an AI command-line tool signed in with your subscription (e.g. Claude Code), instead of paying per token | community |
| [aimm-unitysvc](https://github.com/unitysvc-labs/aimm-unitysvc) | UnitySVC: AI (`balanced` and other tiers), notifications to many services, and email | unitysvc |
| **Notification channels** | | |
| [aimm-email](https://github.com/BoPeng/aimm-email) | email over SMTP, and Gmail | community |
| [aimm-ntfy](https://github.com/BoPeng/aimm-ntfy) | ntfy push notifications, one per listing with its photo and buttons if you like | community |
| [aimm-pushover](https://github.com/BoPeng/aimm-pushover) | Pushover | community |
| [aimm-pushbullet](https://github.com/BoPeng/aimm-pushbullet) | Pushbullet | community |
| [aimm-telegram](https://github.com/BoPeng/aimm-telegram) | Telegram | community |

These are the plugins we know of. Anyone can write more: other marketplaces, AI services or
notification channels, or alternatives to the ones above. A plugin is a Python
package that registers its classes under aimm's entry points
(`ai_marketplace_monitor.marketplaces`, `.ai`, `.notification`, `.commands`), so it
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
aimm configure              # write ~/.ai-marketplace-monitor/config.toml in a chat
aimm run                    # monitor what it describes
aimm webui                  # the same, with a web UI
aimm run alice.toml bob.toml  # one user per file, each over config.toml
aimm check URL              # what aimm would decide about a listing
```

This repository is being built; see NOTICE.md for where it comes from.

## License

AGPL-3.0-or-later.
