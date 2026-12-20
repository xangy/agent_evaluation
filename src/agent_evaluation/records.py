"""Run records as JSONL, for comparing agents later (ADR-0012, ADR-0013).

    var/runs/<run-id>/
      run.json                  what was run: agent, version, model, dataset, images, tools
      attempts.jsonl            one line per task, appended as each task finishes
      summary.json              per-task observations and run totals, written at the end
      <instance_id>/
        submission.patch        the agent's untrusted patch, exactly as collected
        evaluation.patch        the sanitized patch, if anything could be kept
        inference.jsonl         the gateway's record of every model call in the attempt
        agent.stdout            the agent's event stream (agent.output names its format)
        agent.stderr
        tests.stdout            the hidden-test output from the evaluation microVM
        tests.stderr

A record holds both patches inline as well, so attempts.jsonl alone is enough to
compare runs. Hidden dataset fields are not copied into records; the sanitizer's
reasons may say that a file was dropped because the hidden tests touch it.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1


def utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_run_id(agent: str, version: str, model: str, now: float | None = None) -> str:
    stamp = datetime.fromtimestamp(now or time.time(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return re.sub(r"[^A-Za-z0-9._-]+", "-", f"{stamp}-{agent}-{version}-{model}")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_info(path: Path, data: bytes) -> dict[str, Any]:
    return {"path": str(path), "bytes": len(data), "sha256": sha256(data)}


MAX_ERROR_CHARS = 300


# Output item types that are tool calls, as the gateway logs them (chat, responses, Anthropic).
TOOL_ITEMS = frozenset({"tool_call", "function_call", "custom_tool_call", "tool_use"})


def _number(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _add(total: float | None, value: Any) -> float | None:
    """Sum that stays None until some call reports the value: missing is not zero."""
    value = _number(value)
    if value is None:
        return total
    return (total or 0) + value


def inference_summary(path: Path) -> dict[str, Any]:
    """Observations over the gateway's per-call records (ADR-0006, ADR-0012).

    Totals, timing, context growth and how replies ended. A pure function of the log,
    so it can be recomputed for older runs. Values no call reported stay None.
    """
    summary: dict[str, Any] = {
        "path": str(path),
        "calls": 0,
        "failures": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": None,
        "reasoning_tokens": None,
        "response_cost": 0.0,
        "max_prompt_tokens": None,
        "first_call_at": None,
        "last_call_at": None,
        "span_s": None,
        "model_time_s": None,
        "finish_reasons": {},
        "last_finish_reason": None,
        "output_items": {},
        "tool_calls": 0,
        "tools": None,  # calls per tool name; None if the gateway did not record names
        "models": [],
        "errors": [],
    }
    if not path.exists():
        return summary
    errors: Counter[str] = Counter()
    finishes: Counter[str] = Counter()
    items: Counter[str] = Counter()
    tools: Counter[str] | None = None
    models: list[str] = []
    starts: list[float] = []
    ends: list[float] = []
    last: tuple[float, Any] | None = None
    for line in path.read_text(errors="replace").splitlines():
        try:
            call = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(call, dict):
            continue
        summary["calls"] += 1
        if call.get("status") != "success":
            summary["failures"] += 1
            errors[str(call.get("error") or "unknown error")[:MAX_ERROR_CHARS]] += 1
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "response_cost"):
            summary[key] += _number(call.get(key)) or 0
        for key in ("cached_tokens", "reasoning_tokens"):
            summary[key] = _add(summary[key], call.get(key))
        prompt = _number(call.get("prompt_tokens"))
        if prompt is not None:
            summary["max_prompt_tokens"] = max(summary["max_prompt_tokens"] or 0, prompt)
        start, end = _number(call.get("start_time")), _number(call.get("end_time"))
        # Wall time of the call. LiteLLM's response_time is only the time to the first
        # chunk for streamed calls, so it is the fallback when the timestamps are missing.
        duration = end - start if start is not None and end is not None else call.get("response_time")
        summary["model_time_s"] = _add(summary["model_time_s"], duration)
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
        reason = call.get("finish_reason")
        if reason is not None:
            finishes[str(reason)] += 1
            when = end if end is not None else start if start is not None else float(summary["calls"])
            if last is None or when >= last[0]:
                last = (when, reason)
        for item in call.get("output") or []:
            items[str(item)] += 1
            if str(item) in TOOL_ITEMS or str(item).endswith("_call"):
                summary["tool_calls"] += 1
        if isinstance(call.get("tools"), list):
            tools = tools if tools is not None else Counter()
            tools.update(str(name) for name in call["tools"])
        model = call.get("model")
        if isinstance(model, str) and model not in models:
            models.append(model)
    if starts:
        summary["first_call_at"] = utc(min(starts))
    if ends:
        summary["last_call_at"] = utc(max(ends))
    if starts and ends:
        summary["span_s"] = round(max(ends) - min(starts), 3)
    if summary["model_time_s"] is not None:
        summary["model_time_s"] = round(summary["model_time_s"], 3)
    summary["response_cost"] = round(summary["response_cost"], 8)
    summary["finish_reasons"] = dict(finishes.most_common())
    summary["last_finish_reason"] = last[1] if last else None
    summary["output_items"] = dict(items.most_common())
    summary["tools"] = dict(tools.most_common()) if tools is not None else None
    summary["models"] = models
    summary["errors"] = [{"error": error, "count": count} for error, count in errors.most_common()]
    return summary


def _get(record: dict[str, Any], *keys: str) -> Any:
    value: Any = record
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def run_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Per-task observations and run totals, derived from attempts.jsonl records.

    No weights or scores (ADR-0012): only what was measured, with None where nothing was.
    """
    tasks = []
    for record in records:
        tasks.append(
            {
                "instance_id": record.get("instance_id"),
                "error": record.get("error"),
                "agent_duration_s": _get(record, "agent_run", "duration_s"),
                "agent_timed_out": _get(record, "agent_run", "timed_out"),
                "submission": _get(record, "submission", "status"),
                "classification": _get(record, "evaluation", "classification"),
                "tests": _get(record, "tests", "status"),
                "resolved": _get(record, "tests", "resolved"),
                "fail_to_pass": _get(record, "tests", "fail_to_pass"),
                "pass_to_pass": _get(record, "tests", "pass_to_pass"),
                "calls": _get(record, "inference", "calls"),
                "prompt_tokens": _get(record, "inference", "prompt_tokens"),
                "completion_tokens": _get(record, "inference", "completion_tokens"),
                "cached_tokens": _get(record, "inference", "cached_tokens"),
                "max_prompt_tokens": _get(record, "inference", "max_prompt_tokens"),
                "cost": _get(record, "inference", "response_cost"),
                "model_time_s": _get(record, "inference", "model_time_s"),
                "tool_time_s": _get(record, "inference", "tool_time_s"),
                "last_finish_reason": _get(record, "inference", "last_finish_reason"),
                "notes": [n.get("code") for n in _get(record, "notes", "items") or [] if isinstance(n, dict)],
            }
        )
    resolved = sum(1 for task in tasks if task["resolved"] is True)
    tested = sum(1 for task in tasks if task["resolved"] is not None)
    cost = round(sum(task["cost"] or 0 for task in tasks), 8)
    totals = {
        "tasks": len(tasks),
        "submitted": sum(1 for task in tasks if task["submission"] == "file"),
        "tested": tested,
        "resolved": resolved,
        "errors": sum(1 for task in tasks if task["error"]),
        "calls": sum(task["calls"] or 0 for task in tasks),
        "prompt_tokens": sum(task["prompt_tokens"] or 0 for task in tasks),
        "completion_tokens": sum(task["completion_tokens"] or 0 for task in tasks),
        "cost": cost,
        "cost_per_resolved": round(cost / resolved, 8) if resolved else None,
        "agent_time_s": round(sum(task["agent_duration_s"] or 0 for task in tasks), 3),
        "notes": dict(Counter(code for task in tasks for code in task["notes"]).most_common()),
    }
    return {"totals": totals, "tasks": tasks}


class RunRecorder:
    def __init__(self, root: Path, run_id: str, dry_run: bool = False) -> None:
        self.dir = root / run_id
        self.run_id = run_id
        self.dry_run = dry_run

    def task_dir(self, instance_id: str) -> Path:
        return self.dir / instance_id

    def start(self, metadata: dict[str, Any]) -> None:
        if self.dry_run:
            return
        self.dir.mkdir(parents=True, exist_ok=False)
        document = {"schema_version": SCHEMA_VERSION, "run_id": self.run_id, **metadata}
        (self.dir / "run.json").write_text(json.dumps(document, indent=2) + "\n")

    def append(self, record: dict[str, Any]) -> None:
        if self.dry_run:
            return
        line = json.dumps({"schema_version": SCHEMA_VERSION, "run_id": self.run_id, **record}, ensure_ascii=False)
        with open(self.dir / "attempts.jsonl", "a", encoding="utf-8") as out:
            out.write(line + "\n")

    def write_summary(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        """summary.json: derived from the records, so it can always be rebuilt from attempts.jsonl."""
        summary = run_summary(records)
        if not self.dry_run:
            document = {"schema_version": SCHEMA_VERSION, "run_id": self.run_id, **summary}
            (self.dir / "summary.json").write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n")
        return summary
