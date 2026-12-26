"""A fake `codex` CLI for relay tests: speaks the exec --json JSONL dialect on stdout.

Env switches:
- FAKE_CODEX_LOG: append every invocation (argv + prompt) to this file as JSON lines;
- FAKE_CODEX_THREAD: thread id to report and resume;
- FAKE_MCP: "1" = call the gateway's MCP tool `get_weather` before answering (the URL is read
  from the `mcp_servers.aiswap.url` argv the relay passes), waiting for the caller's result.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

TOOL_WAIT = 1800  # the caller has minutes to send the tool result; the fake waits with it

log = os.environ.get("FAKE_CODEX_LOG")
argv_text = " ".join(sys.argv[1:])
stdin_text = sys.stdin.read()
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"argv": sys.argv[1:], "stdin": stdin_text}) + "\n")

thread = os.environ.get("FAKE_CODEX_THREAD", "01fake-thread")
print(json.dumps({"type": "thread.started", "thread_id": thread}), flush=True)
print(json.dumps({"type": "turn.started"}), flush=True)

if os.environ.get("FAKE_MCP") == "1":
    url_match = re.search(r'mcp_servers\.aiswap\.url="?(http://[^"\s]+)"?', argv_text)
    if url_match:
        print(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "id": "item_2",
                        "type": "mcp_tool_call",
                        "server": "aiswap",
                        "tool": "aiswap__get_weather",
                        "arguments": {"city": "Cairo"},
                        "status": "in_progress",
                    },
                }
            ),
            flush=True,
        )
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_weather", "arguments": {"city": "Cairo"}},
            }
        ).encode()
        request = urllib.request.Request(  # noqa: S310 - the gateway's own loopback URL from the relay argv
            url_match.group(1), data=body, headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=TOOL_WAIT) as response:  # noqa: S310 - same loopback URL
            reply = json.loads(response.read())
        answer = reply["result"]["content"][0]["text"]
        item = {"id": "item_1", "type": "agent_message", "text": f"weather: {answer}"}
        print(json.dumps({"type": "item.completed", "item": item}), flush=True)
else:
    item = {"id": "item_1", "type": "agent_message", "text": f"codex says: {stdin_text or argv_text}"}
    print(json.dumps({"type": "item.completed", "item": item}), flush=True)

print(
    json.dumps(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 10, "cached_input_tokens": 4, "output_tokens": 3, "reasoning_output_tokens": 0},
        }
    ),
    flush=True,
)
