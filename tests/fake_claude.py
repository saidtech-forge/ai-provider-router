"""Stand-in for `claude -p --input-format stream-json --output-format stream-json` (one process, many turns).

Each line on stdin is a user message; each gets one turn on stdout, the process waits for the next until
stdin closes, like the real CLI. With FAKE_MCP=1 and an --mcp-config, it connects to the gateway's relay
MCP server at start-up (as the CLI does) and calls the first tool through it, blocking until the
gateway's caller answers. Every turn is logged to $FAKE_CLAUDE_LOG with this process's pid.

Behaviour by --model:
- relay-two      two tool calls in one turn (fetched one after the other), then a final answer
- relay-early    like relay-two, but the first tool is called while the second is still streaming
- fake-limit     error result naming a usage limit;  fake-silent: exits with the limit on stderr
- fake-weekly    429 result with a stated reset;     fake-think: thinking (with signature) before the answer
- fake-websearch Claude's own WebSearch first (must not end the turn), then the answer
- fake-learn     reports a resolved model id that the catalogue does not know yet
- anything else  one tool call when tools are offered (FAKE_MCP=1), else the text "hello"
"""

import json
import os
import sys
import threading
import time
import urllib.request

argv = sys.argv[1:]
model = argv[argv.index("--model") + 1] if "--model" in argv else ""
system_prompt = None
if "--system-prompt-file" in argv:
    with open(argv[argv.index("--system-prompt-file") + 1], encoding="utf-8") as handle:
        system_prompt = handle.read()
url = None
if os.environ.get("FAKE_MCP") == "1" and "--mcp-config" in argv:
    with open(argv[argv.index("--mcp-config") + 1], encoding="utf-8") as handle:
        url = json.load(handle)["mcpServers"]["aiswap"]["url"]
_next_id = [0]
started = time.time()


def rpc(method, params=None, notify=False):
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if not notify:
        _next_id[0] += 1
        body["id"] = _next_id[0]
    request = urllib.request.Request(  # noqa: S310 — the gateway's own loopback URL from --mcp-config
        url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
        raw = response.read()
    return json.loads(raw) if raw else None


def emit(event):
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


def stream(inner):
    emit({"type": "stream_event", "event": inner})


def text_turn(text, usage=None):
    stream({"type": "message_start", "message": {"usage": {"input_tokens": 7, "output_tokens": 0}}})
    stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    for piece in (text[: len(text) // 2], text[len(text) // 2 :]):
        stream({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}})
    stream({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}})
    stream({"type": "message_stop"})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": text,
            "usage": usage
            or {"input_tokens": 7, "output_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 0},
        }
    )


tools = []
if url:
    rpc(
        "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "f", "version": "1"}}
    )
    rpc("notifications/initialized", notify=True)
    tools = rpc("tools/list")["result"]["tools"]

turn = 0
for line in sys.stdin:
    if not line.strip():
        continue
    content = json.loads(line)["message"]["content"]
    text = "".join(b.get("text", "") for b in content if b.get("type") == "text")
    images = [b for b in content if b.get("type") == "image"]
    turn += 1
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "turn": turn,
                        "argv": argv,
                        "stdin": text,
                        "images": images,
                        "tools": [t["name"] for t in tools],
                        "system_prompt": system_prompt,
                        "cwd_files": os.listdir("."),
                        "waited_s": round(time.time() - started, 2),
                        "ANTHROPIC_API_KEY": "ANTHROPIC_API_KEY" in os.environ,
                        "ANTHROPIC_BASE_URL": "ANTHROPIC_BASE_URL" in os.environ,
                        "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
                        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"),
                        "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                    }
                )
                + "\n"
            )
    if turn == 1:
        resolved = "claude-learned-9" if model == "fake-learn" else model
        emit(
            {
                "type": "system",
                "subtype": "init",
                "model": resolved,
                "tools": ["mcp__aiswap__" + t["name"] for t in tools],
            }
        )
    emit(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "unifiedWindows": {
                    "five_hour": {"utilization": 0.25, "resetsAt": 1900000000, "status": "allowed"},
                    "seven_day": {"utilization": 0.5, "resetsAt": 1900500000, "status": "allowed"},
                },
            },
        }
    )
    if model == "fake-silent":
        sys.stderr.write("Claude AI usage limit reached\n")
        sys.exit(1)
    if model == "fake-limit":
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "result": "Claude AI usage limit reached|1767000000",
            }
        )
        continue
    if model == "fake-weekly":
        emit({"type": "assistant", "error": "rate_limit", "api_error_status": 429})
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "result": "You've hit your weekly limit · resets Dec 9, 3am (Asia/Riyadh)",
                "api_error_status": 429,
            }
        )
        continue
    if model == "fake-think":
        stream({"type": "message_start", "message": {"usage": {}}})
        stream({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}})
        stream(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "7*6 is 42."}}
        )
        stream(
            {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "sig-abc"}}
        )
        stream({"type": "content_block_stop", "index": 0})
        stream({"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}})
        stream({"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "42"}})
        stream({"type": "message_delta", "delta": {"stop_reason": "end_turn"}})
        stream({"type": "message_stop"})
        emit(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "42",
                "usage": {"input_tokens": 5, "output_tokens": 9},
            }
        )
        continue
    if model == "fake-websearch":
        stream({"type": "message_start", "message": {"usage": {}}})
        stream(
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "tool_use", "id": "srv_1", "name": "WebSearch", "input": {}},
            }
        )
        stream(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "input_json_delta", "partial_json": '{"query": "x"}'},
            }
        )
        stream({"type": "message_delta", "delta": {"stop_reason": "tool_use"}})
        stream({"type": "message_stop"})
        text_turn("found it on the web")
        continue
    if not tools:
        text_turn("hello")
        continue

    name = tools[0]["name"]
    calls = [("toolu_a", {"city": "Cairo"})]
    if model in ("relay-two", "relay-early"):
        calls.append(("toolu_b", {"city": "Riyadh"}))
    calls = [(f"{call_id}{turn}", args) for call_id, args in calls]
    stream({"type": "message_start", "message": {"usage": {"input_tokens": 12, "output_tokens": 0}}})
    stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
    stream({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me check. "}})
    early, caller = [], None

    def call_tool(args, tool=name):
        return rpc("tools/call", {"name": tool, "arguments": args})["result"]["content"][0]["text"]

    for index, (call_id, args) in enumerate(calls, start=1):
        block = {"type": "tool_use", "id": call_id, "name": "mcp__aiswap__" + name, "input": {}}
        stream({"type": "content_block_start", "index": index, "content_block": block})
        encoded = json.dumps(args)
        for piece in (encoded[:5], encoded[5:]):
            stream(
                {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "input_json_delta", "partial_json": piece},
                }
            )
        stream({"type": "content_block_stop", "index": index})
        if model == "relay-early" and index == 1:
            caller = threading.Thread(target=lambda first=args, done=early: done.append(call_tool(first)))
            caller.start()
            time.sleep(0.5)
    stream({"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 9}})
    stream({"type": "message_stop"})
    if caller:
        caller.join()
    outputs = early + [call_tool(args) for _, args in calls[len(early) :]]
    text_turn("OK. Done: " + " | ".join(outputs), {"input_tokens": 42, "output_tokens": 13})
