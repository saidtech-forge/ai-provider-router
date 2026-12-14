"""Local memory: durable facts across conversations, in the gateway's own SQLite.

One ADD-only pass per turn stores durable facts (mem0's 2026 algorithm: accumulate, never
overwrite); retrieval is hybrid — FTS5 keyword search first, entity boost, newest first.
Memories are local, redaction-swept, exported only on request, and pruned by last use.

Scopes: `agent` (per client label), `project` (per caller-stated working directory), `global`.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from sqlalchemy import text as sql
from sqlalchemy.ext.asyncio import AsyncSession

STOP = {
    "the", "a", "an", "and", "or", "of", "to", "in", "is", "are", "was",
    "for", "on", "it", "that", "this", "with", "as",
}

Word = str
Entity = str


def entities_in(content: str) -> list[str]:
    """Capitalized multiword names and dotted/kebab identifiers; cheap, no model needed."""
    found: list[str] = []
    for match in re.finditer(r"\b(?:[A-Z][\w'+.:/-]*\s){0,2}[A-Z][\w'+.:/-]*\b", content):
        value = match.group(0).strip()
        if value.lower() not in STOP and len(value) > 2 and value not in found:
            found.append(value)
    for match in re.finditer(r"\b[a-z][a-z0-9]+(?:[-_][a-z0-9]+)+\b", content):
        if match.group(0) not in found:
            found.append(match.group(0))
    return found[:8]


def keywords(content: str) -> str:
    words = [word for word in re.findall(r"[a-zA-Z0-9'+._-]+", content.lower()) if word not in STOP and len(word) > 2]
    return " ".join(words[:24])


async def save(session: AsyncSession, content: str, scope: str, subject: str, source: str) -> int | None:
    """One durable fact. ADD-only: a near-duplicate updates `last_used_at` instead of rewriting."""
    trimmed = content.strip()
    if not trimmed:
        return None
    existing = (
        await session.execute(
            sql(
                "SELECT id FROM memories WHERE scope = :scope AND subject = :subject AND content = :content LIMIT 1"
            ),
            {"scope": scope, "subject": subject, "content": trimmed},
        )
    ).scalar()
    if existing is not None:
        await session.execute(
            sql("UPDATE memories SET last_used_at = :now, uses = uses + 1 WHERE id = :id"),
            {"now": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "id": existing},
        )
        return int(existing)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    row = await session.execute(
        sql(
            "INSERT INTO memories (scope, subject, content, source, keywords, created_at, last_used_at, uses)"
            " VALUES (:scope, :subject, :content, :source, :keywords, :now, :now, 1) RETURNING id"
        ),
        {
            "scope": scope,
            "subject": subject,
            "content": trimmed,
            "source": source,
            "keywords": keywords(trimmed),
            "now": now,
        },
    )
    memory_id = int(row.scalar_one())
    for entity in entities_in(trimmed):
        await session.execute(
            sql("INSERT INTO memory_links (memory_id, entity) VALUES (:mid, :entity)"),
            {"mid": memory_id, "entity": entity.lower()},
        )
    await session.execute(
        sql("INSERT INTO memories_fts (rowid, content) VALUES (:mid, :content)"),
        {"mid": memory_id, "content": trimmed},
    )
    return memory_id

async def search(
    session: AsyncSession,
    query: str,
    scope: str,
    subject: str,
    limit: int = 5,
    session_factory: Any = None,
    settings: Any = None,
) -> list[dict[str, Any]]:
    """Hybrid recall: FTS5 keyword match boosted by entity overlap, plus a semantic blend when
    embeddings are enabled (query and content vectors through the pooled embedding model)."""
    if not query.strip():
        return []
    marks = " OR ".join(f'"{word}"' if '"' not in word else word for word in keywords(query).split())
    if scope == "all":  # the dashboard: every scope and subject
        rows = (
            await session.execute(
                sql(
                    "SELECT m.id, m.content, m.scope, m.created_at, bm25(memories_fts) AS rank"
                    " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                    " WHERE memories_fts MATCH :q ORDER BY rank LIMIT :limit"
                ),
                {"q": marks or query, "limit": max(limit * 4, 20)},
            )
        )
    else:
        rows = (
            await session.execute(
                sql(
                    "SELECT m.id, m.content, m.scope, m.created_at, bm25(memories_fts) AS rank"
                    " FROM memories_fts JOIN memories m ON m.id = memories_fts.rowid"
                    " WHERE memories_fts MATCH :q AND m.scope IN (:scope, 'global')"
                    " AND (m.subject = :subject OR m.subject = '')"
                    " ORDER BY rank LIMIT :limit"
                ),
                {"q": marks or query, "scope": scope, "subject": subject, "limit": max(limit * 4, 20)},
            )
        )
    wanted = {entity.lower() for entity in entities_in(query)}
    scored: list[tuple[float, dict[str, Any]]] = []
    by_id: dict[int, dict[str, Any]] = {}
    for row in rows:
        memory_id, content, memory_scope, created, rank = row
        links = {
            r[0]
            for r in await session.execute(
                sql("SELECT entity FROM memory_links WHERE memory_id = :m"), {"m": memory_id}
            )
        }
        boost = 0.25 * len(links & wanted) if wanted else 0.0
        keyword_item: dict[str, Any] = {
            "id": memory_id, "content": content, "scope": memory_scope, "created_at": created,
        }
        by_id[memory_id] = keyword_item
        scored.append((max(0.0, -float(rank or 0)) + boost, keyword_item))
    if session_factory is not None and settings is not None and settings.memory_embedding:
        qvec = await embed(session_factory, settings, query)
        if qvec:
            embedding_rows = (
                await session.execute(sql("SELECT id, embedding FROM memories WHERE embedding IS NOT NULL"))
            ).all()
            for memory_id, raw in embedding_rows:
                try:
                    vec = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                fetched = by_id.get(memory_id)
                item: dict[str, Any] | None = fetched
                if item is None:
                    if scope != "all" and not _subject_match(session, memory_id, scope, subject):
                        continue
                    memo_row = (
                        await session.execute(
                            sql("SELECT content, scope, created_at FROM memories WHERE id = :m"), {"m": memory_id}
                        )
                    ).first()
                    if memo_row is None or not memo_row[0]:
                        continue
                    item = {"id": memory_id, "content": memo_row[0], "scope": memo_row[1], "created_at": memo_row[2]}
                    by_id[memory_id] = item
                semantic = 0.75 * max(0.0, cosine(qvec, vec))
                existing = next((s for s, it in scored if it["id"] == memory_id), None)
                if existing is not None:
                    scored = [(s + semantic, it) if it["id"] == memory_id else (s, it) for s, it in scored]
                else:
                    scored.append((semantic, item))
    scored.sort(key=lambda pair: -pair[0])
    return [item for _score, item in scored[:limit]]

async def _subject_match(session: AsyncSession, memory_id: int, scope: str, subject: str) -> bool:
    row = (
        await session.execute(
            sql("SELECT scope, subject FROM memories WHERE id = :m"), {"m": memory_id}
        )
    ).first()
    return row is not None and (row[0] in (scope, "global")) and (row[1] in (subject, ""))


async def forget(session: AsyncSession, query: str, scope: str, subject: str) -> int:
    """Remove matching memories (exact substring, case-insensitive). Returns how many went."""
    if scope == "all":  # the dashboard: every scope and subject
        rows = (
            await session.execute(
                sql("SELECT id FROM memories WHERE instr(lower(content), lower(:q)) > 0"),
                {"q": query.strip()},
            )
        ).scalars().all()
    else:
        rows = (
            await session.execute(
                sql(
                    "SELECT id FROM memories WHERE scope IN (:scope, 'global')"
                    " AND (subject = :subject OR subject = '') AND instr(lower(content), lower(:q)) > 0"
                ),
                {"scope": scope, "subject": subject, "q": query.strip()},
            )
        ).scalars().all()
    for memory_id in rows:
        await session.execute(sql("DELETE FROM memories WHERE id = :id"), {"id": memory_id})
        await session.execute(sql("DELETE FROM memory_links WHERE memory_id = :id"), {"id": memory_id})
        await session.execute(sql("DELETE FROM memories_fts WHERE rowid = :id"), {"id": memory_id})
    return len(rows)


async def count(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(sql("SELECT scope, COUNT(*) FROM memories GROUP BY scope"))
    return {row[0]: int(row[1]) for row in rows}


async def prune(session: AsyncSession, keep_days: int) -> int:
    """Nightly job: drop memories unused for `keep_days` (0 = keep everything)."""
    if keep_days <= 0:
        return 0
    cutoff = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - keep_days * 86400))
    rows = (
        await session.execute(
            sql("SELECT id FROM memories WHERE last_used_at < :cutoff"), {"cutoff": cutoff}
        )
    ).scalars().all()
    for memory_id in rows:
        await session.execute(sql("DELETE FROM memories WHERE id = :id"), {"id": memory_id})
        await session.execute(sql("DELETE FROM memory_links WHERE memory_id = :id"), {"id": memory_id})
        await session.execute(sql("DELETE FROM memories_fts WHERE rowid = :id"), {"id": memory_id})
    return len(rows)


def cosine(a: list[float], b: list[float]) -> float:
    """Pure-python cosine; an embedding dimension mismatch scores 0."""
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


async def embed(session_factory: Any, settings: Any, content: str) -> list[float] | None:
    """One embedding vector through the first active API-key account; None when off or unavailable."""
    import litellm  # noqa: PLC0415
    from sqlalchemy import select as sa_select  # noqa: PLC0415

    from aiswap import secrets  # noqa: PLC0415
    from aiswap.models import Account  # noqa: PLC0415

    if not settings.memory_embedding:
        return None
    async with session_factory() as session:
        account = (
            await session.execute(
                sa_select(Account)
                .where(Account.kind == "api_key", Account.state.not_in(("unverified", "disabled", "unsupported")))
                .order_by(Account.id)
            )
        ).scalars().first()
        if account is None:
            return None
        refs = json.loads(account.secret_refs or "{}")
        api_key = secrets.get_secret(refs["api_key"]) if refs.get("api_key") else None
    if not api_key:
        return None
    try:
        response = await litellm.aembedding(
            model=settings.memory_embedding,
            input=[content[:4000]],
            api_key=api_key,
            base_url=account.base_url_override or None,
            timeout=30,
        )
        return [float(x) for x in response.data[0]["embedding"]]
    except Exception:  # noqa: BLE001 — embeddings are an enhancement, never a dependency
        return None


async def attach_embedding(session_factory: Any, settings: Any, memory_id: int, content: str) -> None:
    """Best-effort: store the vector for one memory row."""
    from sqlalchemy import text as sql_text  # noqa: PLC0415

    vector = await embed(session_factory, settings, content)
    if not vector:
        return
    async with session_factory() as session:
        await session.execute(
            sql_text("UPDATE memories SET embedding = :e WHERE id = :id"),
            {"e": json.dumps(vector), "id": memory_id},
        )
        await session.commit()


def injection_block(found: list[dict[str, Any]]) -> str:
    """The system-prompt block for a new conversation; empty when nothing was recalled."""
    if not found:
        return ""
    lines = "\n".join(f"- {item['content']}" for item in found)
    return f"[Remembered context (local, editable with the memory tools)]\n{lines}\n"


async def inject_block(
    session_factory: Any, settings: Any, client_label: str, system: str
) -> str:
    """The block to prepend for this request; empty when memory is off or nothing matched."""
    if not settings.memory_enabled:
        return ""
    scope, subject = scope_for(client_label, system)
    async with session_factory() as session:
        found = await search(
            session, system[:400] or client_label, scope, subject, session_factory=session_factory, settings=settings
        )
    return injection_block(found)


def append_to_system(payload: dict[str, Any], block: str) -> None:
    """One system message carries the block; inserted once, before the conversation."""
    if not block:
        return
    messages = payload.get("messages") or []
    for message in messages:
        if message.get("role") in {"system", "developer"}:
            message["content"] = f"{_text_of(message.get('content'))}\n\n{block}".strip()
            return
    payload["messages"] = [{"role": "system", "content": block}, *messages]


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


EXTRACT_SYSTEM = (
    "You extract durable facts worth remembering across conversations: rules, preferences, project "
    "paths, decisions, people, standing commitments. No transient state, no code, no secrets, no "
    'credentials. Reply with JSON only: {"facts": ["..."]}. Empty list when nothing is durable.'
)

_TASKS: set[Any] = set()


def queue_extraction(
    session_factory: Any,
    settings: Any,
    account: Any,
    api_key: str,
    model: str,
    system: str,
    exchange: str,
) -> Any | None:
    """One background extraction call after a completed turn; best-effort, never surfaces errors.

    Only API-key accounts serve it: a plan account would spend the owner's subscription on it."""
    import asyncio  # noqa: PLC0415

    if not (settings.memory_enabled and settings.memory_extraction) or account.kind != "api_key":
        return None
    task = asyncio.create_task(_extract(session_factory, settings, account, api_key, model, system, exchange))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return task


