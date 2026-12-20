"""LiteLLM hooks for the evaluation gateway (ADR-0005). Runs inside the gateway microVM.

Loaded by the generated config.yaml:

    general_settings.custom_auth = "eval_gateway.user_api_key_auth"
    litellm_settings.callbacks   = "eval_gateway.handler"

Per-attempt tokens: the orchestrator writes TOKENS_FILE, mapping the sha256 of each
token to its grant. A token is valid only while its entry exists and has not expired,
only for its models, only on inference routes, and only within its request and cost
limits. The orchestrator revokes a token by removing its entry.

Every inference call, successful or failed, is appended as one JSON line to
INFERENCE_DIR/<attempt>.jsonl. The orchestrator copies the file out after the attempt.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from litellm.integrations.custom_logger import CustomLogger
from litellm.proxy._types import UserAPIKeyAuth

TOKENS_FILE = Path(os.environ.get("EVAL_GATEWAY_TOKENS", "/etc/gateway/tokens.json"))
INFERENCE_DIR = Path(os.environ.get("EVAL_GATEWAY_INFERENCE_DIR", "/var/lib/gateway/inference"))

# Inference routes only. Everything else (key and model management, pass-through
# routes such as /anthropic/* that forward with the provider key, the admin UI,
# files, batches, MCP) is refused for every token.
ALLOWED_ROUTES = frozenset(
    {
        "/v1/messages",
        "/v1/messages/count_tokens",
        "/v1/responses",
        "/responses",
        "/v1/chat/completions",
        "/chat/completions",
        "/v1/models",
        "/models",
        "/health/liveliness",
    }
)

# Provider-side (server-executed) tools could reach the internet, e.g. fetch the
# upstream fix. Client-side tools (plain functions, Codex's local_shell and custom
# tools) execute inside the agent microVM and are allowed. Provider-prefixed types
# such as OpenRouter's "openrouter:web_search" are matched too.
_SERVER_TOOL = re.compile(
    r"^(?:[a-z0-9_-]+:)?(web_search|web_fetch|code_execution|code_interpreter|file_search|mcp|"
    r"image_generation|computer|bash_code_execution|text_editor_code_execution)"
)

# Request fields that turn on provider-side search or browsing without a tool:
# OpenAI's web_search_options (OpenRouter maps it to its web plugin), OpenRouter's
# plugins (web, file parsing), and extra_body, which LiteLLM forwards unchecked.
_SERVER_FIELDS = ("web_search_options", "plugins", "extra_body")

_lock = threading.Lock()
_tokens: dict[str, dict[str, Any]] = {}
_tokens_mtime: float | None = None
_usage: dict[str, dict[str, float]] = {}  # attempt -> {"requests": n, "cost": usd}


def _grants() -> dict[str, dict[str, Any]]:
    global _tokens, _tokens_mtime
    try:
        mtime = TOKENS_FILE.stat().st_mtime_ns
    except FileNotFoundError:
        return {}
    if mtime != _tokens_mtime:
        try:
            _tokens = json.loads(TOKENS_FILE.read_text()).get("tokens", {})
        except (OSError, ValueError):
            return _tokens  # mid-write; keep the previous grants and read it again next time
        _tokens_mtime = mtime
    return _tokens


def _grant_for(api_key: str) -> dict[str, Any] | None:
    if not api_key:
        return None
    digest = hashlib.sha256(api_key.encode()).hexdigest()
    with _lock:
        return _grants().get(digest)


async def user_api_key_auth(request: Request, api_key: str) -> UserAPIKeyAuth:
    route = request.url.path
    if route not in ALLOWED_ROUTES:
        raise HTTPException(status_code=403, detail=f"route {route} is not available through the evaluation gateway")
    grant = _grant_for(api_key)
    if grant is None:
        raise HTTPException(status_code=401, detail="unknown or revoked token")
    if time.time() >= grant["expires_at"]:
        raise HTTPException(status_code=401, detail="token expired")
    attempt = grant["attempt"]
    usage = _usage.setdefault(attempt, {"requests": 0, "cost": 0.0})
    if grant.get("max_requests") is not None and usage["requests"] >= grant["max_requests"]:
        raise HTTPException(status_code=429, detail="request limit for this attempt reached")
    if grant.get("max_budget_usd") is not None and usage["cost"] >= grant["max_budget_usd"]:
        raise HTTPException(status_code=429, detail="budget for this attempt exhausted")
    return UserAPIKeyAuth(
        api_key=hashlib.sha256(api_key.encode()).hexdigest(),
        key_alias=attempt,
        models=list(grant["models"]),
        metadata={"attempt": attempt},
    )


def _attempt_of(kwargs: dict[str, Any]) -> str | None:
    payload = kwargs.get("standard_logging_object") or {}
    metadata = payload.get("metadata") or {}
    return metadata.get("user_api_key_alias")


def _get(obj: Any, key: str) -> Any:
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


_TOOL_NAME_CHARS = re.compile(r"[^A-Za-z0-9_.:-]")
_RESPONSES_TOOL_TYPES = {"function_call", "custom_tool_call", "mcp_call"}  # carry a `name`


def _tool_name(name: Any) -> str:
    """A tool's name only (never its arguments), reduced to a safe, short identifier."""
    return _TOOL_NAME_CHARS.sub("_", str(name or "unknown"))[:64]


