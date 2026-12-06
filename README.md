# aiswap

Local AI provider swap gateway — one endpoint, all your AI accounts.

Point any AI tool (coding agents, editor extensions, scripts, chat clients) at one local
address; requests route down your preferred account order per model, fail over automatically
on rate limits and errors, and every swap is announced. All secrets stay in your OS
credential store; nothing leaves your machine except the provider calls themselves.

Status: work in progress on milestone 001 (see `specs/001-ai-provider-swap/`).

## Development

```powershell
uv sync
cd dashboard; npm install; cd ..
uv run pytest
```

Dashboard: `cd dashboard; npm run dev` (proxies /api to 127.0.0.1:8787); production build
writes to `src/aiswap/static`.
