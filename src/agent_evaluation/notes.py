"""Notes: why an attempt has no submission, from the end of its logs.

Notes are derived results (ADR-0012). Fixed rules (no model) read only what every
agent leaves behind, so they apply to any agent:

- the gateway's inference log: how the last model calls ended;
- the agent's exit: exit code, timeout, run error, duration and last output lines;
- the submission status.

They never change the benchmark verdict, carry the version of the rules that
produced them, and can be recomputed from the kept files when the rules improve.

Each note has:

    code        stable identifier, for counting across runs
    message     what the end of the logs shows, in one sentence
    evidence    the measurements the note is based on
    suggestion  what could be changed in the agent's setup or instructions
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

RULES_VERSION = 2
MAX_QUOTE = 200
TAIL_CALLS = 2
EMPTY_REPLY_TOKENS = 2  # a reply this short, with no output items, carried nothing

# Output item types, as the gateway logs them for chat, responses and Anthropic APIs.
TOOL_ITEMS = {"tool_call", "function_call", "custom_tool_call", "tool_use"}
TEXT_ITEMS = {"text", "message"}
TRUNCATED = {"length", "max_tokens", "incomplete:max_output_tokens"}


def _quote(text: Any) -> str | None:
    if text is None:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_QUOTE else text[: MAX_QUOTE - 1] + "…"


def note(code: str, message: str, suggestion: str | None, **evidence: Any) -> dict[str, Any]:
    return {"code": code, "message": message, "evidence": evidence, "suggestion": suggestion}


def last_calls(path: Path | None, count: int = TAIL_CALLS) -> list[dict[str, Any]]:
    """The last `count` calls of the inference log, oldest first."""
    if path is None or not path.is_file():
        return []
    calls: list[dict[str, Any]] = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            call = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(call, dict):
            calls = (calls + [call])[-count:]
    return calls


def _items(call: dict[str, Any]) -> set[str]:
    return {str(item) for item in call.get("output") or []}


def _call_evidence(call: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": call.get("status"),
        "finish_reason": call.get("finish_reason"),
        "output": call.get("output"),
        "completion_tokens": call.get("completion_tokens"),
    }


def _gap(previous: dict[str, Any] | None, last: dict[str, Any]) -> float | None:
    """Seconds between the previous reply and the last request: the agent's work in between."""
    if previous is None:
        return None
    end, start = previous.get("end_time"), last.get("start_time")
    if isinstance(end, (int, float)) and isinstance(start, (int, float)):
        return round(start - end, 1)
    return None


def _end_of_run(agent_run: dict[str, Any]) -> dict[str, Any]:
    return {
        "exit_code": agent_run.get("exit_code"),
        "timed_out": agent_run.get("timed_out"),
        "duration_s": agent_run.get("duration_s"),
        "error": _quote(agent_run.get("error")),
        "stdout_last_line": _quote((agent_run.get("stdout") or {}).get("last_line")),
        "stderr_last_line": _quote((agent_run.get("stderr") or {}).get("last_line")),
    }


SUBMIT_EARLY = "Instruct the agent to write the submission as soon as it has a candidate fix, and to update it after each change."


def no_submission_reason(record: dict[str, Any], inference_log: Path | None) -> dict[str, Any] | None:
    """One note on why there is no usable submission, or None if there is one (or the agent never ran)."""
    agent_run = record.get("agent_run") or {}
    status = (record.get("submission") or {}).get("status")
    if not agent_run or status in (None, "file"):
        return None
    end = _end_of_run(agent_run)
    if status != "missing":
        return note(
            "submission_unusable",
            f"A submission path existed, but it was {status.replace('-', ' ')}.",
            "Instruct the agent to write the diff as a regular file at the submission path.",
            submission=status,
            **end,
        )
    calls = last_calls(inference_log)
    last = calls[-1] if calls else None
    previous = calls[-2] if len(calls) > 1 else None
    if agent_run.get("timed_out"):
        return note(
            "agent_timed_out",
            "The agent was still working at the deadline and was stopped before writing a submission.",
            SUBMIT_EARLY,
            last_call=_call_evidence(last) if last else None,
            **end,
        )
    if last is None:
        return note(
            "no_model_calls",
            "The agent ended without making any model call.",
            "Check that the agent starts and reaches the gateway with this configuration.",
            **end,
        )
    if last.get("status") != "success":
        return note(
            "model_call_failed",
            "The last model call failed, and the agent ended without a submission.",
            "Check the provider's credits, limits and availability; the failure is outside the agent's work.",
            model_error=_quote(last.get("error") or "unknown error"),
            **end,
        )
    if str(last.get("finish_reason")) in TRUNCATED:
        return note(
            "reply_truncated",
            "The model's last reply was cut off at its output limit.",
            "Raise the output token limit in the agent's configuration, or keep replies shorter.",
            last_call=_call_evidence(last),
            **end,
        )
    empty = (last.get("completion_tokens") or 0) <= EMPTY_REPLY_TOKENS and not _items(last)
    after_tool = previous is not None and bool(_items(previous) & TOOL_ITEMS)
    if empty and after_tool:
        return note(
            "empty_reply_after_tool",
            "The model answered a tool result with an empty reply (no text, no tool call), and the agent ended its turn.",
            SUBMIT_EARLY + " Prefer an agent or model that does not end on an empty reply, for example after a long-running command.",
            tool_time_s=_gap(previous, last),
            previous_call=_call_evidence(previous),
            last_call=_call_evidence(last),
            **end,
        )
    if empty:
        return note(
            "empty_reply",
            "The model's last reply was empty (no text, no tool call), and the agent ended its turn.",
            SUBMIT_EARLY,
            last_call=_call_evidence(last),
            **end,
        )
    if agent_run.get("exit_code") not in (0, None):
        return note(
            "agent_failed",
            "The agent exited with an error after its last model reply.",
            "Check the agent's last output lines for the error.",
            last_call=_call_evidence(last),
            **end,
        )
    if _items(last) & TEXT_ITEMS and not _items(last) & TOOL_ITEMS:
        return note(
            "ended_with_message",
            "The model ended its turn with a text reply and no tool call, without writing a submission.",
            SUBMIT_EARLY + " Make it explicit that the turn is not over until the submission file is written.",
            last_call=_call_evidence(last),
            **end,
        )
    return note(
        "ended_without_submission",
        "The agent ended normally without writing a submission; the end of the logs shows no specific cause.",
        SUBMIT_EARLY,
        last_call=_call_evidence(last),
        **end,
    )


def diagnose(record: dict[str, Any], task_dir: Path | None) -> list[dict[str, Any]]:
    reason = no_submission_reason(record, task_dir / "inference.jsonl" if task_dir else None)
    return [reason] if reason else []


def describe_notes(notes: list[dict[str, Any]]) -> str:
    return ", ".join(n["code"] for n in notes) if notes else "none"
