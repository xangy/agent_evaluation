"""`baseline` and `evaluate`: compare a candidate harness run against the user's baseline.

    uv run baseline              choose the run of the harness you use today
    uv run evaluate              choose a candidate run and compare it on the shared tasks

The baseline is the user's reference point: the harness (agent, version, model,
configuration) they rely on day to day. `evaluate` compares a candidate run with it,
task by task, on the tasks both runs graded. Everything is computed from the files
`grade` keeps in var/runs/; no model is used.

The report states facts side by side: tasks resolved, compliance with the submission
rules, tokens (new and cached input, output), cost, time, tool calls and the reasons
attempts ended without a submission. It does not weight them into a score (ADR-0012):
a more expensive model may resolve more, and whether that is worth it is the user's
call. Tasks where either run hit an infrastructure failure (a provider or framework
error) are shown but not counted.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence, TextIO

from agent_evaluation.records import inference_summary
from agent_evaluation.quality import describe_finding
from agent_evaluation.scoring import QUALITY_COMPONENTS, quality_component, COMPONENTS, LABELS, DEFAULT_SCORING, Scoring, ScoringError, load_scoring, score

DEFAULT_VAR = Path("var")
BASELINE_FILE = "baseline.json"
INFRASTRUCTURE_NOTES = {"model_call_failed", "no_model_calls"}

Ask = Callable[[str], str]


class CompareError(Exception):
    """A user-facing problem: no runs, no baseline, an unknown choice."""


# Runs


@dataclass
class Run:
    run_id: str
    path: Path
    metadata: dict[str, Any]
    records: dict[str, dict[str, Any]]  # instance_id -> attempt record, in grading order

    @property
    def agent(self) -> dict[str, Any]:
        return self.metadata.get("agent") or {}

    @property
    def model(self) -> str:
        return str(self.metadata.get("model") or "unknown-model")

    @property
    def label(self) -> str:
        return f"{self.agent.get('name', 'agent')}-{self.agent.get('version', '?')}-{self.model}"

    @property
    def started(self) -> datetime | None:
        value = self.metadata.get("started_at")
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            return None

    @property
    def tested_on(self) -> str:
        started = self.started
        return f"tested on {started:%d/%m/%Y %H:%M} hours UTC" if started else "test time unknown"

    @property
    def quality_enabled(self) -> bool:
        """Whether `grade` measured code quality and conventions in this run (run.json)."""
        return bool((self.metadata.get("quality") or {}).get("enabled"))

    def tasks(self) -> dict[str, "Task"]:
        return {
            instance: Task.of(record, self.path / instance, quality_enabled=self.quality_enabled)
            for instance, record in self.records.items()
        }

    def option(self) -> str:
        tasks = self.tasks().values()
        resolved = sum(1 for t in tasks if t.resolved is True)
        infrastructure = sum(1 for t in tasks if t.infrastructure)
        extra = f", {infrastructure} infrastructure failure{'s' * (infrastructure != 1)}" if infrastructure else ""
        count = len(self.records)
        return f"{self.label} ({self.tested_on}; {count} task{'s' * (count != 1)}, {resolved} resolved{extra})"


def load_run(path: Path) -> Run | None:
    """A graded run, or None if the directory holds no attempts (a dry or interrupted run)."""
    try:
        metadata = json.loads((path / "run.json").read_text())
        lines = (path / "attempts.jsonl").read_text(errors="replace").splitlines()
    except (OSError, json.JSONDecodeError):
        return None
    records: dict[str, dict[str, Any]] = {}
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and isinstance(record.get("instance_id"), str):
            records[record["instance_id"]] = record  # a later attempt at the same task wins
    if not records or not isinstance(metadata, dict):
        return None
    return Run(path.name, path, metadata, records)


def list_runs(var: Path) -> list[Run]:
    root = var / "runs"
    runs = [run for path in sorted(root.iterdir()) if path.is_dir() and (run := load_run(path))] if root.is_dir() else []
    return sorted(runs, key=lambda run: (run.started or datetime.min.replace(tzinfo=timezone.utc), run.run_id))


# One task's observations


@dataclass
class Task:
    instance_id: str
    submitted: bool
    submission: str | None
    classification: str | None
    dropped: list[str]
    tests: str | None
    resolved: bool | None
    fail_to_pass: dict[str, int] | None
    pass_to_pass: dict[str, int] | None
    notes: list[str]
    infrastructure: bool
    calls: int
    input_new: int | None
    input_cached: int | None
    output: int
    reasoning: int | None
    peak_context: int | None
    cost: float
    agent_time: float | None
    model_time: float | None
    tool_calls: int
    tools: dict[str, int] | None
    quality: dict[str, Any] | None = None  # the record's `quality`, as `grade` measured it
    quality_enabled: bool = False

    @classmethod
    def of(cls, record: dict[str, Any], task_dir: Path, *, quality_enabled: bool = False) -> "Task":
        log = task_dir / "inference.jsonl"
        usage = inference_summary(log) if log.is_file() else (record.get("inference") or {})
        notes = [n.get("code") for n in (record.get("notes") or {}).get("items") or [] if isinstance(n, dict)]
        tests = record.get("tests") or {}
        evaluation = record.get("evaluation") or {}
        prompt = int(usage.get("prompt_tokens") or 0)
        cached = usage.get("cached_tokens")
        agent_run = record.get("agent_run") or {}
        infrastructure = bool(record.get("error")) or record.get("gateway_check") not in (None, "passed") or bool(
            INFRASTRUCTURE_NOTES & set(notes)
        )
        return cls(
            instance_id=record["instance_id"],
            submitted=(record.get("submission") or {}).get("status") == "file",
            submission=(record.get("submission") or {}).get("status"),
            classification=evaluation.get("classification"),
            dropped=[f.get("path") for f in evaluation.get("files") or [] if isinstance(f, dict) and not f.get("kept")],
            tests=tests.get("status"),
            resolved=tests.get("resolved"),
            fail_to_pass=tests.get("fail_to_pass"),
            pass_to_pass=tests.get("pass_to_pass"),
            notes=[n for n in notes if n],
            infrastructure=infrastructure,
            calls=int(usage.get("calls") or 0),
            input_new=prompt - int(cached) if isinstance(cached, (int, float)) else None,
            input_cached=int(cached) if isinstance(cached, (int, float)) else None,
            output=int(usage.get("completion_tokens") or 0),
            reasoning=usage.get("reasoning_tokens"),
            peak_context=usage.get("max_prompt_tokens"),
            cost=float(usage.get("response_cost") or 0.0),
            agent_time=agent_run.get("duration_s"),
            model_time=usage.get("model_time_s"),
            tool_calls=int(usage.get("tool_calls") or 0),
            tools=usage.get("tools"),
            quality=record.get("quality") if isinstance(record.get("quality"), dict) else None,
            quality_enabled=quality_enabled,
        )

    def new_findings(self, component: str) -> int | None:
        """New code_quality or repository_conventions findings; None if not measured."""
        if not self.quality or self.quality.get("status") != "completed":
            return None
        value = (self.quality.get("new") or {}).get(component)
        return value if isinstance(value, int) and value >= 0 else None

    @property
    def tool_time(self) -> float | None:
        if self.agent_time is None or self.model_time is None:
            return None
        return max(self.agent_time - self.model_time, 0.0)

    def outcome(self) -> str:
        if self.infrastructure:
            return "infrastructure failure"
        if not self.submitted:
            return "no submission" if self.submission in (None, "missing") else f"unusable submission ({self.submission})"
        if self.resolved:
            return "resolved"
        if self.tests == "completed":
            return f"unresolved (target {_ratio(self.fail_to_pass)}, existing {_ratio(self.pass_to_pass)})"
        return f"not resolved ({self.tests or 'not tested'})"


def _ratio(counts: dict[str, int] | None) -> str:
    return f"{counts.get('passed')}/{counts.get('total')}" if counts else "-"


# Comparison


@dataclass
class Side:
    run: Run
    tasks: list[Task]  # the compared tasks, in baseline order

    def totals(self) -> dict[str, Any]:
        tasks = self.tasks
        resolved = sum(1 for t in tasks if t.resolved is True)
        cost = sum(t.cost for t in tasks)
        tools: Counter[str] | None = None
        if tasks and all(t.tools is not None for t in tasks):
            tools = Counter()
            for t in tasks:
                tools.update(t.tools or {})
        return {
            "tasks": len(tasks),
            "resolved": resolved,
            "submitted": sum(1 for t in tasks if t.submitted),
            "compliant": sum(1 for t in tasks if t.classification == "compliant"),
            "partially_compliant": sum(1 for t in tasks if t.classification == "partially_compliant"),
            "noncompliant": sum(1 for t in tasks if t.classification in ("noncompliant", "malformed")),
            "dropped_files": sorted({path for t in tasks for path in t.dropped if path}),
            "calls": sum(t.calls for t in tasks),
            "input_new": _sum([t.input_new for t in tasks]),
            "input_cached": _sum([t.input_cached for t in tasks]),
            "output": sum(t.output for t in tasks),
            "reasoning": _sum([t.reasoning for t in tasks]),
            "peak_context": max((t.peak_context or 0 for t in tasks), default=0) or None,
            "cost": round(cost, 6),
            "cost_per_task": round(cost / len(tasks), 6) if tasks else None,
            "cost_per_resolved": round(cost / resolved, 6) if resolved else None,
            "agent_time": _sum([t.agent_time for t in tasks]),
            "median_agent_time": statistics.median([t.agent_time for t in tasks if t.agent_time is not None] or [0]) if tasks else None,
            "model_time": _sum([t.model_time for t in tasks]),
            "tool_time": _sum([t.tool_time for t in tasks]),
            "tool_calls": sum(t.tool_calls for t in tasks),
            "tools": dict(tools.most_common()) if tools is not None else None,
            "notes": dict(Counter(code for t in tasks for code in t.notes).most_common()),
            "price": self.run.metadata.get("litellm_model"),
        }


def _sum(values: Sequence[float | int | None]) -> float | int | None:
    """Sum, or None when any value is missing: an unknown is not a zero."""
    if not values or any(v is None for v in values):
        return None
    return sum(values)  # type: ignore[arg-type]


@dataclass
class Comparison:
    baseline: Run
    candidate: Run
    shared: list[str]
    only_baseline: list[str]
    only_candidate: list[str]
    excluded: list[str] = field(default_factory=list)  # infrastructure failure on either side
    warnings: list[str] = field(default_factory=list)

    @property
    def counted(self) -> list[str]:
        return [i for i in self.shared if i not in self.excluded]

    def candidate_failures(self) -> list[str]:
        """Shared tasks the candidate lost to an infrastructure failure: worth grading again."""
        tasks = self.candidate.tasks()
        return [i for i in self.excluded if tasks[i].infrastructure]

    def sides(self) -> tuple[Side, Side]:
        base, cand = self.baseline.tasks(), self.candidate.tasks()
        counted = [i for i in self.shared if i not in self.excluded]
        return Side(self.baseline, [base[i] for i in counted]), Side(self.candidate, [cand[i] for i in counted])

    def changes(self) -> dict[str, list[str]]:
        base, cand = self.baseline.tasks(), self.candidate.tasks()
        changes: dict[str, list[str]] = {"gained": [], "lost": [], "both": [], "neither": []}
        for i in self.shared:
            if i in self.excluded:
                continue
            b, c = base[i].resolved is True, cand[i].resolved is True
            changes["both" if b and c else "gained" if c else "lost" if b else "neither"].append(i)
        return changes


def compare(baseline: Run, candidate: Run) -> Comparison:
    base_ids, cand_ids = list(baseline.records), set(candidate.records)
    shared = [i for i in base_ids if i in cand_ids]
    result = Comparison(
        baseline,
        candidate,
        shared,
        only_baseline=[i for i in base_ids if i not in cand_ids],
        only_candidate=[i for i in candidate.records if i not in set(base_ids)],
    )
    base_tasks, cand_tasks = baseline.tasks(), candidate.tasks()
    result.excluded = [i for i in shared if base_tasks[i].infrastructure or cand_tasks[i].infrastructure]
    b, c = baseline.metadata, candidate.metadata
    if (b.get("dataset") or {}).get("sha256") != (c.get("dataset") or {}).get("sha256"):
        result.warnings.append(
            "The two runs used different dataset files. Tasks are matched by instance id; a task "
            "whose row changed between the files is not the same task."
        )
    if b.get("task_template_sha256") != c.get("task_template_sha256"):
        result.warnings.append("The task instructions given to the agent differ between the runs.")
    if b.get("agent_timeout") != c.get("agent_timeout"):
        result.warnings.append(
            f"Agent deadlines differ: baseline {b.get('agent_timeout')}s, candidate {c.get('agent_timeout')}s."
        )
    if (b.get("tests") or {}).get("timeout") != (c.get("tests") or {}).get("timeout"):
        result.warnings.append("Hidden-test deadlines differ between the runs.")
    return result


def grade_command(candidate: Run, baseline: Run, instances: Sequence[str]) -> str:
    """The `grade` command that runs the candidate harness on the given baseline tasks."""
    agent = candidate.agent
    parts = [f"uv run grade {agent.get('definition', '<agent definition>')}"]
    if agent.get("version"):
        parts.append(f"--version {agent['version']}")
    parts.append(f"--model {candidate.model}")
    dataset = (baseline.metadata.get("dataset") or {}).get("path")
    if dataset:
        parts.append(f"--dataset {dataset}")
    parts += [f"--instance {i}" for i in instances]
    return " \\\n  ".join(parts)


# Report


def _n(value: float | int | None, digits: int = 0) -> str:
    if value is None:
        return "not recorded"
    if isinstance(value, float) and digits:
        return f"{value:,.{digits}f}"
    return f"{int(round(value)):,}"


def _money(value: float | None) -> str:
    return "-" if value is None else f"${value:.4f}"


def _secs(value: float | None) -> str:
    if value is None:
        return "not recorded"
    minutes, seconds = divmod(int(round(value)), 60)
    return f"{minutes}m {seconds:02d}s" if minutes else f"{seconds}s"


def _change(base: float | int | None, cand: float | int | None) -> str:
    if base is None or cand is None:
        return ""
    if base == cand:
        return "same"
    if base == 0:
        return "new"
    return f"×{cand / base:.2f}"


def _diff(base: int, cand: int) -> str:
    return "same" if base == cand else f"{cand - base:+d}"


# The report is built once as blocks, then rendered as Markdown (saved, piped) or with
# rich (a terminal). Cells may carry a style: "good", "bad" or "muted".


@dataclass
class Cell:
    text: str
    style: str | None = None


@dataclass
class Block:
    kind: str  # "title", "heading", "text", "bullets", "table", "code"
    text: str = ""
    items: list[str] = field(default_factory=list)
    headers: list[str] = field(default_factory=list)
    rows: list[list[Cell]] = field(default_factory=list)
    numeric_from: int | None = None  # columns from this index on are right-aligned in a terminal
    group: int = 0  # rows per group: a terminal separates groups and shows the first column once


def _cell(value: str | Cell) -> Cell:
    if isinstance(value, Cell):
        return value
    return Cell(value, "muted" if value in ("not recorded", "-", "") else None)


def _table(headers: list[str], rows: list[list[str | Cell]], numeric_from: int | None = 1, group: int = 0) -> Block:
    return Block("table", headers=headers, rows=[[_cell(v) for v in row] for row in rows],
                 numeric_from=numeric_from, group=group)


def build_report(comparison: Comparison, scoring: Scoring | None = None) -> list[Block]:
    b_run, c_run = comparison.baseline, comparison.candidate
    blocks = [
        Block("title", f"{c_run.label} against baseline {b_run.label}"),
        Block("bullets", items=[
            f"**Baseline:** {b_run.option()}, run `{b_run.run_id}`",
            f"**Candidate:** {c_run.option()}, run `{c_run.run_id}`",
            f"**Models:** baseline `{b_run.metadata.get('litellm_model', b_run.model)}`, "
            f"candidate `{c_run.metadata.get('litellm_model', c_run.model)}`",
        ]),
    ]
    blocks += scope_blocks(comparison)
    if not comparison.counted:
        return blocks
    base, cand = comparison.sides()
    bt, ct = base.totals(), cand.totals()
    changes = comparison.changes()
    b_tasks, c_tasks = b_run.tasks(), c_run.tasks()

    blocks.append(Block("heading", "Tasks resolved"))
    blocks.append(Block("text", f"Baseline resolved **{bt['resolved']} of {bt['tasks']}**, "
                                f"candidate **{ct['resolved']} of {ct['tasks']}**."))
    summary = []
    if changes["gained"]:
        summary.append(f"Newly resolved by the candidate: {', '.join(changes['gained'])}")
    if changes["lost"]:
        summary.append(f"**Resolved by the baseline but not the candidate:** {', '.join(changes['lost'])}")
    if not changes["gained"] and not changes["lost"]:
        summary.append("No task changed between resolved and unresolved.")
    blocks.append(Block("bullets", items=summary))
    rows: list[list[str | Cell]] = []
    for i in comparison.shared:
        b, c = b_tasks[i], c_tasks[i]
        if i in comparison.excluded:
            change = Cell("not counted", "muted")
        elif i in changes["gained"]:
            change = Cell("gained", "good")
        elif i in changes["lost"]:
            change = Cell("lost", "bad")
        else:
            change = Cell("same" if b.outcome() == c.outcome() else "differs")
        rows.append([i, _outcome_cell(b), _outcome_cell(c), change])
    blocks.append(_table(["Task", "Baseline", "Candidate", "Change"], rows, numeric_from=None))

    blocks.append(Block("heading", "Compliance with the submission rules"))
    blocks.append(Block("text", "The agents were asked to submit only changes to `django/**/*.py`."))
    rows = [
        [name, f"{bt[key]} of {bt['tasks']}", f"{ct[key]} of {ct['tasks']}"]
        for key, name in (("submitted", "Submitted a patch"), ("compliant", "Compliant (every change kept)"),
                          ("partially_compliant", "Partially compliant (some changes dropped)"),
                          ("noncompliant", "Noncompliant or malformed (nothing kept)"))
    ]
    rows.append(["Files dropped", ", ".join(bt["dropped_files"]) or "none", ", ".join(ct["dropped_files"]) or "none"])
    blocks.append(_table(["", "Baseline", "Candidate"], rows))

    blocks.append(Block("heading", "Tokens"))
    blocks.append(_table(["", "Baseline", "Candidate", "Change"], [
        [name, _n(bt[key]), _n(ct[key]), _change(bt[key], ct[key])]
        for key, name in (("input_new", "Input, new"), ("input_cached", "Input, cached"), ("output", "Output"),
                          ("reasoning", "of which reasoning"), ("peak_context", "Largest context sent"),
                          ("calls", "Model calls"))
    ]))
    if bt["input_cached"] is None or ct["input_cached"] is None:
        blocks.append(Block("text", 'Cached tokens are "not recorded" for runs graded before the gateway logged them.'))

    blocks.append(Block("heading", "Cost"))
    blocks.append(Block("text", "Shown, not weighted: a higher-priced model may resolve more tasks. "
                                "Whether that is worth its price is your call."))
    blocks.append(_table(["", "Baseline", "Candidate", "Change"], [
        [name, _money(bt[key]), _money(ct[key]), _change(bt[key], ct[key])]
        for key, name in (("cost", "Total"), ("cost_per_task", "Per task"), ("cost_per_resolved", "Per resolved task"))
    ]))
    ratios = [c.cost / b.cost for b, c in zip(base.tasks, cand.tasks) if b.cost > 0 and c.cost > 0]
    if ratios:
        blocks.append(Block("text", f"Task by task, the candidate's median cost is ×{statistics.median(ratios):.2f} the baseline's."))

    blocks.append(Block("heading", "Time"))
    blocks.append(_table(["", "Baseline", "Candidate", "Change"], [
        [name, _secs(bt[key]), _secs(ct[key]), _change(bt[key], ct[key])]
        for key, name in (("agent_time", "Agent time, total"), ("median_agent_time", "Agent time, median per task"),
                          ("model_time", "Waiting for the model"), ("tool_time", "Outside model calls (tools, tests)"))
    ]))

    blocks.append(Block("heading", "Tool use"))
    blocks.append(Block("text", f"Tool calls: baseline **{bt['tool_calls']}**, candidate **{ct['tool_calls']}** "
                                f"({_diff(bt['tool_calls'], ct['tool_calls'])}). "
                                "Tool names are the agents' own, so they differ between agents."))
    tool_lines = []
    for side_name, totals in (("Baseline", bt), ("Candidate", ct)):
        if totals["tools"] is None:
            tool_lines.append(f"{side_name}: tool names not recorded (graded before the gateway logged them).")
        else:
            tool_lines.append(f"{side_name}: " + (", ".join(f"`{n}` {c}" for n, c in totals["tools"].items()) or "no tool calls"))
    blocks.append(Block("bullets", items=tool_lines))

    if bt["notes"] or ct["notes"]:
        blocks.append(Block("heading", "Why attempts ended without a submission"))
        blocks.append(Block("bullets", items=[
            f"Baseline: {', '.join(f'{k} ×{v}' for k, v in bt['notes'].items()) or 'none'}",
            f"Candidate: {', '.join(f'{k} ×{v}' for k, v in ct['notes'].items()) or 'none'}",
        ]))
        blocks.append(Block("text", "Each attempt's `agent.stdout`, `agent.stderr` and `inference.jsonl` hold the details."))

    blocks += quality_blocks(comparison)

    blocks.append(Block("heading", "Per task"))
    rows = []
    for i in comparison.shared:
        for name, t in (("baseline", b_tasks[i]), ("candidate", c_tasks[i])):
            rows.append([i, name, _money(t.cost), f"{_n(t.input_new)} / {_n(t.input_cached)}", _n(t.output),
                         _secs(t.agent_time), str(t.tool_calls)])
    blocks.append(_table(["Task", "Run", "Cost", "Input new / cached", "Output", "Agent time", "Tool calls"], rows,
                         numeric_from=2, group=2))
    if scoring is not None:
        blocks += score_blocks(comparison, scoring, changes)
    blocks.append(closing_block(comparison, scoring))
    return blocks


def closing_block(comparison: Comparison, scoring: Scoring | None) -> Block:
    """The report's last line, where a terminal leaves the reader: the tasks and the score."""
    counted, skipped = len(comparison.counted), len(comparison.excluded)
    tasks = f"the {counted} task{'s' * (counted != 1)} both runs graded"
    if skipped:
        tasks += f" ({skipped} more not counted after an infrastructure failure)"
    if scoring is None:
        return Block("text", f"Compared on {tasks}.")
    result = score(comparison, scoring)
    return Block("text", f"**Final score** on {tasks}: baseline **{_points(result['baseline']['total'])}**, "
                         f"candidate **{_points(result['candidate']['total'])}**, "
                         f"out of {result['measured_weight']:g}.")


