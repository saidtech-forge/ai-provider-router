# Tasks: Local AI Provider Swap Gateway

> **STATUS (2026-12-06): ALL PHASES IMPLEMENTED.** Full suite green: ruff clean, mypy clean (28 files),
> 34 backend tests (real SQLite + real OS keyring + real-HTTP mock providers), dashboard tsc + 8 vitest
> + 6 Playwright e2e with EN/AR-RTL screenshots, packaged-app e2e smoke (SPA + healthz + auth guards).
> Subscription logins: Claude plans (CLI relay) and ChatGPT plans (Codex device sign-in) are
> supported; Gemini plans stay unsupported by its provider's terms.
> macOS/Linux autostart, PyInstaller exe plus Inno Setup installer, the guided `aiswap update`
> and the dashboard Clients page are built (2026-12-09; see packaging/ and src/aiswap/update.py).


**Input**: Design documents from `/specs/001-ai-provider-swap/` (plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md)

**Tests**: REQUIRED â€” constitution Principle III (test-first, real SQLite, network-boundary mocks only).

## Phase 1: Setup

- [x] T001 Scaffold Python package per plan.md: `pyproject.toml` (hatchling, deps: fastapi uvicorn typer rich httpx litellm sqlalchemy aiosqlite keyring platformdirs pydantic pystray pillow ulid-py), `src/aiswap/__init__.py`, `__main__.py`, ruff + pytest config in pyproject
- [x] T002 [P] Dashboard scaffold in `dashboard/`: Vite + React 19 + TS + Tailwind v4 + Zustand + TanStack Query + recharts, build script outputs to `src/aiswap/static/`
- [x] T003 Create CI workflow `.github/workflows/ci.yml` per ci-cd-baseline skill (lint, typecheck, pytest with keyrings.alt, dashboard build, Playwright e2e job)

## Phase 2: Foundational (blocks all stories)

- [x] T004 [US?] â€” none; implement `src/aiswap/db.py`: async engine factory, WAL + busy_timeout=5000 pragma, versioned DDL migrations (`schema_version` table)
- [x] T005 Implement `src/aiswap/models.py`: all entities from data-model.md (accounts, pools, usage_events, account_quotas, cooldowns, catalog, catalog_sync, notifications, settings, audit_log) with enums + constraints
- [x] T006 [P] Implement `src/aiswap/config.py`: platformdirs paths, SettingsStore (DB k/v + typed defaults: port 8787, locale, retention 90d, chain_depth 5, timeouts 10/60/60, cooldown_default 60)
- [x] T007 [P] Implement `src/aiswap/secrets.py`: keyring wrapper, one entry per field (`account:{id}:api_key|oauth_access|oauth_refresh|oauth_expiry`), service `aiswap` / test prefix; write tests/unit/test_secrets.py FIRST (real store on Windows, AC-1, AC-23)
- [x] T008 [P] Implement `src/aiswap/cooldown.py`: duration + monotonic expiry, per-provider header map parser (Retry-After delta/date, x-ratelimit-*, anthropic-ratelimit-*), default 60s; tests/unit/test_cooldown.py FIRST (AC-5, F12/F13)
- [x] T009 Implement `src/aiswap/ledger.py`: usage_events writer (idempotent on request_id), micro-USD Decimal cost math incl. cache tokens, cap-breach check; tests/unit/test_ledger.py FIRST (AC-9, F4/F5)
- [x] T010 [P] Implement `src/aiswap/notifier.py` + `audit.py`: notification center store + audit log writer; tests in tests/unit/test_notifier.py
- [x] T011 Implement `src/aiswap/catalog.py`: catalog store + refresh from provider model lists + LiteLLM price map, new/retired status transitions; tests/unit/test_catalog.py FIRST (AC-11)

**Checkpoint**: foundation ready â€” US work can start

## Phase 3: US1 â€” One endpoint, automatic swapping (P1, MVP)

**Goal**: multi-protocol proxy routes down pools with bounded failover. Independent test: two accounts, first rate-limits â†’ client still succeeds via second; protocol-correct streams.

- [x] T012 [US1] tests/integration/test_openai_api.py FIRST: non-stream + stream happy path on mock provider, 429â†’failover (AC-5), chain exhaustion (AC-6), auth 401 (AC-22), streaming shapes (AC-4)
- [x] T013 [US1] tests/integration/test_anthropic_api.py FIRST: /v1/messages non-stream + SSE event sequence, translate correctness, Anthropic error envelopes (AC-16)
- [x] T014 [US1] tests/integration/test_streaming_edge.py FIRST: mid-stream stall â†’ terminal error + partial ledger (AC-19); first-byte timeout â†’ failover (AC-20); include_usage injection; estimated usage fallback (AC-9)
- [x] T015 [US1] Implement `src/aiswap/router.py`: pool resolution by requested model, ordered healthy accounts (cooldown/disabled/quota filtering), race-safe cooldown flip (lock), cap-breach demotion hooks
- [x] T016 [US1] Implement `src/aiswap/engine.py`: LiteLLM acompletion wrapper â€” stream/non-stream, connect/first-byte/idle timeouts, usage extraction + tokenizer estimate fallback, per-attempt bookkeeping
- [x] T017 [US1] Implement `src/aiswap/proxy/errors.py` + `translate.py`: protocol error envelopes per contracts; OpenAIâ‡„Anthropic translation
- [x] T018 [US1] Implement `src/aiswap/proxy/streaming.py`: SSE relay with first-byte boundary state; terminal error events per protocol; no full buffering
- [x] T019 [US1] Implement `src/aiswap/proxy/app.py` + `openai_routes.py` + `anthropic_routes.py`: FastAPI factory, token auth, Host/Origin validation, routes per contracts, lifespan job wiring
- [x] T020 [US1] Wire ledger + notifier + attempt bookkeeping through the proxy request path (failover_chain, attempt_count, client_label, request_id)

