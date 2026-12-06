"""ChatGPT plan usage: sign-in, token renewal, routing through /v1/responses, and failure handling."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_openai import MockOpenAI

from aiswap import chatgpt, secrets
from aiswap.models import Account, Cooldown, Notification, UsageEvent


@pytest.fixture()
def openai_mock(monkeypatch):
    mock = MockOpenAI()
    base = mock.start()
    monkeypatch.setattr(chatgpt, "TOKEN_URL", f"{base}/token")
    monkeypatch.setattr(chatgpt, "DISCOVERY_URL", f"{base}/.well-known/openid-configuration")
    monkeypatch.setattr(chatgpt, "API_BASE", f"{base}/v1")
    monkeypatch.setattr(chatgpt, "MODELS_URL", f"{base}/v1/models")
    yield mock
    mock.stop()


async def _connect(client: Any, mock: MockOpenAI, account_id: int | None = None, **callback: Any) -> Any:
    started = await client.post("/api/subscriptions/chatgpt/login", json={"account_id": account_id})
    assert started.status_code == 200, started.text
    body = started.json()
    attempt = chatgpt.ATTEMPTS[body["attempt_id"]]
    mock.nonce = attempt.nonce
    params = {"code": "code-1", "state": attempt.state, "client_id": mock.issued_client_id, **callback}
    params = {k: v for k, v in params.items() if v is not None}
    response = await client.get("/auth/callback", params=params)
    status = (await client.get(f"/api/subscriptions/chatgpt/login/{body['attempt_id']}")).json()
    return response, status, body


async def _chat(client: Any, model: str, **extra: Any) -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}
    )


async def _account(client: Any) -> dict[str, Any]:
    return next(a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription")


async def test_login_url_follows_the_documented_flow(app_client, openai_mock):
    client, _sm = app_client

    started = (await client.post("/api/subscriptions/chatgpt/login", json={})).json()

    query = {k: v[0] for k, v in parse_qs(urlparse(started["authorize_url"]).query).items()}
    assert urlparse(started["authorize_url"]).netloc == "auth.openai.com"
    assert query["client_id"] == "dynamic_agent_client"
    assert query["agent_name_hint"] == "aiswap"
    assert query["code_challenge_method"] == "S256" and len(query["code_challenge"]) == 43
    assert query["redirect_uri"] == "http://127.0.0.1:8787/auth/callback"
    assert query["resource"] == "https://api.openai.com/v1"
    assert {"offline_access", "resource.invoke", "chatgpt.tokens.use.direct"} <= set(query["scope"].split())
    assert query["ext_agent_host_id"].startswith("urn:uuid:")
    again = parse_qs(
        urlparse((await client.post("/api/subscriptions/chatgpt/login", json={})).json()["authorize_url"]).query
    )
    assert again["ext_agent_host_id"][0] == query["ext_agent_host_id"]  # one stable id per installation
    assert again["state"][0] != query["state"]


async def test_sign_in_creates_an_account_with_models_and_no_secret_in_the_api(app_client, openai_mock):
    client, sm = app_client

    response, status, _ = await _connect(client, openai_mock)

    assert response.status_code == 200 and "can now use your ChatGPT plan" in response.text
    assert status["status"] == "done" and status["label"] == "chatgpt-owner"
    account = await _account(client)
    assert (account["provider"], account["state"], account["tos_ack"]) == ("chatgpt", "active", True)
    assert "at-1" not in json.dumps(account) and "rt-1" not in json.dumps(account)
    models = {m["model_id"] for m in (await client.get("/api/catalog")).json()}
    assert models == {"gpt-text", "gpt-tool"}  # the hidden model is not listed
    async with sm() as session:
        row = await session.get(Account, account["id"])
        refs = json.loads(row.secret_refs)
        assert set(refs) == set(chatgpt.SECRET_FIELDS)
        assert secrets.get_secret(refs["oauth_refresh"]) == "rt-1"
        assert json.loads(secrets.get_secret(refs["oauth_meta"]))["client_id"] == "oaiapp_test"
    subs = {s["id"]: s for s in (await client.get("/api/subscriptions")).json()}
    assert subs["chatgpt"]["status"] == "connected"


@pytest.mark.parametrize(
    ("callback", "scope", "message"),
    [
        ({"state": "wrong"}, None, "unknown or has expired"),
        ({"error": "access_denied", "code": None}, None, "was not allowed"),
        ({}, "openid profile email offline_access", "plan usage was not enabled"),
    ],
)
async def test_failed_sign_ins_never_create_an_account(app_client, openai_mock, callback, scope, message):
    client, _sm = app_client
    if scope:
        openai_mock.scope = scope

    response, status, _ = await _connect(client, openai_mock, **callback)

    assert response.status_code == 400 and message in response.text
    assert not [a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription"]
    if callback.get("state") != "wrong":
        assert status["status"] == "error" and message in status["detail"]


async def test_id_token_for_another_sign_in_is_rejected(app_client, openai_mock):
    client, _sm = app_client
    started = await client.post("/api/subscriptions/chatgpt/login", json={})
    attempt = chatgpt.ATTEMPTS[started.json()["attempt_id"]]
    openai_mock.nonce = "someone-elses-nonce"

    response = await client.get(
        "/auth/callback", params={"code": "c", "state": attempt.state, "client_id": "oaiapp_test"}
    )

    assert response.status_code == 400 and "does not belong to this sign-in" in response.text


async def test_callback_is_loopback_only(app_client, openai_mock):
    client, _sm = app_client
    response = await client.get("/auth/callback", params={"code": "c"}, headers={"host": "evil.example"})
    assert response.status_code == 403


async def test_requests_route_to_the_chatgpt_plan_text_stream_and_tools(app_client, openai_mock):
    client, sm = app_client
    await _connect(client, openai_mock)

    plain = (await _chat(client, "gpt-text")).json()
    assert plain["choices"][0]["message"]["content"] == "hello"
    assert plain["usage"]["prompt_tokens"] == 11

    streamed = await _chat(client, "gpt-text", stream=True)
    deltas = [
        json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        for line in streamed.text.splitlines()
        if line.startswith("data: {") and json.loads(line[6:]).get("choices")
    ]
    assert "".join(deltas) == "hello"

    tool = (
        await _chat(
            client, "gpt-tool", tools=[{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]
        )
    ).json()
    call = tool["choices"][0]["message"]["tool_calls"][0]
    assert tool["choices"][0]["finish_reason"] == "tool_calls"
    assert (call["id"], call["function"]["name"], json.loads(call["function"]["arguments"])) == (
        "call_9",
        "get_weather",
        {"city": "Cairo"},
    )

    anthropic = await client.post(
        "/v1/messages",
        json={
            "model": "gpt-tool",
            "max_tokens": 50,
            "stream": True,
            "tools": [{"name": "get_weather", "input_schema": {"type": "object"}}],
            "messages": [{"role": "user", "content": "weather?"}],
        },
    )
    assert "tool_use" in anthropic.text and '"stop_reason": "tool_use"' in anthropic.text

    sent = openai_mock.requests[0]
    assert sent["auth"] == "Bearer at-1"
    assert sent["body"]["store"] is False and sent["body"]["stream"] is True
    async with sm() as session:
        events = (await session.execute(select(UsageEvent))).scalars().all()
        assert events and all(e.cost_micros == 0 for e in events)
    assert (await client.get("/api/usage")).json()["unpriced_models"] == []


async def test_expired_token_is_renewed_once_for_concurrent_requests(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    secrets.set_secret(account["id"], "oauth_expiry", "0")

    results = await asyncio.gather(*[_chat(client, "gpt-text") for _ in range(5)])

    assert all(r.status_code == 200 for r in results)
    assert openai_mock.refresh_calls == 1  # single-flight: no racing on a rotating token
    assert openai_mock.requests[-1]["auth"] == "Bearer at-2"
    refs = {a["id"]: a for a in (await client.get("/api/accounts")).json()}
    assert refs[account["id"]]["state"] == "active"
    assert secrets.get_secret(f"account:{account['id']}:oauth_refresh") == "rt-2"


async def test_a_session_that_cannot_be_renewed_asks_to_sign_in_again_and_fails_over(
    app_client, openai_mock, session, mock_server
):
    client, sm = app_client
    await _connect(client, openai_mock)
    await seed_account(session, mock_server, "backup", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")
    account = await _account(client)
    secrets.set_secret(account["id"], "oauth_expiry", "0")
    openai_mock.reject_refresh = True

    response = await _chat(client, "mock-ok")  # only the backup lists this model, so it still works
    assert response.status_code == 200
    forced = await client.put(
        "/api/pools/gpt-text",
        json={"entries": [{"account_id": account["id"], "position": 1, "preferred": True}]},
    )
    assert forced.status_code == 200
    failed = await _chat(client, "gpt-text")

    assert failed.status_code == 502  # every account in the chain failed
    assert (await _account(client))["state"] == "token_expired"
    async with sm() as fresh:
        titles = (await fresh.execute(select(Notification.title))).scalars().all()
    assert any(t.endswith(": sign in again") for t in titles)


async def test_reconnecting_restores_the_same_account(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    openai_mock.reject_refresh = True
    secrets.set_secret(account["id"], "oauth_expiry", "0")
    await _chat(client, "gpt-text")
    assert (await _account(client))["state"] == "token_expired"

    openai_mock.reject_refresh = False
    response, status, started = await _connect(client, openai_mock, account_id=account["id"])

    assert status["status"] == "done" and status["label"] == account["label"], response.text
    url = chatgpt.ATTEMPTS[started["attempt_id"]]
    assert url.client_id == "oaiapp_test"  # renewal reuses the issued client id
    assert "agent_name_hint" not in started["authorize_url"] and "id_token_hint" in started["authorize_url"]
    assert (await _account(client))["state"] == "active"
    assert (await _chat(client, "gpt-text")).status_code == 200


async def test_reconnecting_with_a_different_chatgpt_account_is_refused(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    openai_mock.subject = "someone-else"

    response, status, _ = await _connect(client, openai_mock, account_id=account["id"])

    assert response.status_code == 400 and "different ChatGPT account" in status["detail"]


async def test_plan_usage_limit_rests_the_account(app_client, openai_mock):
    client, sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    await client.put(
        "/api/pools/gpt-limit", json={"entries": [{"account_id": account["id"], "position": 1, "preferred": True}]}
    )

    assert (await _chat(client, "gpt-limit")).status_code == 502

    async with sm() as session:
        cooldown = await session.get(Cooldown, account["id"])
        assert cooldown is not None and cooldown.reason == "quota"


async def test_a_failed_response_event_is_a_failover_trigger(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    await client.put(
        "/api/pools/gpt-failed", json={"entries": [{"account_id": account["id"], "position": 1, "preferred": True}]}
    )

    assert (await _chat(client, "gpt-failed")).status_code in {429, 502, 503}


async def test_deleting_the_account_revokes_the_session_and_wipes_the_keys(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)

    deleted = await client.delete(f"/api/accounts/{account['id']}?confirm=true")

    assert deleted.status_code == 200
    assert openai_mock.revoked == ["rt-1"]
    assert secrets.get_secret(f"account:{account['id']}:oauth_refresh") is None


def test_request_translation_to_the_responses_api():
    body = chatgpt.build_request(
        {
            "model": "gpt-x",
            "temperature": 0.2,
            "max_tokens": 50,
            "messages": [
                {"role": "system", "content": "be brief"},
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "hi"}, {"type": "image_url", "image_url": {"url": "data:x"}}],
                },
                {
                    "role": "assistant",
                    "content": "checking",
                    "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}],
                },
                {"role": "tool", "tool_call_id": "c1", "content": "30C"},
            ],
            "tools": [
                {"type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object"}}}
            ],
            "tool_choice": {"type": "function", "function": {"name": "f"}},
        }
    )

    assert body["store"] is False and body["stream"] is True and body["instructions"] == "be brief"
    assert "temperature" not in body and "max_tokens" not in body and "max_output_tokens" not in body
    assert not any(item.get("role") == "system" for item in body["input"])
    assert body["input"][0]["content"] == [
        {"type": "input_text", "text": "hi"},
        {"type": "input_image", "image_url": "data:x"},
    ]
    assert body["input"][1] == {"role": "assistant", "content": [{"type": "output_text", "text": "checking"}]}
    assert body["input"][2] == {"type": "function_call", "call_id": "c1", "name": "f", "arguments": "{}"}
    assert body["input"][3] == {"type": "function_call_output", "call_id": "c1", "output": "30C"}
    assert body["tools"] == [{"type": "function", "name": "f", "description": "d", "parameters": {"type": "object"}}]
    assert body["tool_choice"] == {"type": "function", "name": "f"}