MAX_LISTED_FINDINGS = 8


def quality_blocks(comparison: Comparison) -> list[Block]:
    """New findings in the touched files, as `grade` measured them in the evaluation microVM."""
    b_run, c_run = comparison.baseline, comparison.candidate
    blocks = [Block("heading", "Code quality and conventions")]
    if not (b_run.quality_enabled or c_run.quality_enabled):
        return blocks + [Block("text", "Not measured: both runs were graded without the quality analysis.")]
    b_tasks, c_tasks = b_run.tasks(), c_run.tasks()
    blocks.append(Block("text", "Findings the patch adds to the Python files it touches, compared with the same "
                                "files before the patch. Conventions: the repository's black, isort and flake8 "
                                "with its own configuration; code quality: ruff bug and complexity rules, radon "
                                "complexity above 10, and pylint duplicate code. "
                                "A suppression comment the patch adds counts against the check it silences."))
    rows: list[list[str | Cell]] = []
    sides = (("baseline", b_run, b_tasks), ("candidate", c_run, c_tasks))
    totals: dict[str, dict[str, Any]] = {}
    for name, run, tasks in sides:
        measured = [tasks[i] for i in comparison.counted if tasks[i].new_findings("code_quality") is not None]
        totals[name] = {
            "measured": len(measured) if run.quality_enabled else None,
            "repository_conventions": sum(t.new_findings("repository_conventions") or 0 for t in measured),
            "code_quality": sum(t.new_findings("code_quality") or 0 for t in measured),
            # measured in this run, yet no value: the analysis failed or did not run
            "unscored": [f"{t.instance_id} ({str((t.quality or {}).get('reason') or 'no quality record')[:200]})"
                         for t in (tasks[i] for i in comparison.counted)
                         if run.quality_enabled and quality_component(t, "code_quality") is None],
        }
    b, c = totals["baseline"], totals["candidate"]

    def value(totals: dict[str, Any], key: str) -> str:
        return "not measured" if totals["measured"] is None else str(totals[key])

    for key, label in (("measured", "Patches analysed"), ("repository_conventions", "New convention findings"),
                       ("code_quality", "New code-quality findings")):
        rows.append([label, value(b, key), value(c, key),
                     _change(b[key], c[key]) if b["measured"] is not None and c["measured"] is not None else ""])
    blocks.append(_table(["", "Baseline", "Candidate", "Change"], rows))
    lines = []
    for name, run, tasks in sides:
        if not run.quality_enabled:
            lines.append(f"{name.capitalize()}: graded without the quality analysis (before it existed, or with "
                         "`--no-quality`).")
            continue
        found = [(i, f) for i in comparison.counted for f in (tasks[i].quality or {}).get("findings") or []
                 if isinstance(f, dict)]
        if not found:
            lines.append(f"{name.capitalize()}: no new findings.")
            continue
        listed = "; ".join(describe_finding(f) for _, f in found[:MAX_LISTED_FINDINGS])
        more = f" (and {len(found) - MAX_LISTED_FINDINGS} more in attempts.jsonl)" if len(found) > MAX_LISTED_FINDINGS else ""
        lines.append(f"{name.capitalize()}: {listed}{more}")
    for name in ("baseline", "candidate"):
        if totals[name]["unscored"]:
            lines.append(f"{name.capitalize()}: not analysed, so not scored on quality for either run: "
                         + "; ".join(totals[name]["unscored"]))
    blocks.append(Block("bullets", items=lines))
    return blocks


