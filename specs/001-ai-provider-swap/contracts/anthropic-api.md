# Contract: Anthropic-compatible proxy API

Same auth/host rules as [openai-api.md](openai-api.md).

## POST /v1/messages

Request: Anthropic Messages shape (`model`, `max_tokens` required, `messages`, `system`? (string or text blocks), `stream`?, `tools`?, `tool_choice`? (`auto` / `any` / `tool` / `none`, `disable_parallel_tool_use`), `stop_sequences`?, `temperature`?, `top_p`?, `metadata.request_id`? → ledger request id). Message content may hold `text`, `image` (base64 or URL), `tool_use` and `tool_result` blocks.

Translation (R2): Anthropic request → engine call (system blocks joined into the system role; `tool_use` → assistant `tool_calls`; `tool_result` → `tool` messages; images → `image_url` parts; tools → function tools) → Anthropic response. Response `model` echoes the requested name. `usage` = input/output + cache token mapping (`cache_read_input_tokens`, `cache_creation_input_tokens`).

Response (non-stream): Anthropic Message object (`id` gateway-generated `msg_…`, `type: "message"`, `role: "assistant"`, content blocks — `text` and `tool_use` (`id`, `name`, parsed `input`) — `stop_reason` (`end_turn` / `tool_use` / `max_tokens`), `usage`).

Response (stream): SSE `text/event-stream` with Anthropic event sequence:
1. `message_start` (message shell + usage incl.)
2. per block, in order: `content_block_start` (`text`, or `tool_use` with id and name) → `content_block_delta` (`text_delta`, or `input_json_delta` with argument pieces as they arrive)… → `content_block_stop`
3. `message_delta` (stop_reason `end_turn` / `tool_use` / `max_tokens` + cumulative usage)
4. `message_stop`

## POST /v1/messages/count_tokens

Request: the Messages shape (`max_tokens` not needed). Response `{"input_tokens": N}` — a local estimate, no provider call (Claude Code sizes its context with it).

Terminal failure after streaming began → Anthropic `error` SSE event: `event: error\ndata: {"type":"error","error":{"type":"overloaded_error","message":"aiswap: upstream stream interrupted"}}` (AC-19) — never a silent close. Keep-alive comments (`: keep-alive` every 15 s of silence) and reused answers (`x-aiswap-reused: hit`) work as in the OpenAI contract.

Errors before any byte: Anthropic error envelope `{"type":"error","error":{"type": …, "message": …}}` with correct HTTP status:
- 401 `authentication_error` (proxy token)
- 404 `not_found_error` (no pool / no healthy accounts)
- 429 `rate_limit_error` (+ `retry-after` header when all accounts cooling)
- 502 `api_error` (chain exhausted; message lists failover chain)
- 400 `invalid_request_error` (missing max_tokens etc.)

## GET /v1/models

Served by the shared `GET /v1/models` of the [OpenAI contract](openai-api.md): its entries also carry `type: "model"` and `display_name`, so Anthropic list clients read it unchanged.
