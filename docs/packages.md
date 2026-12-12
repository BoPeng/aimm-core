# Packages and bundles

A ✓ marks a package that a bundle installs (see [Install](index.md#install)). The others are added by hand,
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

To write one, start with the [plugin developer guide](development/README.md): it explains
the plugin system, and has a guide for each kind, [marketplaces](development/marketplace.md)
(with a small working example to copy), [AI services](development/ai.md),
[notification channels](development/notification.md) and [email](development/email.md).

Each plugin also teaches the configure chat about itself: its options, what to do, and tools
that look values up for you (e.g. `ollama.list_models`, `telegram.find_chat_id`,
`ebay.check_credentials`).
