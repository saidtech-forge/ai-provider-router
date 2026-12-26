# Feature Specification: Local AI Provider Swap Gateway

**Feature Branch**: `001-ai-provider-swap`

**Created**: 2026-12-06

**Status**: Draft

**Input**: User description: "app to api to swap between the AI provider subscription using CLIs or APIs for my accounts in many places … one CLI or call and it will be swap between my sub and apis based on model and availability in limits … i can see the usage and subscription and API managing this details so i can add or remove or change sequence of calls and disable … enable many subscription for same provider … all available in market … must be allows uptodate … must be used in VS code extensions and claude desktop and chatgpt desktop and all places or anything like hermes and opencode apps, so any place will use same thing to access them … user only select the model and first provider and this system use any of them and just notify the user we change the provider … swap must be local" (full interview log: `docs/discovery/2026-12-06-ai-provider-swap.md`)

## User Scenarios & Testing *(mandatory)*

### User Story 1 - One endpoint, automatic swapping (Priority: P1)

The owner points any AI application (coding agents, editor extensions, scripts, chat clients) at a single local address with one key. The application requests a model by name; the gateway picks the best available account that serves that model, transparently moving to the next account when one hits its limits, errors, or times out. The application never sees a provider change and never needs reconfiguration.

**Why this priority**: This is the core promise — no more manual key swapping. Everything else exists to serve this.

**Independent Test**: Can be fully tested by registering two accounts for the same model, forcing the first to return a rate-limit response, and verifying a client request still succeeds and is served by the second account.

**Acceptance Scenarios**:

1. **Given** two active accounts serve model "glm-5.3", **When** a client app requests "glm-5.3", **Then** the response comes from the preferred (first) account and is protocol-correct for the endpoint the client used.
2. **Given** the preferred account returns a rate-limit error before any response content is sent, **When** the same request is retried by the gateway, **Then** it succeeds via the second account and the client observes a single normal response.
3. **Given** the preferred account starts streaming and then stalls beyond the idle timeout, **When** the timeout fires, **Then** the client receives a protocol-native error event (not a silent hang) and the usage record marks the request as partial.
4. **Given** streaming has already begun on an account, **When** that account fails mid-stream, **Then** the gateway does NOT silently restart on another account (which would duplicate content); it emits the protocol-correct terminal error.
5. **Given** every account in the chain is unavailable, **When** a request arrives, **Then** the client receives a clear, protocol-correct error naming the accounts tried and the reasons.

### User Story 2 - Model pools with a preferred first account (Priority: P1)

For any model available on several of the owner's accounts (for example GLM 5.3 on two subscriptions and three APIs), the owner picks the model once and marks which account is preferred first. The system builds the pool of all accounts serving that model automatically and walks it in the owner's order. Every account/provider change is announced: a notification in the dashboard (time, from → to, reason) and a notice in the CLI.

**Why this priority**: This is the owner's explicitly described daily interaction — select model once, system does the rest, and tells him when it swapped.

**Independent Test**: Can be tested by registering five accounts across different providers for one model, marking a preference order, and verifying request order, automatic failover, and swap notifications without any per-request input.

**Acceptance Scenarios**:

1. **Given** 5 accounts serve "glm-5.3", **When** the owner selects the model and marks account #1 preferred, **Then** the pool lists all 5 in preference order and subsequent requests route down it with no per-request choices.
2. **Given** account #1 rate-limits, **When** the swap to account #2 happens, **Then** a notification with time, A1 → A2 and the reason appears in the dashboard notification center, and the usage ledger shows the same chain.
3. **Given** the owner reorders the pool, **When** the next request arrives, **Then** the new order is respected immediately.

### User Story 3 - Account management with protected credentials (Priority: P2)

The owner registers many accounts, including several for the same provider, of two kinds: API-key accounts and consumer subscription logins (e.g. plan-based logins). He can edit, temporarily disable, re-enable, or remove any account. Secrets are stored only in the operating system's protected credential store, one entry per secret field; the local database keeps only references. Subscription logins require an explicit terms-of-service acknowledgment before they can be enabled and refresh their access tokens automatically, safely (never two refreshes at once for the same account).

