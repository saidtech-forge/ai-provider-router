"""Stand-in for `claude -p` driving the gateway's relay MCP server, like the real CLI does.

Reads --mcp-config, initialises the MCP server, lists its tools, then for each step calls a tool through
MCP (which blocks until the gateway's caller answers) and finally prints a result. Steps by --model:
- relay-one: one tool call to the first listed tool, then answers with the tool's output
- relay-two: two tool calls in one turn (both fetched one after the other), then answers with both
Records argv, stdin and the listed tools to $FAKE_CLAUDE_LOG.
"""

import json
import os
import sys
import urllib.request

argv = sys.argv[1:]
prompt = sys.stdin.read()
model = argv[argv.index("--model") + 1]
with open(argv[argv.index("--mcp-config") + 1], encoding="utf-8") as handle:
    server = json.load(handle)["mcpServers"]["aiswap"]
url = server["url"]
_next_id = [0]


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


rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake", "version": "1"}})
rpc("notifications/initialized", notify=True)
tools = rpc("tools/list")["result"]["tools"]
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": argv, "stdin": prompt, "tools": [t["name"] for t in tools]}) + "\n")
emit({"type": "system", "subtype": "init", "tools": ["mcp__aiswap__" + t["name"] for t in tools]})
name = tools[0]["name"]
calls = (
    [("toolu_a", {"city": "Cairo"})]
    if model == "relay-one"
    else [("toolu_a", {"city": "Cairo"}), ("toolu_b", {"city": "Riyadh"})]
)

stream({"type": "message_start", "message": {"usage": {"input_tokens": 12, "output_tokens": 0}}})
stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
stream({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Let me check. "}})
for index, (call_id, args) in enumerate(calls, start=1):
    stream(
        {
            "type": "content_block_start",
            "index": index,
            "content_block": {"type": "tool_use", "id": call_id, "name": "mcp__aiswap__" + name, "input": {}},
        }
    )
    text = json.dumps(args)
    stream(
        {"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": text[:5]}}
    )
    stream(
        {"type": "content_block_delta", "index": index, "delta": {"type": "input_json_delta", "partial_json": text[5:]}}
    )
stream({"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 9}})
stream({"type": "message_stop"})

outputs = []
for _call_id, args in calls:  # the real CLI fetches results one at a time
    reply = rpc("tools/call", {"name": name, "arguments": args})
    outputs.append(reply["result"]["content"][0]["text"])

answer = " | ".join(outputs)
stream({"type": "message_start", "message": {"usage": {"input_tokens": 30, "output_tokens": 0}}})
stream({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}})
stream({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": f"Done: {answer}"}})
stream({"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 4}})
stream({"type": "message_stop"})
emit(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": f"Done: {answer}",
        "usage": {"input_tokens": 42, "output_tokens": 13},
    }
)
