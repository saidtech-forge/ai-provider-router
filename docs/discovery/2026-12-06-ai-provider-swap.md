# Discovery: AI Agent Swaps — local AI provider swap gateway

- **Date:** 2026-12-06
- **Project:** AI Agent Swaps (`D:\AI agent Swaps`, greenfield — directory empty at discovery time)
- **Owner:** Mahmoud Hassan
- **Status:** final
- **Next step:** `specify init --here --integration claude`, then `/speckit-specify` with this file as input

## 1. The idea

- **In the owner's words:** "i need app to api to swap between the AI provider subscription using CLIs or APIs for my accounts in many places and this one to be one CLI or call and it will be swap bettween my sub and apis based on model and availablity in limits and details and also i can see the usage and subscription and API managing this details so i can add or remove or change sequance of calls and disable … this will be enable many subscription for same provider and must be enable all available in market and also must be allows uptodate"
- **Restated:** A local, single-machine gateway the owner fully controls: one OpenAI-compatible API endpoint + one CLI + one web dashboard in front of all his AI provider accounts (API keys AND consumer subscription logins, several accounts per provider). Requests are routed down an owner-defined account sequence per model, auto-failing over on rate limits, quota exhaustion and errors. The dashboard/CLI show usage, spend, account health, and manage accounts, sequences, enable/disable, and model catalog freshness.
- **Goal and success measure:** Owner points any existing tool (Codex, Claude Code, scripts, chat clients) at one local base URL and never manually swaps keys again; zero dropped requests when one account hits its limit; usage/spend per account visible at a glance. Success = all owner accounts registered, sequences defined, one week of real traffic with automatic failovers visible in the dashboard and no manual key swapping.

## 2. Scope

| In | Out (explicitly) |
|---|---|
| Multi-protocol local proxy: OpenAI-compatible `/v1/chat/completions` + Anthropic-compatible `/v1/messages`, models list, streaming SSE | Multi-user / team deployment, remote access, cloud sync |
| Model pools: pick a model once; every account serving it (any provider/subscription/API) forms an automatic pool under the preferred first account; swaps notify the owner | Manual per-request account picking (requests carry only the model name) |
| Clean-traffic practices per account (official API shapes, standard headers, strict rate-limit respect, per-account separation, no shared identifiers) | Hiding traffic from the provider serving it (technically impossible — documented honestly) |
| Client integration: opencode, Hermes, VS Code extensions (Cline/Continue/Roo…), Claude Code, any base_url-configurable tool | Swapping the chat model inside apps that hard-wire their endpoint (ChatGPT desktop, Claude Desktop chat) — honest per-app matrix instead |
| CLI for full management (accounts, sequences, usage, status, serve, refresh) | Billing/payment integration with providers |
| Web dashboard (usage charts, account CRUD, sequence editor, health, EN/AR RTL) | Team/role management (single owner only) |
| Many accounts per provider; account types: API key + OAuth subscription login (Claude Pro/Max, ChatGPT Plus, Gemini) | Reselling/proxying for other people |
| Strict-sequence routing + auto-failover (failover only before first streamed byte) | Per-group round-robin / least-used modes (deferred — failover semantics undefined for MVP) |
| Auto cooldown on 429/quota; owner-set quotas (RPM, monthly spend caps) with demotion | Automatic quota-increase requests |
| Usage ledger: tokens, latency, estimated $, per account/model/day/month | Full prompt/response content logging (metadata only, opt-in body capture later) |
| Auto-refresh model catalog + prices daily; new-model flags | Auto-enabling unknown new models into live sequences without owner mapping |
| Keys + all data stored locally only (Windows Credential Manager + local SQLite) | Any telemetry or external storage of any kind |
| LiteLLM engine for provider breadth (100+ providers day 1) | Writing per-provider HTTP adapters ourselves |

Release target: MVP (v0.1) on the owner's Windows machine.

## 3. Current system (evidence)

| Area | What exists | Evidence |
|---|---|---|
| Codebase | Nothing — greenfield | `D:\AI agent Swaps` directory listing, 0 entries (2026-12-06) |
| Owner stack defaults | Python 3.12+ typed/async, FastAPI, SQLite/Postgres, Tailwind v4 dark terminal aesthetic, React 19, TanStack Query, Zustand | Owner global config (`CLAUDE.md`), Code section |
| Engine candidate | LiteLLM — 100+ providers, Router with multiple deployments per model, cooldowns, fallbacks, price map | https://github.com/BerriAI/litellm (to be re-verified against current docs at specify/plan time) |

## 4. Impact map

| Part | Change | Callers / dependents to re-check | Risk |
|---|---|---|---|
| Provider adapter layer | New — LiteLLM Router wrapper | Proxy API, health checker, catalog refresher | LiteLLM API drift between versions; pin + controlled upgrades |
| Proxy API (`/v1/*`) | New — OpenAI-compatible surface | Every AI tool the owner points at it | Streaming correctness (SSE passthrough), error-shape compatibility |
| Router/failover engine | New | Proxy, CLI status | Cooldown race conditions under concurrent requests |
| SQLite ledger | New | Dashboard, CLI usage, caps | Locking under WAL; retention growth |
| Credential store | New — Windows Credential Manager via keyring | Account CRUD, OAuth token refresh | DPAPI scope: same Windows user only; backup story |
| Dashboard SPA | New | FastAPI static hosting | EN/AR RTL correctness; chart perf with long ranges |
| Catalog refresher | New — daily job | Dashboard, router model mapping | Provider `/models` shape differences; price-map staleness |
| OAuth subscription logins | New — Claude Pro/Max, ChatGPT, Gemini flows | Keyring, token refresher | Token refresh breakage on provider UI changes; ToS risk (owner accepts per account) |
| Client integration surface | New — one endpoint for every AI tool | opencode, Hermes, VS Code extensions, Claude Code, scripts | Protocol-shape differences (OpenAI vs Anthropic SSE/event formats); apps that refuse custom endpoints |

