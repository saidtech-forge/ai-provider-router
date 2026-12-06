# Contract: Management API (/api/*) — used by dashboard and CLI

Same auth token as the proxy (FR-018). JSON. All mutations write audit_log (FR-014). Errors: `{"detail": …}` FastAPI-shaped with proper status.

## Status & health
- `GET /api/status` → proxy up, version, per-account states, cooldown remaining, pool sizes, catalog freshness, oauth support status
- `GET /api/doctor` → checks: DB, keyring, port, each account reachability (cheap call), catalog staleness (AC-15/doctor)

## Accounts
- `GET /api/accounts` — list incl. state, quotas, secret-ref names (never values)
- `POST /api/accounts` — {provider, label, kind, api_key?|base_url_override?}; api_key stored to keyring immediately; verify call optional
- `PATCH /api/accounts/{id}` — edit label/provider/base_url/enable/disable (+`tos_ack` path for oauth)
- `DELETE /api/accounts/{id}` — confirm flag required; cascades pool entries (AC-2)
- `POST /api/accounts/{id}/verify` — cheap test call → state transition

## Pools
- `GET /api/pools` — groups with ordered accounts + catalog-suggested candidates (FR-009)
- `PUT /api/pools/{group}` — set ordered account list (+preferred flag) — full replace
- `DELETE /api/pools/{group}`
- `POST /api/pools/{group}/test` — walk the chain with a tiny request, report per-account result

## Usage & caps
- `GET /api/usage?group=&account=&client=&from=&to=&aggregate=day|month` — ledger aggregates (tokens, cost_micros, counts, failovers)
- `GET /api/usage/events?limit=&offset=` — raw rows (paged)
- `GET /api/caps` / `PUT /api/caps/{account_id}` — quota kind/limit/on_breach
- `GET /api/notifications?unread=` / `POST /api/notifications/read` — center feed (FR-010)

## Catalog & settings
- `POST /api/catalog/refresh` — run refresh now; `GET /api/catalog?status=new` — incl. new-model flags
- `GET /api/settings` / `PATCH /api/settings` — port, locale, retention, timeouts, chain depth, cooldown default
- `GET /api/clients` — tool config snippets + limitation matrix (FR-016)
- `POST /api/export` → JSON (secrets excluded); `POST /api/import` — restore (FR-019)
