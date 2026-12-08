"""Cost savers: prompt-cache markers kept for Anthropic keys, plan load spread, OpenCode model sync."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import litellm
import pytest

from aiswap import configure as cfg
from aiswap import engine, plan_usage, router, secrets
from aiswap.config import Settings
from aiswap.proxy.translate import anthropic_request_to_payload, anthropic_usage


def _account(provider: str, base_url: str | None = None, kind: str = "api_key", account_id: int = 1) -> object:
    return SimpleNamespace(provider=provider, base_url_override=base_url, kind=kind, id=account_id)


CLAUDE_CODE_STYLE = {
    "model": "claude-haiku-5-5",
    "max_tokens": 100,
    "system": [{"type": "text", "text": "big system prompt", "cache_control": {"type": "ephemeral"}}],
    "tools": [{"name": "Read", "input_schema": {"type": "object"}, "cache_control": {"type": "ephemeral"}}],
    "messages": [
        {"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "x", "cache_control": {"type": "ephemeral"}}
            ],
        },
    ],
    "output_config": {"effort": "medium"},
}


def test_claude_code_cache_markers_survive_translation():
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)

    assert payload["messages"][0]["content"] == [
        {"type": "text", "text": "big system prompt", "cache_control": {"type": "ephemeral"}}
    ]
    assert payload["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"][3]["content"][0]["cache_control"] == {"type": "ephemeral"}  # on the tool result
    assert payload["tools"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["reasoning_effort"] == "medium"


def test_markers_go_to_anthropic_keys_only():
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)
    settings = Settings()

    native = engine._call_kwargs(_account("anthropic"), "k", payload, settings)
    other = engine._call_kwargs(_account("openai", "https://api.z.ai/api/paas/v4"), "k", payload, settings)

    assert "cache_control" in json.dumps(native["messages"]) and "cache_control" in json.dumps(native["tools"])
    assert "cache_control" not in json.dumps(other["messages"]) + json.dumps(other["tools"])
    assert native["reasoning_effort"] == "medium"


def test_anthropic_clients_see_input_without_the_cached_part():
    usage = anthropic_usage({"tokens_in": 10_000, "tokens_out": 50, "cache_read": 8_000, "cache_write": 1_000})
    assert usage == {
        "input_tokens": 1_000,
        "output_tokens": 50,
        "cache_read_input_tokens": 8_000,
        "cache_creation_input_tokens": 1_000,
    }


def test_the_plan_with_more_room_left_goes_first():
    plan_usage.record(1, {"unifiedWindows": {"seven_day": {"utilization": 0.9, "resetsAt": 1}}})
    plan_usage.record(2, {"unifiedWindows": {"seven_day": {"utilization": 0.2, "resetsAt": 1}}})
    busy, free = (_account("claude-cli", kind="oauth_subscription", account_id=i) for i in (1, 2))

    ranked = sorted([busy, free], key=lambda a: router._cost_rank(a, None))

    assert [a.id for a in ranked] == [2, 1]
    assert router._cost_rank(free, None) < router._cost_rank(_account("anthropic", account_id=3), 1)


def test_a_used_up_window_rests_the_plan_until_its_reset():
    import time

    plan_usage.record(
        5, {"unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": time.time() + 3600, "status": "rejected"}}}
    )
    seconds = plan_usage.seconds_until_reset_if_blocked(5)
    assert seconds is not None and 3500 < seconds <= 3600
    assert plan_usage.seconds_until_reset_if_blocked(6) is None


def test_anthropic_keys_ask_for_an_hour_long_cache():
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)
    markers = json.dumps(engine._call_kwargs(_account("anthropic"), "k", payload, Settings())["messages"])

    assert markers.count('"ttl": "1h"') == 3  # the system prompt, the first message and the tool result
    assert engine._call_kwargs(_account("anthropic"), "k", payload, Settings())["tools"][0]["cache_control"] == {
        "type": "ephemeral",
        "ttl": "1h",
    }


def test_the_hour_long_cache_can_be_switched_off_and_a_clients_own_ttl_stands():
    payload = anthropic_request_to_payload(copy.deepcopy(CLAUDE_CODE_STYLE))  # a copy: its ttl is changed below
    payload["messages"][1]["content"][0]["cache_control"]["ttl"] = "5m"

    off = engine._call_kwargs(_account("anthropic"), "k", payload, Settings(cache_ttl_1h=False))
    on = engine._call_kwargs(_account("anthropic"), "k", payload, Settings())

    assert "1h" not in json.dumps(off["messages"]) and '"ttl": "5m"' in json.dumps(off["messages"])
    assert on["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral", "ttl": "5m"}
    assert on["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}


def test_an_hour_long_cache_write_costs_twice_the_input_price():
    from aiswap import ledger

    prices = ledger.Prices(tokens_in=3_000_000, cache_write=3_750_000)

    # 400 five-minute writes at $3.75 and 600 hour-long writes at $6.00 per 1M tokens (no uncached input)
    assert ledger.compute_cost_micros(prices, 1_000, 0, cache_write=1_000, cache_write_1h=600) == 5_100
    assert ledger.compute_cost_micros(prices, 1_000, 0, cache_write=1_000) == 3_750
    assert prices.cache_write_1h == 6_000_000 and prices.assumed is False


def test_usage_keeps_hour_long_writes_apart():
    usage = SimpleNamespace(
        prompt_tokens=2_000,
        completion_tokens=10,
        cache_creation_input_tokens=1_000,
        prompt_tokens_details=SimpleNamespace(
            cached_tokens=0,
            cache_creation_token_details=SimpleNamespace(ephemeral_5m_input_tokens=400, ephemeral_1h_input_tokens=600),
        ),
    )

    assert engine.usage_from_response(SimpleNamespace(usage=usage)) == {
        "tokens_in": 2_000,
        "tokens_out": 10,
        "cache_read": 0,
        "cache_write": 1_000,
        "cache_write_1h": 600,
    }
    plain = SimpleNamespace(prompt_tokens=5, completion_tokens=1, prompt_tokens_details=None)
    assert engine.usage_from_response(SimpleNamespace(usage=plain))["cache_write_1h"] == 0


def test_only_tool_free_single_requests_are_reusable():
    from aiswap.answers import NOT_PART_OF_THE_ANSWER, reuse_key

    question = {"model": "m", "messages": [{"role": "user", "content": "hi"}]}
    same_otherwise = {**question, "stream": True, "stream_options": {"include_usage": True}, "user": "someone-else"}

    assert reuse_key(question) == reuse_key(same_otherwise)
    assert reuse_key(question) != reuse_key({**question, "temperature": 0.2})
    assert reuse_key(question) != reuse_key({**question, "model": "other"})
    assert all(key not in ("tools", "n") for key in NOT_PART_OF_THE_ANSWER)
    assert reuse_key({**question, "tools": [{"type": "function", "function": {"name": "Read"}}]}) is None
    assert reuse_key({**question, "n": 3}) is None
    assert reuse_key({"messages": []}) is None  # no model: not a request yet


def test_an_answer_can_be_served_streamed_and_plain():
    from aiswap.answers import chunks_from_completion, completion_from_chunks, replay

    completion = {
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "hello"},
                "finish_reason": "stop",
            }
        ],
    }
    chunks = chunks_from_completion(completion)
    assert [chunk["choices"][0]["delta"].get("content") for chunk in chunks] == ["hello", None]
    assert chunks[1]["choices"][0]["finish_reason"] == "stop"

    streamed = [
        {"choices": [{"index": 0, "delta": {"content": "hel"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {"content": "lo"}, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
    ]
    assert completion_from_chunks(streamed, "m")["choices"][0]["message"] == {"role": "assistant", "content": "hello"}
    assert replay(streamed[0]).choices[0].delta.content == "hel"  # the adapters read chunk objects


def test_cached_answers_expire_and_stay_bounded():
    from aiswap.answers import Answer, AnswerCache

    cache = AnswerCache()
    answer = Answer({"choices": [{"message": {"content": "x"}}]}, [], {}, False, 1, "m", 5)

    cache.put("k", answer, ttl_s=0)
    assert cache.get("k") is None and len(cache) == 0  # reuse switched off

    cache.put("k", answer, ttl_s=60)
    assert cache.get("k") is answer

    huge = Answer({"choices": [{"message": {"content": "x" * 1_100_000}}]}, [], {}, False, 1, "m", 5)
    cache.put("big", huge, ttl_s=60)
    assert cache.get("big") is None  # an outsized answer is not kept

    for index in range(300):
        cache.put(f"k{index}", answer, ttl_s=60)
    assert len(cache) == 256 and cache.get("k0") is None and cache.get("k299") is answer
    cache.put("k299", Answer({}, [], {}, False, 7, "m", 5), ttl_s=60)
    cache.forget_account(7)
    assert cache.get("k299") is None


def test_expired_answers_are_not_served(monkeypatch):
    from aiswap import answers
    from aiswap.answers import Answer, AnswerCache

    clock = [1000.0]
    monkeypatch.setattr(answers.time, "monotonic", lambda: clock[0])
    cache = AnswerCache()
    answer = Answer({}, [], {}, False, 1, "m", 5)
    cache.put("k", answer, ttl_s=600)

    clock[0] += 599
    assert cache.get("k") is answer
    clock[0] += 1
    assert cache.get("k") is None and len(cache) == 0


async def test_a_refused_hour_long_marker_is_dropped_for_good(monkeypatch):
    seen: list[str] = []

    async def fake(**kwargs: object) -> object:
        seen.append(json.dumps(kwargs["messages"]))
        if '"ttl": "1h"' in seen[-1]:
            raise litellm.BadRequestError(
                message="cache_control.ttl: Input tag '1h' is not one of: '5m'",
                llm_provider="anthropic",
                model="anthropic/claude-haiku-5-5",
            )
        return SimpleNamespace(choices=[], usage=None)

    monkeypatch.setattr(engine.litellm, "acompletion", fake)
    monkeypatch.setattr(engine, "LONG_CACHE_REFUSED", False)
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)
    native = _account("anthropic")

    await engine.complete_non_stream(native, "k", payload, Settings())

    assert len(seen) == 2 and '"ttl": "1h"' in seen[0] and "ttl" not in seen[1]
    assert seen[1].count('"cache_control"') == 3  # the app's own five-minute markers are kept
    assert engine.LONG_CACHE_REFUSED is True
    later = engine._call_kwargs(native, "k", payload, Settings())
    assert "ttl" not in json.dumps(later["messages"]) and later["tools"][0]["cache_control"] == {"type": "ephemeral"}


async def test_other_bad_requests_are_not_mistaken_for_a_refused_marker(monkeypatch):
    async def fake(**kwargs: object) -> object:
        raise litellm.BadRequestError(message="max_tokens: must be greater than 0", llm_provider="anthropic", model="m")

    monkeypatch.setattr(engine.litellm, "acompletion", fake)
    monkeypatch.setattr(engine, "LONG_CACHE_REFUSED", False)

    with pytest.raises(engine.UpstreamError) as refused:
        payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)
        await engine.complete_non_stream(_account("anthropic"), "k", payload, Settings())

    assert refused.value.reason.startswith("error:") and engine.LONG_CACHE_REFUSED is False


def test_opencode_model_list_follows_the_catalogue(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok")
    try:
        assert cfg.sync_opencode(["glm-5.3"]) == ""  # not configured: nothing is written
        cfg.configure_opencode(["glm-5.3", "old-model"])
        path = cfg.opencode_config_path()

        note = cfg.sync_opencode(["glm-5.3", "claude-new-9"])

        assert "added 1: claude-new-9" in note and "removed 1: old-model" in note
        models = json.loads(path.read_text(encoding="utf-8"))["provider"]["aiswap"]["models"]
        assert set(models) == {"glm-5.3", "claude-new-9"}
        assert cfg.sync_opencode(["glm-5.3", "claude-new-9"]) == ""  # unchanged: no rewrite, no backup
    finally:
        secrets.delete_proxy_token()
