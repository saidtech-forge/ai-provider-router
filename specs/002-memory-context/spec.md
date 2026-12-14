# Spec: Memory & Context Optimizer (002)

> Decisions confirmed by the owner 2026-12-14: memory = MCP tools + auto-extraction;
> optimizer = Anthropic pass-through + local emulation; storage = local SQLite with optional
> pooled embeddings. Everything local; opt-in per account; never breaks the caller or the relays.

## 1. Goal

Two opt-in capabilities behind the existing one-endpoint gateway:

- **Context optimizer** — keeps long conversations inside a model's window and cuts token
  spend, using each provider's best mechanism: Anthropic's own server-side strategies when the
  account is a native Anthropic key, the same semantics emulated locally for everyone else.
- **Memory** — durable, local memory across conversations: model-driven tools every client can
  reach through the gateway's MCP infrastructure, plus quiet automatic extraction/injection.

## 2. Research evidence (scanned 2026-12-14)

- **Anthropic context editing** (platform.claude.com docs, beta `context-management-2025-06-27`):
  `clear_tool_uses_20250919` (trigger on input_tokens, `keep` N tool uses, `clear_at_least`,
  `exclude_tools`; async `running` calls never cleared) and `clear_thinking_20251015`
  (`keep` thinking_turns N or "all"). Applied server-side; the client keeps its full history.
  Clearing invalidates the cached prefix at the clear point — `clear_at_least` exists so a
  clear is worth the cache miss. Server-side compaction is the recommended primary strategy
  for long conversations. Anthropic's **Memory tool** (view/create/str_replace/insert/delete/
  rename commands) keeps storage client-side — a gateway can implement it.
- **mem0** (70.5k stars, Apache-2.0, arXiv 2504.19413): one ADD-only extraction pass per turn;
  hybrid retrieval (semantic + BM25 keyword + entity linking); memories injected into the
  system prompt. New algorithm (2026-04): no UPDATE/DELETE overwrite; facts accumulate;
  time-aware retrieval.
- **Letta/MemGPT**: the model manages its own memory via tools; archival storage behind tool
  calls. Maps directly onto the gateway's existing hosted-MCP infrastructure (relays already
  reach `aiswap` MCP tools).
- **LiteLLM proxy**: drops oldest messages on window overflow — information-losing guardrail
  only; our window guard uses summarization instead.
- **LLMLingua**: token-level compression with a small LM — rejected: too heavy for a local
  appliance.

## 3. Architecture

### 3.1 Context optimizer (`src/aiswap/optimizer.py`)

Runs once per request, after pool resolution, before the account call. Per-account config
(Settings default off; on per account or per model group):

1. **Native pass-through** (provider `anthropic`, no `base_url_override`): forward the caller's
   `context_management` body field and append beta `context-management-2025-06-27` to
   `anthropic-beta`. The gateway changes nothing else. The caller's own strategies win.
