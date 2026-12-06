# Tasks: Local AI Provider Swap Gateway

**Input**: Design documents from `/specs/001-ai-provider-swap/` (plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md)

**Tests**: REQUIRED — constitution Principle III (test-first, real SQLite, network-boundary mocks only).

## Phase 1: Setup

- [ ] T001 Scaffold Python package per plan.md: `pyproject.toml` (hatchling, deps: fastapi uvicorn typer rich httpx litellm sqlalchemy aiosqlite keyring platformdirs pydantic pystray pillow ulid-py), `src/aiswap/__init__.py`, `__main__.py`, ruff + pytest config in pyproject
- [ ] T002 [P] Dashboard scaffold in `dashboard/`: Vite + React 19 + TS + Tailwind v4 + Zustand + TanStack Query + recharts, build script outputs to `src/aiswap/static/`
- [ ] T003 Create CI workflow `.github/workflows/ci.yml` per ci-cd-baseline skill (lint, typecheck, pytest with keyrings.alt, dashboard build, Playwright e2e job)

## Phase 2: Foundational (blocks all stories)

- [ ] T004 [US?] — none; implement `src/aiswap/db.py`: async engine factory, WAL + busy_timeout=5000 pragma, versioned DDL migrations (`schema_version` table)
- [ ] T005 Implement `src/aiswap/models.py`: all entities from data-model.md (accounts, pools, usage_events, account_quotas, cooldowns, catalog, catalog_sync, notifications, settings, audit_log) with enums + constraints
- [ ] T006 [P] Implement `src/aiswap/config.py`: platformdirs paths, SettingsStore (DB k/v + typed defaults: port 8787, locale, retention 90d, chain_depth 5, timeouts 10/60/60, cooldown_default 60)
- [ ] T007 [P] Implement `src/aiswap/secrets.py`: keyring wrapper, one entry per field (`account:{id}:api_key|oauth_access|oauth_refresh|oauth_expiry`), service `aiswap` / test prefix; write tests/unit/test_secrets.py FIRST (real store on Windows, AC-1, AC-23)
- [ ] T008 [P] Implement `src/aiswap/cooldown.py`: duration + monotonic expiry, per-provider header map parser (Retry-After delta/date, x-ratelimit-*, anthropic-ratelimit-*), default 60s; tests/unit/test_cooldown.py FIRST (AC-5, F12/F13)
- [ ] T009 Implement `src/aiswap/ledger.py`: usage_events writer (idempotent on request_id), micro-USD Decimal cost math incl. cache tokens, cap-breach check; tests/unit/test_ledger.py FIRST (AC-9, F4/F5)
- [ ] T010 [P] Implement `src/aiswap/notifier.py` + `audit.py`: notification center store + audit log writer; tests in tests/unit/test_notifier.py
- [ ] T011 Implement `src/aiswap/catalog.py`: catalog store + refresh from provider model lists + LiteLLM price map, new/retired status transitions; tests/unit/test_catalog.py FIRST (AC-11)

**Checkpoint**: foundation ready — US work can start

## Phase 3: US1 — One endpoint, automatic swapping (P1, MVP)

**Goal**: multi-protocol proxy routes down pools with bounded failover. Independent test: two accounts, first rate-limits → client still succeeds via second; protocol-correct streams.

- [ ] T012 [US1] tests/integration/test_openai_api.py FIRST: non-stream + stream happy path on mock provider, 429→failover (AC-5), chain exhaustion (AC-6), auth 401 (AC-22), streaming shapes (AC-4)
- [ ] T013 [US1] tests/integration/test_anthropic_api.py FIRST: /v1/messages non-stream + SSE event sequence, translate correctness, Anthropic error envelopes (AC-16)
- [ ] T014 [US1] tests/integration/test_streaming_edge.py FIRST: mid-stream stall → terminal error + partial ledger (AC-19); first-byte timeout → failover (AC-20); include_usage injection; estimated usage fallback (AC-9)
- [ ] T015 [US1] Implement `src/aiswap/router.py`: pool resolution by requested model, ordered healthy accounts (cooldown/disabled/quota filtering), race-safe cooldown flip (lock), cap-breach demotion hooks
- [ ] T016 [US1] Implement `src/aiswap/engine.py`: LiteLLM acompletion wrapper — stream/non-stream, connect/first-byte/idle timeouts, usage extraction + tokenizer estimate fallback, per-attempt bookkeeping
- [ ] T017 [US1] Implement `src/aiswap/proxy/errors.py` + `translate.py`: protocol error envelopes per contracts; OpenAI⇄Anthropic translation
- [ ] T018 [US1] Implement `src/aiswap/proxy/streaming.py`: SSE relay with first-byte boundary state; terminal error events per protocol; no full buffering
- [ ] T019 [US1] Implement `src/aiswap/proxy/app.py` + `openai_routes.py` + `anthropic_routes.py`: FastAPI factory, token auth, Host/Origin validation, routes per contracts, lifespan job wiring
- [ ] T020 [US1] Wire ledger + notifier + attempt bookkeeping through the proxy request path (failover_chain, attempt_count, client_label, request_id)