def _ending(response: Any) -> dict[str, Any]:
    """Why the model's reply ended, what it contained and which tools it called, without content or arguments."""
    if response is None:
        return {}
    choices = _get(response, "choices")
    if choices:  # chat completions
        first = choices[0]
        message = _get(first, "message") or {}
        calls = _get(message, "tool_calls") or []
        return {
            "finish_reason": _get(first, "finish_reason"),
            "output": ["text"] * bool(_get(message, "content")) + ["tool_call"] * len(calls),
            "tools": [_tool_name(_get(_get(call, "function"), "name")) for call in calls],
        }
    output = _get(response, "output")
    if output is not None:  # responses
        incomplete = _get(response, "incomplete_details")
        types = [_get(item, "type") for item in output]
        return {
            "finish_reason": _get(response, "status") if not incomplete else f"incomplete:{_get(incomplete, 'reason')}",
            "output": types,
            "tools": [
                _tool_name(_get(item, "name")) if kind in _RESPONSES_TOOL_TYPES else _tool_name(kind)
                for item, kind in zip(output, types)
                if kind in _RESPONSES_TOOL_TYPES or (isinstance(kind, str) and kind.endswith("_call"))
            ],
        }
    content = _get(response, "content")
    if content is not None:  # anthropic messages
        return {
            "finish_reason": _get(response, "stop_reason"),
            "output": [_get(block, "type") for block in content],
            "tools": [_tool_name(_get(block, "name")) for block in content if _get(block, "type") == "tool_use"],
        }
    return {}


def _first(obj: Any, *paths: tuple[str, ...]) -> Any:
    for path in paths:
        value = obj
        for key in path:
            value = _get(value, key) if value is not None else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return None


def _usage_details(response: Any) -> dict[str, Any]:
    """Cached and reasoning tokens; None when the provider does not report them."""
    usage = _get(response, "usage") if response is not None else None
    if usage is None:
        return {"cached_tokens": None, "reasoning_tokens": None}
    return {
        "cached_tokens": _first(
            usage,
            ("prompt_tokens_details", "cached_tokens"),
            ("input_tokens_details", "cached_tokens"),
            ("cache_read_input_tokens",),
        ),
        "reasoning_tokens": _first(
            usage,
            ("completion_tokens_details", "reasoning_tokens"),
            ("output_tokens_details", "reasoning_tokens"),
        ),
    }


class EvalGatewayHandler(CustomLogger):
    async def async_pre_call_hook(self, user_api_key_dict: UserAPIKeyAuth, cache: Any, data: dict, call_type: Any):
        attempt = user_api_key_dict.key_alias
        if attempt is None:
            raise HTTPException(status_code=401, detail="request is not bound to an attempt")
        model = data.get("model")
        if model not in (user_api_key_dict.models or []):
            raise HTTPException(status_code=403, detail=f"model {model!r} is not granted to this attempt")
        for tool in data.get("tools") or []:
            kind = tool.get("type", "") if isinstance(tool, dict) else ""
            if _SERVER_TOOL.match(kind or ""):
                raise HTTPException(status_code=403, detail=f"provider-side tool {kind!r} is not allowed")
        if data.get("mcp_servers"):
            raise HTTPException(status_code=403, detail="provider-side MCP servers are not allowed")
        for field in _SERVER_FIELDS:
            if data.get(field):
                raise HTTPException(status_code=403, detail=f"request field {field!r} is not allowed")
        with _lock:
            _usage.setdefault(attempt, {"requests": 0, "cost": 0.0})["requests"] += 1
        return data

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, start_time, end_time, "success", response_obj)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self._record(kwargs, start_time, end_time, "failure")

    def _record(self, kwargs: dict[str, Any], start_time: Any, end_time: Any, status: str, response: Any = None) -> None:
        attempt = _attempt_of(kwargs)
        if attempt is None or not re.fullmatch(r"[A-Za-z0-9._-]+", attempt):
            return
        payload = kwargs.get("standard_logging_object") or {}
        cost = payload.get("response_cost") or 0.0
        with _lock:
            _usage.setdefault(attempt, {"requests": 0, "cost": 0.0})["cost"] += cost
        record = {
            "attempt": attempt,
            "status": status,
            "call_type": payload.get("call_type"),
            "model_group": payload.get("model_group"),
            "model": payload.get("model"),
            "provider": payload.get("custom_llm_provider"),
            "stream": payload.get("stream"),
            "prompt_tokens": payload.get("prompt_tokens"),
            "completion_tokens": payload.get("completion_tokens"),
            "total_tokens": payload.get("total_tokens"),
            "response_cost": cost,
            "start_time": payload.get("startTime"),
            "end_time": payload.get("endTime"),
            "response_time": payload.get("response_time"),
            "cache_hit": payload.get("cache_hit"),
            "error": payload.get("error_str"),
            "request_id": payload.get("id"),
            "cached_tokens": None,
            "reasoning_tokens": None,
        }
        try:
            record.update(_usage_details(response))
        except Exception:  # never lose the record over a response shape we do not know
            pass
        try:
            record.update(_ending(response))
        except Exception:
            pass
        INFERENCE_DIR.mkdir(parents=True, exist_ok=True)
        with _lock, open(INFERENCE_DIR / f"{attempt}.jsonl", "a", encoding="utf-8") as log:
            log.write(json.dumps(record, default=str) + "\n")


handler = EvalGatewayHandler()
