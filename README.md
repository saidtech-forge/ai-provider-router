# AI Provider Router

[![Tests](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/test.yml/badge.svg)](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/test.yml)
[![Lint](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/lint.yml/badge.svg)](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/lint.yml)

**AI provider auto swap**: one local endpoint for all your AI accounts. Point any tool at
`http://127.0.0.1:8787`; the router picks the account that serves the model, swaps on limits,
errors and timeouts, and tells you every swap. The command, package and data paths are `aiswap`.

## Stays on your machine

- **Uses your original provider CLI or API key.** A plan account goes through the provider's own
  CLI sign-in on this PC; an API account through its key. The router never borrows, copies or
  shares credentials between accounts, and never adds routing metadata to provider traffic.
- **No data leaves your PC** except the request you sent to the provider you chose: the dashboard,
  ledger and keys are local. Keys live in the OS credential store (Windows Credential Manager,
  macOS Keychain, libsecret on Linux), never in the database, and there is no telemetry.
- The gateway answers on loopback only; the dashboard is served on the same address.

## How it works

```mermaid
flowchart LR
    subgraph PC["Your PC"]
        C1["Claude Code / opencode<br/>VS Code extensions / scripts"]
        R["AI Provider Router<br/>127.0.0.1:8787"]
        DB[("Local database<br/>accounts, pools, groups,<br/>usage, caps")]
        K[("OS credential store<br/>API keys and sign-ins")]
        C1 -->|"one local endpoint"| R
        R <--> DB
        R <--> K
    end
    R -->|"its own CLI sign-in"| P1["Claude plan"]
    R -->|"API key"| P2["Anthropic API"]
    R -->|"API key"| P3["OpenRouter"]
    R -->|"API key"| P4["Z.AI / Ollama / ChatGPT plan"]
```

The router keeps a list of accounts, what each lists, its limits and its state. For every request
it builds a chain for the requested model - a model group, a pinned pool, or every account that
lists it, free and flat-rate first - and walks it.

## One request, step by step

```mermaid
sequenceDiagram
    autonumber
    participant C as Client tool
    participant R as AI Provider Router
    participant D as Local database
    participant A as Provider A (account 1)
    participant B as Provider B (account 2)

    C->>R: POST /v1/chat/completions {model}
    R->>D: accounts that serve the model, in order
    R->>A: request using its own key or CLI sign-in
    A-->>R: 429 rate limit / quota
    R->>D: note cooldown, record the swap
    R->>B: same model, account 2's own key
    B-->>R: streamed answer
    R->>D: usage, cost, failover chain
    R-->>C: the answer, unchanged shape
```

A limit rests that account for its stated window and the next request tries it again. Every swap
appears in the dashboard notification center and in `aiswap usage show`.

## Install

**Windows installer (no Python needed).** `dist\ai-provider-router-setup-<version>.exe` installs
for your user; two optional ticks add start-at-login and the `aiswap` command to your PATH.
Uninstall removes what it added and offers (never assumes) deleting your stored keys. The
installer is not code-signed, so SmartScreen warns the first time.

**uv, on Windows, macOS and Linux (needs Python 3.12+).**

```powershell
uv tool install "D:\AI agent Swaps"
aiswap init              # wizard: language (en/ar), proxy token, first account
aiswap service install   # start at login: HKCU Run / LaunchAgent / systemd user unit
aiswap tray              # the gateway, with a tray icon
```

The port answers immediately; the first model list follows in the background. From a checkout:
`uv sync`, then `cd dashboard; npm install; npm run build`.

GitHub Releases build the wheel, the exe and the installer on every tag.

## Daily use

Steady state is zero commands: the gateway runs in the tray, tools are configured once, swaps
happen and are announced.

```powershell
aiswap accounts add|list|edit|enable|disable|remove|verify
aiswap accounts verify <id>                              # a new account is routed only once verified
aiswap pools set <model> --order acc-a,acc-b              # optional: pin one model's order
aiswap pools test <model>                                # check each account that would serve it
aiswap groups suggest                                    # same model under several provider names
aiswap groups set <name> --order a:model,b:model --aliases other-name
aiswap usage show --day                                  # requests, tokens, swaps, estimated cost
aiswap notifications list --unread
aiswap clients                                            # snippet per tool, with the token filled in
aiswap export backup.json                                 # keys are never in the file
aiswap update --check                                     # newer provider engine?
aiswap doctor                                             # one-screen diagnostics
# tray menu: pause/resume, per-account on/off, check for updates, open dashboard, quit
```

Dashboard pages: **Status, Accounts, Models, Pools, Model groups, Usage, Notifications, Clients,
Settings**. The **Clients** page also sets a tool up for you (opencode, Continue, Claude Code per
project) and restores its original config from the backup it took; `aiswap configure … --rollback`
does the same from the CLI.

## What can and cannot use it

Anything that accepts a custom OpenAI-compatible or Anthropic-compatible endpoint: opencode,
Claude Code, Cline/Roo/Kilo/Continue, scripts and SDKs, Hermes, agents run by Multica. Desktop
chat apps that hard-wire their endpoint (ChatGPT desktop, Claude Desktop chat) cannot.

Plans: Claude plans work through a relay of the real `claude` CLI on this PC; ChatGPT plans work
through the same Codex sign-in OpenAI documents for third-party tools. Gemini plans are not
supported: Google's terms do not allow it. Using a consumer plan outside its own app is your
choice, acknowledged per account, and can breach a provider's terms.

## Tests and CI

Python: pytest against real SQLite, the real OS credential store and local mock providers; ruff
and mypy. Dashboard: TypeScript, vitest and Playwright (EN and Arabic RTL). Packaging: the exe is
built and smoke-tested against a mock provider; the installer is exercised install-uninstall in
CI. Security: semgrep, bandit, trivy, pip/npm audit, trufflehog and CodeQL on every pull request.

## License

Proprietary, copyright saidtech-forge. You may run the unmodified software for personal,
non-commercial use; modification, redistribution and commercial use need written permission.
See [LICENSE](LICENSE).
