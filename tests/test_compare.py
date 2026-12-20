from __future__ import annotations

import io
import json

import pytest

from pathlib import Path

from agent_evaluation.compare import baseline_main, compare, evaluate_main, load_run
from agent_evaluation.scoring import ScoringError, load_scoring, score, task_components

ROOT = Path(__file__).resolve().parents[1]
SCORING = str(ROOT / "tests" / "fixtures" / "scoring.toml")


def _call(prompt, completion, cached=None, tools=None, cost=0.01, output=("function_call",)):
    call = {"status": "success", "prompt_tokens": prompt, "completion_tokens": completion, "response_cost": cost,
            "start_time": 0.0, "end_time": 2.0, "finish_reason": "completed", "output": list(output),
            "cached_tokens": cached}
    if tools is not None:
        call["tools"] = tools
    return call


def _attempt(instance, resolved=True, submitted=True, classification="compliant", dropped=(), calls=(), notes=(),
             duration=60.0):
    files = [{"path": "django/x.py", "kept": True, "reason": None}] + [
        {"path": path, "kept": False, "reason": "outside django/"} for path in dropped
    ]
    return {
        "instance_id": instance,
        "gateway_check": "passed",
        "agent_run": {"exit_code": 0, "timed_out": False, "duration_s": duration},
        "submission": {"status": "file" if submitted else "missing"},
        "evaluation": {"classification": classification if submitted else "missing", "files": files if submitted else []},
        "tests": {"status": "completed", "resolved": resolved,
                  "fail_to_pass": {"passed": int(resolved), "total": 1}, "pass_to_pass": {"passed": 5, "total": 5}}
        if submitted else {"status": "not_run", "resolved": None},
        "notes": {"rules_version": 2, "items": [{"code": code} for code in notes]},
        "_calls": list(calls),
    }