**Why this priority**: Without account management there is nothing to swap between; but it stands beside the proxy rather than before it.

**Independent Test**: Can be tested by adding, disabling, re-enabling and removing accounts via CLI and dashboard, then verifying that no readable secret exists anywhere on disk outside the OS credential store, and disabled accounts stop receiving traffic immediately.

**Acceptance Scenarios**:

1. **Given** a fresh install, **When** the owner adds two accounts, **Then** no app-owned file (database, logs, exports, temp) contains a plaintext secret; secrets exist only in the OS credential store.
2. **Given** an account is disabled, **When** requests arrive for a model it serves, **Then** traffic skips it and its state is visible in dashboard and CLI.
3. **Given** a subscription account whose access token expired, **When** a request routes to it, **Then** the token refreshes automatically (single-flight) and the request succeeds without owner action.
4. **Given** the owner tries to enable a subscription account without acknowledging the terms warning, **When** saving, **Then** the account stays disabled with an explanatory state.

### User Story 4 - Usage, spend and health visibility (Priority: P2)

The owner can see, per account and per model: request counts, token usage, estimated cost, latency, failures and every swap. He can set spending caps per account (monthly/daily) and request-rate caps; reaching a cap demotes or disables the account per his choice and raises an alert. A health view shows each account's state (active, cooling, disabled, quota exhausted, token expired) and recent errors.

**Why this priority**: The owner explicitly asked to "see the usage and subscription" — this is the control tower; caps protect his money.

**Independent Test**: Can be tested by running scripted traffic through the gateway and verifying ledger rows, dashboard charts, cap breach demotion and the alert badge all agree on the same numbers.

**Acceptance Scenarios**:

1. **Given** any completed request, **When** the owner views usage in dashboard or CLI, **Then** tokens, cost estimate, latency, account and failover chain match the ledger row (including estimated-flag rows where a provider omitted usage data).
2. **Given** an account with a monthly cap of $10 reaches $10.01 estimated spend, **When** the next routing decision occurs, **Then** the account is demoted or disabled per the owner's cap setting and an alert is visible.
3. **Given** the dashboard in Arabic, **When** opened, **Then** the layout is fully RTL with localized labels, and the choice persists.

### User Story 5 - Always current (Priority: P3)

The system refreshes its catalog of available models and prices across all providers on a daily schedule and shows what's new; a new model becomes usable once the owner maps it (or a default rule matches). An update check reports new releases of the underlying provider-adapter engine and applies upgrades in one guided step.

**Why this priority**: "Must be allows uptodate" — but staleness for a day does not break the core promise.

**Independent Test**: Can be tested by simulating a provider adding a model, triggering refresh, and verifying the new-model flag and the not-routable-until-mapped rule.

**Acceptance Scenarios**:

1. **Given** a provider adds a new model overnight, **When** the daily refresh runs, **Then** the model appears flagged "new" and is not routable until mapped (or a default rule matches).
2. **Given** a refresh attempt fails (network down), **When** the owner checks status, **Then** the last good catalog remains in force with its staleness date shown.

### User Story 6 - Installs and runs like an appliance (Priority: P3)

The owner installs via a one-command package-manager path (all desktop OSes) or a standalone Windows installer. After setup, the gateway auto-starts with the OS, lives in the system tray (live status, quick account enable/disable, open dashboard), serves the dashboard in the browser, and is fully manageable from the CLI. A wizard covers first run: language, accounts, pools, and printing ready-to-paste configuration for every installed AI tool (including an honest matrix of which apps can and cannot be pointed at a custom endpoint).

**Why this priority**: Determines daily quality of life, but the gateway is useful even started manually.

**Independent Test**: Can be tested by installing on a clean machine, completing the wizard, rebooting, and verifying the proxy answers without any manual action and the tray reflects real state.

**Acceptance Scenarios**:

1. **Given** a clean machine, **When** the install path completes and the OS is rebooted, **Then** the proxy answers on its local address with no manual start, and the tray icon shows live account status.
2. **Given** the owner asks for client configs, **When** he runs the clients command, **Then** working snippets for his tools (coding-agent CLIs, editor extensions, generic OpenAI-compatible apps) are printed, with documented limitations for apps that cannot use a custom endpoint (e.g. chat model inside ChatGPT desktop / Claude Desktop chat).
3. **Given** uninstall with secret purge, **When** it completes, **Then** autostart is removed and every stored credential is wiped from the OS credential store.

### Edge Cases

- What happens when a provider accepts the connection but never responds? A per-attempt first-byte timeout triggers automatic failover before any content is sent; mid-stream, the idle timeout produces a protocol-native terminal error and a partial ledger row.
- What happens when two requests hit a rate limit at the same moment? One cooldown flip wins under a lock; in-flight requests finish; no thundering-herd onto the cooled account.
- What happens when a requested model has no accounts? A protocol-correct error listing the model group and how to map it.
- What happens when a provider omits usage data in streaming responses? The gateway requests usage upstream when supported and otherwise records a tokenizer-based estimate flagged as estimated, so caps and cost views never silently undercount.
- What happens when the same model id exists on multiple providers? One pool; responses echo the model name the client asked for.
- What happens when the owner edits settings while traffic flows? Management writes never block or fail the proxy; no database-lock errors.
- What happens when a subscription login's refresh token rotates during a scheduled and an on-demand refresh at once? A per-account single-flight lock guarantees one refresh; the rotated token is persisted atomically.
- What happens when the OS credential store is unavailable? Startup fails loudly with a diagnostic rather than silently dropping accounts.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: System MUST expose a local-only API endpoint speaking both OpenAI-compatible chat completions and Anthropic-compatible messages formats, including streaming, so any tool configured with a custom endpoint can use it unchanged.
- **FR-002**: System MUST route each request to the first healthy account in the owner-defined pool for the requested model, failing over on rate-limit, quota-exhaustion, server errors, network errors and timeouts, honoring provider-provided retry hints.
- **FR-003**: System MUST limit failover to before the first forwarded response byte; after streaming begins, failures MUST produce a protocol-native terminal error event and a partial usage record with tokens counted so far.
- **FR-004**: System MUST enforce per-attempt timeouts (connection, first byte, mid-stream idle) with configurable values, and a bounded failover chain depth (default 5).
- **FR-005**: System MUST cool down an account automatically after rate-limit/quota responses, deriving the cooldown from provider headers where available (per-provider mapping, sensible default otherwise), and re-open accounts via scheduled lightweight health checks.
- **FR-006**: System MUST support unlimited accounts per provider, of two kinds: API-key accounts and subscription (OAuth-style) logins; subscription flows are gated per provider on a verified feasibility check and per-account terms acknowledgment before enablement.
- **FR-007**: System MUST store all secrets only in the OS protected credential store, one entry per secret field; the local database MUST keep references only. All other data lives in a local database; nothing is sent to any third party except configured provider calls.
- **FR-008**: System MUST let the owner create, edit, enable/disable, reorder and remove accounts and pools from both CLI and dashboard; removal requires confirmation and cleans pool references.
- **FR-009**: System MUST auto-build each model's pool from accounts whose catalog serves that model, with the owner choosing only the preferred order.
- **FR-010**: System MUST announce every account/provider change via a dashboard notification center (time, from → to, reason) and CLI notices, and record the chain in the usage ledger.
- **FR-011**: System MUST record per-request usage: time, account, model, input/output token counts, cache token counts, latency, estimated cost, status (ok/partial/failed), estimated flag, attempt count and failover chain — estimating with a flagged fallback when providers omit usage data.
- **FR-012**: System MUST support owner-set per-account caps (requests per minute, daily/monthly spend) whose breach demotes or disables the account per the owner's choice, with an alert.
- **FR-013**: System MUST provide a local web dashboard: usage charts, per-account health/limits/cooldowns, account CRUD, pool editor, catalog with new-model flags, caps, notifications, in English and Arabic with full RTL.
- **FR-014**: System MUST provide a CLI covering init, serve, service install/uninstall, accounts, pools/sequences, usage, caps, notifications, client-config printing, refresh, update, doctor, export/import.
- **FR-015**: System MUST auto-refresh the provider model catalog and prices daily into the local store, flag new models, and keep them non-routable until mapped (or matched by a default rule).
- **FR-016**: System MUST print tested, ready-to-paste configuration for supported client apps (coding-agent CLIs, editor extensions, Multica-orchestrated agents, generic OpenAI-compatible tools) and document honestly which apps cannot use a custom endpoint.
- **FR-017**: System MUST run as a user-session auto-start background process with a tray icon showing live status and quick controls (open dashboard, pause, per-account enable/disable, update check, quit).
- **FR-018**: System MUST generate a required access token at first run for its own API, validate it on every request, restrict the endpoint to loopback, and never log secrets.
- **FR-019**: System MUST offer backup export/import of all non-secret data, retention pruning of usage history (default 90 days), and clean uninstall including optional credential purge.
- **FR-020**: System MUST provide an update path that checks new releases of the provider-adapter engine, reports newly supported providers, and upgrades in one guided step with migration notes.

