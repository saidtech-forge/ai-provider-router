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
- `GET /api/pools` — *pinned* pools (ordered accounts, each with `display_provider`) plus `suggestions: [{model_id, providers}]` for other models those accounts list. Routing needs no pool: a request goes to every enabled account whose catalogue lists the model; a pinned pool only overrides the order (FR-009)
- `POST /api/pools/from-model` `{model_id}` — pin a pool named after a catalogued model, holding every enabled account that lists it (404 not in catalogue, 409 already pinned)
- `PUT /api/pools/{group}` — set ordered account list (+preferred flag) — full replace
- `DELETE /api/pools/{group}`
- `POST /api/pools/{group}/test` — walk the chain with a tiny request, report per-account result

## Usage & caps
- `GET /api/usage?group=&account=&client=&from=&to=&aggregate=day|month` — ledger aggregates (tokens, cost_micros, counts, failovers)
- `GET /api/usage/events?limit=&offset=` — raw rows (paged)
- `GET /api/caps` / `PUT /api/caps/{account_id}` — `kind` is `rpm` (requests/minute), `daily_usd` or `monthly_usd` (limit in micro-USD); `on_breach` is `demote` or `disable`; anything else is a 422
- `GET /api/notifications?unread=` / `POST /api/notifications/read` — center feed (FR-010)

## Catalog & settings
- `POST /api/catalog/refresh` — run refresh now; `GET /api/catalog?status=new` — incl. new-model flags
- `GET /api/settings` / `PATCH /api/settings` — `{port, locale, retention_days, chain_depth, timeouts: {connect_s, first_byte_s, idle_s}, cooldown_default_s, refresh_schedule_hours}`; unknown keys are a 422; a changed `port` applies after restart
- `GET /api/clients` — tool config snippets + limitation matrix (FR-016)
- `POST /api/export` → JSON (secrets excluded); `POST /api/import` — restore (FR-019)
