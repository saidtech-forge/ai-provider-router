# Contract: Anthropic-compatible proxy API

Same auth/host rules as [openai-api.md](openai-api.md).

## POST /v1/messages

Request: Anthropic Messages shape (`model`, `max_tokens` required, `messages`, `system`?, `stream`?, `metadata.request_id`? → ledger request id).

Translation (R2): Anthropic request → engine call (system folded into system role; roles normalized) → Anthropic response. Response `model` echoes the requested name. `usage` = input/output + cache token mapping (`cache_read_input_tokens`, `cache_creation_input_tokens`).

Response (non-stream): Anthropic Message object (`id` gateway-generated `msg_…`, `type: "message"`, `role: "assistant"`, content blocks, `stop_reason`, `usage`).

Response (stream): SSE `text/event-stream` with Anthropic event sequence:
1. `message_start` (message shell + usage incl.)
2. `content_block_start` → `content_block_delta` (`text_delta`)… → `content_block_stop`
3. `message_delta` (stop_reason + cumulative usage)
4. `message_stop`

Terminal failure after streaming began → Anthropic `error` SSE event: `event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"aiswap: upstream stream interrupted"}}` (AC-19) — never a silent close.

Errors before any byte: Anthropic error envelope `{"type":"error","error":{"type": …, "message": …}}` with correct HTTP status:
- 401 `authentication_error` (proxy token)
- 404 `not_found_error` (no pool / no healthy accounts)
- 429 `rate_limit_error` (+ `retry-after` header when all accounts cooling)
- 502 `api_error` (chain exhausted; message lists failover chain)
- 400 `invalid_request_error` (missing max_tokens etc.)

## GET /v1/models

Served by the shared `GET /v1/models` of the [OpenAI contract](openai-api.md): its entries also carry `type: "model"` and `display_name`, so Anthropic list clients read it unchanged.
