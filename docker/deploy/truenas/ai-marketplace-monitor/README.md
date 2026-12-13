# AI Marketplace Monitor

[AI Marketplace Monitor](https://github.com/unitysvc-labs/ai-marketplace-monitor) (aimm) watches online marketplaces for the items you describe, has an AI rate each listing it finds against what you want, and tells you about the good ones.

aimm is a small core plus plugins: marketplaces (such as eBay), AI services (OpenAI, Anthropic, Ollama, UnitySVC and more) and notification channels (email, ntfy, Telegram, Pushover and more). Open the web UI and sign in with the web UI username and password set in the app's configuration or, with no password set, the one in `webui-password` in the data folder. Install the plugins you want from **Settings > Plugins** (aimm restarts to load them), then describe what you are looking for in the **Configure** chat. The web UI also serves MCP at `/mcp`, with the token in `mcp-token` in the data folder.
