from __future__ import annotations

import json

import pytest

from agent_evaluation.evaluation import parse_unittest, runner_command, split_labels
from test_grade import ROOT, SUBMISSION, FakeBackend, _grade

A = "app.tests.T.test_a"
B = "app.tests.T.test_b"
C = "app.tests.U.test_c"


# Parser


def test_parses_plain_verbose_lines():
    text = f"test_a ({A}) ... ok\ntest_b ({B}) ... FAIL\ntest_c ({C}) ... ERROR\n"
    assert parse_unittest(text, [A, B, C]) == {A: "passed", B: "failed", C: "error"}


def test_docstring_line_between_name_and_status():
    text = f"test_a ({A})\nChecks that a thing works. ... ok\ntest_b ({B})\nAnother one. ... FAIL\n"
    assert parse_unittest(text, [A, B]) == {A: "passed", B: "failed"}


def test_output_printed_by_a_test_before_its_status():
    text = f"test_a ({A}) ... some noise from the test\nok\n"
    assert parse_unittest(text, [A]) == {A: "passed"}


def test_summary_blocks_downgrade_a_test_with_failing_subtests():
    text = f"test_a ({A}) ... ok\n\n======\nFAIL: test_a ({A}) (i=2)\n------\nTraceback\n"
    assert parse_unittest(text, [A]) == {A: "failed"}


def test_worst_status_wins_and_spoofed_passes_do_not_help():
    text = f"test_a ({A}) ... ERROR\ntest_a ({A}) ... ok\n"
    assert parse_unittest(text, [A]) == {A: "error"}


@pytest.mark.parametrize(
    "word, status",
    [("skipped 'needs feature'", "skipped"), ("expected failure", "passed"), ("unexpected success", "failed")],
)
def test_other_unittest_outcomes(word, status):
    assert parse_unittest(f"test_a ({A}) ... {word}\n", [A]) == {A: status}


def test_setupclass_error_leaves_the_class_missing():
    text = f"ERROR: setUpClass (app.tests.U)\n------\nTraceback\ntest_a ({A}) ... ok\n"
    assert parse_unittest(text, [A, C]) == {A: "passed", C: "missing"}


def test_unreported_and_unknown_tests():
    text = "test_z (app.tests.T.test_z) ... ok\nRan 1 test\n"
    assert parse_unittest(text, [A]) == {A: "missing"}


def test_gis_labels_run_with_spatialite_settings():
    groups = split_labels([A, "gis_tests.geoapp.tests.GeoTests.test_x", B])
    assert groups == [("test_sqlite", [A, B]), ("test_spatialite", ["gis_tests.geoapp.tests.GeoTests.test_x"])]
    assert runner_command("test_sqlite", [A])[:7] == [
        "python", "runtests.py", "--settings=test_sqlite", "--parallel=1", "--noinput", "-v", "2"
    ]


# Flow inside grade


def _attempt(tmp_path, monkeypatch, *args, **backend_args):
    backend = FakeBackend(**backend_args)
    code, out, _, backend = _grade(
        tmp_path, monkeypatch, "--instance", "django__django-21127", *args, backend=backend
    )
    (run_dir,) = (tmp_path / "var" / "runs").iterdir()
    (record,) = [json.loads(line) for line in (run_dir / "attempts.jsonl").read_text().splitlines()]
    return code, out, backend, record, run_dir / "django__django-21127"


