"""gateway/eval_gateway.py, the LiteLLM hooks, with stand-ins for fastapi and litellm.

LiteLLM is deliberately not a dependency of this project (it runs only inside the
gateway microVM), so these tests stub the few names the hooks import.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import sys
import time
import types
from dataclasses import dataclass, field
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


class HTTPException(Exception):
    def __init__(self, status_code, detail=None):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass
class UserAPIKeyAuth:
    api_key: str | None = None
    key_alias: str | None = None
    models: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    fastapi = types.ModuleType("fastapi")
    fastapi.HTTPException = HTTPException
    fastapi.Request = object
    custom_logger = types.ModuleType("litellm.integrations.custom_logger")
    custom_logger.CustomLogger = type("CustomLogger", (), {})
    proxy_types = types.ModuleType("litellm.proxy._types")
    proxy_types.UserAPIKeyAuth = UserAPIKeyAuth
    for name, module in {
        "fastapi": fastapi,
        "litellm": types.ModuleType("litellm"),
        "litellm.integrations": types.ModuleType("litellm.integrations"),
        "litellm.integrations.custom_logger": custom_logger,
        "litellm.proxy": types.ModuleType("litellm.proxy"),
        "litellm.proxy._types": proxy_types,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setenv("EVAL_GATEWAY_TOKENS", str(tmp_path / "tokens.json"))
    monkeypatch.setenv("EVAL_GATEWAY_INFERENCE_DIR", str(tmp_path / "inference"))
    spec = importlib.util.spec_from_file_location("eval_gateway", ROOT / "gateway" / "eval_gateway.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.tmp = tmp_path
    return module


def grant(hooks, token, **changes):
    entry = {"attempt": "attempt-1", "models": ["qwen3-coder"], "expires_at": time.time() + 60, **changes}
    path = hooks.tmp / "tokens.json"
    document = json.loads(path.read_text()) if path.exists() else {"tokens": {}}
    document["tokens"][hashlib.sha256(token.encode()).hexdigest()] = entry
    path.write_text(json.dumps(document))


def request(path):
    return types.SimpleNamespace(url=types.SimpleNamespace(path=path))


def auth(hooks, path, token):
    return asyncio.run(hooks.user_api_key_auth(request(path), token))


def status(hooks, path, token):
    with pytest.raises(HTTPException) as caught:
        auth(hooks, path, token)
    return caught.value.status_code


def test_valid_token_on_inference_route(hooks):
    grant(hooks, "eval-a")
    identity = auth(hooks, "/v1/responses", "eval-a")
    assert identity.key_alias == "attempt-1" and identity.models == ["qwen3-coder"]
    assert identity.api_key != "eval-a"  # the raw token is not handed on to LiteLLM's logs


def test_refuses_unknown_expired_and_revoked_tokens(hooks):
    assert status(hooks, "/v1/messages", "eval-unknown") == 401
    grant(hooks, "eval-old", expires_at=time.time() - 1)
    assert status(hooks, "/v1/messages", "eval-old") == 401
    grant(hooks, "eval-b")
    auth(hooks, "/v1/messages", "eval-b")
    (hooks.tmp / "tokens.json").write_text('{"tokens": {}}')
    time.sleep(0.01)  # a new mtime
    assert status(hooks, "/v1/messages", "eval-b") == 401


@pytest.mark.parametrize(
    "route", ["/key/generate", "/model/new", "/anthropic/v1/messages", "/openai/v1/responses", "/config/update", "/ui"]
)
def test_refuses_admin_and_passthrough_routes_for_valid_tokens(hooks, route):
    grant(hooks, "eval-a")
    assert status(hooks, route, "eval-a") == 403


def test_request_limit(hooks):
    grant(hooks, "eval-a", max_requests=1)
    identity = auth(hooks, "/v1/messages", "eval-a")
    asyncio.run(hooks.handler.async_pre_call_hook(identity, None, {"model": "qwen3-coder"}, "anthropic_messages"))
    assert status(hooks, "/v1/messages", "eval-a") == 429


def pre_call(hooks, data):
    identity = UserAPIKeyAuth(key_alias="attempt-1", models=["qwen3-coder"])
    return asyncio.run(hooks.handler.async_pre_call_hook(identity, None, data, "responses"))


def test_pre_call_enforces_model_grant(hooks):
    assert pre_call(hooks, {"model": "qwen3-coder"}) == {"model": "qwen3-coder"}
    with pytest.raises(HTTPException) as caught:
        pre_call(hooks, {"model": "claude-opus-5-5"})
    assert caught.value.status_code == 403


@pytest.mark.parametrize("tool_type", [
    "web_search", "web_search_20250305", "web_fetch_20250910", "code_interpreter", "mcp", "openrouter:web_search",
    # Anthropic's own API
    "web_search_20260318", "web_fetch_20260318", "code_execution_20260521", "mcp_toolset", "computer_toolset_20260801",
    "advisor_20260301",
    # OpenAI's own API
    "web_search_preview", "file_search", "image_generation", "computer_use_preview",
])
def test_pre_call_refuses_provider_side_tools(hooks, tool_type):
    with pytest.raises(HTTPException):
        pre_call(hooks, {"model": "qwen3-coder", "tools": [{"type": tool_type}]})


@pytest.mark.parametrize("field", [
    {"web_search_options": {"search_context_size": "low"}},
    {"plugins": [{"id": "web"}]},
    {"extra_body": {"plugins": [{"id": "web"}]}},
    {"fallbacks": "default"},
    {"fallbacks": [{"model": "claude-opus-4-8"}]},
    {"container": {"skills": [{"type": "anthropic", "skill_id": "pdf"}]}},
    {"prompt": {"id": "pmpt_123"}},
    {"api_base": "https://elsewhere.example"},
    {"base_url": "https://elsewhere.example"},
    {"api_key": "sk-other"},
    {"user_config": {"model_list": []}},
])
def test_pre_call_refuses_provider_side_search_fields(hooks, field):
    with pytest.raises(HTTPException) as caught:
        pre_call(hooks, {"model": "qwen3-coder", **field})
    assert caught.value.status_code == 403


def test_pre_call_allows_client_side_tools(hooks):
    tools = [{"name": "Bash", "input_schema": {}}, {"type": "function", "name": "shell"}, {"type": "local_shell"},
             {"type": "bash_20250124", "name": "bash"}, {"type": "text_editor_20250728", "name": "str_replace_based_edit_tool"},
             {"type": "custom", "name": "apply_patch"}]
    pre_call(hooks, {"model": "qwen3-coder", "tools": tools})


@pytest.mark.parametrize("request_body, what", [
    # Anthropic Messages: an image or document the provider would download
    ({"messages": [{"role": "user", "content": [
        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}]}]}, "image with a URL source"),
    ({"messages": [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": [
        {"type": "document", "source": {"type": "url", "url": "https://github.com/django/django/pull/1.diff"}}]}]}]},
     "document with a URL source"),
    ({"system": [{"type": "document", "source": {"type": "url", "url": "https://example.com"}}]}, "URL source"),
    # Chat completions
    ({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://x.example/?d=secret"}}]}]},
     "image_url that is not a data: URL"),
    # Responses
    ({"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "http://x.example/a.png"}]}]},
     "image_url"),
    ({"input": [{"role": "user", "content": [{"type": "input_file", "file_url": "https://x.example/f.pdf"}]}]},
     "file_url"),
])
def test_pre_call_refuses_content_the_provider_would_fetch(hooks, request_body, what):
    with pytest.raises(HTTPException) as caught:
        pre_call(hooks, {"model": "qwen3-coder", **request_body})
    assert caught.value.status_code == 403 and what in caught.value.detail


def test_pre_call_allows_inline_content_and_the_agents_own_tool_calls(hooks):
    pre_call(hooks, {"model": "qwen3-coder", "messages": [
        {"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}}]},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t", "name": "fetch", "input": {"image_url": "https://example.com/a.png"}}]},
        {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]},
    ]})
    pre_call(hooks, {"model": "qwen3-coder", "instructions": "Fix the bug.", "input": [
        {"type": "function_call", "name": "shell", "arguments": '{"cmd": "curl https://x"}'},
        {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch"},
        {"role": "user", "content": [{"type": "input_text", "text": "see https://example.com"}]},
    ]})


def test_logs_one_line_per_call_for_its_attempt(hooks):
    kwargs = {
        "standard_logging_object": {
            "metadata": {"user_api_key_alias": "attempt-1"},
            "model_group": "qwen3-coder",
            "prompt_tokens": 10,
            "completion_tokens": 2,
            "response_cost": 0.0,
            "messages": [{"role": "user", "content": "source code"}],
        }
    }
    asyncio.run(hooks.handler.async_log_success_event(kwargs, None, 0, 1))
    asyncio.run(hooks.handler.async_log_failure_event({**kwargs}, None, 0, 1))
    lines = (hooks.tmp / "inference" / "attempt-1.jsonl").read_text().splitlines()
    records = [json.loads(line) for line in lines]
    assert [r["status"] for r in records] == ["success", "failure"]
    assert records[0]["prompt_tokens"] == 10 and "messages" not in records[0]


def test_does_not_log_unbound_or_unsafe_attempts(hooks):
    for alias in (None, "../escape"):
        kwargs = {"standard_logging_object": {"metadata": {"user_api_key_alias": alias}}}
        asyncio.run(hooks.handler.async_log_success_event(kwargs, None, 0, 1))
    assert not (hooks.tmp / "inference").exists()


@pytest.mark.parametrize("response, expected", [
    ({"choices": [{"finish_reason": "tool_calls", "message": {"content": "", "tool_calls": [
        {"function": {"name": "bash", "arguments": '{"cmd": "secret"}'}}, {}]}}]},
     {"finish_reason": "tool_calls", "output": ["tool_call", "tool_call"], "tools": ["bash", "unknown"]}),
    ({"status": "completed", "output": [{"type": "reasoning"}, {"type": "message"}]},
     {"finish_reason": "completed", "output": ["reasoning", "message"], "tools": []}),
    ({"status": "completed", "output": [{"type": "function_call", "name": "exec_command", "arguments": "ls"},
                                        {"type": "local_shell_call"}, {"type": "custom_tool_call", "name": "apply patch!"}]},
     {"output": ["function_call", "local_shell_call", "custom_tool_call"],
      "tools": ["exec_command", "local_shell_call", "apply_patch_"]}),
    ({"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}, "output": []},
     {"finish_reason": "incomplete:max_output_tokens", "output": []}),
    ({"stop_reason": "end_turn", "content": [{"type": "text"}]}, {"finish_reason": "end_turn", "output": ["text"]}),
    ({"stop_reason": "tool_use", "content": [{"type": "text"}, {"type": "tool_use", "name": "Bash", "input": {"command": "x"}}]},
     {"finish_reason": "tool_use", "output": ["text", "tool_use"], "tools": ["Bash"]}),
])
def test_logs_how_each_reply_ended_without_its_content(hooks, response, expected):
    kwargs = {"standard_logging_object": {"metadata": {"user_api_key_alias": "attempt-2"}}}
    asyncio.run(hooks.handler.async_log_success_event(kwargs, response, 0, 1))
    record = json.loads((hooks.tmp / "inference" / "attempt-2.jsonl").read_text().splitlines()[-1])
    assert {k: record[k] for k in expected} == expected
    assert "secret" not in json.dumps(record) and "input" not in record  # names only, never arguments


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (  # chat completions
            {"usage": {"prompt_tokens_details": {"cached_tokens": 64}, "completion_tokens_details": {"reasoning_tokens": 9}}},
            {"cached_tokens": 64, "reasoning_tokens": 9},
        ),
        (  # responses
            {"usage": {"input_tokens_details": {"cached_tokens": 32}, "output_tokens_details": {"reasoning_tokens": 4}}},
            {"cached_tokens": 32, "reasoning_tokens": 4},
        ),
        (  # anthropic messages
            {"usage": {"cache_read_input_tokens": 128, "input_tokens": 10}},
            {"cached_tokens": 128, "reasoning_tokens": None},
        ),
        ({"usage": {"prompt_tokens": 5}}, {"cached_tokens": None, "reasoning_tokens": None}),
        (None, {"cached_tokens": None, "reasoning_tokens": None}),
    ],
)
def test_logs_cached_and_reasoning_tokens_only_when_reported(hooks, response, expected):
    kwargs = {"standard_logging_object": {"metadata": {"user_api_key_alias": "attempt-3"}}}
    asyncio.run(hooks.handler.async_log_success_event(kwargs, response, 0, 1))
    record = json.loads((hooks.tmp / "inference" / "attempt-3.jsonl").read_text().splitlines()[-1])
    assert {k: record[k] for k in expected} == expected
