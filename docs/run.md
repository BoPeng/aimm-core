# Ways to run aimm

aimm runs in three ways: on your own machine, in Docker, and hosted for other people. They use the same packages and the same configuration; they differ in who installs and runs them.

## Self-hosted, with pip

Install a bundle (see [Install](index.md#install)), add the marketplaces you use, and run it:

```bash
pip install "aimm-core[community]"   # or [base] or [unitysvc]
pip install aimm-ebay                # a marketplace; plugins are added the same way
aimm configure                       # write ~/.aimm/config.toml in a chat with an AI
aimm run                             # watch what the configuration describes
aimm webui                           # the same, with a web UI
```

It needs Python 3.10 or higher. The configuration is `~/.aimm/config.toml` (`AIMM_HOME` names another folder), and each account keeps its database and log next to it: see [Configuration, accounts, users and email](configuration.md). To update, run `pip install -U` with the same bundle.

## Docker

The image of aimm for UnitySVC, `ghcr.io/unitysvc-labs/aimm-unitysvc`, is aimm with its web UI, configure chat and MCP server, the UnitySVC AI, notifications and email, eBay, and Facebook Marketplace with the browser it needs (Chromium on a virtual display, shown on the web UI's Browser page for a login or a CAPTCHA). It uses the Compose files in the [`docker-compose/`](https://github.com/unitysvc-labs/aimm-unitysvc/tree/main/docker-compose) folder of aimm-unitysvc:

```bash
cp .env.example .env && chmod 600 .env   # then edit .env: your keys and settings
docker compose up -d
```

Open <http://localhost:8467>. Without a Facebook login in `.env`, sign in as `admin`, with the password that the container generates in `data/webui-password`. The configuration and the database are in `./data`, and the configure chat runs in the container:

```bash
docker compose exec aimm aimm configure
```

An MCP client such as Claude Code or Codex connects at `http://localhost:8467/mcp` with the token in `data/mcp-token`. The [aimm-unitysvc documentation](../aimm-unitysvc/index.md) has the details: the two configuration files, Traefik, and building the image yourself. To update, pull the newer image and recreate the container.

A general image without UnitySVC, with the web UI and with plugins installed from its Settings page, is not published yet.

## Hosted: aimm for other people

One person or organization runs aimm for several users, each with a configuration of their own.

- **One engine for many users.** `aimm run alice.toml bob.toml` runs one tenant for each file, over the base configuration `~/.aimm/config.toml`. The base holds what is shared, such as the AI and the notification channel (with aimm-unitysvc: `[unitysvc]`, `[ai.unitysvc]` and `[notification.unitysvc]`), and its `[monitor]` section limits what a user's file may set. aimm rejects a secret in a user's file, so a user cannot set a key. See the [plugin developer guide](development/README.md#files-and-layers).
- **One container per user, on a cluster.** Each container of the aimm-unitysvc image gets the user's own settings: port `8467` (HTTP: put TLS in front, and keep the `Host` header), a persistent volume at `/data`, the user's Facebook login (which is also the web UI's sign-in) and `UNITYSVC_API_KEY`, so that AI and notifications are made for and billed to that user's account. Chromium needs memory and a `/dev/shm` larger than Docker's 64 MB. The table of settings is in the [aimm-unitysvc documentation](https://github.com/unitysvc-labs/aimm-unitysvc/blob/main/docker-compose/README.md#on-a-cluster).