## 5. Users and roles

| Role | Can see | Can do | Plan / limits |
|---|---|---|---|
| Owner (only human user; local) | Everything: accounts, keys (masked), usage, spend, sequences, health | Full CRUD, reorder, enable/disable, caps, refresh, serve | All limits come from his provider accounts, not this app |
| Client tools (Codex, Claude Code, scripts, chat clients) | OpenAI-compatible API only | Send requests with an optional local proxy token | Governed by the sequence + caps the owner defines |

## 6. Journeys

**J1 — First run / onboarding.** `aiswap init` → wizard creates DB + keyring entries, opens dashboard empty states → owner adds first account (pick provider, paste key or run OAuth login) → assigns it to model group → done; dashboard shows account "active".
**J2 — Add API-key account.** Dashboard or CLI `aiswap accounts add` → provider, label, key → key validated with a cheap test call → stored in Credential Manager, reference in DB.
**J3 — Add subscription login.** `aiswap accounts add --type oauth claude` → browser OAuth flow → tokens stored in keyring → ToS acknowledgment checkbox required → refresh scheduler armed.
**J4 — Define a sequence.** `aiswap sequences set gpt-4.1 --order acc1,acc2,acc3` or dashboard drag-editor → saved; test-call button in dashboard walks the chain.
**J5 — Normal request.** Tool sends `POST 127.0.0.1:<port>/v1/chat/completions` model `gpt-4.1` → router picks first healthy account → provider call → response streamed back; ledger row written.
**J6 — Failover.** Account #1 returns 429 (or quota error / 5xx / network fail) → marked cooling (Retry-After respected) → next account tried transparently → client sees one success; ledger marks which account served and that failover occurred.
**J7 — Spend cap hit.** Monthly estimated spend for an account crosses its cap → account demoted to last position (or disabled, per cap setting) + dashboard badge + CLI warning on next command.
**J8 — New model appears.** Daily refresher pulls provider model list/price changes → dashboard "new models" flag → owner maps it to a group/sequence (or a default rule catches it).
**J9 — Review usage.** Dashboard charts (tokens, $, per account/model/day/month) or `aiswap usage show --month`.
**J10 — Update engine.** `aiswap update-check` reports new LiteLLM release + new supported providers; owner upgrades in one command.
**J11 — Point a tool at the gateway.** `aiswap clients` prints the exact snippet for each installed tool: opencode provider config, VS Code extension base_url settings, Claude Code `ANTHROPIC_BASE_URL`/`ANTHROPIC_AUTH_TOKEN` env vars, generic OpenAI-compatible. Owner pastes once; the tool now uses the same swap gateway as everything else.
**J12 — Model pool.** Owner selects model `glm-5.3` once and marks his preferred subscription as first entry; the pool auto-includes all 5 accounts serving it (2 subscriptions + 3 APIs). Requests route down the pool; when the top account rate-limits, the swap happens automatically and a notification (time, from → to, reason) appears in the dashboard and the CLI.

### 6.1 Supported clients matrix (evidence to re-verify at specify/plan time)

| Client | How it connects | Status |
|---|---|---|
| opencode | Custom provider in config → OpenAI-compatible base_url; also supports Anthropic-protocol providers | native — both protocols |
| Claude Code (CLI / VS Code terminal) | `ANTHROPIC_BASE_URL` + `ANTHROPIC_AUTH_TOKEN` env vars | native via env vars — needs `/v1/messages` |
| VS Code extensions: Cline, Roo Code, Continue, Kilo Code | Settings: custom OpenAI-compatible base_url + key | native — OpenAI protocol |
| Hermes | Expected OpenAI-compatible base_url config; exact mechanism verified at build | to verify (expected native) |
| Multica (multica-ai/multica — shared task board where people + AI coding agents work as teammates; multica.ai) | Orchestrates coding-agent sessions; agents carry their own model config and route through the gateway like any other client; if Multica itself exposes an LLM provider setting it is expected OpenAI-compatible — verify at build | native via its agents — mechanism verify at build |
| Generic tools/scripts (LangChain, curl, chat clients) | Any OpenAI-compatible base_url | native |
| Claude Desktop (chat) | Chat model endpoint is hard-wired; NOT swappable. Partial integration only: this tool can expose an MCP server so Claude Desktop uses gateway accounts for tool-calls | partial — chat model not swappable, honest limitation |
| ChatGPT desktop (chat) | No custom endpoint support | not supported for chat — documented limitation |

ASSUMPTION to verify at build: exact config mechanism for Hermes; Claude Desktop MCP integration shape; Multica's own LLM provider setting (its agents are the primary path). Each row's mechanism is re-checked against current tool docs before release; the matrix ships in `aiswap clients` output and the README.

### 6.2 Product shape, installation and daily use (owner question Q15)

**Shape — one background service, three surfaces:**

| Surface | What it is | When you touch it |
|---|---|---|
| Background service | `aiswap serve` running as a user-session auto-start app (NOT a Windows system service — Credential Manager/DPAPI secrets are per-user, so the process must run as the logged-in user) | Never — starts with Windows automatically |
| Tray icon | Small icon in the system tray: green/yellow/red status, hover shows account states, menu: open dashboard, pause proxy, disable/enable an account, check updates, quit | Glance at it; click when something changed |
| Web dashboard | `http://127.0.0.1:8787` (settings) — full management UI: pools, sequences, usage charts, notifications, caps, catalog | When you want detail: usage, adds/edits, notifications |
| CLI (`aiswap`) | Same management power as the dashboard, scriptable: init, serve, accounts, pools/sequences, usage, caps, notifications, clients, doctor, refresh, update, export/import | Terminal work and automation |

