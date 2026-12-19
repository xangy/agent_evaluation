"""Run records as JSONL, for comparing agents later (ADR-0012, ADR-0013).

    var/runs/<run-id>/
      run.json                  what was run: agent, version, model, dataset, images, tools
      attempts.jsonl            one line per task, appended as each task finishes
      <instance_id>/
        submission.patch        the agent's untrusted patch, exactly as collected
        evaluation.patch        the sanitized patch, if anything could be kept
        inference.jsonl         the gateway's record of every model call in the attempt
        agent.stdout            the agent's event stream (agent.output names its format)
        agent.stderr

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


def inference_summary(path: Path) -> dict[str, Any]:
    """Totals over the gateway's per-call records, with failed calls grouped by error."""
    summary: dict[str, Any] = {
        "path": str(path),
        "calls": 0,
        "failures": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "response_cost": 0.0,
        "errors": [],
    }
    if not path.exists():
        return summary
    errors: Counter[str] = Counter()
    for line in path.read_text(errors="replace").splitlines():
        try:
            call = json.loads(line)
        except json.JSONDecodeError:
            continue
        summary["calls"] += 1
        if call.get("status") != "success":
            summary["failures"] += 1
            errors[str(call.get("error") or "unknown error")[:MAX_ERROR_CHARS]] += 1
        for key in ("prompt_tokens", "completion_tokens", "response_cost"):
            summary[key] += call.get(key) or 0
    summary["errors"] = [{"error": error, "count": count} for error, count in errors.most_common()]
    return summary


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
