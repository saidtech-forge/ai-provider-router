"""ChatGPT plan usage: device sign-in, token renewal, routing through the Codex backend, failures."""

from __future__ import annotations

import asyncio
import json
from typing import Any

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
    monkeypatch.setattr(chatgpt, "TOKEN_URL", f"{base}/oauth/token")
    monkeypatch.setattr(chatgpt, "DEVICE_CODE_URL", f"{base}/api/accounts/deviceauth/usercode")
    monkeypatch.setattr(chatgpt, "DEVICE_POLL_URL", f"{base}/api/accounts/deviceauth/token")
    monkeypatch.setattr(chatgpt, "REVOKE_URL", f"{base}/oauth/revoke")
    monkeypatch.setattr(chatgpt, "API_BASE", f"{base}/backend-api/codex")
    monkeypatch.setattr(chatgpt, "MODELS_URL", f"{base}/backend-api/codex/models")
    yield mock
    mock.stop()


async def _poll(client: Any, attempt_id: str) -> dict[str, Any]:
    chatgpt.ATTEMPTS[attempt_id].next_poll = 0
    return (await client.get(f"/api/subscriptions/chatgpt/login/{attempt_id}")).json()


async def _start(client: Any, account_id: int | None = None) -> dict[str, Any]:
    response = await client.post("/api/subscriptions/chatgpt/login", json={"account_id": account_id})
    assert response.status_code == 200, response.text
    return response.json()


async def _connect(client: Any, mock: MockOpenAI, account_id: int | None = None) -> tuple[Any, Any]:
    started = await _start(client, account_id)
    mock.approved = True
    return started, await _poll(client, started["attempt_id"])


async def _chat(client: Any, model: str, **extra: Any) -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}
    )


async def _account(client: Any) -> dict[str, Any]:
    return next(a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription")


async def test_the_sign_in_shows_a_code_and_waits_for_it(app_client, openai_mock):
    client, _sm = app_client

    started = await _start(client)
    assert started["authorize_url"] == "https://auth.openai.com/codex/device"
    assert started["user_code"] == "CODE-1" and started["interval"] >= 3

    pending = await _poll(client, started["attempt_id"])  # the owner has not entered it yet
    assert pending["status"] == "pending" and not [a for a in (await client.get("/api/accounts")).json()]

    assert (await client.get("/api/subscriptions/chatgpt/login/nope")).status_code == 404


async def test_sign_in_creates_an_account_with_models_and_no_secret_in_the_api(app_client, openai_mock):
    client, sm = app_client

    _started, status = await _connect(client, openai_mock)

    assert status == {"status": "done", "detail": "", "label": "chatgpt-owner"}
    account = await _account(client)
    assert (account["provider"], account["state"], account["tos_ack"]) == ("chatgpt", "active", True)
    assert "Bearer" not in json.dumps(account) and "rt-1" not in json.dumps(account)
    models = {m["model_id"] for m in (await client.get("/api/catalog")).json()}
    assert models == {"gpt-text", "gpt-tool"}
    async with sm() as session:
        row = await session.get(Account, account["id"])
        refs = json.loads(row.secret_refs)
        assert set(refs) == set(chatgpt.SECRET_FIELDS)
        assert secrets.get_secret(refs["oauth_refresh"]) == "rt-1"
        meta = json.loads(secrets.get_secret(refs["oauth_meta"]))
        assert (meta["subject"], meta["account_id"], meta["plan"]) == ("user-123", "acct-1", "plus")
    subs = {s["id"]: s for s in (await client.get("/api/subscriptions")).json()}
    assert subs["chatgpt"]["status"] == "connected"


async def test_a_rejected_exchange_creates_no_account(app_client, openai_mock):
    client, _sm = app_client
    openai_mock.exchange_error = True

    _started, status = await _connect(client, openai_mock)

    assert status["status"] == "error" and "invalid_grant" in status["detail"]
    assert not [a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription"]


async def test_an_unfinished_sign_in_times_out(app_client, openai_mock):
    client, _sm = app_client
    started = await _start(client)
    chatgpt.ATTEMPTS[started["attempt_id"]].created -= chatgpt.ATTEMPT_TTL_S + 1

    status = await _poll(client, started["attempt_id"])

    assert status["status"] == "error" and "timed out" in status["detail"]
    assert not [a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription"]


async def test_the_old_callback_page_loopback_only_and_points_to_the_dashboard(app_client, openai_mock):
    client, _sm = app_client

    assert (await client.get("/auth/callback", headers={"host": "evil.example"})).status_code == 403
    page = await client.get("/auth/callback")
    assert page.status_code == 400 and "dashboard" in page.text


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
    account = await _account(client)
    refs = json.loads((await _row(sm, account["id"])).secret_refs)
    assert sent["auth"] == f"Bearer {secrets.get_secret(refs['oauth_access'])}"
    assert sent["account"] == "acct-1" and sent["originator"] == "aiswap"
    assert sent["body"]["store"] is False and sent["body"]["stream"] is True
    async with sm() as session:
        events = (await session.execute(select(UsageEvent))).scalars().all()
        assert events and all(e.cost_micros == 0 for e in events)
    assert (await client.get("/api/usage")).json()["unpriced_models"] == []


async def _row(sm: Any, account_id: int) -> Account:
    async with sm() as session:
        row = await session.get(Account, account_id)
        session.expunge(row)
        return row


async def test_expired_token_is_renewed_once_for_concurrent_requests(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    secrets.set_secret(account["id"], "oauth_expiry", "0")

    results = await asyncio.gather(*[_chat(client, "gpt-text") for _ in range(5)])

    assert all(r.status_code == 200 for r in results)
    assert openai_mock.refresh_calls == 1  # single-flight: no racing on a rotating token
    assert secrets.get_secret(f"account:{account['id']}:oauth_refresh") == "rt-2"
    assert (await _account(client))["state"] == "active"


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
    _started, status = await _connect(client, openai_mock, account_id=account["id"])

    assert status["status"] == "done" and status["label"] == account["label"]
    assert (await _account(client))["state"] == "active"
    assert (await _chat(client, "gpt-text")).status_code == 200


async def test_reconnecting_with_a_different_chatgpt_account_is_refused(app_client, openai_mock):
    client, _sm = app_client
    await _connect(client, openai_mock)
    account = await _account(client)
    openai_mock.subject = "someone-else"

    _started, status = await _connect(client, openai_mock, account_id=account["id"])

    assert status["status"] == "error" and "different ChatGPT account" in status["detail"]
    assert (await _account(client))["state"] == "active"  # the working account is untouched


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