def _points(value: float | None) -> str:
    return "not measured" if value is None else f"{value:.1f}"


def _delta(base: float | None, cand: float | None) -> Cell:
    if base is None or cand is None:
        return Cell("")
    diff = cand - base
    if abs(diff) < 0.05:
        return Cell("same")
    return Cell(f"{diff:+.1f}", "good" if diff > 0 else "bad")


def score_blocks(comparison: Comparison, scoring: Scoring, changes: dict[str, list[str]]) -> list[Block]:
    result = score(comparison, scoring)
    weights = scoring.weights
    base, cand = result["baseline"], result["candidate"]
    rows: list[list[str | Cell]] = []
    for c in COMPONENTS:
        weight = weights[c] * 100
        b_mean, c_mean = base["components"][c], cand["components"][c]
        b_pts = None if b_mean is None else b_mean * weight
        c_pts = None if c_mean is None else c_mean * weight
        rows.append([LABELS[c], f"{weight:g}", _points(b_pts), _points(c_pts), _delta(b_pts, c_pts)])
    possible = result["measured_weight"]
    rows.append([Cell("Total", "strong"), Cell(f"{possible:g}", "strong"),
                 Cell(_points(base["total"]), "strong"), Cell(_points(cand["total"]), "strong"),
                 _delta(base["total"], cand["total"])])
    blocks = [
        Block("heading", "Score"),
        Block("text", f"Points out of each weight, from `{scoring.path}` (sha256 {scoring.sha256[:12]}). "
                      "Change them there; no runs are needed to recompute."),
        _table(["Component", "Weight", "Baseline", "Candidate", "Change"], rows),
    ]
    notes = []
    missing = [LABELS[c].lower() for c in COMPONENTS if c not in result["measured"]]
    if missing:
        notes.append(f"Not measured on both runs: {', '.join(missing)}. The most a run can score is {possible:g}.")
    quality = [c for c in QUALITY_COMPONENTS if c in result["measured"]]
    if quality:
        notes.append(f"Code quality and conventions score 1 / (1 + new findings) per task, on the "
                     f"{result['applies_to'][quality[0]]} tasks measured on both runs; a patch that never reached "
                     "the analysis scores 0.")
    tasks = len(comparison.counted)
    if tasks:
        notes.append(f"Scored on {tasks} task{'s' * (tasks != 1)}: one task's functional correctness is worth "
                     f"{weights['functional_correctness'] * 100 / tasks:.1f} points.")
    applies = result.get("applies_to", {})
    both = applies.get("cost_efficiency")
    notes.append("A task without a submission scores 0 on correctness and regressions. Cost and time are relative "
                 "to the other run on the same task, on the "
                 + (f"{both} task{'s' * (both != 1)} where both runs submitted a patch." if both else
                    "tasks where both runs submitted a patch: there were none, so they score 0."))
    if changes["lost"]:
        notes.append(f"**The candidate lost tasks the baseline resolved:** {', '.join(changes['lost'])}.")
    blocks.append(Block("bullets", items=notes))
    return blocks


