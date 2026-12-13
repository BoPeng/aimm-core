# AI Marketplace Monitor

AI Marketplace Monitor (aimm) watches online marketplaces for the items you describe, has an AI
rate each listing it finds against what you want, and tells you about the good ones.

This package is the core: the AI evaluation workflow (searching, filtering, rating, deciding,
notifying, daily digests) and the interfaces its plugins implement. It has no marketplace, AI
service or notification channel of its own; those are plugins. It keeps its data in
SQLite.

## Install

Pick a bundle. Each one installs aimm with its web UI, configure chat and MCP server, and
the plugins in its column of the [packages table](https://ai-marketplace-monitor.readthedocs.io/en/latest/modular/aimm-core/packages.html):

| Bundle | Install | For |
| --- | --- | --- |
| **base** | `pip install "aimm-core[base]"` | the essentials: add the marketplaces, AI services and notification channels you want |
| **unitysvc** | `pip install "aimm-core[unitysvc]"` | AI, notifications and email through UnitySVC, with the key of the aimm-unitysvc app or one you made yourself |
| **community** | `pip install "aimm-core[community]"` | the AI services, email and notification channels that need only your own account or key |

Marketplaces are not part of a bundle. Add the ones you use, e.g. `pip install aimm-ebay`.
Any plugin can be added to any bundle the same way, and `aimm --version` lists what is
installed. (`aimm-core[ui]` is the earlier name of `base`.)

Or run it in Docker, with the web UI, where the web UI's **Settings > Plugins** installs and
removes plugins: see [the Docker image](https://github.com/BoPeng/aimm-core/tree/main/docker).

## Ways to run aimm

- **Local, with pip**: `pip install "aimm-core[community]"`, then `aimm configure` and `aimm run` (or `aimm webui`). Python 3.10 or higher; the configuration is `~/.aimm/config.toml`.
- **Self-hosted, on a home lab or NAS**: aimm is **official** in Unraid's Community Applications, **community** in Portainer's community template collection, and installs from a **recipe** (a template file) on CasaOS and ZimaOS, Umbrel, Cosmos, TrueNAS SCALE, Synology, QNAP and Runtipi, where it is not in a store yet. The status of each is tracked in [issue 417](https://github.com/BoPeng/ai-marketplace-monitor/issues/417). Plugins are installed from the web UI.
- **Docker**: two images, and both install more plugins from the web UI's **Settings > Plugins**, with no rebuild: the generic image (`ghcr.io/bopeng/ai-marketplace-monitor`) will have the web UI, configure chat and MCP server once its modular release is published, and until then holds only the classic aimm 0.10 releases (the last is 0.10.17, which has the classic web UI); the UnitySVC image (`ghcr.io/unitysvc-labs/aimm-unitysvc`) adds UnitySVC, eBay and Facebook Marketplace. Copy `.env.example` to `.env` and run `docker compose up -d` with the [Compose files](https://github.com/unitysvc-labs/aimm-unitysvc/tree/main/docker-compose), then open <http://localhost:8467>.
- **Hosted by UnitySVC**: [UnitySVC runs aimm for you](https://unitysvc.com/services/labs/aimm-unitysvc), nothing to install: **$15 a month, about $0.50 a day, billed by the minute** while it runs, plus the AI at its own price. To run it for several users yourself: one engine with a configuration file for each user (`aimm run alice.toml bob.toml`), or one container for each user on a cluster.

Each is described, with the commands, in [Ways to run aimm](https://ai-marketplace-monitor.readthedocs.io/en/latest/modular/aimm-core/run.html).

## Documentation

Configuration, accounts, users, email, every package, and the plugin developer guide: **[aimm-core on the AI Marketplace Monitor documentation](https://ai-marketplace-monitor.readthedocs.io/en/latest/modular/aimm-core/index.html)**.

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
