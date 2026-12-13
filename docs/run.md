# Ways to run aimm

aimm runs locally on your own computer (with pip), self-hosted on a home lab or NAS, in Docker, or hosted by UnitySVC. To try it without installing anything, use [the hosted aimm on UnitySVC](#hosted-by-unitysvc). All of them use the same packages and the same configuration; they differ in who installs and runs them.

## Local, with pip

Install a bundle (see [Install](index.md#install)), add the marketplaces you use, and run it:

```bash
pip install "aimm-core[community]"   # or [base] or [unitysvc]
pip install aimm-ebay                # a marketplace; plugins are added the same way
aimm configure                       # write ~/.aimm/config.toml in a chat with an AI
aimm run                             # watch what the configuration describes
aimm webui                           # the same, with a web UI
```

It needs Python 3.10 or higher. The configuration is `~/.aimm/config.toml` (`AIMM_HOME` names another folder), and each account keeps its database and log next to it: see [Configuration, accounts, users and email](configuration.md). To update, run `pip install -U` with the same bundle.

## Self-hosted: home lab and NAS

aimm is meant to run around the clock on a home server or NAS, from the app store of your platform, or from a recipe where there is no store yet. Both install an image of the [Docker section](#docker), the web UI on port 8467 with a data folder at `/data`, and you add marketplaces, AI services and notification channels from **Settings > Plugins** in the web UI. The recipe of every platform sets the same things: the web UI's sign-in (the user `admin` and a generated password, in `webui-password` in the data folder), `PUID` and `PGID` where the platform has them, the time zone, and 1 GB of shared memory for the browser a marketplace plugin uses.

Each platform has one of three statuses:

- **Official**: aimm is listed in the platform's own app store.
- **Community**: aimm is listed in a store or collection that the community runs.
- **Recipe**: aimm is not in a store yet. You add it yourself from a recipe, the template file for that platform. Every platform here lets a user add an app this way, so a recipe works whatever the status of the store.

| Platform | Status | Install |
| --- | --- | --- |
| **Unraid** | Official | Community Applications, Unraid's app store. Recipe: [`unraid/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/unraid). |
| **Portainer** | Community | App Templates, with the URL of the community collection that lists aimm (Lissy93/portainer-templates); not in Portainer's own list. Recipe: [`portainer/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/portainer). |
| **CasaOS and ZimaOS** | Recipe | **App Store > Custom Install > Import**: [`casaos/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/casaos). Submitted to the official store (IceWhaleTech/CasaOS-AppStore#1079). |
| **Umbrel** | Recipe | [`umbrel/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/umbrel). Submitted to the official store (getumbrel/umbrel-apps#6175). |
| **Cosmos Cloud** | Recipe | Import the Compose file: [`cosmos/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/cosmos). Submitted to the official market (azukaar/cosmos-servapps-official#313). |
| **TrueNAS SCALE** | Recipe | Install via YAML: [`truenas/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/truenas). Proposed to the apps repository (truenas/apps#6044). |
| **Synology and QNAP** | Recipe | Container Manager or Container Station with the [Compose file](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/docker-compose). Neither has an app store for Docker apps. |
| **Runtipi** | Recipe | A custom app store: [`runtipi/`](https://github.com/BoPeng/ai-marketplace-monitor/tree/main/deploy/runtipi). No community store accepts outside submissions. |

The recipes were tried on CasaOS, Portainer, Umbrel, TrueNAS and Cosmos, but not yet on a real Unraid, Synology or QNAP host. [Issue 417](https://github.com/BoPeng/ai-marketplace-monitor/issues/417) tracks every platform; check it for what has been accepted since this page was written. The image is also on Docker Hub as `bopeng/ai-marketplace-monitor`, so that a NAS image search finds it. The recipes linked in the table, and the stores that list aimm, still install the classic image, `ghcr.io/bopeng/ai-marketplace-monitor`, which holds only the aimm 0.10 releases and has the classic web UI. The recipes for the modular image, `ghcr.io/bopeng/aimm`, are in [`docker/deploy/`](https://github.com/BoPeng/aimm-core/tree/main/docker/deploy) of aimm-core, for the same platforms. They are not in any store yet: add one by hand the way the table describes, and expect the stores to move to them as the submissions in [issue 417](https://github.com/BoPeng/ai-marketplace-monitor/issues/417) are updated.

## Docker

There are two images, and **both can install more plugins while they run**. Open the web UI, go to **Settings > Plugins**, and aimm lists its known packages with their latest versions on PyPI. Install one (an AI service, a notification channel, a marketplace), upgrade or uninstall it, or install a package that is not on PyPI from a URL such as `git+https://github.com/BoPeng/aimm-facebook`. aimm then restarts and loads it. You never rebuild the image to add a plugin. The page is in [the web UI's documentation](../aimm-webui/commands.md); outside Docker it only lists the packages, and you install them with pip.

| Image | What it has | Status |
| --- | --- | --- |
| **Generic**, `ghcr.io/bopeng/aimm` | aimm with its web UI, configure chat and MCP server, and what a browser marketplace needs (Chromium's libraries, a virtual display, and VNC in the web UI's Browser page for a login or a CAPTCHA). Everything else is installed from **Settings > Plugins**. | Published: `ghcr.io/bopeng/aimm:0.1.5` and `latest`, for amd64 and arm64, and every release of aimm-core adds a tag of its version. It is a new image, not the classic aimm's `ghcr.io/bopeng/ai-marketplace-monitor` (0.10 and earlier, with the classic web UI and no modular plugins), which keeps its own tags. Its [Dockerfile and Compose file](https://github.com/BoPeng/aimm-core/tree/main/docker) are in aimm-core. |
| **UnitySVC**, `ghcr.io/unitysvc-labs/aimm-unitysvc` | The same, with the UnitySVC AI, notifications and email, eBay and Facebook Marketplace already installed. | Published. |

To try the generic image, run it with a data folder and open <http://localhost:8467>:

```bash
docker run -d --name aimm -p 8467:8467 -v "$HOME/.aimm-docker:/data" -e PUID=$(id -u) -e PGID=$(id -g) ghcr.io/bopeng/aimm:latest
```

The [Docker README](https://github.com/BoPeng/aimm-core/tree/main/docker) of aimm-core has its Compose file and settings. Or run either image with Docker Compose, mapping port 8467 and a data folder (`/data` in the container), which holds the configuration, the database and the logs. For the UnitySVC image, use the Compose files in the [`docker-compose/`](https://github.com/unitysvc-labs/aimm-unitysvc/tree/main/docker-compose) folder of aimm-unitysvc:

```bash
cp .env.example .env && chmod 600 .env   # then edit .env: your keys and settings
docker compose up -d
```

Open <http://localhost:8467>. Without a Facebook login in `.env`, sign in as `admin`, with the password that the container generates in `data/webui-password`. The configure chat runs in the container:

```bash
docker compose exec aimm aimm configure
```

An MCP client such as Claude Code or Codex connects at `http://localhost:8467/mcp` with the token in `data/mcp-token`. The [aimm-unitysvc documentation](../aimm-unitysvc/index.md) has the details of the UnitySVC image: the two configuration files, Traefik, and building the image yourself. To update the image, pull the newer one and recreate the container. Plugins are installed inside the container, not in the data folder, so a recreated container has only the plugins of its image: install the others again from **Settings > Plugins** (your configuration and data are kept in the data folder).

## Hosted by UnitySVC

The quickest way to try or use aimm: [UnitySVC runs it for you](https://unitysvc.com/services/labs/aimm-unitysvc), in a container of its own with its own HTTPS address. You fund a UnitySVC wallet, enroll with your Facebook login (the same username and password sign you in to your instance's web UI), and describe what you are looking for in the configure chat or the config editor. aimm searches eBay and Facebook Marketplace on a schedule, an AI rates each new listing, and you are notified of the good ones.

- **Cost.** The instance is **$15 a month, about $0.50 a day**, billed by the minute while it runs, so stop it when you are not searching. A heavier **pro** channel (two cores, 4 GiB) is $30 a month. The AI that rates the listings and the notifications are billed to your UnitySVC account at each service's price (the platform's balanced model by default), or free of UnitySVC's charge if you use your own provider key; a single `msg-to-*` notification channel, such as `msg-to-discord`, is free.
- **Nothing to install.** UnitySVC gives the instance its own API key for the AI, notifications and email, with the access you approve when you enroll. Its image is the UnitySVC image of the [Docker section](#docker), so you can also install more plugins from its web UI.
- **Limits.** It is for personal, non-commercial use, and scheduled searches are at least 30 minutes apart (you can search now at any time). Facebook's terms govern your account.

The [service page](https://unitysvc.com/services/labs/aimm-unitysvc) has the steps and a support room with the seller.

## Running aimm for other people

To run aimm yourself for several users, each with a configuration of their own:

- **One engine for many users.** `aimm run alice.toml bob.toml` runs one tenant for each file, over the base configuration `~/.aimm/config.toml`. The base holds what is shared, such as the AI and the notification channel (with aimm-unitysvc: `[unitysvc]`, `[ai.unitysvc]` and `[notification.unitysvc]`), and its `[monitor]` section limits what a user's file may set. aimm rejects a secret in a user's file, so a user cannot set a key. See the [plugin developer guide](development/README.md#files-and-layers).
- **One container per user, on a cluster.** Each container of the aimm-unitysvc image gets the user's own settings: port `8467` (HTTP: put TLS in front, and keep the `Host` header), a persistent volume at `/data`, the user's Facebook login (which is also the web UI's sign-in) and `UNITYSVC_API_KEY`, so that AI and notifications are made for and billed to that user's account. Chromium needs memory and a `/dev/shm` larger than Docker's 64 MB. The table of settings is in the [aimm-unitysvc documentation](https://github.com/unitysvc-labs/aimm-unitysvc/blob/main/docker-compose/README.md#on-a-cluster).
