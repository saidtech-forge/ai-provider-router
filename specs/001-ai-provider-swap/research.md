# Research: 001-ai-provider-swap

All unknowns resolved from the discovery interview (Q1–Q15) and decisions D1–D13. No NEEDS CLARIFICATION remains. Verification tasks at build time are listed in V-items.

## R1 — Provider adapter layer

- **Decision**: Call providers through LiteLLM's `acompletion` (completion layer) inside **our own** router loop. We do NOT use LiteLLM's Router/cooldown classes.
- **Rationale**: We need exact ownership of: the pre-first-byte failover boundary, per-attempt timeouts, dual-protocol output (OpenAI + Anthropic), our own cooldown/health semantics, and a testable single-unit router. LiteLLM still gives 100+ provider adapters and the price map — satisfying "all providers in market, up to date".
- **Alternatives**: LiteLLM Router class (rejected: duplicates/conflicts with our cooldown + boundary control); hand-written per-provider HTTP adapters (rejected: permanent maintenance burden against the "up to date" requirement).
- **V1**: Re-verify `litellm.acompletion` streaming + `stream_options={"include_usage": True}` support and the price-map API name against current LiteLLM docs before wiring (Context7).

## R2 — Anthropic protocol surface

- **Decision**: Implement `/v1/messages` natively: translate Anthropic request shape → OpenAI-style call → translate result/stream back to Anthropic message + SSE event shapes (`message_start`, `content_block_delta`, `message_delta`, `message_stop`, `error`), in `proxy/translate.py`.
- **Rationale**: Small, well-documented surface; full control of the terminal `error` event needed by the failover boundary.
- **Alternatives**: LiteLLM's adapter transforms (rejected for MVP: extra API surface to verify under time pressure; revisit later).
- **V2**: Verify against Anthropic Messages API docs (Context7) before writing translate tests.

## R3 — Storage engine details

- **Decision**: SQLite, WAL, `busy_timeout=5000ms`, short write transactions, one async engine; DDL migrations via a versioned `schema_version` table (no Alembic for MVP — schema is small and local).
- **Rationale**: Personal scale; management-under-load test (AC-21) proven by busy_timeout + short txns.
- **Alternatives**: Postgres+Redis (rejected: Discovery Q-storage answer); Alembic (deferred: YAGNI until schema churn).

## R4 — Secrets

- **Decision**: `keyring` library; service name `aiswap`, test prefix `aiswap-test`; one entry per secret field (`account:{id}:api_key`, `account:{id}:oauth_access`, `account:{id}:oauth_refresh`, `account:{id}:oauth_expiry`). Windows Credential Manager via keyring's Win32 backend.
- **Rationale**: Blob-limit safety (adversarial F8); real-store tests on Windows.
- **CI note**: GitHub runners have no user keyring → tests that need a backend use `keyrings.alt.InsecureDictionary` file backend in CI only (explicitly NOT in local Windows runs, which use the real store).

## R5 — Subscription (OAuth) logins

- **Decision**: Deferred in v0.1 per constitution gate: accounts of kind `oauth_subscription` are accepted in schema, but enablement returns status `unsupported (spike pending)` until the per-provider feasibility spike lands (v0.2). Surfaced honestly in status/doctor; never silently missing.
- **Rationale**: FR-006 explicitly gates this; consumer endpoints are unofficial and must be spiked first.

## R6 — Background jobs

- **Decision**: Plain asyncio tasks with jittered daily intervals (catalog refresh, health checks), started/stopped in FastAPI lifespan. No scheduler framework.
- **Rationale**: YAGNI (Principle V); two jobs don't justify a dependency.

## R7 — Tray & autostart

- **Decision**: pystray menu (status, open dashboard, pause, per-account quick toggle, update check, quit). Autostart: Windows — `HKCU\...\CurrentVersion\Run` registry value launching `aiswap tray` (user session, DPAPI-compatible); macOS/Linux — launchd agent / systemd user unit (same CLI, shipped after Windows-first validation).
- **Rationale**: Discovery D12 (user-session requirement) + D13.

## R8 — Dashboard

- **Decision**: React 19 + Vite SPA, Tailwind v4 dark terminal aesthetic, Zustand (locale/session), TanStack Query (all `/api/*`), recharts (usage). Built `dist/` is copied to `src/aiswap/static/` and mounted by the API process. i18n: two static dictionaries (en/ar) + `dir="rtl"` switching — no i18n framework (YAGNI at 2 locales).
- **V3**: Playwright e2e must capture AR RTL screenshot (owner UI rule).

## R9 — Cost math

- **Decision**: integer micro-USD (`cost_micros`), Decimal at boundaries; prices from LiteLLM's price map plus per-provider catalog overrides; cache-read/write priced separately when the provider reports cache tokens.
- **Rationale**: NFR-5; adversarial F5.

## R10 — Idempotency & client labels

- **Decision**: ledger request id = client `X-Request-Id`/Anthropic `metadata.request_id` if provided else generated ULID; client label from optional `X-Client-Label` header or per-client token name recorded at auth; default `unknown`.
- **Rationale**: adversarial F15; multi-tool visibility in usage views.
