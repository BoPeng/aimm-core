# The Docker image

The generic Docker image of [AI Marketplace Monitor](https://github.com/BoPeng/aimm-core)
(aimm): the monitor (aimm-core) with its web UI (aimm-webui), its configure chat
(aimm-configure) and its MCP server (aimm-mcp), so that Claude Code, Codex or another MCP
client can configure and use it. The `Dockerfile` is at the root of this repository.

Everything else is a plugin you install from the web UI: **Settings > Plugins** lists the
known aimm packages (marked when installed, with Uninstall), installs one from PyPI, or one
from a URL (`git+https://github.com/...`) if it isn't published. aimm restarts to load it.
The image already has what a browser marketplace such as aimm-facebook needs: Chromium's
system libraries, a virtual display, and VNC in the web UI's Browser page, for a login or a
CAPTCHA.

The image is `ghcr.io/bopeng/aimm`. A release `vX.Y.Z` of aimm-core pushes `ghcr.io/bopeng/aimm:X.Y.Z`
(amd64 and arm64) and moves `latest` to it, after building and testing it. It is not the classic aimm's
image, `ghcr.io/bopeng/ai-marketplace-monitor` (0.10 and earlier), which keeps its own tags.

Templates for self-hosted app stores (Unraid, CasaOS, Portainer, Umbrel, Runtipi, TrueNAS SCALE, Cosmos) are in [`deploy/`](deploy/).

## Run

```bash
cd docker
cp .env.example .env    # set PUID/PGID to `id -u`/`id -g`, and your secrets
docker compose up -d --build
```

Open <http://localhost:8467> and sign in as `admin`, with the password in
`docker/data/webui-password`. The data folder (`./data`, `/data` in the container) holds the
base config `config.toml`, the tenants' files, the SQLite cache and the logs.

To use the published image instead of building it, without Compose:

```bash
docker run -d --name aimm -p 8467:8467 -v "$HOME/.aimm-docker:/data" -e PUID=$(id -u) -e PGID=$(id -g) ghcr.io/bopeng/aimm:latest
```

Or build it from the root of the repository (`docker build -t aimm .`) and run `aimm` in its place.

The other commands run in the container too (as the `aimm` user), e.g. the configure chat:

```bash
docker compose exec aimm aimm configure
```

## MCP: Claude Code and Codex

Over HTTP, through the web UI at `/mcp`, with the token in `data/mcp-token`:

```bash
claude mcp add --transport http aimm http://localhost:8467/mcp --header "Authorization: Bearer $(cat data/mcp-token)"
```

Or over stdio, which the client starts in the container (`aimm` here is the container's name):

```bash
claude mcp add aimm -- docker exec -i aimm aimm mcp
```

```bash
codex mcp add aimm -- docker exec -i aimm aimm mcp
```

## Build

aimm-core is installed from this checkout, and aimm-webui, aimm-configure and aimm-mcp from
PyPI. To try a change of theirs that is not released, `docker/build.sh` takes the folders
next to this repository, `../aimm-webui`, `../aimm-configure` and `../aimm-mcp`, or the
folders that `AIMM_WEBUI_SRC`, `AIMM_CONFIGURE_SRC` and `AIMM_MCP_SRC` name. It copies the
files git tracks in each:

```bash
docker/build.sh -t aimm:dev
```

## How it runs

- The container starts as root only to give the `aimm` user your `PUID`/`PGID` (default
  1000:1000) and the data folder and the installation (`/opt/aimm`) to it. Everything then
  runs as that user, under tini and supervisord: Xvfb, x11vnc, and `aimm webui`.
- supervisord starts aimm again when it exits, which is how a plugin install takes effect.
- `AIMM_DOCKER=1` tells the web UI that it may install plugins.
- The health check asks `/api/health`.