2. **Local emulation** (everyone else): mirror the Anthropic semantics on the OpenAI-shaped
   payload:
   - estimate input tokens (`engine.estimate_tokens_in`);
   - past `trigger_input_tokens` (default 40_000): replace the content of tool results older
     than the last `keep_tool_uses` (default 5) with `"[cleared: <tool> result removed to save
     context]"`, unless the result is in the current tool round (`_tail` semantics);
   - only clear when at least `clear_at_least_tokens` (default 5_000) would be freed
     (cache-aware, mirroring Anthropic's rationale);
   - thinking/reasoning content older than `keep_thinking_turns` (default 1) is dropped the
     same way, where the provider stores it in the payload.
3. **Window guard**: if the estimated input exceeds the account's context window minus
   `max_tokens` headroom, summarize the oldest turns through the cheapest pooled model and
   replace them with one user-message summary block. The last user message and every
   tool_call/tool_result id pair are never touched.

### 3.2 Memory (`src/aiswap/memory.py` + `mcp` tools + job)

- **Storage**: SQLite tables in the existing DB (versioned DDL):
  - `memories(id, scope, subject, content, source, created_at, last_used_at, uses)` —
    `scope` = one of `agent` (per client label), `project` (per caller-stated working
    directory), `global`; FTS5 index over `content`;
  - `memory_links(memory_id, entity)` — entity linking for retrieval boosting.
- **MCP tools** (served by the gateway; reachable by both relays via the existing per-session
  MCP config and by any HTTP caller via `/mcp/memory/<token>`): `memory_save(text, scope?)`,
  `memory_search(query, scope?)`, `memory_forget(query)`. These join the relay tool allow-list
  only when the account enables memory.
- **Auto-memory** (mem0-style, ADD-only): after each completed non-stream/stream turn, one
  background extraction call through the cheapest pooled model turns the new exchange into
  0..N durable facts; each is embedded (optional, pooled embedding model) and stored with its
  entities. Failures are logged and notified, never surfaced to the caller.
- **Injection**: for a **new conversation only** (no live relay session matches and no prior
  user fingerprint overlap), retrieved memories (top_k 5, hybrid score) are appended to the
  system prompt under a labeled block. Mid-session requests are never modified.

### 3.3 Settings & surfaces

- Settings: `memory_enabled` (default off), `memory_embedding` (off | model id),
  `optimizer_mode` (off | auto | force), thresholds above; per-account overrides win.
- CLI: `aiswap memory list|search|forget|clear`, `aiswap memory status`.
- Dashboard: Memory page (list, search, forget, counts per scope) + Settings toggles.
- Usage ledger: extraction and summarization calls are recorded as `internal` events so caps
  and cost views stay honest.
- Doctor: memory DB health, FTS5 availability, embedding route reachable.

## 4. Safety invariants (the "no issues" contract)

1. A request that matches a **live relay session** (Claude or codex fingerprint match) is
   served exactly as today: no optimizer pass, no memory injection. New conversations only.
2. `tool_call` ids and `tool_result` pairing are never altered; clearing replaces content
   only, keeping every pair valid for both API shapes.
3. The last user message is never modified; system prompt changes happen only on new
   conversations and are recorded in the failover chain log entry.
4. Everything local: memories in SQLite, exports exclude them unless asked, the redaction
   sweep covers memory content, audit log records memory writes.
5. Memory/summarization calls honor caps and cooldowns like any account call; a memory
   failure must never fail the caller's request (best-effort injection, queue-based write).
6. Retention: `memory_retention_days` (default 0 = keep); the nightly job prunes by
   `last_used_at`.

## 5. Tasks

- [ ] T001 `optimizer.py`: token estimation, tool-result clearing (emulation), thinking
      clearing; unit tests FIRST (thresholds, keep-N, clear_at_least, pair integrity)
- [ ] T002 Native pass-through in `engine._call_kwargs` + anthropic routes beta header;
      integration test asserting the field and header reach the provider untouched
- [ ] T003 Window guard with pooled-model summarization; test with a tiny window account
- [ ] T004 `memories` tables + FTS5 in `db.py` migrations; `memory.py` store
      (save/search/forget/link); unit tests FIRST
- [ ] T005 Memory MCP tools + `/mcp/memory/<token>` route; relay wiring when the account
      enables memory; integration tests through both relays
- [ ] T006 Auto-extraction job (queue, ADD-only, entities) + injection on new conversations;
      integration test: fact saved on turn 1, injected on a fresh conversation, absent mid-session
- [ ] T007 Settings + CLI `aiswap memory …` + doctor; ledger `internal` events
- [ ] T008 Dashboard Memory page + Settings toggles; e2e screenshots (EN/AR)
- [ ] T009 Guide + README sections; quickstart scenario
- [ ] T010 Full local CI green; packaging smoke covers memory page and one memory round-trip

## 6. Explicitly out of scope (v1)

- Cross-device sync, multi-user ACLs, cloud memory
- LLMLingua-style token compression
- Automatic memory sharing between scopes (agent sees project only via explicit search)
