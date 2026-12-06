# Contract: Management API (/api/*) — used by dashboard and CLI

Same auth token as the proxy (FR-018). JSON. All mutations write audit_log (FR-014). Errors: `{"detail": …}` FastAPI-shaped with proper status.

## Status & health
- `GET /api/status` → proxy up, version, per-account states, `cooldowns: [{account_id, remaining_s, until, reason}]` (`until` = UTC ISO end of the rest; `reason` `quota` = balance or plan limit used up, rested until a stated reset when the provider gives one), catalog freshness, subscription support status
- `GET /api/doctor` → checks: DB, keyring, port, each account reachability (cheap call), catalog staleness (AC-15/doctor)

## Accounts
- `GET /api/accounts` — list incl. state, `display_provider`, quotas, `cooldown_reason`, `cooldown_remaining_s`, `cooldown_until` (UTC ISO); never secret values
- `POST /api/accounts` — `{provider, label, api_key, base_url_override?}` for API keys. `provider` is `openai`, `anthropic`, `gemini` (`google` accepted), `openrouter` (base URL defaulted) or `custom` (base URL required, routed as OpenAI-compatible). Several accounts per provider are allowed (each has its own catalogue). Subscription logins are not added here (422)
- `PATCH /api/accounts/{id}` — `{label?, enabled?}`; enabling a resting account (cooling / quota_exhausted / unhealthy) ends the rest ("retry now")
- `DELETE /api/accounts/{id}?confirm=true` — cascades pool entries (AC-2), wipes its keyring entries, revokes a ChatGPT session
- `POST /api/accounts/{id}/verify` — cheap test call → state transition

## Subscriptions
- `GET /api/subscriptions` — per provider (`chatgpt`, `claude`, `gemini`): CLI installed + version, signed in, plan, `routable`, `status` (`connected` / `ready` / `needs_setup` / `blocked` / `not_supported`), reason, next step, install hint. Read-only; never returns token values
- `POST /api/subscriptions/claude/connect` — `{acknowledge_terms: true, config_dir?, oauth_token?, label?}` → 201 account (`provider: claude-cli`, `kind: oauth_subscription`). 422 without the acknowledgement, without the CLI, or when not signed in / token not from `claude setup-token`; 409 if that login or token is already connected. Requests are served by the local `claude` CLI (its own tools, hooks and user settings off). Requests carrying tools go through the tool relay: the caller's tools are offered to the CLI as an MCP server at `POST /mcp/relay/{secret}` (one-time secret, loopback only, outside the token guard), Claude's tool calls are returned to the caller as normal tool calls, and the caller's tool results resume the paused CLI session (15-minute wait; otherwise the conversation is replayed as a transcript)
- `POST /api/subscriptions/chatgpt/login` — `{account_id?}` → `{attempt_id, authorize_url}` (Sign in with ChatGPT, PKCE, loopback callback `GET /auth/callback`, outside the token guard); `GET /api/subscriptions/chatgpt/login/{attempt_id}` → `{status: pending|done|error, detail, label}`. Currently refused by OpenAI's token endpoint (`invalid_grant`); the dashboard shows it as blocked

## Pools
- `GET /api/pools` — *pinned* pools (ordered accounts, each with `display_provider`) plus `suggestions: [{model_id, providers}]` for other models those accounts list. Routing needs no pool: a request goes to every enabled account whose catalogue lists the model; a pinned pool only overrides the order (FR-009)
- `POST /api/pools/from-model` `{model_id}` — pin a pool named after a catalogued model, holding every enabled account that lists it (404 not in catalogue, 409 already pinned)
- `PUT /api/pools/{group}` — set ordered account list (+preferred flag) — full replace
- `DELETE /api/pools/{group}`
- `POST /api/pools/{group}/test` — walk the chain with a tiny request, report per-account result

## Usage & caps
- `GET /api/usage?group=&account=&aggregate=day|month` — `{rows, totals, unpriced_models}`: ledger aggregates (tokens, cost_micros, counts, failovers) and the models that served requests with no known price (their cost reads $0 unmeasured; subscription accounts are flat and excluded)
- `GET /api/usage/events?limit=&offset=` — raw rows (paged)
- `GET /api/caps` / `PUT /api/caps/{account_id}` — `kind` is `rpm`, `daily_requests`, `monthly_requests`, `daily_usd` or `monthly_usd` (USD limits in micro-USD; windows in UTC); `on_breach` is `demote` or `disable`; anything else is a 422. A capped account returns by itself when its window rolls over
- `GET /api/notifications?unread=` / `POST /api/notifications/read` — center feed (FR-010)

## Catalog & settings
- `POST /api/catalog/refresh` — run refresh now; `GET /api/catalog?status=new` — rows keyed per account: `{provider (account key), model_id, display_name, status, price_in_micros, price_out_micros}`; prices are micro-USD per million tokens from the provider's own listing, else LiteLLM's price table, `null` when unknown
- `GET /api/settings` / `PATCH /api/settings` — `{port, locale, retention_days, chain_depth, timeouts: {connect_s, first_byte_s, idle_s}, cooldown_default_s, refresh_schedule_hours}`; unknown keys are a 422; a changed `port` applies after restart
- `GET /api/clients` — tool config snippets + limitation matrix (FR-016)
- `POST /api/export` → JSON (secrets excluded); `POST /api/import` — restore (FR-019)