def _run(var, run_id, started, agent, model, attempts, dataset_sha="d1", quality=False):
    path = var / "runs" / run_id
    path.mkdir(parents=True)
    metadata = {
        "run_id": run_id, "started_at": started,
        "agent": {"name": agent, "version": "1.0.0", "definition": f"agents/{agent}.toml"},
        "model": model, "litellm_model": f"openrouter/x/{model}",
        "dataset": {"path": "benchmarks/dataset.jsonl", "sha256": dataset_sha},
        "task_template_sha256": "t1", "agent_timeout": 3600, "tests": {"timeout": 1800},
        "quality": {"enabled": quality},
    }
    (path / "run.json").write_text(json.dumps(metadata))
    lines = []
    for attempt in attempts:
        calls = attempt.pop("_calls")
        (path / attempt["instance_id"]).mkdir()
        (path / attempt["instance_id"] / "inference.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
        lines.append(json.dumps(attempt))
    (path / "attempts.jsonl").write_text("\n".join(lines) + "\n")
    return path


@pytest.fixture
def var(tmp_path):
    var = tmp_path / "var"
    _run(var, "r1-codex-deepseek", "2026-12-19T16:23:45Z", "codex", "deepseek", [
        _attempt("t1", calls=[_call(1000, 100, cached=800, tools=["exec_command", "exec_command"], cost=0.01)]),
        _attempt("t2", resolved=False, calls=[_call(500, 50, cached=0, tools=["exec_command"], cost=0.02)]),
        _attempt("t3", submitted=False, notes=["ended_with_message"], calls=[_call(100, 5, cached=0, tools=[], cost=0.001)]),
    ])
    _run(var, "r2-codex-astra", "2026-12-20T11:40:00Z", "codex-astra", "astra", [
        _attempt("t1", calls=[_call(2000, 200, cached=1500, tools=["exec_command", "apply_patch"], cost=0.40)]),
        _attempt("t2", calls=[_call(800, 80, cached=600, tools=["apply_patch"], cost=0.30)]),
        _attempt("t3", resolved=False, classification="partially_compliant", dropped=["tests/t.py"],
                 calls=[_call(300, 30, cached=200, tools=["exec_command"], cost=0.10)]),
        _attempt("t9", calls=[_call(10, 1, cost=0.01)]),  # not in the baseline
    ])
    return var


def _choose(var, *answers):
    replies = iter(answers)
    return lambda prompt: next(replies)


def test_baseline_lists_readable_options_and_saves_the_choice(var):
    out = io.StringIO()
    assert baseline_main(["--var", str(var)], out=out, ask=_choose(var, "1")) == 0
    text = out.getvalue()
    assert "1. codex-1.0.0-deepseek (tested on 19/12/2026 16:23 hours UTC; 3 tasks, 1 resolved)" in text
    assert "2. codex-astra-1.0.0-astra (tested on 20/12/2026 11:40 hours UTC; 4 tasks, 3 resolved)" in text
    assert json.loads((var / "baseline.json").read_text())["run_id"] == "r1-codex-deepseek"
    out = io.StringIO()
    assert baseline_main(["--var", str(var), "--show"], out=out) == 0
    assert "baseline codex-1.0.0-deepseek" in out.getvalue()


def test_baseline_accepts_a_run_id_and_rejects_unknown_choices(var, capsys):
    assert baseline_main(["--var", str(var), "r2"], out=io.StringIO()) == 0  # unique prefix
    assert json.loads((var / "baseline.json").read_text())["run_id"] == "r2-codex-astra"
    assert baseline_main(["--var", str(var), "7"], out=io.StringIO()) == 2
    assert "not one of the listed runs" in capsys.readouterr().err


def test_evaluate_needs_a_baseline(var, capsys):
    assert evaluate_main(["--var", str(var), "--scoring", SCORING], out=io.StringIO(), ask=_choose(var, "1")) == 2
    assert "uv run baseline" in capsys.readouterr().err


def test_evaluate_names_the_baseline_and_does_not_offer_it(var):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    out = io.StringIO()
    assert evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save"], out=out, ask=_choose(var, "1")) == 0
    text = out.getvalue()
    menu = text[: text.index("# ")]
    assert "You will be evaluating against this baseline:\n  codex-1.0.0-deepseek (tested on 19/12/2026" in menu
    assert "1. codex-astra-1.0.0-astra" in menu and "deepseek" not in menu.split("Which run")[1]


def test_report_compares_only_shared_tasks(var):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    out = io.StringIO()
    evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "1"], out=out)
    text = out.getvalue()
    assert "**Final score** on the 3 tasks both runs graded: baseline" in text
    assert "the candidate also graded 1 task(s) the baseline did not (t9)" in text
    assert "Baseline resolved **1 of 3**, candidate **2 of 3**." in text
    assert "Newly resolved by the candidate: t2, t3" not in text  # t3 was not resolved by the candidate
    assert "- Newly resolved by the candidate: t2" in text
    assert "| t3 | no submission | unresolved (target 0/1, existing 5/5) | differs |" in text


def test_report_tokens_cost_compliance_and_tools(var):
    base, cand = load_run(var / "runs" / "r1-codex-deepseek"), load_run(var / "runs" / "r2-codex-astra")
    sides = compare(base, cand).sides()
    b, c = (side.totals() for side in sides)
    assert (b["input_new"], b["input_cached"], b["output"]) == (200 + 500 + 100, 800, 155)
    assert (c["input_new"], c["input_cached"]) == (500 + 200 + 100, 2300)
    assert b["cost"] == pytest.approx(0.031) and c["cost_per_resolved"] == pytest.approx(0.40)
    assert b["submitted"] == 2 and c["partially_compliant"] == 1 and c["dropped_files"] == ["tests/t.py"]
    assert c["tools"] == {"exec_command": 2, "apply_patch": 2} and c["tool_calls"] == 3
    assert b["notes"] == {"ended_with_message": 1}


def test_unknown_values_stay_unknown(tmp_path):
    var = tmp_path / "var"
    _run(var, "a", "2026-12-19T10:00:00Z", "a", "m", [_attempt("t1", calls=[_call(100, 10)])])  # no cached, no tools
    _run(var, "b", "2026-12-19T11:00:00Z", "b", "m", [_attempt("t1", calls=[_call(100, 10, cached=50, tools=[])])])
    baseline_main(["--var", str(var), "a"], out=io.StringIO())
    out = io.StringIO()
    evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "b"], out=out)
    text = out.getvalue()
    assert "| Input, cached | not recorded | 50 |" in text
    assert "Baseline: tool names not recorded" in text