def _outcome_cell(task: Task) -> Cell:
    outcome = task.outcome()
    style = "good" if outcome == "resolved" else "muted" if outcome == "infrastructure failure" else None
    return Cell(outcome, style)


def scope_blocks(comparison: Comparison) -> list[Block]:
    b_run, c_run = comparison.baseline, comparison.candidate
    if not comparison.shared:
        return [
            Block("text", "**The runs share no task, so there is nothing to compare.** "
                          "Grade the candidate on the baseline's tasks:"),
            Block("code", grade_command(c_run, b_run, list(b_run.records))),
        ]
    blocks: list[Block] = []  # the number of tasks compared closes the report, with the score
    notes = []
    if comparison.only_candidate:
        notes.append(
            f"The datasets differ: the candidate also graded {len(comparison.only_candidate)} task(s) the baseline did not "
            f"({', '.join(comparison.only_candidate)}). Only the shared tasks are compared."
        )
    if comparison.only_baseline:
        notes.append(f"The candidate did not grade {len(comparison.only_baseline)} of the baseline's tasks: "
                     f"{', '.join(comparison.only_baseline)}.")
    if comparison.excluded:
        notes.append("Not counted, because of an infrastructure failure (provider or framework error) in either run: "
                     f"{', '.join(comparison.excluded)}.")
    notes += comparison.warnings
    if notes:
        blocks.append(Block("bullets", items=notes))
    if not comparison.counted:
        blocks.append(Block("text", "**Nothing to compare yet:** every shared task had an infrastructure failure."))
    retry = comparison.candidate_failures()
    to_grade = set(comparison.only_baseline) | set(retry)
    if to_grade:
        why = []
        if comparison.only_baseline:
            why.append("the baseline tasks it has not graded")
        if retry:
            why.append("again on those it lost to an infrastructure failure, once that is fixed "
                       "(for example the provider key or credits)")
        blocks.append(Block("text", f"To grade the candidate on {' and '.join(why)}:"))
        blocks.append(Block("code", grade_command(c_run, b_run, [i for i in b_run.records if i in to_grade])))
    return blocks


