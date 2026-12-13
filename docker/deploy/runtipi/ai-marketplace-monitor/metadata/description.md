# AI Marketplace Monitor

AI Marketplace Monitor (aimm) watches online marketplaces for the items you describe, has an AI rate each listing it finds against what you want, and tells you about the good ones.

aimm is a small core plus plugins: marketplaces (such as eBay), AI services (OpenAI, Anthropic, Ollama, UnitySVC and more) and notification channels (email, ntfy, Telegram, Pushover and more).

## Getting started

1. Open the app and sign in as `admin`, with the web UI password you entered when installing or, if you left it empty, the one in `webui-password` in the app's data folder.
2. Install the plugins you want from **Settings > Plugins**. aimm restarts to load them.
3. Describe what you are looking for in the **Configure** chat, or edit `config.toml` in the web UI.

The web UI also serves MCP at `/mcp`, so that Claude Code, Codex or another MCP client can configure and use aimm, with the token in `mcp-token` in the data folder.

See [aimm-core](https://github.com/BoPeng/aimm-core/tree/main/docker) for more.
