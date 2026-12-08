"""PC credential discovery (owner request: first run / every run scans the PC).

Read-only scan of well-known locations + environment variables. Imports go through the
same keyring storage as manual accounts; imported accounts start `unverified`, are in no pool and are
not used for routing until the owner verifies them on the dashboard.

Sources:
- environment variables (OPENAI_API_KEY, ANTHROPIC_API_KEY, GEMINI_API_KEY, ...)
- opencode auth.json (~/.local/share/opencode/auth.json) — API keys per provider
- codex auth.json (~/.codex/auth.json) — API key when present; OAuth reported as gated
- claude credentials (~/.claude/.credentials.json) — claudeAiOauth reported as gated
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import secrets
from aiswap.models import Account

# provider → OpenAI-compatible base URL; None → provider natively known (litellm routes it)
KNOWN_BASE_URLS: dict[str, str | None] = {
    "openai": None,
    "anthropic": None,
    "gemini": None,
    "google": None,
    "openrouter": "https://openrouter.ai/api/v1",
    "groq": "https://api.groq.com/openai/v1",
    "deepseek": "https://api.deepseek.com",
    "mistral": "https://api.mistral.ai/v1",
    "xai": "https://api.x.ai/v1",
    "cerebras": "https://api.cerebras.ai/v1",
    "together": "https://api.together.xyz/v1",
    "fireworks": "https://api.fireworks.ai/inference/v1",
    "cohere": "https://api.cohere.ai/compatibility/v1",
    "perplexity": "https://api.perplexity.ai",
    "anyscale": "https://api.endpoints.anyscale.com/v1",
    "zai": "https://api.z.ai/api/paas/v4",
    "zai-coding-plan": "https://api.z.ai/api/coding/paas/v4",
    "zhipu": "https://open.bigmodel.cn/api/paas/v4",
    "opencode-go": "https://opencode.ai/zen/v1",
    "opencode-zen": "https://opencode.ai/zen/v1",
    "moonshot": "https://api.moonshot.cn/v1",
    "minimax": "https://api.minimaxi.com/v1",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "sambanova": "https://api.sambanova.ai/v1",
    "nvidia": "https://integrate.api.nvidia.com/v1",
}

# Local servers: no key needed (clients must still send one, which the server ignores).
LOCAL_PROVIDERS = {"ollama", "lmstudio"}

ENV_VARS: dict[str, str] = {
    "OPENAI_API_KEY": "openai",
    "ANTHROPIC_API_KEY": "anthropic",
    "ANTHROPIC_AUTH_TOKEN": "anthropic",
    "GEMINI_API_KEY": "gemini",
    "GOOGLE_API_KEY": "gemini",
    "GOOGLE_GENERATIVE_AI_API_KEY": "gemini",
    "OPENROUTER_API_KEY": "openrouter",
    "GROQ_API_KEY": "groq",
    "MISTRAL_API_KEY": "mistral",
    "DEEPSEEK_API_KEY": "deepseek",
    "XAI_API_KEY": "xai",
    "TOGETHER_API_KEY": "together",
    "FIREWORKS_API_KEY": "fireworks",
    "CEREBRAS_API_KEY": "cerebras",
    "COHERE_API_KEY": "cohere",
    "PERPLEXITY_API_KEY": "perplexity",
    "ZAI_API_KEY": "zai",
    "ZHIPUAI_API_KEY": "zhipu",
    "MOONSHOT_API_KEY": "moonshot",
}


@dataclass
class Candidate:
    provider: str
    label: str
    api_key: str
    base_url: str | None = None
    source: str = ""
    fingerprint: str = field(default="")

    def __post_init__(self) -> None:
        if not self.fingerprint:
            self.fingerprint = hashlib.sha256(
                f"{self.provider}:{self.api_key}:{self.base_url or ''}".encode()
            ).hexdigest()[:16]

    def masked(self) -> str:
        key = self.api_key
        return f"{key[:6]}…{key[-4:]}" if len(key) > 12 else "…"


@dataclass
class ScanResult:
    candidates: list[Candidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _home() -> Path:
    return Path(os.environ.get("AISWAP_FAKE_HOME", str(Path.home())))


def _scan_env() -> list[Candidate]:
    found: list[Candidate] = []
    for var, provider in ENV_VARS.items():
        value = os.environ.get(var)
        if value and len(value) >= 8 and not value.startswith("${"):
            base = KNOWN_BASE_URLS.get(provider)
            found.append(
                Candidate(
                    provider=provider,
                    label=f"{provider}-env",
                    api_key=value,
                    base_url=base,
                    source=f"env:{var}",
                )
            )
    return found


def _scan_opencode(notes: list[str]) -> list[Candidate]:
    path = _home() / ".local" / "share" / "opencode" / "auth.json"
    alt = _home() / ".config" / "opencode" / "auth.json"
    for candidate_path in (path, alt):
        if candidate_path.exists():
            path = candidate_path
            break
    else:
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        notes.append(f"opencode auth unreadable: {exc}")
        return []
    found: list[Candidate] = []
    for provider, entry in data.items():
        if not isinstance(entry, dict):
            continue
        if entry.get("type") not in {"api", "api_key"}:
            notes.append(
                f"opencode:{provider} is a {entry.get('type', '?')} login, not an API key — see Subscriptions"
            )
            continue
        key = entry.get("key")
        if not key or len(str(key)) < 8:
            continue
        provider_key = str(provider)
        base = KNOWN_BASE_URLS.get(provider_key)
        found.append(
            Candidate(
                provider="openai" if base else provider_key,
                label=provider_key,
                api_key=str(key),
                base_url=base,
                source=f"opencode:{path.name}",
            )
        )
    return found


def _scan_codex(notes: list[str]) -> list[Candidate]:
    path = _home() / ".codex" / "auth.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        notes.append(f"codex auth unreadable: {exc}")
        return []
    api_key = data.get("OPENAI_API_KEY")
    if api_key and len(str(api_key)) >= 8:
        return [
            Candidate(
                provider="openai", label="openai-codex", api_key=str(api_key), source="codex:auth.json"
            )
        ]
    if data.get("tokens"):
        notes.append("codex: ChatGPT login detected — connect it under Subscriptions (separate sign-in)")
    return []


def _scan_claude(notes: list[str]) -> list[Candidate]:
    path = _home() / ".claude" / ".credentials.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if isinstance(data.get("claudeAiOauth"), dict) and data["claudeAiOauth"].get("accessToken"):
        notes.append(
            "claude: plan login detected — not routable (Anthropic's terms); add an API key to use Claude here"
        )
    return []


def scan() -> ScanResult:
    notes: list[str] = []
    candidates = _scan_env() + _scan_opencode(notes) + _scan_codex(notes) + _scan_claude(notes)
    # dedupe within scan by fingerprint + base (same key at two endpoints = two plan variants)
    seen: dict[str, Candidate] = {}
    for candidate in candidates:
        seen.setdefault(f"{candidate.fingerprint}:{candidate.base_url}", candidate)
    return ScanResult(candidates=list(seen.values()), notes=notes)


async def _existing_fingerprints(session: AsyncSession) -> set[str]:
    fingerprints: set[str] = set()
    accounts = (await session.execute(select(Account))).scalars().all()
    for account in accounts:
        from json import loads  # noqa: PLC0415

        refs = loads(account.secret_refs)
        key_ref = refs.get("api_key")
        if not key_ref:
            continue
        value = secrets.get_secret(key_ref)
        if value:
            fingerprints.add(
                hashlib.sha256(
                    f"{account.provider}:{value}:{account.base_url_override or ''}".encode()
                ).hexdigest()[:16]
            )
    return fingerprints


async def import_new(session: AsyncSession, result: ScanResult, auto: bool = True) -> list[Candidate]:
    """Import candidates not already present. Auto-labels avoid collisions; accounts start unverified."""
    existing = await _existing_fingerprints(session)
    labels_in_use = set(
        (await session.execute(select(Account.label))).scalars().all()
    )
    imported: list[Candidate] = []
    for candidate in result.candidates:
        if candidate.fingerprint in existing:
            continue
        label = candidate.label or candidate.provider
        suffix = 2
        while label in labels_in_use:
            label = f"{candidate.label}-{suffix}"
            suffix += 1
        account = Account(
            provider=candidate.provider,
            label=label,
            kind="api_key",
            state="unverified",
            base_url_override=candidate.base_url,
        )
        session.add(account)
        await session.flush()
        account.secret_refs = secrets.refs_for(account.id, ["api_key"])
        secrets.set_secret(account.id, "api_key", candidate.api_key)
        session.add(account)
        labels_in_use.add(label)
        existing.add(candidate.fingerprint)
        imported.append(candidate)
    return imported
