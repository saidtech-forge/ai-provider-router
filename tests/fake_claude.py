"""Stand-in for the `claude` CLI in print mode with --output-format stream-json.

Records argv, stdin and selected environment variables to $FAKE_CLAUDE_LOG (one JSON per run).
Behaviour by --model: fake-limit → usage-limit error result; fake-silent → exits with no result.
"""

import json
import os
import sys

argv = sys.argv[1:]
prompt = sys.stdin.read()
model = argv[argv.index("--model") + 1] if "--model" in argv else ""
system_prompt = None
if "--system-prompt-file" in argv:
    with open(argv[argv.index("--system-prompt-file") + 1], encoding="utf-8") as prompt_file:
        system_prompt = prompt_file.read()
log = os.environ.get("FAKE_CLAUDE_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(
            json.dumps(
                {
                    "argv": argv,
                    "system_prompt": system_prompt,
                    "stdin": prompt,
                    "cwd_files": os.listdir("."),
                    "ANTHROPIC_API_KEY": "ANTHROPIC_API_KEY" in os.environ,
                    "ANTHROPIC_BASE_URL": "ANTHROPIC_BASE_URL" in os.environ,
                    "CLAUDE_CONFIG_DIR": os.environ.get("CLAUDE_CONFIG_DIR"),
                    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": os.environ.get("CLAUDE_CODE_DISABLE_CLAUDE_MDS"),
                    "CLAUDE_CODE_OAUTH_TOKEN": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
                }
            )
            + "\n"
        )


def emit(event: dict) -> None:
    sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


emit({"type": "system", "subtype": "init", "model": model})
if model == "fake-silent":
    sys.stderr.write("Claude AI usage limit reached\n")
    sys.exit(1)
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
    sys.exit(1)
if model == "fake-limit":
    emit(
        {"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|1767000000"}
    )
    sys.exit(1)
for piece in ("hel", "lo"):
    emit(
        {
            "type": "stream_event",
            "event": {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": piece}},
        }
    )
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "hello"}]}})
emit(
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "hello",
        "usage": {
            "input_tokens": 7,
            "output_tokens": 2,
            "cache_read_input_tokens": 3,
            "cache_creation_input_tokens": 0,
        },
    }
)
