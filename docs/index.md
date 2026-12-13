# AI Marketplace Monitor

AI Marketplace Monitor (aimm) watches online marketplaces for the items you describe, has an AI
rate each listing it finds against what you want, and tells you about the good ones.

This package is the core: the AI evaluation workflow (searching, filtering, rating, deciding,
notifying, daily digests) and the interfaces its plugins implement. It has no marketplace, AI
service or notification channel of its own; those are plugins. It keeps its data in
SQLite.

## Install

Pick a bundle. Each one installs aimm with its web UI, configure chat and MCP server, and
the plugins in its column of the [packages table](packages.md):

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

## Use

```bash
aimm configure              # write ~/.aimm/config.toml in a chat
aimm run                    # monitor what it describes
aimm webui                  # the same, with a web UI
aimm run --config mine.toml   # config.toml with your own file over it
aimm check URL              # what aimm would decide about a listing
```

This repository is being built; see NOTICE.md for where it comes from.

## More

- [Ways to run aimm](run.md): self-hosted with pip, Docker, and hosted for other people
- [Configuration, accounts, users and email](configuration.md)
- [Packages and bundles](packages.md): every plugin and the bundle that includes it
- [Plugin developer guide](development/README.md): write a marketplace, AI service, notification channel or email provider
