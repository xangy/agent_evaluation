"""Weighted scores for a baseline–candidate comparison (ADR-0012).

Scores are derived results: computed by `evaluate` from the kept observations with the
weights in scoring.toml, never stored by `grade`. The rules, per task and per run:

- functional_correctness: 1 if every target test (FAIL_TO_PASS) passed, else 0 (pass@1).
- regression_prevention: the share of existing tests (PASS_TO_PASS) that still pass.
  Kept apart from the target tests, so a regression is not counted twice.
- code_quality, repository_conventions: 1 / (1 + new findings), where new findings are
  those the patch adds to the files it touches (quality.py, ADR-0011). 0 when the run
  measured quality but the patch did not get that far (no submission, not graded, or it
  does not apply), as with correctness. Not measured (None) for runs graded without
  quality, or when the analysis itself failed.
- cost_efficiency, execution_efficiency: relative to the other run on the same task,
  only on tasks where both runs submitted a patch: the cheaper (faster) run scores 1 and
  the other scores cheaper / its own. A run without a submission is already scored 0 on
  correctness and regressions; comparing its cost with nothing would reward an expensive
  attempt just because the other run gave up. The framework sets no budget; spending
  limits belong to the provider.

Submitting is the agent's choice: a task without a submission scores 0 on correctness
and regressions. Tasks with an infrastructure failure on either side are not scored.
Each component is the mean over the tasks where it is measured on both sides; a run's
score is the weighted sum, out of the measured weight. When a component is not measured
on any shared task (e.g. a baseline graded before quality was measured), the most a run
can score drops by that weight, and the report says so.
"""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent_evaluation.compare import Comparison, Task

SCHEMA_VERSION = 1
DEFAULT_SCORING = Path("scoring.toml")
COMPONENTS = (
    "functional_correctness",
    "regression_prevention",
    "code_quality",
    "repository_conventions",
    "cost_efficiency",
    "execution_efficiency",
)
LABELS = {
    "functional_correctness": "Functional correctness",
    "regression_prevention": "Regression prevention",
    "code_quality": "Code quality",
    "repository_conventions": "Repository conventions",
    "cost_efficiency": "Cost efficiency",
    "execution_efficiency": "Execution efficiency",
}
QUALITY_COMPONENTS = ("code_quality", "repository_conventions")


class ScoringError(ValueError):
    """scoring.toml is missing or invalid."""


@dataclass(frozen=True)
class Scoring:
    path: Path
    sha256: str
    weights: dict[str, float]


def load_scoring(path: Path = DEFAULT_SCORING) -> Scoring:
    try:
        data = path.read_bytes()
        document = tomllib.loads(data.decode())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ScoringError(f"{path}: {exc}") from exc
    if document.get("schema_version") != SCHEMA_VERSION:
        raise ScoringError(f"{path}: schema_version must be {SCHEMA_VERSION}")
    weights = document.get("weights")
    if not isinstance(weights, dict) or set(weights) != set(COMPONENTS):
        raise ScoringError(f"{path}: [weights] must set exactly {', '.join(COMPONENTS)}")
    if not all(isinstance(w, (int, float)) and not isinstance(w, bool) and w >= 0 for w in weights.values()):
        raise ScoringError(f"{path}: every weight must be a number of at least 0")
    if abs(sum(weights.values()) - 1) > 1e-9:
        raise ScoringError(f"{path}: the weights add up to {sum(weights.values()):g}, not 1")
    return Scoring(path, hashlib.sha256(data).hexdigest(), {k: float(weights[k]) for k in COMPONENTS})


def _relative(own: float | None, other: float | None) -> float | None:
    """Lower is better: the lower side scores 1, the other lower / own. None if unknown."""
    if own is None or other is None:
        return None
    best = min(own, other)
    return 1.0 if own <= 0 or own == best else best / own


def quality_component(task: "Task", component: str) -> float | None:
    if not task.quality_enabled:
        return None
    new = task.new_findings(component)
    if new is not None:
        return 1 / (1 + new)
    graded = task.classification in ("compliant", "partially_compliant")
    if not task.submitted or not graded or task.tests == "patch_failed":
        return 0.0  # the patch never reached the analysis, as with correctness
    return None  # the analysis failed or was not run: not measured


def task_components(task: "Task", other: "Task") -> dict[str, float | None]:
    """Each component of one side's score on one task, from 0 to 1; None if not measured."""
    both = task.submitted and other.submitted  # efficiency compares two patches, or nothing
    efficiency = {
        "cost_efficiency": _relative(task.cost, other.cost) if both else None,
        "execution_efficiency": _relative(task.agent_time, other.agent_time) if both else None,
    }
    quality = {c: quality_component(task, c) for c in QUALITY_COMPONENTS}
    if not task.submitted:
        return {"functional_correctness": 0.0, "regression_prevention": 0.0, **quality, **efficiency}
    ftp, ptp = task.fail_to_pass or {}, task.pass_to_pass or {}
    tested = task.tests == "completed"
    return {
        "functional_correctness": float(tested and ftp.get("total", 0) > 0 and ftp.get("passed") == ftp.get("total")),
        "regression_prevention": (ptp.get("passed", 0) / ptp["total"] if ptp.get("total") else 1.0) if tested else 0.0,
        **quality,
        **efficiency,
    }


def score(comparison: "Comparison", scoring: Scoring) -> dict[str, Any]:
    """Per-component means and the weighted total for both sides, over the counted tasks."""
    base_tasks, cand_tasks = comparison.baseline.tasks(), comparison.candidate.tasks()
    per_task: dict[str, dict[str, dict[str, float | None]]] = {}
    for i in comparison.counted:
        per_task[i] = {
            "baseline": task_components(base_tasks[i], cand_tasks[i]),
            "candidate": task_components(cand_tasks[i], base_tasks[i]),
        }
    # A component applies to a task when both sides have a value; it is measured if it
    # applies to at least one task, and its mean covers those tasks.
    applies = {
        c: [i for i in per_task if all(per_task[i][side][c] is not None for side in per_task[i])] for c in COMPONENTS
    }
    measured = [c for c in COMPONENTS if applies[c]]
    result: dict[str, Any] = {
        "scoring": {"path": str(scoring.path), "sha256": scoring.sha256, "weights": scoring.weights},
        "measured": measured,
        "measured_weight": round(sum(scoring.weights[c] for c in measured) * 100, 6),
        "applies_to": {c: len(applies[c]) for c in measured},
        "tasks": per_task,
    }
    for side in ("baseline", "candidate"):
        components = {
            c: (sum(per_task[i][side][c] or 0.0 for i in applies[c]) / len(applies[c]) if c in measured and applies[c] else None)
            for c in COMPONENTS
        }
        total = sum(scoring.weights[c] * (components[c] or 0.0) for c in measured) * 100 if per_task else None
        result[side] = {"components": components, "total": total}
    return result
