# AI Provider Router

**AI provider auto swap**: one local endpoint for all your AI accounts. The command, package and data paths stay `aiswap`.

Point any AI tool (coding agents, editor extensions, scripts, chat clients) at one local
address; requests route down your preferred account order per model, fail over automatically
on rate limits, errors and timeouts, and every swap is announced in the dashboard notification
center and CLI. All secrets stay in your OS credential store; nothing leaves your machine
except the provider calls themselves. Works with tools that accept a custom OpenAI-compatible
or Anthropic-compatible endpoint (opencode, Claude Code, Cline/Roo/Continue, Hermes, agents
orchestrated by Multica, generic SDKs) — with an honest matrix for apps that hard-wire their
endpoint (ChatGPT desktop / Claude Desktop chat).

## Install

**Windows installer (no Python needed).** `dist\aiswap-setup-<version>.exe` installs aiswap for
your user; two optional ticks add start-at-login and the `aiswap` command to your PATH.
Uninstall removes what it added, and offers (never assumes) deleting your stored keys. The
installer is not code-signed, so SmartScreen warns the first time.

**uv, on Windows, macOS and Linux (needs Python 3.12+).**

```powershell
uv tool install "D:\AI agent Swaps"
aiswap init              # wizard: language (en/ar), proxy token, first account
aiswap service install   # start at login: HKCU Run / LaunchAgent / systemd user unit
aiswap tray              # the gateway, with a tray icon
```

The gateway answers on http://127.0.0.1:8787; the port opens immediately and the first model
list follows in the background. Building from a checkout instead:

```powershell
uv sync
cd dashboard; npm install; npm run build; cd ..   # builds SPA into src/aiswap/static
```

GitHub Releases build the wheel, the exe and the installer on every tag.

## Daily use

Steady state is **zero commands**: the gateway runs in the tray, tools are configured once,
swaps happen and are announced. Use the dashboard (`http://127.0.0.1:8787`) or CLI for
management:

```powershell
uv run aiswap accounts add|list|edit|enable|disable|remove|verify
uv run aiswap pools set <model> --order acc-a,acc-b     # optional: pin an order for one model
uv run aiswap pools test <model>                        # check each account that would serve it
uv run aiswap groups suggest                            # same model under several provider names
uv run aiswap groups set <name> --order a:model,b:model --aliases other-name
uv run aiswap usage show     # this month: requests, tokens, recent swaps (costs are list-price estimates)
uv run aiswap update --check   # is a newer provider engine available?
uv run aiswap notifications list --unread
uv run aiswap export backup.json   # and `import backup.json`; keys are never in the file
uv run aiswap doctor         # one-screen diagnostics
uv run aiswap clients        # copy-paste configs for every tool + limitations
uv run aiswap refresh        # refresh each account's model list now
```

## Tests / CI

```powershell
uv run ruff check src tests
uv run mypy src
$env:AISWAP_KEYRING_SERVICE="aiswap-test"; uv run pytest tests
cd dashboard: npx tsc --noEmit; npm test -- --run; npx playwright test
```

Backend tests use real SQLite and the real Windows Credential Manager under the
`aiswap-test` service prefix; provider APIs are exercised through a real in-process
mock server (HTTP boundary only). CI mirrors this on GitHub Actions.

## Status

Milestone 001 complete (see `specs/001-ai-provider-swap/`). Tool calls work in both protocols,
streaming or not. A ChatGPT plan sign-in (OpenAI's own flow for open-source tools) is built but
currently refused by OpenAI's preview token endpoint (`invalid_grant`), so it does not connect yet.
A Claude Pro/Max plan serves both plain and agent requests through your own `claude` CLI, after
you acknowledge that Anthropic does not support this: for agents, the caller's tools are offered to
the CLI and Claude's tool calls are relayed back to the caller (OpenCode, Cline, Claude Code).
Gemini plan logins are not routed (use an API key).
