# App store files

Templates for self-hosted platforms that install this repository's Docker image of the modular aimm, `ghcr.io/bopeng/ai-marketplace-monitor` (the image name of classic aimm 0.10, so that the stores that list aimm keep working). Progress of each store is tracked in [BoPeng/ai-marketplace-monitor#417](https://github.com/BoPeng/ai-marketplace-monitor/issues/417). For Docker Compose without an app store, see [`compose.yaml`](../compose.yaml) and the [Docker README](../README.md).

| Folder | Platform | Image tag |
| --- | --- | --- |
| [`unraid/`](unraid/) | Unraid Community Applications | `latest` |
| [`casaos/AIMarketplaceMonitor/`](casaos/AIMarketplaceMonitor/) | CasaOS and ZimaOS App Store | pinned |
| [`portainer/`](portainer/) | Portainer app templates | `latest` |
| [`umbrel/ai-marketplace-monitor/`](umbrel/ai-marketplace-monitor/) | Umbrel App Store | pinned by digest |
| [`runtipi/ai-marketplace-monitor/`](runtipi/ai-marketplace-monitor/) | Runtipi community stores | pinned |
| [`truenas/ai-marketplace-monitor/`](truenas/ai-marketplace-monitor/) | TrueNAS SCALE apps (community train) | pinned by digest |
| [`cosmos/AI-Marketplace-Monitor/`](cosmos/AI-Marketplace-Monitor/) | Cosmos Cloud servapps market | `latest` |

The pinned templates name the first release of this image, `1.0.0`, which does not exist yet. Until a release pushes the image (see the `docker` workflow), the pinned templates cannot be installed; after it, pin each to the released version (and, for Umbrel and TrueNAS, its digest) by hand.

## What every template sets

The image is aimm's core with its web UI, its configure chat and its MCP server. Marketplaces, AI services and notification channels are plugins: the web UI's **Settings > Plugins** installs them in the container (`AIMM_DOCKER=1` allows it), and supervisord starts aimm again to load them. So the templates ask for no marketplace or AI credentials. They set:

