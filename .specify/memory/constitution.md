# AI Agent Swaps Constitution

## Core Principles

### I. Local-First & Privacy (NON-NEGOTIABLE)
Every secret, account, usage record and setting lives on the owner's machine only. Secrets go exclusively into the OS credential store (never in readable files or the database). No telemetry, no cloud sync, no third-party endpoints except the AI provider APIs the owner configures. The proxy binds to loopback only. Any change that sends user data off-machine is a constitution violation.

### II. Provider Respect (Clean Traffic)
Requests to providers use their official API shapes and standard headers only. Each account's rate limits are strictly respected. No cross-account shared identifiers or routing metadata is ever transmitted. The swap logic itself never leaves the machine. Overloading or disguising traffic beyond official APIs is prohibited.

### III. Test-First (NON-NEGOTIABLE)
Tests are written before the behavior they cover (red-green-refactor). Tests always run against real local databases and the real OS credential store; databases are never mocked. Provider APIs are mocked at the network boundary with a local mock server. Streaming, failover and cooldown behavior must have regression tests from day one.

### IV. Streaming Correctness
The gateway is protocol-faithful: OpenAI-format and Anthropic-format requests and streams must behave exactly as the official APIs would. Failover may only occur before the first forwarded byte; after that, failures produce protocol-native error events and honest partial ledgers. No buffering of whole streams.

### V. Simplicity (YAGNI)
Strict owner-defined sequences only until a need is proven. No routing modes, features or abstractions beyond the discovery spec. Every tunable lives in configuration, none hardcoded. Complexity must be justified in writing during plan review.

### VI. Observability & Honest Ledger
Every request produces a ledger row (account, model, tokens, cost estimate, status, failover chain). Logs are structured, rotated, and redacted of secrets. A doctor command must be able to diagnose the system from its own records.

### VII. Bilingual by Design
CLI output and dashboard ship in English and Arabic with full RTL layout; locale is a first-class setting, not an afterthought.

## Additional Constraints

- Single-owner, personal-machine product; multi-user/remote access is out of scope.
- Consumer subscription logins (OAuth) carry provider ToS risk: gated per provider on a feasibility spike and per-account owner acknowledgment, never enabled silently.
- Engine breadth comes from an upstream adapter library (kept pinned; upgrades are deliberate, one-command, with migration notes).

## Development Workflow

- Spec-driven: constitution → /speckit-specify → /speckit-plan → /speckit-tasks → implement → /speckit-converge; every step reviewed before the next.
- Discovery specs (docs/discovery/) are the evidence base; plans must cite them.
- Every non-trivial change ships with a test plan; UI changes are browser-tested (Playwright) with screenshots before completion.
- CI baseline (lint, tests, security) must pass before any merge.

## Governance

This constitution supersedes all other practices. Amendments require a written rationale in the spec folder and a migration note. Complexity contrary to Principle V must be justified at plan review and rejected by default.

**Version**: 1.0.0 | **Ratified**: 2026-12-06 | **Last Amended**: 2026-12-06