def test_hidden_tests_run_offline_in_a_fresh_microvm_after_the_agent(tmp_path, monkeypatch):
    from agent_evaluation.sandbox import NO_NETWORK

    code, out, backend, record, task_dir = _attempt(tmp_path, monkeypatch)
    assert code == 0
    creates = [c for c in backend.calls if c[0] in ("create", "destroy") and c[1] != "inference-gateway"]
    assert [c[0] for c in creates] == ["create", "destroy", "create", "destroy"]  # agent first, then evaluation
    eval_name = creates[2][1]
    assert eval_name.startswith("eval-django-django-21127-") and creates[2][2].startswith("localhost/django-bench-env:")
    assert backend.networks[eval_name] == NO_NETWORK

    # Inputs: the source archive, test_patch and the evaluation patch, written as root.
    row = json.loads((ROOT / "tests" / "fixtures" / "dataset.jsonl").read_text().splitlines()[1])
    assert row["instance_id"] == "django__django-21127"
    assert ("copy", eval_name, "base.tar.gz", "/tmp/source.tar.gz") in [
        (c[0], c[1], "base.tar.gz", c[3]) for c in backend.ops("copy") if c[1] == eval_name
    ]
    assert backend.eval_stdin["/eval/test.patch"] == row["test_patch"]
    assert backend.eval_stdin["/eval/evaluation.patch"] == (task_dir / "evaluation.patch").read_text()
    # The golden patch and the labels never reach the agent's microVM, and the golden patch no microVM.
    assert all(row["patch"] not in text for text in backend.eval_stdin.values())
    agent_run = backend.agent_runs[0]
    assert row["test_patch"] not in (agent_run["stdin"] or b"").decode()

    # Steps in order, patches applied as bench with git apply --check first.
    steps = [(user, cwd, script.split(" &&")[0]) for script, user, cwd in backend.eval_scripts]
    assert [s[0] for s in steps] == ["root", "root", "root", "bench", "bench", "bench"]
    assert steps[4][2] == "git apply --check /eval/test.patch"
    assert steps[5][2] == "git apply --check /eval/evaluation.patch"

    (test_run,) = backend.test_runs
    assert test_run["user"] == "bench" and test_run["cwd"] == "/workspace/tests"
    assert test_run["env"]["PYTHONPATH"] == "/workspace"
    assert set(test_run["argv"][7:]) == set(row["FAIL_TO_PASS"]) | set(row["PASS_TO_PASS"])

    tests = record["tests"]
    assert tests["status"] == "completed" and tests["resolved"] is True
    assert tests["fail_to_pass"] == {"passed": 1, "total": 1}
    assert tests["pass_to_pass"] == {"passed": len(row["PASS_TO_PASS"]), "total": len(row["PASS_TO_PASS"])}
    assert (task_dir / "tests.stderr").exists()
    assert "tests resolved (FAIL_TO_PASS 1/1" in out and "resolved 1 of 1 tasks" in out


def test_failing_hidden_test_is_unresolved_not_a_grade_failure(tmp_path, monkeypatch):
    fail = lambda test_id: "FAIL" if "outside_admin" in test_id else "ok"
    code, out, _, record, _ = _attempt(tmp_path, monkeypatch, test_word=fail, test_exit=1)
    assert code == 0
    assert record["tests"]["status"] == "completed" and record["tests"]["resolved"] is False
    assert record["tests"]["fail_to_pass"] == {"passed": 0, "total": 1}
    assert "tests unresolved (FAIL_TO_PASS 0/1" in out and "resolved 0 of 1 tasks" in out


def test_patch_that_does_not_apply_is_patch_failed(tmp_path, monkeypatch):
    code, out, backend, record, _ = _attempt(tmp_path, monkeypatch, eval_step_failure="--check /eval/evaluation.patch")
    assert record["tests"]["status"] == "patch_failed" and record["tests"]["resolved"] is False
    assert "patch failed" in record["tests"]["reason"]
    assert not backend.test_runs
    eval_creates = [c for c in backend.ops("create") if c[1].startswith("eval-")]
    assert ("destroy", eval_creates[0][1]) in backend.calls


def test_runner_crash_is_recorded_apart_from_test_failures(tmp_path, monkeypatch):
    code, out, _, record, _ = _attempt(tmp_path, monkeypatch, test_word=lambda t: "", test_exit=1)
    assert record["tests"]["status"] == "runner_failed" and record["tests"]["resolved"] is False


def test_test_deadline_gives_timed_out(tmp_path, monkeypatch):
    code, out, backend, record, _ = _attempt(tmp_path, monkeypatch, "--test-timeout", "60", test_exit=None)
    assert record["tests"]["status"] == "timed_out" and record["tests"]["resolved"] is None
    assert backend.test_runs[0]["timeout"] == 60


@pytest.mark.parametrize("submission, reason", [(None, "missing"), (b"diff --git a/README b/README\n", "noncompliant")])
def test_no_usable_evaluation_patch_means_not_run(tmp_path, monkeypatch, submission, reason):
    code, out, backend, record, _ = _attempt(tmp_path, monkeypatch, submission=submission)
    assert record["tests"]["status"] == "not_run" and reason in record["tests"]["reason"]
    assert not [c for c in backend.ops("create") if c[1].startswith("eval-")]
    assert "tests not run" in out


def test_no_tests_option_skips_the_evaluation_microvm(tmp_path, monkeypatch):
    code, out, backend, record, _ = _attempt(tmp_path, monkeypatch, "--no-tests")
    assert code == 0 and "tests" not in record
    assert not [c for c in backend.ops("create") if c[1].startswith("eval-")]
    assert not [c for c in backend.ops("load") if "django-bench-env" in c[1]]


def test_submission_constant_is_compliant():
    assert SUBMISSION.startswith(b"diff --git a/django/")
