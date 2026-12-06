# Contract: OpenAI-compatible proxy API

Auth: `Authorization: Bearer <proxy token>` (required, FR-018). Bind loopback only. Host header must be localhost/127.0.0.1. Optional `X-Client-Label` header → ledger client_label. `X-Request-Id` → ledger request id (R10).

## POST /v1/chat/completions

Request: OpenAI Chat Completion shape (model, messages, stream?, stream_options?, tools?, …) — forwarded semantically unchanged to the serving provider via the engine.

Response (non-stream): OpenAI Chat Completion object. `model` field echoes the client's requested name; `usage` always present (provider-reported or estimated → gateway appends `"aiswap_estimated": true` extension field).

Response (stream): SSE `text/event-stream` of OpenAI chunks; final chunk carries usage (`stream_options.include_usage` is injected by the gateway when the client omitted it). Terminal failure AFTER streaming began → OpenAI-shaped error chunk: `data: {"error": {"message": …, "type": "aiswap_upstream_failure", "param": null, "code": "aiswap_stream_interrupted"}}` then `data: [DONE]` (AC-19).

Errors before any byte: OpenAI error envelope with correct HTTP status:
- 401 `invalid_api_key` shape for missing/wrong proxy token
- 404 `model_not_found` when no pool/healthy accounts: message lists pool and hint
- 429 with `Retry-After` when every account in the pool is cooling/exhausted (max retry hint across chain)
- 502 `aiswap_chain_exhausted` when accounts were tried and failed: message lists `failover_chain` with per-account reasons (AC-6)
- 400 for unparseable requests

## POST /v1/completions

Legacy completions: supported for non-streaming only in MVP; streaming returns 400 with a clear upgrade hint (YAGNI; no client needs it today).

## GET /v1/models

Aggregated model list across pools + catalog: `{"object":"list","data":[{"id": "<group or model id>", "object":"model", …}]}`. On id collision, the pool (group) entry wins; provider-specific entries suffixed `provider/model-id` (adversarial F6).

## Failover semantics (protocol-independent)

- Failover allowed only before first forwarded byte (FR-003).
- Triggers: 429 / quota-exhaustion / 5xx / network error / connect-timeout / first-byte-timeout.
- After stream start: idle timeout → terminal error chunk (above) + `partial` ledger row with tokens so far.
- Chain depth from settings (default 5). Every attempt appended to ledger `failover_chain`; swap notifications emitted per change (FR-010).
