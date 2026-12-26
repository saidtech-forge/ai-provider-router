"""Real OS credential store roundtrip (AC-1, AC-23). Runs against Windows Credential Manager."""

from __future__ import annotations

import json

import pytest

from aiswap import secrets


@pytest.fixture(autouse=True)
def _cleanup():
    fields = ["api_key", "oauth_access", "oauth_refresh", "oauth_expiry"]
    yield
    refs = json.dumps({f: secrets.key_for(990001, f) for f in fields})
    secrets.delete_account_secrets(refs)


def test_key_for_rejects_unknown_field():
    with pytest.raises(KeyError):
        secrets.key_for(1, "not_a_field")


def test_set_get_delete_roundtrip():
    key = secrets.set_secret(990001, "api_key", "sk-test-value-1234567890" * 10)
    assert secrets.get_secret(key) == "sk-test-value-1234567890" * 10
    secrets.delete_secret(key)
    assert secrets.get_secret(key) is None


def test_large_jwt_like_secret_fits_own_entry():
    jwt = "eyJhbGciOiJSUzI1NiIsInR5cCI6IkpXVCJ9." + "A" * 3000 + ".SIG"
    key = secrets.set_secret(990001, "oauth_access", jwt)
    assert secrets.get_secret(key) == jwt
    secrets.delete_secret(key)


def test_chunk_boundaries_roundtrip():
    for size in (secrets.CHUNK_SIZE, secrets.CHUNK_SIZE + 1, secrets.CHUNK_SIZE * 2 + 7):
        value = "x" * size
        key = secrets.set_secret(990001, "oauth_refresh", value)
        assert secrets.get_secret(key) == value
        secrets.delete_secret(key)
        assert secrets.get_secret(key) is None


def test_refs_and_bulk_delete():
    fields = ["api_key", "oauth_access", "oauth_refresh", "oauth_expiry"]
    refs = json.loads(secrets.refs_for(990001, fields))
    assert set(refs) == set(fields)
    for field, value in zip(fields, ["v1", "v2", "v3", "1700000000"], strict=True):
        secrets.set_secret(990001, field, value)
        assert secrets.get_secret(refs[field]) == value
    secrets.delete_account_secrets(json.dumps(refs))
    assert all(secrets.get_secret(k) is None for k in refs.values())