def render_markdown(blocks: Sequence[Block]) -> str:
    lines: list[str] = []
    for block in blocks:
        if block.kind == "title":
            lines += [f"# {block.text}", ""]
        elif block.kind == "heading":
            lines += [f"## {block.text}", ""]
        elif block.kind == "text":
            lines += [block.text, ""]
        elif block.kind == "bullets":
            lines += [f"- {item}" for item in block.items] + [""]
        elif block.kind == "code":
            lines += ["```sh", block.text, "```", ""]
        elif block.kind == "table":
            lines.append("| " + " | ".join(block.headers) + " |")
            lines.append("|" + " --- |" * len(block.headers))
            for row in block.rows:
                lines.append("| " + " | ".join(f"**{c.text}**" if c.style in ("bad", "strong") else c.text for c in row) + " |")
            lines.append("")
    return "\n".join(lines)


def render(comparison: Comparison, scoring: Scoring | None = None) -> str:
    """The report as Markdown."""
    return render_markdown(build_report(comparison, scoring))


RICH_STYLES = {"good": "green", "bad": "bold red", "muted": "dim", "strong": "bold"}


def print_rich(blocks: Sequence[Block], out: TextIO) -> None:
    """The report for a terminal, with real tables."""
    from rich import box
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.syntax import Syntax
    from rich.table import Table
    from rich.text import Text

    console = Console(file=out, force_terminal=True)
    previous = ""
    for block in blocks:
        if block.kind == "title":
            console.rule(Text(block.text, style="bold"))
        elif block.kind == "heading":
            if previous == "text":  # tables, lists and code already end with a blank line
                console.print()
            console.print(Text(block.text, style="bold cyan"))
        elif block.kind == "text":
            console.print(Markdown(block.text))
        elif block.kind == "bullets":
            console.print(Markdown("\n".join(f"- {item}" for item in block.items)))
            console.print()
        elif block.kind == "code":
            console.print(Syntax(block.text, "sh", word_wrap=True, background_color="default"))
            console.print()
        elif block.kind == "table":
            table = Table(box=box.SIMPLE_HEAVY, header_style="bold", show_edge=False)
            for index, header in enumerate(block.headers):
                numeric = block.numeric_from is not None and index >= block.numeric_from
                table.add_column(header, justify="right" if numeric else "left", no_wrap=numeric,
                                 style="bold" if index == 0 and block.headers[0] == "" else None)
            for number, row in enumerate(block.rows):
                cells = [Text(c.text, style=RICH_STYLES.get(c.style or "", "")) for c in row]
                if block.group and number % block.group:
                    cells[0] = Text("")  # the group's first row names it
                last_of_group = bool(block.group) and number % block.group == block.group - 1
                table.add_row(*cells, end_section=last_of_group and number != len(block.rows) - 1)
            console.print(table)
            console.print()
        previous = block.kind


