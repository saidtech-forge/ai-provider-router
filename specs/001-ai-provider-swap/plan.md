# Implementation Plan: Local AI Provider Swap Gateway

**Branch**: `001-ai-provider-swap` | **Date**: 2026-12-06 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/001-ai-provider-swap/spec.md`

## Summary

A local-only gateway that fronts every AI provider account the owner holds (many per provider; API keys now, subscription logins gated). One multi-protocol proxy (OpenAI + Anthropic compatible, streaming), a tray/CLI/dashboard management surface, model pools with owner-preferred order, automatic failover on limits/errors/timeouts with a strict pre-first-byte boundary, per-request usage ledger with cost estimates and caps, daily model-catalog refresh, EN/AR dashboard. Engine breadth via LiteLLM's completion layer inside a custom router loop (full control of failover/timeouts/protocols).

## Technical Context

**Language/Version**: Python 3.12+ (typed, async); Node 20+ only for the dashboard build

**Primary Dependencies**: FastAPI + uvicorn, Typer + Rich (CLI), httpx, LiteLLM (provider adapters + price map), SQLAlchemy 2.0 async + aiosqlite, keyring, platformdirs, pystray + Pillow (tray), React 19 + Vite + TypeScript + Tailwind v4 + Zustand + TanStack Query + recharts (dashboard)

**Storage**: SQLite (WAL, busy_timeout 5000, short write transactions) via async SQLAlchemy; secrets in OS credential store only (keyring; Windows Credential Manager)

**Testing**: pytest + pytest-asyncio; real SQLite temp DBs (never mocked); real OS keyring on Windows (service prefix `aiswap-test`), `keyrings.alt` fallback only in CI; in-process mock provider server (FastAPI on random port) at the network boundary; Playwright for dashboard e2e

**Target Platform**: Windows first (owner machine), packaged via uv for all desktop OSes; PyInstaller .exe as secondary Windows path

**Project Type**: local service + CLI + web dashboard (single process serves API and built SPA)

**Performance Goals**: routing overhead < 100 ms typical (non-streaming); streaming first byte relayed without buffering; 8 concurrent streams; 100% of swaps notified within 2 s

**Constraints**: loopback bind only; token-authenticated; zero plaintext secrets outside OS credential store; failover only before first forwarded byte; no telemetry

**Scale/Scope**: single user, ~10–50 accounts, personal request volumes; MVP scope per spec user stories 1–6 with subscription logins (US3 OAuth part) gated/deferred honestly

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Status | Evidence |
|---|---|---|
| I. Local-first & privacy | pass | loopback bind + token auth (FR-018); keyring-only secrets (FR-007); no telemetry anywhere in design |
| II. Provider respect | pass | official shapes only (contracts); per-provider header map; strict limit respect (FR-002/005) |
| III. Test-first | pass | TDD tasks per phase; real SQLite; network-boundary mock providers; regression tests for streaming/failover/cooldown |
| IV. Streaming correctness | pass | pre-first-byte failover rule (FR-003); protocol-native terminal errors; no full-response buffering |
| V. Simplicity | pass | strict pools only; plain asyncio background jobs (no scheduler framework); single process |
| VI. Observability | pass | ledger per request; doctor; structured rotating redacted logs |
| VII. Bilingual | pass | en/ar dicts + RTL as first-class dashboard feature |

Post-design re-check: no violations. Subscription (OAuth) logins intentionally deferred behind the constitution's feasibility-spike gate — surfaced as `unsupported (spike pending)` in status, never silently missing.

## Project Structure

### Documentation (this feature)

```text
specs/001-ai-provider-swap/
├── plan.md              # This file
├── research.md          # Phase 0 output
├── data-model.md        # Phase 1 output
├── quickstart.md        # Phase 1 output
├── contracts/           # Phase 1 output
│   ├── openai-api.md
│   ├── anthropic-api.md
│   ├── management-api.md
│   └── cli.md
└── tasks.md             # /speckit-tasks output
```

### Source Code (repository root)

```text
pyproject.toml                # uv/hatchling package; deps; tool config
src/aiswap/
├── __init__.py
├── __main__.py               # python -m aiswap → cli
├── cli.py                    # Typer app (contracts/cli.md)
├── config.py                 # paths (platformdirs), settings store (DB k/v + defaults)
├── db.py                     # async engine, WAL/busy_timeout, DDL migrations (versioned)
├── models.py                 # ORM entities (data-model.md)
├── secrets.py                # keyring wrapper: one entry per field, service prefixes
├── cooldown.py               # duration+monotonic cooldowns; per-provider header map
├── catalog.py                # provider model/price catalog + daily refresh job
├── router.py                 # pool resolution → ordered healthy accounts; race-safe cooldowns
├── engine.py                 # LiteLLM acompletion calls: stream/non-stream, timeouts, usage extraction/estimation
├── ledger.py                 # usage rows, micro-USD cost math (incl. cache), caps check
├── notifier.py               # notification center store
├── audit.py                  # config-change audit log
├── proxy/
│   ├── app.py                # FastAPI factory: auth, Host/Origin check, static SPA, lifecycle (jobs)
│   ├── openai_routes.py      # /v1/chat/completions, /v1/completions, /v1/models
│   ├── anthropic_routes.py   # /v1/messages
│   ├── streaming.py          # SSE relay; first-byte boundary; terminal error events
│   ├── errors.py             # protocol-correct envelopes (per protocol + HTTP status)
│   └── translate.py          # OpenAI ⇄ Anthropic payload translation
├── api/
│   └── management.py         # /api/* REST for dashboard + CLI (contracts/management-api.md)
├── service/
│   ├── jobs.py               # asyncio background jobs: health checks, catalog refresh
│   ├── health.py             # cheap account health checks
│   └── servicectl.py         # autostart install/uninstall (HKCU Run; launchd/systemd user units later)
├── tray.py                   # pystray tray (menu per FR-017)
└── static/                   # built dashboard SPA (dashboard/dist copied here at build)
dashboard/                    # React 19 + Vite + TS + Tailwind v4 SPA source
├── src/
│   ├── main.tsx, App.tsx
│   ├── api.ts                # TanStack Query client of /api/*
│   ├── i18n.ts               # en/ar dicts; RTL switch (dir attribute)
│   └── pages/                # Status, Accounts, Pools, Usage, Notifications, Settings
└── tests/e2e/                # Playwright smoke + RTL screenshot
tests/
├── conftest.py               # tmp real DB, mock provider server, real-keyring fixtures, app client
├── unit/                     # router, cooldown, ledger cost math, translate, catalog
├── integration/              # proxy APIs (both protocols, streaming), caps, secrets, jobs
└── e2e/                      # Playwright dashboard (incl. AR RTL screenshot)
.github/workflows/ci.yml     # ci-cd-baseline: lint, typecheck, tests, dashboard build, e2e
```

**Structure Decision**: Single Python package (`src/aiswap`) with an embedded dashboard subproject (`dashboard/`) built to static assets served by the same process — one thing to install, run and stop (Discovery D2/D13).

## Complexity Tracking

> No constitution violations. Note (not a violation): custom router loop over LiteLLM's completion layer instead of LiteLLM's Router class — required to own the failover boundary, per-attempt timeouts and dual-protocol streaming (Discovery D3 refinement; see research.md R1).