**Checkpoint**: US1 demoable via curl against mock providers

## Phase 4: US2 — Model pools + notifications (P1)

**Goal**: pools with preferred order, auto-candidates, swap notifications. Independent test: 5 accounts/1 model, reorder → order respected; swap notifies.

- [ ] T021 [US2] tests/integration/test_pools.py FIRST: pool CRUD via management API, reorder affects routing (AC-3), suggestion list from catalog, swap notification content (AC-25/24)
- [ ] T022 [US2] Implement `src/aiswap/api/management.py` (part 1): /api/status, /api/pools CRUD + test-walk endpoint, /api/notifications (+read), /api/accounts CRUD + verify (needed by pools UI), /api/doctor
- [ ] T023 [US2] Implement `src/aiswap/cli.py` (part 1): init wizard, serve, accounts add/list/edit/enable/disable/remove/verify, pools list/set/remove/test, notifications list/read, doctor, --locale/--json

**Checkpoint**: full management loop works headless

## Phase 5: US3 — Accounts + protected credentials (P2)

- [ ] T024 [US3] tests/integration/test_accounts_flow.py FIRST: add→verify→disable→skip-in-routing→remove cascade; oauth kind gated `unsupported (spike pending)` + tos_ack path (AC-13); no plaintext scan (AC-1)
- [ ] T025 [US3] Wire keyring lifecycle into accounts API/CLI (store on add, delete on remove, refs in DB), duplicate-label rejection, export/import (secrets excluded) in `api/management.py` + `cli.py` (AC-27 partial)

## Phase 6: US4 — Usage, spend, health visibility (P2)

- [ ] T026 [US4] tests/integration/test_usage_caps.py FIRST: aggregates correctness incl. estimated rows, cap breach demote/disable + alert notification (AC-8, AC-9), retention pruning
- [ ] T027 [US4] Implement usage/caps endpoints + `aiswap usage`/`aiswap caps` CLI; health job (service/health.py) marking unhealthy + recovery (AC-7); jobs.py wiring (R6)
- [ ] T028 [US4] Dashboard: build all pages (Status, Accounts, Pools editor with reorder, Usage charts, Notifications, Settings) with en/ar + RTL switch, dark terminal aesthetic; api.ts client; e2e: dashboard/tests/e2e — smoke + AR RTL screenshot (AC-10)

## Phase 7: US5 — Always current (P3)

- [ ] T029 [US5] tests/integration/test_catalog_flow.py FIRST: refresh job adds model → `new` flag, non-routable until mapped (AC-11); sync-failure staleness retention; `aiswap refresh` + update-check honest stub (status + release notes link; no auto-upgrade in MVP — documented)

## Phase 8: US6 — Appliance (P3)

- [ ] T030 [US6] Implement `src/aiswap/service/servicectl.py` + `tray.py`: HKCU Run autostart install/uninstall (+--purge-keys), pystray tray menu per FR-017; tests/integration/test_service.py FIRST (install/uninstall registry, AC-27)
- [ ] T031 [US6] Implement `aiswap clients` snippet generator (opencode, Claude Code env, Cline-class, generic) + limitation matrix (AC-18); AC-28 Multica entry in matrix
- [ ] T032 [US6] Dashboard static mount + tray-serve integration; final Playwright pass with screenshots (no console errors, happy path, error state, screenshot)

## Phase 9: Polish

- [ ] T033 Redaction sweep in logging + doctor hardening (AC-14); structured rotating logs
- [ ] T034 README + quickstart validation run (owner manual pass list), version pin + update-notes scaffolding (FR-020 path)
- [ ] T035 Full local CI run green: ruff, mypy/pyright, pytest, dashboard build + e2e; quickstart.md scenarios 1–10 verified

## Dependencies & Order

Setup → Foundational (T004–T011) → US1 (T012–T020, blocks US2 routing assertions) → US2 → US3/US4 (parallelizable) → US5 → US6 → Polish.
Parallel: T002 dashboard scaffold agent can run in a worktree during Phase 2; T006–T008, T010 [P]; T012–T014 test files [P].

## MVP strategy

US1+US2+US3 = swappable core (today's must). US4 dashboard = control tower. US5/US6 complete the appliance. OAuth spike stays honestly deferred (R5).