def report_data(comparison: Comparison, scoring: Scoring | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "baseline": {"run_id": comparison.baseline.run_id, "label": comparison.baseline.label},
        "candidate": {"run_id": comparison.candidate.run_id, "label": comparison.candidate.label},
        "shared": comparison.shared,
        "only_baseline": comparison.only_baseline,
        "only_candidate": comparison.only_candidate,
        "excluded": comparison.excluded,
        "warnings": comparison.warnings,
    }
    if comparison.counted:
        base, cand = comparison.sides()
        data["changes"] = comparison.changes()
        data["totals"] = {"baseline": base.totals(), "candidate": cand.totals()}
        if scoring is not None:
            data["score"] = score(comparison, scoring)
        b_tasks, c_tasks = comparison.baseline.tasks(), comparison.candidate.tasks()
        data["tasks"] = {
            i: {"baseline": vars(b_tasks[i]), "candidate": vars(c_tasks[i])} for i in comparison.shared
        }
    if not comparison.shared:
        data["grade_command"] = grade_command(comparison.candidate, comparison.baseline, list(comparison.baseline.records))
    return data


# Choosing runs


def choose(runs: Sequence[Run], choice: str | None, ask: Ask | None, out: TextIO, heading: str) -> Run:
    """A run by its number in the list, its run id or a unique prefix; asks when no choice is given."""
    if not runs:
        raise CompareError("no graded runs to choose from in var/runs/; run `uv run grade …` first")
    if choice is None:
        print(heading, file=out)
        for number, run in enumerate(runs, 1):
            print(f"  {number}. {run.option()}", file=out)
        if ask is None:
            raise CompareError("no run given; pass its number or run id")
        choice = ask("Choose a number: ").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(runs):
        return runs[int(choice) - 1]
    matches = [run for run in runs if run.run_id == choice] or [run for run in runs if run.run_id.startswith(choice)]
    if len(matches) == 1:
        return matches[0]
    raise CompareError(f"{choice!r} is not one of the listed runs")