### Key Entities *(include if feature involves data)*

- **Account**: a provider account the owner holds — provider, label, kind (API key / subscription), state (active, cooling, disabled, quota-exhausted, token-expired), credential references, optional quota settings, terms acknowledgment for subscription kind.
- **Credential**: one secret field per OS-credential-store entry — API key, or subscription access/refresh tokens with expiry; referenced, never copied, by Account.
- **Model group (pool)**: a canonical model name the owner selected; ordered list of accounts; auto-populated from the catalog; the unit of routing.
- **Usage event**: one row per request — account, pool, requested/served model, token counts (incl. cache), latency, estimated cost, status, estimated flag, attempt count, failover chain, client label, request id.
- **Catalog entry**: a provider model — name, prices (incl. cache pricing), context window, first/last seen, status (known/new/retired).
- **Notification**: a swap or alert event — time, kind, from → to, reason, read/unread.
- **Setting**: one tunable — port, locale, retention, timeouts, chain depth, refresh schedule, token hash.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: A client application configured once continues to receive successful responses across account rate-limits without any manual intervention (verified over a week of real use with at least one automatic swap observed and announced).
- **SC-002**: Failover adds no visible disruption: requests failing over before first byte complete with a single normal response; 100% of mid-stream failures end with a protocol-correct error event, never a silent hang.
- **SC-003**: First-run setup (install → accounts added → pools confirmed → at least one tool configured) completes in under 15 minutes.
- **SC-004**: After steady-state setup, daily operation requires zero commands; 100% of swaps appear as notifications within 2 seconds of occurring.
- **SC-005**: Secret audit passes: zero plaintext secrets in any app-owned location outside the OS credential store, verified by automated scan.
- **SC-006**: Dashboard answers "how much did each account cost / serve this month?" in under 5 seconds for a month of personal-scale traffic.
- **SC-007**: Routing overhead versus calling a provider directly is imperceptible in normal chat use (non-streaming added latency under 100 ms typical; streaming first byte passed through without full-response buffering).
- **SC-008**: Eight simultaneous client applications/streams work concurrently without errors, lock failures or dropped requests.

## Assumptions

- Single owner, single machine, personal use; no multi-user or remote access in v1.
- The owner's operating systems provide a per-user protected credential store (Windows first; macOS/Linux via their native key stores).
- Providers' official API shapes and rate-limit headers differ; per-provider handling is expected and fixture-tested for the providers the owner actually holds.
- Subscription (consumer plan) logins rely on unofficial endpoints for some providers; each ships only after a feasibility spike and carries an explicit per-account terms acknowledgment — unsupported providers are reported honestly rather than faked.
- English + Arabic are the v1 languages; other locales come later without redesign.
- Model catalog freshness is daily; real-time provider announcements are out of scope.
- The product name/command is "aiswap" (working name); final naming can change before release without functional impact.