def test_no_shared_task_gives_the_grade_command(tmp_path):
    var = tmp_path / "var"
    _run(var, "a", "2026-12-19T10:00:00Z", "codex", "deepseek", [_attempt("t1"), _attempt("t2")])
    _run(var, "b", "2026-12-19T11:00:00Z", "codex-astra", "astra", [_attempt("t9")])
    baseline_main(["--var", str(var), "a"], out=io.StringIO())
    out = io.StringIO()
    assert evaluate_main(["--var", str(var), "--scoring", SCORING, "b"], out=out) == 1
    text = out.getvalue()
    assert "share no task" in text
    assert "uv run grade agents/codex-astra.toml \\\n  --version 1.0.0 \\\n  --model astra" in text
    assert "--instance t1 \\\n  --instance t2" in text
    assert not (var / "reports").exists()


def test_infrastructure_failures_are_not_counted_and_can_be_regraded(tmp_path):
    var = tmp_path / "var"
    _run(var, "a", "2026-12-19T10:00:00Z", "codex", "deepseek", [_attempt("t1"), _attempt("t2")])
    _run(var, "b", "2026-12-19T11:00:00Z", "codex-astra", "astra", [
        _attempt("t1", submitted=False, notes=["model_call_failed"]), _attempt("t2"),
    ])
    baseline_main(["--var", str(var), "a"], out=io.StringIO())
    out = io.StringIO()
    assert evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "b"], out=out) == 0
    text = out.getvalue()
    assert "infrastructure failure (provider or framework error) in either run: t1" in text
    assert "Baseline resolved **1 of 1**, candidate **1 of 1**." in text
    assert "| t1 | resolved | infrastructure failure | not counted |" in text
    assert "**Final score** on the 1 task both runs graded (1 more not counted after an infrastructure failure):" in text
    assert "--instance t1\n```" in text


def test_dataset_differences_are_warned_and_reports_saved(tmp_path):
    var = tmp_path / "var"
    _run(var, "a", "2026-12-19T10:00:00Z", "codex", "deepseek", [_attempt("t1")])
    _run(var, "b", "2026-12-19T11:00:00Z", "codex", "glm", [_attempt("t1")], dataset_sha="d2")
    baseline_main(["--var", str(var), "a"], out=io.StringIO())
    out = io.StringIO()
    assert evaluate_main(["--var", str(var), "--scoring", SCORING, "b"], out=out) == 0
    assert "different dataset files" in out.getvalue()
    (md,) = (var / "reports").glob("*.md")
    (data,) = (var / "reports").glob("*.json")
    tail = out.getvalue().rstrip().splitlines()[-3:]
    assert tail[0].startswith("For the details behind the score, scroll up, or open the saved report")
    assert tail[1] == f"  report  {md}" and tail[2] == f"  data    {data}"
    assert md.name.endswith("-codex-1.0.0-glm-vs-codex-1.0.0-deepseek.md")
    assert json.loads(data.read_text())["totals"]["candidate"]["resolved"] == 1


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_terminal_gets_rich_tables_and_plain_forces_markdown(var):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    out = _Terminal()
    assert evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "1"], out=out) == 0
    text = out.getvalue()
    assert "━━━" in text and "| --- |" not in text  # drawn table, not Markdown
    assert "\x1b[" in text  # colour
    out = _Terminal()
    evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "--plain", "1"], out=out)
    assert "| Task | Baseline | Candidate | Change |" in out.getvalue() and "\x1b[" not in out.getvalue()


def test_saved_report_is_markdown_even_from_a_terminal(var):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    evaluate_main(["--var", str(var), "--scoring", SCORING, "1"], out=_Terminal())
    (md,) = (var / "reports").glob("*.md")
    assert md.read_text().startswith("# codex-astra-1.0.0-astra against baseline") and "\x1b[" not in md.read_text()


# Scores


def test_scores_follow_the_weights_and_rules(var):
    base, cand = load_run(var / "runs" / "r1-codex-deepseek"), load_run(var / "runs" / "r2-codex-astra")
    result = score(compare(base, cand), load_scoring(Path(SCORING)))
    assert result["measured_weight"] == 80
    assert result["measured"] == ["functional_correctness", "regression_prevention", "cost_efficiency", "execution_efficiency"]
    b, c = result["baseline"]["components"], result["candidate"]["components"]
    assert b["functional_correctness"] == pytest.approx(1 / 3) and c["functional_correctness"] == pytest.approx(2 / 3)
    assert b["regression_prevention"] == pytest.approx(2 / 3)  # t3 has no submission: 0
    assert b["code_quality"] is None
    # Cost on t1 and t2 only (both submitted): the baseline is cheaper on both.
    assert result["applies_to"]["cost_efficiency"] == 2
    assert b["cost_efficiency"] == 1.0 and c["cost_efficiency"] == pytest.approx((0.01 / 0.40 + 0.02 / 0.30) / 2)
    total = 55 * (2 / 3) + 15 * 1 + 7 * c["cost_efficiency"] + 3 * 1.0
    assert result["candidate"]["total"] == pytest.approx(total)