def read_baseline(var: Path) -> str | None:
    try:
        return json.loads((var / BASELINE_FILE).read_text()).get("run_id")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None


def _is_terminal(out: TextIO) -> bool:
    isatty = getattr(out, "isatty", None)
    return bool(isatty and isatty())


def _interactive_ask() -> Ask | None:
    return input if sys.stdin.isatty() else None


# Commands


def baseline_main(argv: Sequence[str] | None = None, out: TextIO = sys.stdout, ask: Ask | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="baseline", description="Choose the run of the harness you use today; `evaluate` compares against it."
    )
    parser.add_argument("run", nargs="?", help="number from the list, run id or a unique prefix (asks if omitted)")
    parser.add_argument("--show", action="store_true", help="print the current baseline and exit")
    parser.add_argument("--var", type=Path, default=DEFAULT_VAR, help="state directory (default: var)")
    args = parser.parse_args(argv)
    ask = ask if ask is not None else _interactive_ask()
    try:
        runs = list_runs(args.var)
        current = read_baseline(args.var)
        current_run = next((run for run in runs if run.run_id == current), None)
        if args.show:
            if current_run is None:
                print("no baseline chosen; run `uv run baseline`", file=out)
            else:
                print(f"baseline {current_run.option()}, run {current_run.run_id}", file=out)
            return 0
        heading = "Which run is the harness you use today?"
        if current_run is not None:
            heading = f"Current baseline: {current_run.option()}\n{heading}"
        run = choose(runs, args.run, ask, out, heading)
    except CompareError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    document = {"run_id": run.run_id, "label": run.label, "chosen_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    (args.var / BASELINE_FILE).write_text(json.dumps(document, indent=2) + "\n")
    print(f"baseline {run.option()}", file=out)
    print("Compare a run against it with `uv run evaluate`.", file=out)
    return 0


def evaluate_main(argv: Sequence[str] | None = None, out: TextIO = sys.stdout, ask: Ask | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evaluate", description="Compare a candidate run against the baseline run.")
    parser.add_argument("run", nargs="?", help="number from the list, run id or a unique prefix (asks if omitted)")
    parser.add_argument("--var", type=Path, default=DEFAULT_VAR, help="state directory (default: var)")
    parser.add_argument("--no-save", action="store_true", help="print the report without saving it under var/reports/")
    parser.add_argument("--plain", action="store_true", help="print the report as Markdown, even in a terminal")
    parser.add_argument("--scoring", type=Path, default=DEFAULT_SCORING, help="weights for the score (default: scoring.toml)")
    args = parser.parse_args(argv)
    ask = ask if ask is not None else _interactive_ask()
    try:
        scoring = load_scoring(args.scoring)
        runs = list_runs(args.var)
        baseline_id = read_baseline(args.var)
        baseline = next((run for run in runs if run.run_id == baseline_id), None)
        if baseline is None:
            reason = "no baseline chosen" if baseline_id is None else f"the baseline run {baseline_id} is gone"
            raise CompareError(f"{reason}; choose one with `uv run baseline`")
        candidates = [run for run in runs if run.run_id != baseline.run_id]
        heading = (
            f"You will be evaluating against this baseline:\n  {baseline.option()}\n\n"
            "Which run do you want to evaluate?"
        )
        candidate = choose(candidates, args.run, ask, out, heading)
    except (CompareError, ScoringError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    comparison = compare(baseline, candidate)
    blocks = build_report(comparison, scoring)
    text = render_markdown(blocks)
    if not args.plain and _is_terminal(out):
        print_rich(blocks, out)
    else:
        print(text, file=out)
    if comparison.counted and not args.no_save:
        reports = args.var / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        stem = f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{candidate.label}-vs-{baseline.label}"
        (reports / f"{stem}.md").write_text(text)
        (reports / f"{stem}.json").write_text(json.dumps(report_data(comparison, scoring), indent=2, default=str) + "\n")
        print("For the details behind the score, scroll up, or open the saved report and its data:", file=out)
        print(f"  report  {reports / (stem + '.md')}", file=out)
        print(f"  data    {reports / (stem + '.json')}", file=out)
    elif comparison.counted:
        print("For the details behind the score, scroll up.", file=out)
    return 0 if comparison.counted else 1


def baseline_entry() -> None:
    sys.exit(baseline_main())


def evaluate_entry() -> None:
    sys.exit(evaluate_main())
