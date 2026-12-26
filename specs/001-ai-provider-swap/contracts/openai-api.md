# Contract: OpenAI-compatible proxy API

Auth: `Authorization: Bearer <proxy token>` (required, FR-018). Bind loopback only. Host header must be localhost/127.0.0.1. Optional `X-Client-Label` header → ledger client_label. `X-Request-Id` → ledger request id (R10).

## POST /v1/chat/completions

Request: OpenAI Chat Completion shape (model, messages, stream?, stream_options?, tools?, tool_choice?, parallel_tool_calls?, response_format?, max_tokens / max_completion_tokens?, temperature?, top_p?, stop?, seed?, penalties?) — forwarded semantically unchanged to the serving provider via the engine; a field the provider lacks is dropped rather than failing the request. Streams forward text, reasoning and tool-call deltas as they arrive, with the upstream `finish_reason` (`stop` / `tool_calls` / `length`).

Response (non-stream): OpenAI Chat Completion object. `model` field echoes the client's requested name; `usage` always present (provider-reported or estimated → gateway appends `"aiswap_estimated": true` extension field).

Response (stream): SSE `text/event-stream` of OpenAI chunks; final chunk carries usage (`stream_options.include_usage` is injected by the gateway when the client omitted it). Terminal failure AFTER streaming began → OpenAI-shaped error chunk: `data: {"error": {"message": …, "type": "aiswap_upstream_failure", "param": null, "code": "aiswap_stream_interrupted"}}` then `data: [DONE]` (AC-19). While the model is silent the gateway sends SSE comments (`: keep-alive`) every 15 s; every client skips them. A request without tools that repeats one answered within `reuse_minutes` gets the earlier answer back, plain or streamed, with the header `x-aiswap-reused: hit`; `Cache-Control: no-cache` or `x-aiswap-no-reuse` asks for a fresh call.

Errors before any byte: OpenAI error envelope with correct HTTP status:
- 401 `invalid_api_key` shape for missing/wrong proxy token
- 404 `model_not_found` when no verified, enabled account lists or can serve the model, or when every account tried answered "model not found"
- 429 with `Retry-After` when every account in the pool is cooling/exhausted (max retry hint across chain)
- 502 `aiswap_chain_exhausted` when accounts were tried and failed: message lists `failover_chain` with per-account reasons (AC-6)
- 400 for unparseable requests

## POST /v1/completions

Legacy completions: supported for non-streaming only in MVP; streaming returns 400 with a clear upgrade hint (YAGNI; no client needs it today).

## GET /v1/models

Every model a caller can request, one entry per plain model id (pinned pool names plus every catalogued model): `{"object":"list","has_more":false,"data":[{"id":"<model id>","object":"model","type":"model","owned_by":"aiswap","display_name":"…"}]}`. The same endpoint serves OpenAI and Anthropic list clients, and every listed id is routable.

## Failover semantics (protocol-independent)

- Failover allowed only before first forwarded byte (FR-003).
- Triggers: 429 / quota-exhaustion / 5xx / network error / connect-timeout / first-byte-timeout.
- After stream start: idle timeout → terminal error chunk (above) + `partial` ledger row with tokens so far. Silence after the model already sent its finish reason ends the stream normally instead (its usage is then estimated).
- Chain depth from settings (default 5). Every attempt appended to ledger `failover_chain`; swap notifications emitted per change (FR-010).
