"""OS credential store wrapper.

One entry per secret field; oversized values are chunked across part entries.
Windows Credential Manager rejects blobs above ~2560 bytes (verified: WinError 1783), so values
longer than CHUNK_SIZE are split; the primary entry holds the part count.
Keys never touch the database; the DB stores only the key names returned here (FR-007).
"""

from __future__ import annotations

import contextlib
import json
import math
import os

import keyring

SERVICE = os.environ.get("AISWAP_KEYRING_SERVICE", "aiswap")

_FIELDS = ("api_key", "oauth_access", "oauth_refresh", "oauth_expiry", "oauth_id", "oauth_meta")
# empirically verified: CredWrite fails above 1280 ASCII chars (2560-byte UTF-16 blob cap)
CHUNK_SIZE = 1000


def _backend_from_env() -> None:
    """CI-only fallback: AISWAP_KEYRING_BACKEND=alt picks the keyrings.alt store."""
    if os.environ.get("AISWAP_KEYRING_BACKEND") == "alt":
        from keyrings.alt import InsecureDictionary  # noqa: PLC0415

        keyring.set_keyring(InsecureDictionary())  # type: ignore[arg-type]


_backend_from_env()


def key_for(account_id: int, field: str) -> str:
    if field not in _FIELDS:
        msg = f"unknown secret field: {field}"
        raise KeyError(msg)
    return f"account:{account_id}:{field}"


def _part_key(base_key: str, index: int) -> str:
    return f"{base_key}:part{index}"


def set_secret(account_id: int, field: str, value: str) -> str:
    base_key = key_for(account_id, field)
    if len(value) <= CHUNK_SIZE:
        keyring.set_password(SERVICE, base_key, value)
        return base_key
    parts = math.ceil(len(value) / CHUNK_SIZE)
    keyring.set_password(SERVICE, base_key, json.dumps({"c": parts}))
    for index in range(parts):
        chunk = value[index * CHUNK_SIZE : (index + 1) * CHUNK_SIZE]
        keyring.set_password(SERVICE, _part_key(base_key, index), chunk)
    return base_key


def get_secret(key: str) -> str | None:
    primary = keyring.get_password(SERVICE, key)
    if primary is None:
        return None
    try:
        envelope = json.loads(primary)
    except json.JSONDecodeError:
        return primary
    if isinstance(envelope, dict) and isinstance(envelope.get("c"), int):
        parts = [keyring.get_password(SERVICE, _part_key(key, i)) for i in range(envelope["c"])]
        if any(p is None for p in parts):
            return None
        return "".join(p or "" for p in parts)
    return primary


def delete_secret(key: str) -> None:
    primary = keyring.get_password(SERVICE, key)
    if primary is not None:
        try:
            envelope = json.loads(primary)
        except json.JSONDecodeError:
            envelope = None
        if isinstance(envelope, dict) and isinstance(envelope.get("c"), int):
            for i in range(envelope["c"]):
                with contextlib.suppress(keyring.errors.PasswordDeleteError):
                    keyring.delete_password(SERVICE, _part_key(key, i))
    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(SERVICE, key)


def refs_for(account_id: int, fields: list[str]) -> str:
    """Build the JSON secret_refs blob stored on the account row."""
    return json.dumps({field: key_for(account_id, field) for field in fields if field in _FIELDS})


def delete_account_secrets(secret_refs_json: str) -> None:
    refs = json.loads(secret_refs_json)
    for key in refs.values():
        if isinstance(key, str) and key.startswith("account:"):  # other values are settings, not secrets
            delete_secret(key)


PROXY_TOKEN_KEY = "proxy_token"  # noqa: S105 — keyring entry name, not a secret


def set_proxy_token(token: str) -> None:
    """Plaintext proxy token lives in the OS credential store like every other secret;
    the DB keeps only the hash used for request auth checks."""
    keyring.set_password(SERVICE, PROXY_TOKEN_KEY, token)


def get_proxy_token() -> str | None:
    return keyring.get_password(SERVICE, PROXY_TOKEN_KEY)


def delete_proxy_token() -> None:
    delete_secret(PROXY_TOKEN_KEY)
