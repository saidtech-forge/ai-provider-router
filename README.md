# AI Provider Router

<p align="center">
  <img src="docs/logo.svg" alt="AI Provider Router logo" width="180">
</p>

<h1 align="center">AI Provider Router</h1>

<p align="center">
  <strong>Every model you pay for. One endpoint. Zero token copying.</strong><br>
  Your plans keep their own CLI. Your keys keep their own name. The router just swaps.
</p>

<p align="center">
  <img src="docs/marketing-diagram.svg" alt="How the router routes: your tools to one local endpoint to your real provider CLIs and API keys" width="820">
</p>

[![Tests](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/test.yml/badge.svg)](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/test.yml)
[![Lint](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/lint.yml/badge.svg)](https://github.com/saidtech-forge/ai-provider-router/actions/workflows/lint.yml)

**AI provider auto swap**: one local endpoint for all your AI accounts. Point any tool at
`http://127.0.0.1:8787`; the router picks the account that serves the model, swaps on limits,
errors and timeouts, and tells you every swap. The command, package and data paths are `aiswap`.

## What it does

- **One endpoint for every account.** OpenAI, Anthropic, OpenRouter, Z.AI, Ollama, local
  servers, Claude plans, ChatGPT plans — all behind `127.0.0.1:8787` in both OpenAI and
  Anthropic shapes.
- **Automatic swapping.** Every request walks a chain of the accounts that serve the model; a
  429, quota, error or timeout moves to the next account and you get a notification.
- **Plan accounts through the real CLIs.** Claude plans run the actual `claude` CLI (one live
  process per conversation); ChatGPT plans run the actual `codex` CLI in their own `CODEX_HOME`.
  The provider sees its own CLI; the router holds no plan token.
- **Account features keep working.** Claude Code's Remote Control, cloud review and feature
  flags ride to Anthropic untouched — the router forwards what it does not serve itself.
- **Usage you can see.** Per request: tokens, estimated cost, latency, failover chain. Caps
  demote or disable an account and alert you. The dashboard speaks English and Arabic (RTL).

- **Memory you control.** Local memory across conversations: the model can save and recall
  durable facts through tools the gateway hosts; the gateway can auto-extract facts after
  turns (opt-in, it costs tokens); recall is injected into requests. A dashboard **Memory**
  page searches and forgets. Everything lives in the local database, never leaves the machine,
  and never touches a live swap.
- **Context optimizer.** Old tool results and stale reasoning clear out of long conversations
  before they leave — Anthropic's own server-side strategies for native keys, the same
  semantics locally for everyone else. Off by default.

## Status board

Every capability, and where it stands: **✅ working in the tool today**, **🔧 in progress (core landed, being wired)**, **📋 planned next**.

```mermaid
flowchart LR
    subgraph done["✅ done"]
        P1["One endpoint, both API shapes<br/>OpenAI + Anthropic compatible"]
        P2["Automatic swapping<br/>429, quota, error, timeout"]
        P3["Real-CLI plan relays<br/>claude CLI · codex CLI"]
        P4["Account-channel pass-through<br/>Remote Control, cloud review"]
        P5["Model groups · pools · caps<br/>usage ledger · notifications"]
        P6["Memory: CLI + MCP tools,<br/>injection, dashboard page"]
        P7["Context optimizer<br/>(off by default)"]
        P8["Semantic memory recall<br/>optional pooled embeddings"]
    end
    planned["📋 planned — nothing; the board is green"]
    done ~~~ planned
```

Details: [spec 002](specs/002-memory-context/spec.md) covers the memory and context-optimizer
design, its safety invariants (a live relay-matched conversation is never rewritten, tool_call
pairing is never touched) and what ships in which phase.

## Stays on your machine

- **Uses your original provider CLI or API key.** A plan account goes through the provider's own
  CLI sign-in on this PC; an API account through its key. The router never borrows, copies or
  shares credentials between accounts, and never adds routing metadata to provider traffic.
- **No data leaves your PC** except the request you sent to the provider you chose: the dashboard,
  ledger, memory and keys are local. Keys live in the OS credential store (Windows Credential
  Manager, macOS Keychain, libsecret on Linux), never in the database, and there is no telemetry.
  Memories live in the local database, are never in exports, and never leave the machine.
- **Memory never rewrites a live swap.** A conversation the relays already hold is served
  exactly as it is; recall rides in the system prompt of requests, tool_call pairing is never
  touched, and extraction (if enabled) runs after the answer in the background.
- The gateway answers on loopback only; the dashboard is served on the same address.

## How it works

```mermaid
flowchart LR
    subgraph PC["Your PC"]
        C1["Claude Code / opencode<br/>Cline, Roo, Kilo / scripts"]
        R["AI Provider Router<br/>127.0.0.1:8787<br/>optimizer · pools · failover"]
        DB[("Local database<br/>accounts, pools, groups,<br/>usage, caps")]
        K[("OS credential store<br/>API keys and sign-ins")]
        M[("Memory store<br/>facts + vectors, all local")]
        CL["claude CLI relay<br/>one process per conversation"]
        CX["codex CLI relay<br/>one exec per turn in its own<br/>CODEX_HOME"]
        C1 -->|"one local endpoint"| R
        R <--> DB
        R <--> K
        R <-->|"recall into requests<br/>facts · vectors · extraction"| M
        R --> CL
        R --> CX
    end
    CL -->|"plan's own login"| P1["Claude plan"]
    R -->|"everything but inference,<br/>untouched"| P0["Anthropic account channel<br/>Remote Control, cloud review"]
    CX -->|"plan's own login"| P5["ChatGPT plan"]
    R -->|"API key"| P2["Anthropic API"]
    R -->|"API key"| P3["OpenRouter"]
    R -->|"API key"| P4["Z.AI / Ollama"]
    R -.->|"embedding model<br/>(optional)"| P6["the first active<br/>API-key account"]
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
    participant M as Memory store (local)
    participant D as Local database
    participant A as Provider A (account 1)
    participant B as Provider B (account 2)

    C->>R: POST /v1/chat/completions {model}
    R->>M: recall facts for this request (hybrid: keywords + vectors)
    R->>R: optimizer: clear old tool results past the trigger
    R->>D: accounts that serve the model, in order
    R->>A: request with recalled facts in the system prompt
    A-->>R: 429 rate limit / quota
    R->>D: note cooldown, record the swap
    R->>B: same model, account 2's own key
    B-->>R: streamed answer
    R->>D: usage, cost, failover chain
    R-->>M: (auto-extract, opt-in) durable facts from the exchange
    R-->>C: the answer, unchanged shape
```

A limit rests that account for its stated window and the next request tries it again. Every swap
appears in the dashboard notification center and in `aiswap usage show`. Memory is opt-in:
recalled facts ride in the system prompt, the model can save and recall through the gateway's
memory tools, and extraction (if enabled) runs in the background after the answer — a live
relay-matched conversation is never rewritten, and nothing is sent anywhere but the provider.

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
aiswap subscriptions-codex                               # connect a ChatGPT plan via your real codex CLI
aiswap pools set <model> --order acc-a,acc-b              # optional: pin one model's order
aiswap pools test <model>                                # check each account that would serve it
aiswap groups suggest                                    # same model under several provider names
aiswap groups set <name> --order a:model,b:model --aliases other-name
aiswap memory save "durable fact"                        # remember across conversations (project scope)
aiswap memory search "query"                             # recall: keywords + entity boost (+ vectors if enabled)
aiswap memory forget "text"                              # remove matching memories
aiswap usage show --day                                  # requests, tokens, swaps, estimated cost
aiswap notifications list --unread
aiswap clients                                            # snippet per tool, with the token filled in
aiswap export backup.json                                 # keys and memories are never in the file
aiswap update --check                                     # newer provider engine?
aiswap doctor                                             # one-screen diagnostics
# tray menu: pause/resume, per-account on/off, check for updates, open dashboard, quit
```

Memory and the context optimizer are toggled in **Settings → Enable local memory / Auto-extract
facts / Embedding model** (or `PATCH /api/settings`); both are off by default.

Dashboard pages: **Status, Accounts, Models, Pools, Model groups, Usage, Memory, Notifications,
Clients, Settings**. The **Memory** page searches and forgets what the gateway remembers; the
**Clients** page also sets a tool up for you (opencode, Continue, Claude Code per project) and
restores its original config from the backup it took; `aiswap configure … --rollback` does the
same from the CLI.

## What can and cannot use it

Anything that accepts a custom OpenAI-compatible or Anthropic-compatible endpoint: opencode,
Claude Code, Cline/Roo/Kilo/Continue, scripts and SDKs, Hermes, agents run by Multica. Desktop
chat apps that hard-wire their endpoint (ChatGPT desktop, Claude Desktop chat) cannot.

Plans: **Claude plans** are served by the real `claude` CLI — one live CLI process per
conversation, the plan's own login, nothing stored; pointing Claude Code itself at the router
keeps its account features (Remote Control, cloud review, feature flags) because every request
the router does not serve is carried to Anthropic untouched. **ChatGPT plans** go through your
real `codex` CLI in the account's own `CODEX_HOME` (`aiswap subscriptions-codex`) — one
`codex exec` per turn, resumed per conversation, your tools offered as a local MCP server; the
gateway holds no OpenAI credential at all. The older device sign-in (tokens in the OS
credential store) stays for machines without the Codex CLI. **Gemini plans are not supported:**
Google's terms do not allow it. Using a consumer plan outside its own app is your choice,
acknowledged per account, and can breach a provider's terms.

## Tests and CI

Python: pytest against real SQLite, the real OS credential store and local mock providers; ruff
and mypy. Memory and the optimizer carry unit and integration tests (injection proven through
the fake CLI, extraction through the mock provider, embedding recall with vectors). Dashboard:
TypeScript, vitest and Playwright (EN and Arabic RTL). Packaging: the exe is built and
smoke-tested against a mock provider; the installer is exercised install-uninstall in CI.
Security: semgrep, bandit, trivy, pip/npm audit, trufflehog and CodeQL on every pull request.

## License

Proprietary, copyright saidtech-forge. You may run the unmodified software for personal,
non-commercial use; modification, redistribution and commercial use need written permission.
See [LICENSE](LICENSE).