def test_target_tests_and_existing_tests_are_scored_apart():
    from agent_evaluation.compare import Task

    def task(**changes):
        values = dict(instance_id="t", submitted=True, submission="file", classification="compliant", dropped=[],
                      tests="completed", resolved=False, fail_to_pass={"passed": 1, "total": 1},
                      pass_to_pass={"passed": 20, "total": 24}, notes=[], infrastructure=False, calls=1, input_new=1,
                      input_cached=0, output=1, reasoning=None, peak_context=1, cost=0.2, agent_time=10.0,
                      model_time=5.0, tool_calls=1, tools=None)
        values.update(changes)
        return Task(**values)

    regressed, nothing = task(), task(submitted=False, submission="missing", tests="not_run", cost=0.9)
    parts = task_components(regressed, nothing)
    assert parts["functional_correctness"] == 1.0  # the target test passes
    assert parts["regression_prevention"] == pytest.approx(20 / 24)  # the broken existing tests cost here only
    assert parts["cost_efficiency"] is None  # nothing to compare against
    assert task_components(nothing, regressed)["functional_correctness"] == 0.0
    assert task_components(nothing, regressed)["regression_prevention"] == 0.0
    patch_failed = task(tests="patch_failed", fail_to_pass=None, pass_to_pass=None)
    assert task_components(patch_failed, regressed)["functional_correctness"] == 0.0
    assert task_components(patch_failed, regressed)["regression_prevention"] == 0.0


def test_report_ends_with_the_score_and_the_tasks_it_covers(var):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    out = io.StringIO()
    evaluate_main(["--var", str(var), "--scoring", SCORING, "--no-save", "1"], out=out)
    text = out.getvalue()
    assert "**Score:**" not in text  # no score line above the details
    assert text.index("## Tasks resolved") < text.index("## Per task") < text.index("## Score") < text.index("**Final score**")
    final = [line for line in text.splitlines() if line.startswith("**Final score**")][0]
    assert final.endswith("out of 80.") and "details in Score" not in final
    # Then only the pointer to the details.
    assert text.rstrip().splitlines()[-1] == "For the details behind the score, scroll up."
    assert "| Code quality | 10 | not measured | not measured |  |" in text
    assert "The most a run can score is 80." in text
    assert "one task's functional correctness is worth 18.3 points" in text


@pytest.mark.parametrize("body, message", [
    ("schema_version = 2", "schema_version"),
    ("schema_version = 1\n[weights]\nfunctional_correctness = 1.0", "must set exactly"),
    ("schema_version = 1\n[weights]\n" + "\n".join(f"{c} = 0.5" for c in (
        "functional_correctness", "regression_prevention", "code_quality", "repository_conventions",
        "cost_efficiency", "execution_efficiency")), "add up to 3"),
])
def test_scoring_config_is_validated(tmp_path, body, message):
    path = tmp_path / "scoring.toml"
    path.write_text(body)
    with pytest.raises(ScoringError, match=message):
        load_scoring(path)


def test_shipped_scoring_config_is_valid():
    # Only that it loads; the weights are the user's to change.
    load_scoring(ROOT / "scoring.toml")


def test_evaluate_reports_a_bad_scoring_config(var, tmp_path, capsys):
    baseline_main(["--var", str(var), "1"], out=io.StringIO())
    bad = tmp_path / "bad.toml"
    bad.write_text("schema_version = 1")
    assert evaluate_main(["--var", str(var), "--scoring", str(bad), "1"], out=io.StringIO()) == 2
    assert "must set exactly" in capsys.readouterr().err


