"""Protocol-correct error envelopes (contracts/openai-api.md, contracts/anthropic-api.md)."""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse


def openai_error(status: int, message: str, err_type: str, code: str | None = None) -> JSONResponse:
    body: dict[str, Any] = {
        "error": {"message": message, "type": err_type, "param": None, "code": code}
    }
    return JSONResponse(body, status_code=status, headers=_retry_header(status, message))


def anthropic_error(status: int, err_type: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"type": "error", "error": {"type": err_type, "message": message}},
        status_code=status,
        headers=_retry_header(status, message),
    )


def _retry_header(status: int, message: str) -> dict[str, str]:
    if status != 429:
        return {}
    if "retry after " in message.lower():
        try:
            seconds = message.lower().split("retry after ")[1].split("s")[0]
            return {"retry-after": str(int(seconds))}
        except (IndexError, ValueError):
            return {}
    return {}


class ProtocolErrors:
    """Per-protocol builders chosen by the routes."""

    def __init__(self, protocol: str) -> None:
        self.protocol = protocol

    def unauthorized(self) -> JSONResponse:
        return (
            openai_error(401, "Invalid proxy token", "invalid_api_key", "invalid_api_key")
            if self.protocol == "openai"
            else anthropic_error(401, "authentication_error", "Invalid proxy token")
        )

    def no_pool(self, model: str) -> JSONResponse:
        message = (
            f"model_not_found: no verified, enabled account lists '{model}'. "
            "Check the model name, or run `aiswap refresh` after adding accounts."
        )
        return (
            openai_error(404, message, "invalid_request_error", "model_not_found")
            if self.protocol == "openai"
            else anthropic_error(404, "not_found_error", message)
        )

    def none_verified(self, model: str) -> JSONResponse:
        message = (
            f"model_not_found: no verified account can serve '{model}'. "
            "Verify one on the dashboard or with `aiswap accounts verify <id>`."
        )
        return (
            openai_error(404, message, "invalid_request_error", "model_not_found")
            if self.protocol == "openai"
            else anthropic_error(404, "not_found_error", message)
        )

    def all_cooling(self, retry_s: int) -> JSONResponse:
        message = f"all accounts cooling or exhausted; retry after {retry_s}s"
        return (
            openai_error(429, message, "rate_limit_error", "rate_limit_exceeded")
            if self.protocol == "openai"
            else anthropic_error(429, "rate_limit_error", message)
        )

    def paused(self) -> JSONResponse:
        message = "aiswap: paused by the owner; resume from the tray"
        return (
            openai_error(503, message, "server_error")
            if self.protocol == "openai"
            else anthropic_error(503, "api_error", message)
        )

    def chain_exhausted(self, chain: list[str], reasons: list[str]) -> JSONResponse:
        detail = "; ".join(reasons) or ", ".join(chain)
        if reasons and all("error:NotFound" in reason for reason in reasons):
            message = f"model_not_found: no account could serve this model [{detail}]"
            return (
                openai_error(404, message, "invalid_request_error", "model_not_found")
                if self.protocol == "openai"
                else anthropic_error(404, "not_found_error", message)
            )
        message = f"aiswap: every account in the pool failed [{detail}]"
        return (
            openai_error(502, message, "aiswap_upstream_failure", "aiswap_chain_exhausted")
            if self.protocol == "openai"
            else anthropic_error(502, "api_error", message)
        )

    def bad_request(self, message: str) -> JSONResponse:
        return (
            openai_error(400, message, "invalid_request_error")
            if self.protocol == "openai"
            else anthropic_error(400, "invalid_request_error", message)
        )
