# Data Model: 001-ai-provider-swap

Entities map 1:1 to `src/aiswap/models.py`. All timestamps UTC (stored as ISO-8601 UTC); UI renders local with tz label. Money: integer micro-USD. DB: SQLite WAL (R3).

## accounts

| Field | Type | Rules |
|---|---|---|
| id | int PK | |
| provider | str | non-empty, lowercase provider id (litellm-style, e.g. `openai`, `anthropic`, `gemini`, `openrouter`) |
| label | str | unique, non-empty, owner-facing |
| kind | str enum | `api_key` \| `oauth_subscription` |
| state | str enum | `unverified` → `active` ⇄ `cooling` / `unhealthy`; → `disabled`; `quota_exhausted`; `token_expired` (oauth only); `unsupported` (oauth until spike) |
| secret_refs | JSON | field→keyring key map; values never stored here |
| base_url_override | str \| null | for self-hosted/compatible endpoints |
| tos_ack | bool | must be true to enable oauth kind (AC-13) |
| disabled_reason | str \| null | set by owner or system (cap breach, health fail) |
| created_at / updated_at | datetime | |

State transitions: `unverified → active` on first successful verify; `active ⇄ cooling` (cooldown expiry or health check); `* → disabled` (owner or system); `disabled → active` (owner re-enable, verify first).

## pools

| Field | Type | Rules |
|---|---|---|
| id | int PK | |
| group_name | str | unique with (group_name, position); canonical model name (e.g. `glm-5.3`) or alias (`fast-chat`) |
| position | int | 1-based, strict order |
| account_id | int FK | cascade-cleaned on account delete (AC-2) |
| preferred | bool | exactly one per group = the first entry owner marked |
| mode | str enum | `strict` only in MVP (deferred modes rejected, D7) |

Pool membership source: owner picks order; `catalog` auto-suggests candidates (FR-009) — suggestions surfaced in UI/CLI, membership itself owner-confirmed.

## usage_events

| Field | Type | Rules |
|---|---|---|
| id | int PK | |
| ts | datetime UTC | indexed; retention-pruned (default 90 days, setting) |
| request_id | str | client `X-Request-Id` / Anthropic metadata id / ULID (R10); indexed |
| account_id | int FK | serving account |
| pool | str | group name |
| requested_model / served_model | str | served = provider-specific resolved name |
| tokens_in / tokens_out | int | ≥ 0 |
| cache_read_tokens / cache_write_tokens | int | ≥ 0 (adversarial F5) |
| cost_micros | int | ≥ 0, Decimal math at boundary (NFR-5) |
| latency_ms | int | |
| status | str enum | `ok` \| `partial` \| `failed` \| `reused` (the earlier answer to an identical request, no call made) |
| estimated | bool | true when usage was tokenizer-estimated (F4), or when the model had no price and the account's dearest known one stood in |
| attempt_count | int | 0 for `reused`; otherwise ≥ 1, ≤ chain depth |
| failover_chain | JSON | ordered account labels tried (F15) |
| client_label | str | default `unknown` (R10) |

## account_quotas

| Field | Type | Rules |
|---|---|---|
| id | int PK | |
| account_id | int FK | unique with kind |
| kind | str enum | `rpm` \| `daily_usd` \| `monthly_usd` |
| limit_value | int | rpm = requests; usd = micro-USD |
| on_breach | str enum | `demote` (move to pool tail) \| `disable` |

Breach check runs on each routing decision + ledger write (AC-8/AC-22 in discovery).

## cooldowns

| Field | Type | Rules |
|---|---|---|
| account_id | int PK FK | |
| duration_s | int | from header map or default 60 (F12/F13) |
| started_mono | float | `time.monotonic()` — expiry evaluated against monotonic clock, never wall time |
| reason | str | e.g. `429`, `quota`, `retry_after` |
| header_source | str | which header/field produced it |

## catalog

| Field | Type | Rules |
|---|---|---|
| provider + model_id | composite PK | |
| display_name | str | |
| price_in_micros / price_out_micros | int \| null | micro-USD per million tokens; the provider's own listing, else LiteLLM's price table; null = unknown |
| cache_read_price_micros / cache_write_price_micros | int \| null | |
| context_window | int \| null | |
| first_seen / last_seen | datetime | |
| status | str enum | `known` \| `new` (flagged until mapped) \| `retired` |

## catalog_sync

provider, ran_at, result (`ok`/`error`), detail — staleness surfaced in dashboard/doctor.

## notifications

id, ts, kind (`swap`/`cap`/`health`/`system`), title, detail (from→to, reason), read (bool) — feeds dashboard center + tray; swaps written by router on every account change (FR-010/AC-25).

## settings

key (PK), value (JSON) — port (default 8787), locale (`en`/`ar`), retention_days (90), chain_depth (5), timeouts (connect 10s / first_byte 60s / idle 60s), cooldown_default_s (60), refresh_schedule, proxy_token_hash, telemetry-absent-by-design.

## audit_log

ts, actor (`cli`/`dashboard`/`system`), action, entity, summary (diff-level) — every config mutation (FR-014).

## relationships

accounts 1—N usage_events; accounts N—M pools (via position rows); accounts 1—N account_quotas; accounts 1—1 cooldowns; pools reference catalog via group_name↔model_id match for suggestions.
