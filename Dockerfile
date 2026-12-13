# AI Marketplace Monitor in Docker: aimm, its web UI, its configure chat and its MCP server.
#
# The image has aimm-core (this checkout), aimm-webui, aimm-configure and aimm-mcp (the
# web UI serves MCP at /mcp; `docker exec -i -u aimm <container> aimm mcp` for stdio). Everything else
# (marketplaces, AI services, notification channels) is a plugin the user installs from the web
# UI's Settings > Plugins, which pip installs inside the container; aimm then restarts.
#
# It also has what a browser marketplace (aimm-facebook) needs, so that one can be installed
# that way too: the system libraries of Playwright's Chromium, a virtual display (Xvfb), and
# x11vnc + noVNC for the web UI's Browser page (to finish a login or a CAPTCHA).
#
# Everything runs as the unprivileged `aimm` user, who owns aimm's installation (so plugins can
# be installed) and the data folder, /data. The container starts as root only to give that user
# the PUID/PGID asked for (default 1000:1000); see docker/entrypoint.sh.
#
# aimm-core is installed from this checkout, and aimm-webui, aimm-configure and aimm-mcp from
# PyPI by default. To build with local checkouts of those instead (an unreleased change), use
# docker/build.sh, which passes them as the build contexts aimm-webui, aimm-configure and
# aimm-mcp.
#
#   docker build -t aimm .
#   docker run -d -p 8467:8467 -v "$HOME/.ai-marketplace-monitor:/data" aimm
#   web UI: http://localhost:8467

# the sources of the three packages: empty unless docker/build.sh gives local checkouts
FROM scratch AS aimm-webui
FROM scratch AS aimm-configure
FROM scratch AS aimm-mcp

FROM python:3.12-slim-bookworm

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DISPLAY=:99 \
    SCREEN_GEOMETRY=1280x800x24 \
    VNC_PORT=5900 \
    AIMM_DOCKER=1 \
    AIMM_WEBUI_HOST=0.0.0.0 \
    AIMM_WEBUI_PORT=8467 \
    AIMM_ENABLE_VNC=1 \
    AIMM_NOVNC_DIR=/usr/share/novnc \
    AIMM_VNC_HOST=127.0.0.1 \
    AIMM_VNC_PORT=5900 \
    AIMM_HOME=/data \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright \
    PATH=/opt/aimm/bin:$PATH

LABEL org.opencontainers.image.title="AI Marketplace Monitor" \
      org.opencontainers.image.description="Watch marketplaces for the items you want, rate listings with AI, and get notified of good deals" \
      org.opencontainers.image.url="https://github.com/BoPeng/aimm-core" \
      org.opencontainers.image.source="https://github.com/BoPeng/aimm-core" \
      org.opencontainers.image.licenses="AGPL-3.0-or-later"

# Xvfb + x11vnc + xauth: the virtual display and VNC; websockify + novnc: VNC in the browser;
# supervisor: runs them and aimm (and starts aimm again after a plugin install); git: plugins
# installed from a git URL
RUN apt-get update && apt-get install -y --no-install-recommends \
        xvfb x11vnc xauth websockify novnc supervisor \
        ca-certificates curl git tini libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && if [ ! -e /usr/share/novnc/vnc.html ] && [ -e /usr/share/novnc/vnc_lite.html ]; then \
        ln -s /usr/share/novnc/vnc_lite.html /usr/share/novnc/vnc.html; \
    fi

# Chromium's system libraries, for a browser marketplace installed later (installing them needs
# root, which the web UI does not have); Playwright itself is the plugin's to bring
RUN python -m venv /tmp/playwright \
    && /tmp/playwright/bin/pip install playwright \
    && /tmp/playwright/bin/playwright install-deps chromium \
    && rm -rf /tmp/playwright /var/lib/apt/lists/*

RUN groupadd -g 1000 aimm \
    && useradd -u 1000 -g aimm -m -d /home/aimm -s /bin/sh aimm \
    && mkdir -p /opt/aimm /opt/ms-playwright /data /src \
    && chown aimm:aimm /opt/aimm /opt/ms-playwright /data /src \
    && mkdir -p /tmp/.X11-unix && chmod 1777 /tmp/.X11-unix

COPY --chown=aimm:aimm pyproject.toml README.md LICENSE /src/aimm-core/
COPY --chown=aimm:aimm src /src/aimm-core/src
COPY --from=aimm-webui --chown=aimm:aimm / /src/aimm-webui/
COPY --from=aimm-configure --chown=aimm:aimm / /src/aimm-configure/
COPY --from=aimm-mcp --chown=aimm:aimm / /src/aimm-mcp/

# aimm-core from this checkout; the others from the local sources when given, else from PyPI
USER aimm
RUN python -m venv /opt/aimm \
    && set -- /src/aimm-core \
    && for p in aimm-webui aimm-configure aimm-mcp; do \
        if [ -f "/src/$p/pyproject.toml" ]; then set -- "$@" "/src/$p"; else set -- "$@" "$p"; fi; \
    done \
    && /opt/aimm/bin/pip install "$@" \
    && /opt/aimm/bin/aimm --version

USER root
COPY docker/supervisord.conf /etc/aimm/supervisord.conf
COPY docker/entrypoint.sh /usr/local/bin/aimm-entrypoint
COPY docker/aimm-wrapper.sh /usr/local/bin/aimm
RUN chmod 755 /usr/local/bin/aimm-entrypoint /usr/local/bin/aimm \
    && ln -s aimm /usr/local/bin/ai-marketplace-monitor

EXPOSE 8467

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${AIMM_WEBUI_PORT}/api/health" || exit 1

# the entrypoint starts tini (as PID 1) once it no longer needs root
ENTRYPOINT ["/usr/local/bin/aimm-entrypoint"]
CMD ["/usr/bin/supervisord", "-c", "/etc/aimm/supervisord.conf", "-n"]