def _quality(conventions=0, code=0, findings=(), status="completed"):
    if status != "completed":
        return {"status": status, "reason": "before the patch: analysis output is not JSON"}
    return {"status": "completed", "reason": None, "files": ["django/x.py"],
            "new": {"repository_conventions": conventions, "code_quality": code}, "findings": list(findings)}


@pytest.fixture
def quality_var(tmp_path):
    var = tmp_path / "var"
    finding = {"category": "quality", "tool": "radon", "path": "django/x.py", "code": "complexity",
               "message": "f is above complexity 10", "line": 7, "value": 14, "before": 11}
    base = [_attempt("t1"), _attempt("t2"), _attempt("t3", submitted=False), _attempt("t4")]
    for attempt, quality in zip(base, (_quality(), _quality(conventions=1), None, _quality())):
        if quality:
            attempt["quality"] = quality
    cand = [_attempt("t1"), _attempt("t2"), _attempt("t3"), _attempt("t4")]
    for attempt, quality in zip(cand, (_quality(code=1, findings=[finding]), _quality(conventions=3),
                                       _quality(), _quality(status="not_run"))):
        attempt["quality"] = quality
    _run(var, "r1-base", "2026-12-19T16:23:45Z", "codex", "deepseek", base, quality=True)
    _run(var, "r2-cand", "2026-12-20T11:40:00Z", "codex", "glm", cand, quality=True)
    _run(var, "r0-old", "2026-12-18T10:00:00Z", "codex", "deepseek", [_attempt(f"t{i}") for i in range(1, 5)])
    return var


def test_quality_scores_one_over_one_plus_new_findings(quality_var):
    runs = {name: load_run(quality_var / "runs" / name) for name in ("r1-base", "r2-cand")}
    result = score(compare(runs["r1-base"], runs["r2-cand"]), load_scoring(Path(SCORING)))
    assert result["measured_weight"] == 100
    # t4: the candidate's analysis failed, so t4 is not scored on quality for either run.
    assert result["applies_to"]["code_quality"] == result["applies_to"]["repository_conventions"] == 3
    b, c = result["baseline"]["components"], result["candidate"]["components"]
    # t3: the baseline did not submit, so it scores 0, as on correctness.
    assert b["repository_conventions"] == pytest.approx((1 + 1 / 2 + 0) / 3)
    assert c["repository_conventions"] == pytest.approx((1 + 1 / 4 + 1) / 3)
    assert b["code_quality"] == pytest.approx(2 / 3) and c["code_quality"] == pytest.approx((1 / 2 + 1 + 1) / 3)


def test_quality_against_a_baseline_graded_without_it_is_not_measured(quality_var):
    old, cand = load_run(quality_var / "runs" / "r0-old"), load_run(quality_var / "runs" / "r2-cand")
    result = score(compare(old, cand), load_scoring(Path(SCORING)))
    assert result["measured_weight"] == 80 and "code_quality" not in result["measured"]
    assert result["candidate"]["components"]["code_quality"] is None


def test_report_lists_new_findings_and_failed_analyses(quality_var):
    baseline_main(["--var", str(quality_var), "r1-base"], out=io.StringIO())
    out = io.StringIO()
    evaluate_main(["--var", str(quality_var), "--scoring", SCORING, "--no-save", "r2-cand"], out=out)
    text = out.getvalue()
    section = text[text.index("## Code quality and conventions"):text.index("## Per task")]
    assert "| New convention findings | 1 | 3 | ×3.00 |" in section
    assert "Candidate: `django/x.py:7` radon complexity f is above complexity 10 (14, was 11)" in section
    assert "Baseline: no new findings." in section
    assert ("Candidate: not analysed, so not scored on quality for either run: "
            "t4 (before the patch: analysis output is not JSON)") in section
    assert "Baseline: not analysed" not in section  # t3 has no submission: scored 0, not skipped
    assert "| Code quality | 10 |" in text and "The most a run can score is" not in text
    assert "Code quality and conventions score 1 / (1 + new findings) per task, on the 3 tasks" in text

    baseline_main(["--var", str(quality_var), "r0-old"], out=io.StringIO())
    out = io.StringIO()
    evaluate_main(["--var", str(quality_var), "--scoring", SCORING, "--no-save", "r2-cand"], out=out)
    text = out.getvalue()
    assert "Baseline: graded without the quality analysis" in text
    assert "Not measured on both runs: code quality, repository conventions. The most a run can score is 80." in text