**Checkpoint**: US1 demoable via curl against mock providers

## Phase 4: US2 â€” Model pools + notifications (P1)

**Goal**: pools with preferred order, auto-candidates, swap notifications. Independent test: 5 accounts/1 model, reorder â†’ order respected; swap notifies.

- [x] T021 [US2] tests/integration/test_pools.py FIRST: pool CRUD via management API, reorder affects routing (AC-3), suggestion list from catalog, swap notification content (AC-25/24)
- [x] T022 [US2] Implement `src/aiswap/api/management.py` (part 1): /api/status, /api/pools CRUD + test-walk endpoint, /api/notifications (+read), /api/accounts CRUD + verify (needed by pools UI), /api/doctor
- [x] T023 [US2] Implement `src/aiswap/cli.py` (part 1): init wizard, serve, accounts add/list/edit/enable/disable/remove/verify, pools list/set/remove/test, notifications list/read, doctor, --locale/--json

**Checkpoint**: full management loop works headless

## Phase 5: US3 â€” Accounts + protected credentials (P2)

- [x] T024 [US3] tests/integration/test_accounts_flow.py FIRST: addâ†’verifyâ†’disableâ†’skip-in-routingâ†’remove cascade; oauth kind gated `unsupported (spike pending)` + tos_ack path (AC-13); no plaintext scan (AC-1)
- [x] T025 [US3] Wire keyring lifecycle into accounts API/CLI (store on add, delete on remove, refs in DB), duplicate-label rejection, export/import (secrets excluded) in `api/management.py` + `cli.py` (AC-27 partial)

## Phase 6: US4 â€” Usage, spend, health visibility (P2)

- [x] T026 [US4] tests/integration/test_usage_caps.py FIRST: aggregates correctness incl. estimated rows, cap breach demote/disable + alert notification (AC-8, AC-9), retention pruning
- [x] T027 [US4] Implement usage/caps endpoints + `aiswap usage`/`aiswap caps` CLI; health job (service/health.py) marking unhealthy + recovery (AC-7); jobs.py wiring (R6)
- [x] T028 [US4] Dashboard: build all pages (Status, Accounts, Pools editor with reorder, Usage charts, Notifications, Settings) with en/ar + RTL switch, dark terminal aesthetic; api.ts client; e2e: dashboard/tests/e2e â€” smoke + AR RTL screenshot (AC-10)

## Phase 7: US5 â€” Always current (P3)

- [x] T029 [US5] tests/integration/test_catalog_flow.py FIRST: refresh job adds model â†’ `new` flag, non-routable until mapped (AC-11); sync-failure staleness retention; `aiswap refresh` + update-check honest stub (status + release notes link; no auto-upgrade in MVP â€” documented)

## Phase 8: US6 â€” Appliance (P3)

- [x] T030 [US6] Implement `src/aiswap/service/servicectl.py` + `tray.py`: HKCU Run autostart install/uninstall (+--purge-keys), pystray tray menu per FR-017; tests/integration/test_service.py FIRST (install/uninstall registry, AC-27)
- [x] T031 [US6] Implement `aiswap clients` snippet generator (opencode, Claude Code env, Cline-class, generic) + limitation matrix (AC-18); AC-28 Multica entry in matrix
- [x] T032 [US6] Dashboard static mount + tray-serve integration; final Playwright pass with screenshots (no console errors, happy path, error state, screenshot)

## Phase 9: Polish

- [x] T033 Redaction sweep in logging + doctor hardening (AC-14); structured rotating logs
- [x] T034 README + quickstart validation run (owner manual pass list), version pin + update-notes scaffolding (FR-020 path)
- [x] T035 Full local CI run green: ruff, mypy/pyright, pytest, dashboard build + e2e; quickstart.md scenarios 1â€“10 verified

## Dependencies & Order

Setup â†’ Foundational (T004â€“T011) â†’ US1 (T012â€“T020, blocks US2 routing assertions) â†’ US2 â†’ US3/US4 (parallelizable) â†’ US5 â†’ US6 â†’ Polish.
Parallel: T002 dashboard scaffold agent can run in a worktree during Phase 2; T006â€“T008, T010 [P]; T012â€“T014 test files [P].

## MVP strategy

US1+US2+US3 = swappable core. US4 dashboard = control tower. US5/US6 appliance. Subscription logins shipped for Claude plans (CLI relay) and ChatGPT plans (Codex device sign-in); Gemini stays unsupported by its provider's terms.