- the web UI on port **8467**; it also serves MCP at `/mcp`, with the bearer token in `mcp-token` in the data folder;
- the data folder mounted at **`/data`**: `config.toml`, the users' files, the cache, the logs, `webui-password` and `mcp-token`;
- **`PUID`/`PGID`** where the platform has a convention for them (the image's default is 1000:1000). The container starts as root, gives that user `/data` and aimm's installation (`/opt/aimm`, so that plugins can be installed), and then runs everything as that user. Do not start it with `user:` / `--user` set to another user than 1000:1000: it then runs, but cannot install plugins, because aimm's installation belongs to 1000:1000;
- the web UI's sign-in: the username `admin` (`AIMM_WEBUI_USERNAME`) and the password `AIMM_WEBUI_PASSWORD` or, when that is empty, the one aimm generates in `webui-password` in the data folder. Behind a reverse proxy that signs users in, `AIMM_WEBUI_AUTH` (`proxy`, `authelia`, `authentik`, `cloudflare`) and its settings replace it; see the aimm-webui README;
- `TZ`, for the daily digest, where the platform does not pass it itself;
- 1 GB of shared memory (`shm_size`) where the platform allows it, for Chromium, which a browser marketplace plugin uses (Portainer and Cosmos have no such setting);
- nothing for the health check: the image checks `/api/health` itself (TrueNAS, which defines its own, uses the same).

The API keys of the plugins can go in the configure chat or the config editor, or be passed as variables and referred to in `config.toml` as `${NAME}` (Unraid, CasaOS, TrueNAS and Portainer let you add variables).

Compared to the 0.10 templates, the Facebook username and password, the UnitySVC API key of 0.10's default configuration and the `facebook` sign-in mode are gone: Facebook is a plugin now, and nothing is configured until you install plugins.

## Unraid

[`unraid/ai-marketplace-monitor.xml`](unraid/ai-marketplace-monitor.xml) uses Unraid's conventions: `PUID=99`, `PGID=100` and data in `/mnt/user/appdata/ai-marketplace-monitor`. Unraid sets `TZ` itself. `--shm-size=1g` is in the extra parameters, and the web UI password is a masked field.

Until it is listed in Community Applications, install it by hand: copy the file to `/boot/config/plugins/dockerMan/templates-user/my-ai-marketplace-monitor.xml` on the Unraid server, then choose it in **Docker › Add Container › Template**.

To list it, use the current [Community Apps submission portal](https://ca.unraid.net/submit), not the older forum-only submission procedure:

1. Publish the template from a public repository with an OSI-approved root `LICENSE` and a root `ca_profile.xml` with the required non-empty profile, so that its `TemplateURL`, icon and documentation links resolve. The `TemplateURL` names this repository, which must then be public; the 0.10 repository has the profile.
2. Test the template on an Unraid host: installation, web UI sign-in, installing a plugin from **Settings > Plugins**, persisted configuration, restart and image updates. Record the results in #417.
3. Sign in with an Unraid account, enter the public repository in the submission flow, run **Validate** and **Scan**, and inspect the listing preview. Fix any scan findings before submitting.
4. Complete submission and track review/listing in #417. Keep the XML and profile current as the app changes.

See the [submission requirements](https://ca.unraid.net/submit/help) and [XML reference](https://ca.unraid.net/submit/help/repository-xml).

## CasaOS / ZimaOS

[`casaos/AIMarketplaceMonitor/docker-compose.yml`](casaos/AIMarketplaceMonitor/docker-compose.yml) follows the [CasaOS App Store](https://github.com/IceWhaleTech/CasaOS-AppStore) format: CasaOS passes `$PUID`, `$PGID` and `$TZ`, and keeps the data in `/DATA/AppData/$AppID/data`.

Until it is in the store, install it with **App Store › Custom Install › Import** and paste the file. Set `AIMM_WEBUI_PASSWORD`, or leave it empty and read the generated password in `webui-password` in the app's data folder with the Files app.

To submit it, copy the folder to `Apps/AIMarketplaceMonitor/` of a fork of the CasaOS App Store, add `icon.png`, `screenshot-1.png` and `thumbnail.png`, point `icon`, `thumbnail` and `screenshot_link` at those files in the store repository, and run the store's current v2 build (`./scripts/build_dist.sh`) and compose validator before opening a pull request. The template includes the v2 reverse-domain `id`, app `version`, and supported `AI` category. Service-level `x-casaos` descriptions are retained for legacy CasaOS imports; the v2 build removes them. See the [contribution guide](https://github.com/IceWhaleTech/CasaOS-AppStore/blob/main/CONTRIBUTING.md) and [metadata specification](https://github.com/IceWhaleTech/CasaOS-AppStore/blob/main/docs/specs/compose-and-x-casaos.md).

## Portainer

Portainer has no app store: it lists the templates of one URL, set in **Settings › App Templates**. [`portainer/templates.json`](portainer/templates.json) is such a list (format version 3) with one container template: the web UI on port 8467, a named volume for `/data`, and fields for the web UI password, the time zone and the web UI sign-in.

- To use it, set the templates URL to the raw URL of `deploy/portainer/templates.json` on `main` of this repository (once it is public), then deploy **AI Marketplace Monitor** from **App Templates**. This URL replaces Portainer's default list.
- The 0.10 file (`BoPeng/ai-marketplace-monitor`'s `deploy/portainer/templates.json`) is a source of [Lissy93/portainer-templates](https://github.com/Lissy93/portainer-templates) and is submitted to Portainer's default list ([portainer/templates#280](https://github.com/portainer/templates/pull/280)). Point them at this file, or copy this file there, when the 1.0 image is released.
- To use Docker Compose instead, paste [`compose.yaml`](../compose.yaml) (without its `build:` line, and with `AIMM_IMAGE=ghcr.io/bopeng/ai-marketplace-monitor:latest`) into **Stacks › Add stack** and enter the variables of `.env.example` under **Environment variables**. Portainer saves them in a file named `stack.env`, not `.env`.

## Umbrel

[`umbrel/ai-marketplace-monitor/`](umbrel/ai-marketplace-monitor/) has the `umbrel-app.yml` manifest and a `docker-compose.yml` behind Umbrel's `app_proxy`, with the image pinned by digest. Umbrel has no settings form for an app. Umbrel's own login protects the app, and aimm also signs users in: the username `umbrel` and Umbrel's per-install `APP_PASSWORD`, which Umbrel shows for the app (`deterministicPassword: true`). This also protects aimm from other containers on Umbrel's network.

To submit it, copy the folder to a fork of [getumbrel/umbrel-apps](https://github.com/getumbrel/umbrel-apps), include screenshots and the source logo in the PR body, and set `submission` to the pull request's URL (it names the 0.10 submission, [getumbrel/umbrel-apps#6175](https://github.com/getumbrel/umbrel-apps/pull/6175); update that pull request instead if it is still open). Keep `gallery: []` for the initial submission; the Umbrel team prepares and hosts the final store assets. Run `npm run lint:apps -- ai-marketplace-monitor --check-images` in the store repository before submitting. Follow the [current packaging guidance](https://github.com/getumbrel/umbrel-apps/blob/master/.agents/skills/umbrel-package-app/SKILL.md). To try it first, add the folder to a community app store of your own.

Before the first release the compose file pins `1.0.0` without a digest, because the image does not exist yet; add the digest after the release.

## Runtipi

[`runtipi/ai-marketplace-monitor/`](runtipi/ai-marketplace-monitor/) has `config.json` (with a form field for the web UI password), the dynamic `docker-compose.json`, and `metadata/` with the description and logo. Runtipi passes `TZ` and `APP_DATA_DIR`. The official store is maintained but no longer accepts new apps; see [the maintainers’ explanation](https://github.com/runtipi/runtipi/issues/2317#issuecomment-3217972183). Submit to a maintained community store that accepts contributions, or publish a custom store. #417 lists candidate stores; more are discoverable in [Runtipi's App Stores discussions](https://github.com/runtipi/runtipi/discussions/categories/app-stores). Confirm the chosen store's contribution policy, copy the folder into its `apps/`, run its validation, and test the app on Runtipi before requesting inclusion. For a custom store, follow [Create your own app store](https://runtipi.io/docs/guides/create-your-own-app-store).

## TrueNAS SCALE

[`truenas/ai-marketplace-monitor/`](truenas/ai-marketplace-monitor/) is an app for the community train of [truenas/apps](https://github.com/truenas/apps), made from its current apps: `app.yaml`, `item.yaml`, `ix_values.yaml` (the image pinned by digest), `questions.yaml` (the web UI username and password, and additional variables), and `templates/docker-compose.yaml` with test values. The catalog drops all capabilities by default; aimm starts as root with only `CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETGID` and `SETUID`, which its entrypoint needs to run as the configured user (`PUID`/`PGID`, the `apps` user 568 by default) and give it the data folder and aimm's installation. A permissions container also gives that user the data folder. (0.10 ran as `user: 568`, which in 1.0 would stop the web UI from installing plugins.)

[`truenas/install-via-yaml.yaml`](truenas/install-via-yaml.yaml) is the same as a custom app, for **Install via YAML**, until the app is in the catalog.

To submit it, copy the folder to `ix-dev/community/` of a fork of truenas/apps. Select the latest supported non-v1 `lib_version`, run `devbox run copy-lib`, and commit the generated `templates/library/` and refreshed `lib_version_hash` with the app **before** opening a pull request. Do not copy or edit the library by hand, or rely on CI to supply missing files. Run the catalog's validation/rendering checks and port validation, and test installation on TrueNAS SCALE. Attach the icon and screenshots to the PR (or supply their URLs); the reviewer supplies the final TrueNAS CDN URLs. Follow the [current contribution guide](https://github.com/truenas/apps/blob/master/CONTRIBUTIONS.md).

## Cosmos Cloud

[`cosmos/AI-Marketplace-Monitor/`](cosmos/AI-Marketplace-Monitor/) has `cosmos-compose.json`, whose install form asks for the web UI password and the time zone, and `description.json`. Cosmos exposes the web UI through its reverse proxy; aimm's own sign-in protects it. The data is in a named volume, so set the web UI password in the form rather than reading `webui-password`. To submit it, copy the folder to `servapps/` of a fork of [azukaar/cosmos-servapps-official](https://github.com/azukaar/cosmos-servapps-official), add `icon.png` and a `screenshots/` folder, point `cosmos-icon` at the icon's URL in that repository, and open a pull request.

## Links and assets

The icon and screenshot URLs point at the public 0.10 repository (`BoPeng/ai-marketplace-monitor`, `docs/icon.png` and `docs/webui_screenshot.png`); the screenshot shows 0.10's web UI and should be replaced with one of 1.0. Project and support links name the 1.0 core, [`unitysvc-labs/ai-marketplace-monitor`](https://github.com/unitysvc-labs/ai-marketplace-monitor), and the Unraid and Portainer URLs name this repository: they resolve for store users only once those repositories are public.

## Validation and release readiness

These files are submission starting points; a successful parse or Docker smoke test does not verify a platform's installer or store acceptance. #417 records real-host tests and external submissions. Never include real credentials in committed templates or screenshots.

Before submitting, validate in the target store repository and test installation, sign-in, installing a plugin from **Settings > Plugins** (which restarts aimm), configuration persistence, restart and image updates on that platform. Supply any platform-owned assets and generated files required by its current contribution guide.

The `latest` templates (Unraid, Portainer, Cosmos) follow the image's `latest` tag, which the `docker` workflow does not move: it still holds classic aimm 0.10 (currently 0.10.17), whose settings differ from these templates'. Moving `latest` to the modular image is a separate, deliberate step; when it happens, users of the 0.10 templates get the modular aimm on their next update, the Facebook credentials do nothing there, `AIMM_WEBUI_AUTH=facebook` (the 0.10 Unraid and Portainer default) keeps the web UI from starting until it is changed to `local`, and no plugins are installed yet.
