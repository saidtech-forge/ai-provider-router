# Quickstart: validate 001-ai-provider-swap end-to-end

## Prerequisites
- Windows (primary), Python 3.12+, uv; Node 20+ for dashboard build; Playwright browsers for e2e.

## Setup
```powershell
uv sync                                    # backend + dev deps
cd dashboard; npm install; npm run build; cd ..   # builds SPA into src/aiswap/static
uv run pytest                              # full suite (unit + integration, real SQLite + real keyring)
```

## Run
```powershell
uv run aiswap init          # wizard: locale, token, first account + pool
uv run aiswap serve         # foreground gateway (dashboard on http://127.0.0.1:8787)
uv run aiswap doctor        # one-screen health
```

## Scenario checks (map to spec ACs)
1. **Swap + notify (US2/AC-24, AC-25)**: register two accounts for one model; make the first rate-limit (mock provider or low-RPM account); send a chat request → success via account #2; notification + ledger chain show A1→A2.
2. **Streaming both protocols (AC-4, AC-16, AC-17)**: `curl -N` a streaming chat completion and a streaming `/v1/messages` against the local mock provider → incremental chunks in correct shapes; first forwarded byte within +150 ms of mock's first byte (test harness measures p95).
3. **Mid-stream failure (AC-19)**: mock provider kills the stream mid-way → client receives protocol-native terminal error; ledger row `status=partial` with tokens-so-far.
4. **Caps (AC-8)**: script spend past a monthly cap → account demoted/disabled per setting + alert visible.
5. **Secrets (AC-1, SC-005)**: add accounts → scan DB/logs/temp for any key substring → zero hits; entries visible in Windows Credential Manager under `aiswap`.
6. **Management under load (AC-21)**: 8 parallel streams while saving a pool + editing a cap in dashboard → no `database is locked`, no failed requests.
7. **AR RTL (AC-10)**: switch locale to Arabic → RTL layout screenshot (Playwright) persists across reload.
8. **New model (AC-11)**: mock provider adds a model → refresh → flagged new, not routable until mapped.
9. **Doctor (AC-15)**: stop mock provider → doctor reports the unreachable account and catalog staleness, exit 2.
10. **Client configs (AC-18)**: `aiswap clients` prints working snippets (opencode, Claude Code env vars, editor extension base_url, generic) + honest limitations (ChatGPT/Claude desktop chat).

Full acceptance matrix: discovery spec §8. Contracts: `contracts/`.