**Daily use (steady state): zero commands.** Tools point at `127.0.0.1:8787`; swaps happen and are announced via tray + notification center; you open the dashboard when you want to look.

**Install (two supported paths, all OSes):**

1. `uv tool install aiswap` (primary path; Windows/macOS/Linux — needs Python, which the owner has) → `aiswap init` wizard → `aiswap service install` registers auto-start (Startup entry / launchd / systemd user unit) → done.
2. Windows standalone `.exe` installer (secondary path, packaging target once stable; no Python required) → same `aiswap init` flow.

Upgrade: `uv tool upgrade aiswap` or `aiswap update` (checks + guides); uninstall: `aiswap service uninstall` + `uv tool uninstall aiswap`, with optional `--purge-keys` to wipe Credential Manager entries.

**First run (10 minutes):** `aiswap init` → pick language (EN/AR) → add accounts (paste keys or OAuth logins) → confirm pools (auto-built from catalog) → pick preferred account per model → `aiswap clients` prints snippets → paste into your tools.

## 7. Requirements

| ID | Requirement | Priority | Source |
|---|---|---|---|
| FR-1 | All accounts, keys, tokens, usage and config stored locally only; no telemetry, no cloud sync; proxy binds 127.0.0.1 | must | Q5 (condition on engine choice) |
| FR-2 | Account CRUD: add/remove/edit/enable/disable; multiple accounts per provider; types: `api_key`, `oauth_subscription`; keys/tokens in OS keyring with ONE keyring entry per secret field (api_key; oauth access / refresh / expiry separately — respects Credential Manager blob limits), DB stores references only | must | Q1, Q8 + adversarial F8 |
| FR-3 | Per-model (and model-group) ordered account sequences; CLI + dashboard drag reorder; strict mode only in MVP (round-robin/least-used deferred to later release) | must | Q6 |
| FR-4 | Local multi-protocol proxy: OpenAI-compatible `/v1/chat/completions` + `/v1/models` (aggregated view) + `/v1/completions`; Anthropic-compatible `/v1/messages` with correct Anthropic streaming event shapes; streaming SSE passthrough, non-streaming JSON — every tool configures the same local base URL. Model groups are canonical names; on collision in `/v1/models` the group wins; responses echo the client's requested model name | must | Q2 + Q13 + adversarial F6/F7 |
| FR-5 | Auto-failover down the sequence on 429 / quota-exhausted / 5xx / network error / timeout, respecting Retry-After; max chain depth 5. Failover is allowed only BEFORE the first response byte is forwarded to the client; after streaming has begun, the gateway emits a protocol-native terminal error event (OpenAI error chunk / Anthropic `error` SSE event) and ledgers a `partial` row with tokens-so-far. Per-attempt timeouts (settings-tunable): connect 10s, first-byte 60s, stream-idle 60s — timeout counts as failover trigger before first byte, partial-error path after | must | Q6 + adversarial F1/F2 |
| FR-6 | Cooldown management: cooldown stored as a duration, evaluated against a monotonic clock; expiry parsed from per-provider header map (Retry-After delta or HTTP-date, `x-ratelimit-*`, `anthropic-ratelimit-*`; default 60s when absent); scheduled cheap health check re-opens accounts | must | Q7 + adversarial F12/F13 |
| FR-7 | Owner-set per-account quotas: RPM, daily/monthly spend caps; cap breach → demote or disable (owner's choice per cap) + alert badge | must | Q7, Q11 |
| FR-8 | Usage ledger per request: timestamp, account, model group, tokens in/out, cached/cache-read/cache-write token counts, latency, est. cost, status (`ok`/`partial`/`failed`), attempt_count, failover_chain (JSON), client_label; gateway always requests usage upstream (`stream_options.include_usage`) and falls back to tokenizer estimate flagged `estimated=true` when a provider omits usage | must | Q10 + adversarial F4/F15 |
| FR-9 | Dashboard (local web): usage charts, per-account health/limits/cooldown, account CRUD, sequence editor, catalog + new-model flags, spend caps, EN/AR toggle with full RTL, dark terminal aesthetic | must | Q2, Q12 |
| FR-10 | CLI (`aiswap`): init, serve, accounts/sequences/usage/status/caps/refresh/update-check/doctor/export/import/clients | must | Q2 |
| FR-11 | Daily auto-refresh of model catalog + prices into local DB; new models flagged, routable after mapping or default-group rule | must | Q9 |
| FR-12 | OAuth subscription logins (Claude Pro/Max, ChatGPT Plus/Codex, Gemini) — per-provider gated on a build-time feasibility spike (verified / unsupported status recorded before release); automatic token refresh with a single-flight per-account refresh lock and atomic persist of rotated refresh tokens; per-account ToS acknowledgment required before enabling | must (gated) | Q8 + adversarial F3 |
| FR-13 | Engine up-to-date path: update-check against LiteLLM releases; one-command upgrade with config migration notes | should | Q9 / "must be allows uptodate" |
| FR-14 | Security hygiene: proxy auth token REQUIRED by default (generated at `init`, embedded in `aiswap clients` snippets); Host/Origin validation on the proxy; dashboard localhost-only; keys never logged (redaction); config-change audit log | must | engineering + adversarial F10 |
| FR-15 | Backup/restore: `aiswap export/import` JSON (keyring secrets exported encrypted or excluded — owner choice at build) | should | engineering |
| FR-16 | Client integration pack: tested config snippets/env vars per tool (opencode, Hermes, VS Code extensions, Claude Code, generic OpenAI-compatible); `aiswap clients` prints them; per-app matrix documents what is native, env-var-based, or impossible | must | Q13 |
| FR-17 | Model pools: when the owner maps a model group, the system auto-includes every account (any provider, API-key or subscription) whose catalog serves that model; owner picks only the model and the preferred first account; routing walks the pool automatically; one model id on several providers is one pool | must | Q14 |
| FR-18 | Swap notifications: every account/provider change is announced — dashboard notification center (time, from → to, reason: rate-limit / quota / cap / error) + CLI notice on affected commands; ledger already records the chain | must | Q14 |
| FR-19 | Clean-traffic practice per account: requests use the provider's official API shape and standard headers only; per-account rate limits strictly respected; no cross-account shared identifiers or routing metadata ever sent to providers; swap logic never transmitted anywhere (swap visibility to other providers: none by architecture; visibility to the serving provider: only its own normal-looking traffic — documented honestly) | must | Q14 |
| FR-20 | Background service + tray: `aiswap serve` auto-starts with the OS as a user-session process (required for Credential Manager access); tray icon with live status (accounts active/cooling, proxy up), menu: open dashboard, pause, per-account quick enable/disable, update check, quit | must | Q15 |
| FR-21 | Packaging & distribution: `uv tool install` primary path for Windows/macOS/Linux; Windows standalone `.exe` installer as secondary path (no Python); `service install/uninstall` commands; clean uninstall incl. optional keyring purge | must | Q15 |

Non-functional requirements:

| ID | Requirement | Target |
|---|---|---|
| NFR-1 | Local-first: zero data leaves the machine except the provider API calls themselves | absolute |
| NFR-2 | Router overhead vs direct provider call: < 100 ms added p50 for non-streaming; streaming first byte passed through without buffering whole response | < 100 ms |
| NFR-3 | Concurrency: ≥ 8 simultaneous client requests with correct cooldown race handling | 8 parallel |
| NFR-4 | SQLite in WAL mode; usage ledger pruned to 90 days by default (configurable) | 90 days default |
| NFR-5 | Costs stored as integer micro-USD (Decimal math, USD only — provider prices are USD); display formats in UI locale | exact |
| NFR-6 | Windows-first (PowerShell friendly); pure-Python deps so macOS/Linux later is a config change, not a rewrite | win32 first |
| NFR-7 | Dashboard + CLI in English and Arabic, full RTL layout for Arabic | 2 locales |
| NFR-8 | Per-attempt upstream timeouts (connect / first-byte / stream-idle) are settings-backed, never infinite | tunable, defaults in FR-5 |
| NFR-9 | SQLite: WAL + busy_timeout + short write transactions; management writes (dashboard/CLI) must never block or fail while proxy traffic is live | no `database is locked` under load |

## 8. Acceptance criteria

| AC | For | Given / When / Then |
|---|---|---|
| AC-1 | FR-1 | Given a fresh install, when the owner adds 2 accounts, then no app-owned location (DB, logs, exports, temp dirs) contains a plaintext key or token; secrets exist only in Windows Credential Manager (verified by scan of app-owned files in tests) |
| AC-2 | FR-2 | Given provider `openai` has accounts A1, A2, when `aiswap accounts add` a third, then list shows 3 with distinct labels, types and states |
| AC-3 | FR-3 | Given sequence for group `gpt-4.1` = [A1, A2], when owner drags A2 above A1 in dashboard or runs `sequences set`, then next requests hit A2 first |
| AC-4 | FR-4 | Given a client sends an OpenAI-format streaming request, when proxied, then SSE chunks stream through incrementally with first forwarded byte ≤ mock-provider first byte + 150 ms (p95, measured by the mock harness), and final usage chunk is ledgered |
| AC-5 | FR-5 | Given A1 returns 429 with Retry-After 30 BEFORE any byte is forwarded, when a request arrives, then it is served by A2 transparently, A1 is cooling for 30s, ledger row shows attempt_count=2 and failover_chain=[A1] |
| AC-6 | FR-5 | Given all accounts in a chain fail, when the request exhausts depth 5, then the client receives a protocol-correct aggregate error naming the chain and reasons (OpenAI envelope on `/v1/chat/completions`, Anthropic `{"type":"error",...}` envelope with proper status on `/v1/messages`) |
| AC-7 | FR-6 | Given A1 cooling, when its health check succeeds after expiry, then A1 returns to active and appears first again |
| AC-8 | FR-7 | Given A1 monthly cap $10 and spend reaches $10.01, when next routing decision occurs, then A1 is demoted/disabled per cap setting and dashboard shows an alert |
| AC-9 | FR-8 | Given any completed request, when queried via `usage show` or dashboard, then tokens, est. cost, latency, account, failover chain match the ledger row — both for providers reporting usage and for the estimated-fallback branch (`estimated=true`) |
| AC-10 | FR-9 | Given locale = AR, when dashboard opens, then layout is RTL, charts/labels localized, toggle persists |
| AC-11 | FR-11 | Given a provider adds model X overnight, when daily refresh runs, then X appears flagged "new" and is not routable until mapped (or default rule matches) |
| AC-12 | FR-12 | Given an OAuth account with expired access token, when a request routes to it, then refresh happens automatically (single-flight: concurrent requests never trigger parallel refreshes; rotated refresh token persisted atomically) and the request succeeds without owner action |
| AC-13 | FR-12 | Given adding an OAuth account without checking the ToS acknowledgment, when saving, then the account stays disabled with an explanatory state |
| AC-14 | FR-14 | Given logs from a full session, when scanned, then no key/token substring appears |
| AC-15 | FR-10 | Given `aiswap doctor`, then it reports DB, keyring, port, each account's reachability, and catalog freshness in one screen |
| AC-16 | FR-4/16 | Given Claude Code configured with the gateway as `ANTHROPIC_BASE_URL`, when a chat request streams, then Anthropic-format SSE events are returned with correct shapes and the ledger records the request |
| AC-17 | FR-4/16 | Given opencode or a VS Code extension configured with the gateway as an OpenAI-compatible provider, when a chat request streams, then OpenAI-format SSE chunks stream correctly end-to-end |
| AC-18 | FR-16 | Given `aiswap clients`, then it prints working config snippets for opencode, Claude Code, Cline-class VS Code extensions and generic OpenAI-compatible tools, with the honest per-app limitation matrix |
| AC-19 | FR-5 | Given streaming from A1 has started and A1 stalls past the stream-idle timeout mid-stream, when the timeout fires, then the client receives a protocol-native terminal error event, and the ledger records `status=partial` with tokens-so-far |
| AC-20 | FR-5 | Given A1 accepts the connection but never sends a first byte within the first-byte timeout, when a request arrives, then failover to A2 happens automatically within the timeout window |
| AC-21 | NFR-9 | Given 8 parallel streaming requests running, when the owner saves a sequence edit and edits a cap in the dashboard simultaneously, then all writes succeed with no `database is locked` error and requests are unaffected |
| AC-22 | FR-14 | Given a request without the proxy token, when sent to `/v1/chat/completions` or `/v1/messages`, then it is rejected with 401 before any provider call; Host header not matching localhost is rejected |
| AC-23 | FR-2 | Given OAuth tokens at real-world sizes (Claude/ChatGPT/Gemini JWTs), when stored, then each secret field fits its own Credential Manager entry with no truncation (storage test) |
| AC-24 | FR-17 | Given GLM-5.3 is served by 2 subscription accounts and 3 API accounts, when the owner picks model `glm-5.3` with preferred account #1, then the pool lists all 5 in preference order and requests route down it automatically |
| AC-25 | FR-18 | Given a request failed over from A1 to A2 (rate limit), when the swap happens, then a notification appears in the dashboard notification center (time, A1 → A2, reason) and the next `aiswap usage show` prints the swap notice; ledger chain matches |
| AC-26 | FR-20 | Given the service installed, when Windows boots and the owner logs in, then the proxy answers on 127.0.0.1:8787 without any manual action and the tray icon shows live status; tray "disable account" takes effect within one request |
| AC-27 | FR-21 | Given a fresh machine, when `uv tool install aiswap && aiswap init && aiswap service install` runs (Windows/macOS/Linux), then the wizard completes and the service is registered; on Windows the `.exe` installer path yields the same result; `aiswap service uninstall --purge-keys` removes autostart and wipes all keyring entries |
| AC-28 | FR-16 | Given Multica configured with its agents pointed at the gateway, when an agent session runs a task, then requests route through the gateway and appear in the ledger with Multica/agent client labels |

## 9. States and edge cases

| Case | Expected behaviour | AC |
|---|---|---|
| Account states | `active` / `cooling(t)` / `disabled` / `quota_exhausted` / `token_expired` / `unverified` — all visible in dashboard + CLI | AC-5, AC-7, AC-13 |
| No accounts for requested model | OpenAI-shaped 404-style error listing the group and hint to map it | AC-6 |
| Duplicate account label | Rejected with clear message | AC-2 |
| Concurrent requests while A1 rate-limits | First 429 flips A1 to cooling under a lock; in-flight requests on A1 finish; no thundering-herd onto A1 | AC-5 |
| OAuth token expired mid-cooldown | `token_expired` state, refresh on next pick, chain continues meanwhile | AC-12 |
| Clock/timezone | Monthly windows in UTC; dashboard renders in local time with timezone label | AC-9 |
| Huge streaming response | Streamed through; ledger aggregates usage from final chunk | AC-4 |
| Provider outage (all 5xx) | Chain exhausts → aggregate error; dashboard marks provider unhealthy | AC-6 |
| Mid-stream provider death (after bytes forwarded) | Failover impossible; protocol-native terminal error event + `partial` ledger row with tokens-so-far | AC-19 |
| Hung provider (connects, never responds) | First-byte timeout → automatic failover before any byte forwarded; idle timeout → partial path mid-stream | AC-20, AC-19 |
| Missing usage in provider response | `stream_options.include_usage` requested upstream; tokenizer estimate flagged `estimated=true` | AC-9 |
| Concurrent OAuth refresh (scheduler + on-demand) | Single-flight per-account refresh lock; rotated refresh token persisted atomically | AC-12 |
| Management write while traffic flows | WAL + busy_timeout + short transactions; no lock errors | AC-21 |
| Catalog refresh fails (network down) | Keeps last good catalog, flags staleness date | AC-11 |
| Deleting an account referenced by sequences | Confirm dialog; references cleaned from all sequences | AC-2 |
| Keyring unavailable (DPAPI error) | `doctor` fails loudly; serve refuses to start rather than silently dropping accounts | AC-15 |

## 10. Data

Entities (SQLite, WAL; async access):
- `accounts` — id, provider, label (unique), type (`api_key`/`oauth_subscription`), state, secret_ref (keyring), base_url_override, tos_ack (bool, oauth), created_at, disabled_reason
- `credentials` (keyring, not DB) — one entry per secret field: API key; OAuth access token, refresh token, expiry (respects Credential Manager blob limits; size-tested AC-23)
- `sequences` — group (canonical name e.g. `gpt-4.1` or alias `fast-chat`), position, account_id, mode (strict in MVP)
- `usage_events` — ts, account_id, group, requested_model, served_model, tokens_in, tokens_out, cache_read_tokens, cache_write_tokens, cost_micros, latency_ms, status (`ok`/`partial`/`failed`), estimated (bool), attempt_count, failover_chain (JSON), client_label, request_id (idempotency)
- `account_quotas` — account_id, kind (rpm/daily_usd/monthly_usd), limit, on_breach (demote/disable)
- `cooldowns` — account_id, duration_seconds, started_at_monotonic, reason, header_source
- `model_catalog` — provider, model_id, display_name, price_in_micros, price_out_micros, cache_read_price_micros, cache_write_price_micros, context_window, first_seen, last_seen, status (known/new/retired)
- `catalog_sync` — provider, ran_at, result
- `audit_log` — ts, actor (cli/dashboard), action, entity, diff-summary
- `settings` — k/v: port, retention_days, locale, proxy_token_hash, refresh schedule, timeouts (connect/first-byte/idle), chain_depth, busy_timeout

Lifecycle: usage_events pruned at 90 days (setting); accounts hard-deleted after confirm with cascade from sequences; export/import for backup. Migration: LiteLLM version bumps handled by FR-13 notes. Sync: none — local DB is the only source of truth. Idempotency: ledger keyed by request id (client request id or generated) to survive retries.

## 11. Security, privacy, compliance

- Threats: local malware reading config → mitigated by keyring (DPAPI); another local user/process calling the proxy → 127.0.0.1 bind + optional token; logs leaking keys → redaction + AC-14; dashboard CSRF → localhost + same-origin + token for state-changing calls; supply chain (LiteLLM dep) → pinned versions, update-check flow.
- Privacy: prompts/responses NOT stored by default (metadata only); opt-in body capture explicitly out of scope for MVP. Nothing leaves the machine except provider calls. No telemetry.
- Provider visibility (owner question Q14, answered honestly): the swap happens locally — no other provider ever sees it, and no routing metadata leaves the machine. A provider sees only the requests that hit its own account, which the gateway shapes as clean, official-API traffic (FR-19): standard headers, strict rate-limit respect, no cross-account identifiers. No tool can hide traffic from the provider receiving it; the realistic protection is clean traffic + never exceeding each account's natural usage pattern. Consumer-subscription risk stays gated by the ToS acknowledgment (AC-13).
- Compliance/legal: using consumer subscriptions (Claude Pro/Max, ChatGPT Plus, Gemini) outside official apps may violate provider ToS — owner explicitly acknowledges per account (AC-13); personal use, no resale (out of scope).

## 12. Operations

- All tunables in `settings` (DB), none hardcoded: port, retention, caps defaults, refresh schedule, chain depth.
- Observability: rotating structured logs (redacted), ledger as the request record, `doctor` command, dashboard status page (per-account last success/error).
- Kill switches: disable any account instantly; `aiswap serve --down` stops proxy; caps act as automatic kill switches per account.
- Rollout: greenfield MVP on owner machine; no flags needed; rollback = reinstall previous version, DB schema migrations via migration tool.

## 13. Test plan

| Test | Type | Covers AC | Data |
|---|---|---|---|
| Keyring-only secret storage scan | integration (real Credential Manager) | AC-1 | fake keys |
| Account CRUD + duplicate rejection | integration (real SQLite) | AC-2 | fake accounts |
| Sequence reorder affects routing order | integration | AC-3 | fake accounts |
| Streaming SSE passthrough end-to-end | API (local mock provider server, real proxy) | AC-4 | synthetic chunks |
| Failover on 429 + Retry-After cooldown | integration | AC-5, AC-7 | mock 429 then 200 |
| Chain exhaustion aggregate error | API | AC-6 | all-mock-fail |
| Concurrent 429 race (8 parallel) | integration | AC-5 | mock mixed |
| Cap breach demotion | integration | AC-8 | scripted spend |
| Ledger accuracy vs response usage | API | AC-9 | fixed-token mock |
| Locale AR/EN + RTL | e2e (Playwright, screenshots) | AC-10 | seeded DB |
| New-model flag not routable until mapped | integration | AC-11 | fake catalog |
| OAuth auto-refresh | integration (mock OAuth server) | AC-12 | fake tokens |
| ToS gate on OAuth add | API | AC-13 | — |
| Log redaction scan | integration | AC-14 | session with fake keys |
| `doctor` output | API/manual | AC-15 | — |
| Dashboard full walkthrough (CRUD, charts, sequence editor) | e2e (Playwright) | AC-2/3/8/9/10 | seeded DB |
| Anthropic-protocol streaming via `/v1/messages` | API (local mock provider, Anthropic-shaped client request) | AC-16 | synthetic events |
| OpenAI-protocol streaming via `/v1/chat/completions` | API | AC-17 | synthetic chunks |
| Client config snippets correctness (`aiswap clients`) | manual + e2e smoke against opencode/Claude Code configs | AC-18 | real tools, fake gateway key |

Regression: n/a greenfield — suite above is the regression base from day 1. Databases tested against real SQLite only (no mocks). Providers mocked at HTTP boundary with a local mock server; real-account smoke checks are the owner's manual pass.

## 14. Coverage matrix

| # | Dimension | Status | Notes / evidence / reason |
|---|---|---|---|
| 1 | Goal and problem | covered | §1 |
| 2 | Scope | covered | §2 |
| 3 | Users and roles | covered | §5 — single owner + local client tools |
| 4 | Plans and entitlements | covered | limits are per provider account (FR-7); app itself has no tiers |
| 5 | User journeys | covered | §6 |
| 6 | States | covered | §9 account states; dashboard empty/loading/error states per FR-9 |
| 7 | Edge cases | covered | §9; concurrency NFR-3; monthly window UTC decided |
| 8 | Undo and recovery | decided | delete = confirmed hard delete + audit trail (§10); disable is the soft path |
| 9 | Notifications | covered | FR-18 swap notification center + CLI notices; cap alerts FR-7; OS toasts later (out of scope) |
| 10 | Data model | covered | §10 |
| 11 | Data lifecycle | covered | §10 retention/export/prune |
| 12 | Source of truth and sync | decided | local DB sole truth; no sync by design (FR-1) |
| 13 | Money and numbers | decided | micro-USD integers, USD only, Decimal math (NFR-5) |
| 14 | Platforms | covered | Windows-first local + cross-OS distribution via uv + Windows .exe (Q15, FR-21); dashboard in any browser; tray (FR-20) |
| 15 | UI placement and navigation | covered | dashboard on 127.0.0.1 + CLI; §2 |
| 16 | i18n and RTL | covered | EN + AR full RTL (owner Q12) |
| 17 | Accessibility | decided | keyboard-navigable dashboard, WCAG-minded contrast per dark terminal aesthetic; full audit later |
| 18 | Onboarding and help | covered | `init` wizard + dashboard empty states (J1) |
| 19 | Security | covered | §11 + FR-14 |
| 20 | Privacy | covered | §11 — metadata only, no telemetry |
| 21 | Compliance and legal | covered | §11 ToS acknowledgment (AC-13) |
| 22 | Abuse and misuse | covered | adversarial F10: proxy token required by default + Host/Origin validation (FR-14, AC-22); runaway-loop protection via chain depth (FR-5) |
| 23 | Dependencies | covered | §4 impact map; provider outage → failover; LiteLLM pinning + FR-13 |
| 24 | Impact on existing behaviour | n/a | greenfield; external tools adopt voluntarily by changing base_url |
| 25 | Performance and scale | covered | NFR-2/3/4 |
| 26 | Observability | covered | §12 + FR-8 |
| 27 | Admin and ops | covered | §12 settings-in-DB, kill switches |
| 28 | Rollout | decided | greenfield MVP; migrations from day 1; rollback via reinstall |
| 29 | Testing | covered | §13 |
| 30 | Acceptance and done | covered | §8 ACs; owner signs off with real accounts (J1–J10 manual pass) |

## 15. Interview log

| Q | Question | Options offered | Owner's answer (verbatim) | Date |
|---|---|---|---|---|
| Q1 | Core engine | Custom app + LiteLLM engine (rec) / Fully custom / one-api as-is | "we can use frist option if all of user data accounts and APIs must be only stored locally" | 2026-12-06 |
| Q2 | Interfaces | CLI + local proxy API (rec) / CLI only / CLI + proxy + dashboard | "CLI + proxy + web dashboard" | 2026-12-06 |
| Q3 | Deployment | Personal this machine (rec) / Central multi-user | "Personal, this machine (Recommended)" | 2026-12-06 |
| Q4 | MVP providers | All supported day 1 (rec) / Only my accounts | "All supported from day 1 (Recommended)" | 2026-12-06 |
| Q5 | Key condition | — (condition attached to Q1) | local-only storage required | 2026-12-06 |
| Q6 | Swap policy | Strict sequence + auto-failover (rec) / Strict only / Smart auto | "Strict sequence + auto-failover (Recommended)" | 2026-12-06 |
| Q7 | Limit detection | Auto headers + my quotas (rec) / Reactive headers / Manual only | "Auto from responses + my quotas (Recommended)" | 2026-12-06 |
| Q8 | Account types | API keys + subscription logins (rec) / API keys only | "API keys + subscription logins (Recommended)" | 2026-12-06 |
| Q9 | Freshness | Auto-refresh catalog (rec) / Manual refresh | "Auto-refresh catalog (Recommended)" | 2026-12-06 |
| Q10 | Cost tracking | Tokens + $ + caps (rec) / Tokens only | "Tokens + $ estimates + caps (Recommended)" | 2026-12-06 |
| Q11 | Caps | included in Q10 rec | accepted caps | 2026-12-06 |
| Q12 | Language | English only (rec) / EN + AR RTL | "English + Arabic (RTL)" | 2026-12-06 |
| Q13 | Client universality | (owner directive, no options needed) | "this must be used in VS code extinction and claude disktop and chatgpt disktop and all places or any thing like hermes and opencode apps, so any place will use same thing to access them" | 2026-12-06 |
| Q14 | Manual+automatic swap, model pools, provider visibility | (owner directive + question) | "is it will be manual and automatic ? for example user select model GLM 5.3 but it shows in 2 subscription and also in 3 APIs so user only select the model and frist provider and model and this system use any of them and just notify the user we change the provider, ( this swap must be local and don't allow the provider know that to avoid any issues or disable sub or APIs in this part )" — answered: both modes; pool per model; notify on swap; local swap invisible to other providers; serving provider always sees its own traffic (honest limit stated) | 2026-12-06 |
| Q15 | Product shape, install, "multica" | Background service + tray (rec) / manual / desktop app · uv (rec) / exe / both · "multica" meaning | "both, as there's app called multica and also recommended must be done also" (Multica = multica-ai/multica task board, verified) + Background service + tray + install "both UV and exe, for windows and all OS" | 2026-12-06 |

## 16. Decisions (engineering, no owner input needed)

| D | Decision | Reason | Alternatives rejected |
|---|---|---|---|
| D1 | Python 3.12+, async, typed; FastAPI proxy; Typer CLI; SQLite via async SQLAlchemy (WAL) | matches owner stack defaults; personal single-file DB per Q-storage answer | Postgres+Redis (heavier than needed locally) |
| D2 | Dashboard = React 19 + Vite SPA + Tailwind v4 (dark terminal aesthetic), Zustand + TanStack Query, built assets served by FastAPI — single `aiswap serve` process | local single-user tool; one process to run/stop; Next.js SSR adds nothing here | separate Next.js server process |
| D3 | Router = thin wrapper over LiteLLM Router (deployments = owner accounts) | battle-tested cooldown/fallback mechanics; provider breadth | hand-rolled per-provider adapters |
| D4 | Mock providers via local mock OpenAI/OAuth server in tests; real SQLite always | owner testing rules (no DB mocks) | respx-only HTTP mocking without a server |
| D5 | Chain depth 5; timeout defaults: connect 10s, first-byte 60s, stream-idle 60s; cooldown default 60s when no header | bounded worst case; safe defaults | unlimited retries / infinite waits |
| D6 | Monthly quota window = UTC; UI shows local time | deterministic accounting | local-month windows |
| D7 | Round-robin / least-used modes cut from MVP (deferred) | owner's chosen option label was "Strict sequence + auto-failover"; per-mode failover semantics undefined and untested — strict-only matches every AC | shipping untested routing modes |
| D8 | Proxy token required by default, generated at `init` | any local process or web page could otherwise burn paid quota (adversarial F10) | optional token |
| D9 | OAuth providers gated on a build-time feasibility spike before FR-12 ships | consumer subscription endpoints are undocumented/unofficial per provider; verify before promising | unconditional FR-12 |
| D10 | One keyring entry per secret field | Windows Credential Manager blob cap (~2,560 B) vs JWT sizes (adversarial F8) | single blob per account |
| D11 | Cost formula includes cache-read/write tokens with their price fields | cache-dominated traffic (Claude Code) otherwise misstates spend and caps (adversarial F5) | in/out tokens only |
| D12 | `aiswap serve` runs as a user-session autostart app, never a Windows system service | Credential Manager/DPAPI secrets are per-user; a SYSTEM service could not read them | Windows Service |
| D13 | Packaging: pyproject + uv tool primary; PyInstaller-built Windows .exe installer secondary; cross-OS via uv (launchd/systemd user units for autostart) | owner wants both paths on all OSes (Q15); uv matches owner tooling | single distribution path |
| D14 | Requests are routed automatically to every enabled account whose catalogue lists the model, in account order; an account with an empty catalogue stays eligible; a pinned pool only overrides the order | owner directive 2026-12-06 ("it should be from the caller ... the gateway covers the swap") and FR-009; supersedes "non-routable until mapped" in FR-015/AC-11 (the default rule is "any account that lists it") | one manually created pool per model |
| D15 | Only account-level failures (rate limit, timeout, network, 5xx, auth) put an account into cooldown; request-specific errors (unknown model, bad request) fail over without cooling | a mistyped model name must not take a healthy account offline | cooling on every upstream error |

## 17. Open items

| Item | Default if not answered | Blocks? |
|---|---|---|
| Proxy default port (default 8787) + CLI/tool name (`aiswap` placeholder) | yes as stated | no |
| Whether exported backups may contain an encrypted key bundle or keys excluded | keys excluded (safest) | no |
| Exact OAuth providers in MVP: Claude Pro/Max, ChatGPT Plus, Gemini assumed | yes as stated | no |
| Default-group rule shape for unmapped new models (default: unmapped = not routable) | yes as stated | no |
| Which VS Code extension(s) the owner actually uses (Cline / Continue / Roo assumed representative) | test with Cline + Continue configs | no |
| Hermes exact config mechanism | verified at build; expected OpenAI-compatible base_url | no |
| Whether Claude Desktop MCP integration is wanted in MVP (default: later — MVP ships the honest limitation only) | MCP later | no |
| OAuth feasibility spike results per provider (Claude / ChatGPT / Gemini) — D9 gate | spike runs first in plan phase; unsupported providers deferred honestly | blocks FR-12 only, not the rest |
| Exact per-provider rate-limit header map (fixtures per provider the owner holds) | built from LiteLLM + owner's providers | no |

## 18. Adversarial review

Fresh-context reviewer (general agent), 2026-12-06. All 15 findings verified; all accepted. F11 accepted with a scoping decision (D7).

| Finding | Verified? | Action taken |
|---|---|---|
| F1 blocker: mid-stream failover impossible after first forwarded byte; FR-5/AC-5 overpromised | yes — fundamental SSE streaming fact | FR-5 split: failover pre-first-byte only; post-byte = protocol-native error event + `partial` ledger; §9 row; AC-19 |
| F2 blocker: hung provider stalls chain — no timeouts defined | yes — none of FR-5's triggers fire on a stall | per-attempt connect/first-byte/idle timeouts (FR-5, NFR-8); AC-20 |
| F3 blocker: OAuth feasibility unverified per provider; concurrent refresh can brick rotating tokens | yes — consumer flows are undocumented per provider | FR-12 gated on build-time spike (D9); single-flight refresh lock + atomic persist; AC-12 updated |
| F4 major: usage absent in streams without `include_usage`; silent zero-cost rows | yes | FR-8: request usage upstream + tokenizer-estimate fallback flagged `estimated`; AC-9 both branches |
| F5 major: cached-token pricing missing; caps wrong for cache-heavy traffic | yes | FR-8/§10: cache-read/write token + price fields; D11 |
| F6 major: model id collisions, group mapping, response `model` field undefined | yes | FR-4: canonical groups, collision rule, echo requested name |
| F7 major: Anthropic-protocol error envelopes unspecified | yes | AC-6 protocol-correct errors both protocols |
| F8 major: Credential Manager ~2,560 B blob cap vs OAuth JWT sizes | yes (CRED_MAX_CREDENTIAL_BLOB_SIZE) | FR-2 one entry per secret field; AC-23 size test |
| F9 major: SQLite writer contention beyond WAL | yes — single writer serialized | NFR-9 busy_timeout + short txns; AC-21 management-under-load test |
| F10 major: optional token + no Host check = local/page-driven quota burn | yes — contradicts §11's own threat list | FR-14 token required by default + Host/Origin validation; AC-22; matrix #22 now covered |
| F11 major: round-robin/least-used modes unsourced, no failover semantics or ACs | partly — modes appeared in Q6 option text, but owner's chosen label was strict-only | deferred out of MVP (D7) |
| F12 minor: absolute wall-clock cooldowns fragile | yes | cooldown as duration + monotonic clock (FR-6, §10) |
| F13 minor: per-provider header shapes differ; single rule untestable | yes | FR-6 per-provider header map + fixtures |
| F14 minor: AC-4/AC-1 untestable as written | yes | AC-4 rewritten measurable (mock harness, +150 ms p95); AC-1 scoped to app-owned locations |
| F15 minor: `failover_from` can't hold multi-hop chains; `client_label` has no capture | yes | schema: attempt_count + failover_chain JSON; client labeling via per-client tokens/header (default unknown) |