async def _extract(
    session_factory: Any, settings: Any, account: Any, api_key: str, model: str, system: str, exchange: str
) -> None:
    from aiswap import engine  # noqa: PLC0415

    scope, subject = scope_for("", system)
    payload = {
        "model": model,
        "max_tokens": 500,
        "messages": [
            {"role": "system", "content": EXTRACT_SYSTEM},
            {"role": "user", "content": f"Project: {subject}\n\nExchange:\n{exchange[:8000]}"},
        ],
    }
    try:
        response, _usage = await engine.complete_non_stream(account, api_key, payload, settings)
    except Exception:  # noqa: BLE001 — extraction must never break a served request
        return
    raw = engine.response_text(response)
    try:
        start, end = raw.find("{"), raw.rfind("}")
        facts = json.loads(raw[start : end + 1]).get("facts", [])
    except (ValueError, AttributeError, TypeError):
        return
    if not isinstance(facts, list):
        return
    async with session_factory() as session:
        for fact in facts[:10]:
            if isinstance(fact, str) and fact.strip():
                memory_id = await save(session, fact.strip(), scope, subject, "auto")
                if memory_id:
                    await session.commit()
                    await attach_embedding(session_factory, settings, memory_id, fact.strip())
        await session.commit()


def scope_for(client_label: str, system: str) -> tuple[str, str]:
    """(scope, subject): agent memory per client label; project memory when the caller names a folder."""
    match = re.search(r"(?im)^[-* ]*(?:primary |current )?working +directory[^:\n]*:", system or "")
    if match:
        folder = ((system[match.end() :].splitlines() or [""])[0]).strip("`'\" ")
        if folder:
            return "project", folder[:200]
    return "agent", (client_label or "unknown")[:64]


def extraction_prompt() -> str:
    """The ADD-only extraction instruction for the internal call."""
    return json.dumps(
        {
            "instruction": (
                "Extract durable facts worth remembering across conversations from the exchange. "
                "Rules, preferences, project paths, decisions, people, standing commitments. "
                "No transient state, no code, no secrets. Output JSON: {\"facts\": [\"...\"]}. "
                "Empty list when nothing is durable."
            )
        }
    )
