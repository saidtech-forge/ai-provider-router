# Contract: Management API (/api/*) — used by dashboard and CLI

Same auth token as the proxy (FR-018). JSON. All mutations write audit_log (FR-014). Errors: `{"detail": …}` FastAPI-shaped with proper status.

## Status & health
- `GET /api/status` → proxy up, version, per-account states, `cooldowns: [{account_id, remaining_s, until, reason}]` (`until` = UTC ISO end of the rest; `reason` `quota` = balance or plan limit used up, rested until a stated reset when the provider gives one), catalog freshness, subscription support status
- `GET /api/doctor` → checks: DB, keyring, port, each account reachability (cheap call), catalog staleness (AC-15/doctor)

## Accounts
- `GET /api/accounts` — list incl. state, `display_provider`, quotas, `cooldown_reason`, `cooldown_remaining_s`, `cooldown_until` (UTC ISO), and for Claude plan accounts `plan_usage` (`{status, at, windows: {five_hour, seven_day: {utilization, resets_at, status}}}`, from the CLI's last report; `null` until the first request after a restart); never secret values
- `POST /api/accounts` — `{provider, label, api_key, base_url_override?}` for API keys. `provider` is `openai`, `anthropic`, `gemini` (`google` accepted), `openrouter` (base URL defaulted) or `custom` (base URL required, routed as OpenAI-compatible). Several accounts per provider are allowed (each has its own catalogue). Subscription logins are not added here (422)
- `PATCH /api/accounts/{id}` — `{label?, enabled?}`; enabling a resting account (cooling / quota_exhausted / unhealthy) ends the rest ("retry now")
- `DELETE /api/accounts/{id}?confirm=true` — cascades pool entries (AC-2), wipes its keyring entries, revokes a ChatGPT session
- `POST /api/accounts/{id}/verify` — cheap test call → state transition

## Subscriptions
- `GET /api/subscriptions` — per provider (`chatgpt`, `claude`, `gemini`): CLI installed + version, signed in, plan, `routable`, `status` (`connected` / `ready` / `needs_setup` / `blocked` / `not_supported`), reason, next step, install hint, and for `claude` the last self-check `check: {version, ok, detail, at}`. Read-only; never returns token values
- `POST /api/subscriptions/claude/check` — run the plan-session self-test now (one tool round trip on haiku); also runs by itself every 6 h when the CLI version changed
- `POST /api/subscriptions/claude/connect` — `{acknowledge_terms: true, config_dir?, oauth_token?, label?}` → 201 account (`provider: claude-cli`, `kind: oauth_subscription`). 422 without the acknowledgement, without the CLI, or when not signed in / token not from `claude setup-token`; 409 if that login or token is already connected. Requests are served by the local `claude` CLI, one live process per conversation fed with `--input-format stream-json` (hooks and user settings off; only web search/fetch among its own tools, per the `plan_web_tools` setting). The next message of a conversation is matched by the earlier user messages and the request's shape (model, effort, tools, system prompt) and goes into the same process. Requests carrying tools go through the tool relay: the caller's tools are offered to the CLI as an MCP server at `POST /mcp/relay/{secret}` (one-time secret, loopback only, outside the token guard), Claude's tool calls are returned to the caller as normal tool calls, and the caller's tool results resume the paused session. Idle sessions end after 15 minutes; an unmatched conversation is replayed once as a transcript
- `POST /api/subscriptions/chatgpt/login` — `{account_id?}` → `{attempt_id, authorize_url, user_code, interval}`: Codex device sign-in, the owner enters the code at `authorize_url`; `GET /api/subscriptions/chatgpt/login/{attempt_id}` polls OpenAI → `{status: pending|done|error, detail, label}`. `/auth/callback` from older versions only points to the dashboard

## Pools
- `GET /api/pools` — *pinned* pools (ordered accounts, each with `display_provider`) plus `suggestions: [{model_id, providers}]` for other models those accounts list. Routing needs no pool: a request goes to every enabled account whose catalogue lists the model; a pinned pool only overrides the order (FR-009)
- `POST /api/pools/from-model` `{model_id}` — pin a pool named after a catalogued model, holding every enabled account that lists it (404 not in catalogue, 409 already pinned)
- `PUT /api/pools/{group}` — set ordered account list (+preferred flag) — full replace
- `DELETE /api/pools/{group}`
- `POST /api/pools/{group}/test` — walk the chain with a tiny request, report per-account result

## Usage & caps
- `GET /api/usage?group=&account=&aggregate=day|month` — `{rows, totals, unpriced_models}`: ledger aggregates (tokens, cost_micros, counts, failovers, `reused` = answers served again without a call) and the models that served requests with no known price (on a pay-per-token account their cost is counted at the account's dearest known price and flagged estimated; subscription accounts are flat and excluded)
- `GET /api/usage/events?limit=&offset=` — raw rows (paged)
- `GET /api/caps` / `PUT /api/caps/{account_id}` — `kind` is `rpm`, `daily_requests`, `monthly_requests`, `daily_usd` or `monthly_usd` (USD limits in micro-USD; windows in UTC); `on_breach` is `demote` or `disable`; anything else is a 422. A capped account returns by itself when its window rolls over. A dollar cap is also checked before a request goes out: an account whose remaining room is smaller than the request's estimated input cost is skipped for that request (`<label>: daily_usd cap` in the chain)
- `GET /api/notifications?unread=` / `POST /api/notifications/read` — center feed (FR-010)

## Catalog & settings
- `POST /api/catalog/refresh` — run refresh now; `GET /api/catalog?status=new` — rows keyed per account: `{provider (account key), model_id, display_name, status, price_in_micros, price_out_micros}`; prices are micro-USD per million tokens from the provider's own listing, else LiteLLM's price table, `null` when unknown
- `GET /api/settings` / `PATCH /api/settings` — `{port, locale, retention_days, chain_depth, timeouts: {connect_s, first_byte_s, idle_s}, cooldown_default_s, refresh_schedule_hours, plan_web_tools, cache_ttl_1h, reuse_minutes, small_model}` (`plan_web_tools`: Claude plan sessions may use Claude's own web search/fetch, default on; `cache_ttl_1h`: Anthropic keys ask for the hour-long prompt cache, default on; a 400 that speaks of the marker makes the gateway retry without it, set the setting to false and raise the notification "1-hour prompt cache switched off"; `reuse_minutes`: how long an identical tool-less request gets the earlier answer back, default 10, 0 = off; `small_model`: model for side tasks such as titles, empty = the cheapest flat-rate one; `timeouts.idle_s` defaults to 300 and the gateway sends an SSE keep-alive comment every 15 s while the model is silent); unknown keys are a 422; a changed `port` applies after restart
- `GET /api/groups` → model groups: `{name, aliases, entries: [{account_id, account_label, model_id, position}]}`; `PUT /api/groups` `{name, aliases, entries: [{account_id, model_id}]}` creates or replaces one (its order replaces a pinned pool under those names; an alias served elsewhere is a 409); `DELETE /api/groups/{name}`; `GET /api/groups/suggestions` → names that differ only by vendor prefix or separators on two or more accounts
- `POST /api/configure/{tool}` `{project?, small_model?}` / `DELETE /api/configure/{tool}?project=` - write or restore a tool's own config (opencode, continue, claude-code with a project, all); a backup is taken first; vscode stays manual
- `GET /api/clients` — tool config snippets + limitation matrix (FR-016)
- `POST /api/export` → JSON (secrets excluded); `POST /api/import` — restore (FR-019)
