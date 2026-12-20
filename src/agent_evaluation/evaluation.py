"""Hidden-test grading in an offline evaluation microVM (ADR-0009, ADR-0010).

For one task and one evaluation patch:

1. create a fresh microVM from the environment image (no agent; with the analysis
   tools added when quality is measured), with no network;
2. copy in the same history-free source archive the agent got, and make the base
   commit the same way;
3. as root, write the row's test_patch and the evaluation patch to /eval;
4. as bench: apply test_patch, then `git apply --check` and apply the evaluation patch;
   with quality tools in the image, the touched Python files are analysed just before
   and just after the evaluation patch is applied (quality.py, ADR-0011);
5. run the FAIL_TO_PASS and PASS_TO_PASS tests with the benchmark's documented
   command (benchmarks/README.md), streaming the output to host files;
6. destroy the microVM, then parse the output on the host, one status per test ID.

The test output comes from candidate code and is untrusted: it is size-capped and
only parsed, never executed. The golden patch never enters the microVM.
"""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, TextIO

from agent_evaluation import quality as q
from agent_evaluation.attempt import OutputLog
from agent_evaluation.dataset import Instance, patch_paths
from agent_evaluation.images import GUEST_USER, GUEST_WORKSPACE, slug
from agent_evaluation.sandbox import NO_NETWORK, SandboxBackend, execution_sandbox
from agent_evaluation.sources import GUEST_ARCHIVE, provision_script

EVAL_DIR = "/eval"
TEST_PATCH = f"{EVAL_DIR}/test.patch"
EVALUATION_PATCH = f"{EVAL_DIR}/evaluation.patch"
TESTS_DIR = f"{GUEST_WORKSPACE}/tests"
DEFAULT_TEST_TIMEOUT = 30 * 60
MAX_TEST_TIMEOUT = 4 * 60 * 60
STEP_TIMEOUT = 600
SANDBOX_GRACE = 10 * 60  # provisioning and patching around the test runs
GRADED_CLASSIFICATIONS = ("compliant", "partially_compliant")

SQLITE_SETTINGS = "test_sqlite"
SPATIALITE_SETTINGS = "test_spatialite"
# benchmarks/README.md: gis_tests use test_sqlite.py with the SpatiaLite backend.
SPATIALITE_SCRIPT = (
    f"sed 's/django\\.db\\.backends\\.sqlite3/django.contrib.gis.db.backends.spatialite/g'"
    f" {SQLITE_SETTINGS}.py > {SPATIALITE_SETTINGS}.py"
)
PREPARE_SCRIPT = (
    f"mkdir -p {GUEST_WORKSPACE} {EVAL_DIR} && chown {GUEST_USER}:{GUEST_USER} {GUEST_WORKSPACE}"
    f" && chmod 0755 {EVAL_DIR}"
)

# Worst status wins when one test ID is reported more than once (subtests, summary blocks).
SEVERITY = {"missing": 0, "passed": 1, "skipped": 2, "failed": 3, "error": 4}
_RESULT_WORDS = (
    ("ok", "passed"),
    ("expected failure", "passed"),
    ("unexpected success", "failed"),
    ("FAIL", "failed"),
    ("ERROR", "error"),
    ("skipped", "skipped"),
)
_TEST_LINE = re.compile(r"^(?P<name>\w+) \((?P<id>[\w.]+)\)(?P<rest>.*)$")
_SUMMARY = re.compile(r"^(?P<kind>FAIL|ERROR|UNEXPECTED SUCCESS): \w+ \((?P<id>[\w.]+)\)")


def _status_word(text: str) -> str | None:
    text = text.strip()
    for word, status in _RESULT_WORDS:
        if text == word or text.startswith(word + " ") or text.startswith(word + "\t"):
            return status
    return None


def parse_unittest(text: str, labels: Iterable[str]) -> dict[str, str]:
    """Status of each label from unittest's verbose output: passed, failed, error, skipped or missing.

    Lines look like `test_x (module.Class.test_x) ... ok`; a docstring line may come
    between the name and `... status`. `FAIL:`/`ERROR:` summary headers (also for
    subtests) downgrade a test. A label never reported, e.g. because setUpClass
    failed, stays missing.
    """
    seen: dict[str, str] = {}

    def note(test_id: str, status: str) -> None:
        if SEVERITY[status] > SEVERITY.get(seen.get(test_id, "missing"), 0):
            seen[test_id] = status

    pending: str | None = None  # test whose status line has not been seen yet
    awaiting = False  # its line ended in " ... " followed by other output
    for line in text.splitlines():
        summary = _SUMMARY.match(line)
        if summary:
            note(summary["id"], "error" if summary["kind"] == "ERROR" else "failed")
            pending, awaiting = None, False
            continue
        if pending and awaiting:
            status = _status_word(line)
            if status and line.strip().split(" ", 1)[0] in ("ok", "FAIL", "ERROR", "skipped", "expected", "unexpected"):
                note(pending, status)
                pending, awaiting = None, False
                continue
        match = _TEST_LINE.match(line)
        if match:
            pending, awaiting = match["id"], False
            rest = match["rest"]
            if " ... " in rest:
                status = _status_word(rest.rsplit(" ... ", 1)[1])
                if status:
                    note(pending, status)
                    pending = None
                else:
                    awaiting = True  # the test printed something after " ... "
            continue
        if pending and not awaiting and " ... " in line:  # after a docstring line
            status = _status_word(line.rsplit(" ... ", 1)[1])
            if status:
                note(pending, status)
                pending = None
            else:
                awaiting = True
    return {label: seen.get(label, "missing") for label in labels}


def split_labels(labels: Sequence[str]) -> list[tuple[str, list[str]]]:
    """Group the labels by the settings module they run with."""
    gis = [label for label in labels if label.startswith("gis_tests.")]
    other = [label for label in labels if not label.startswith("gis_tests.")]
    groups = []
    if other:
        groups.append((SQLITE_SETTINGS, other))
    if gis:
        groups.append((SPATIALITE_SETTINGS, gis))
    return groups


def runner_command(settings: str, labels: Sequence[str]) -> list[str]:
    return ["python", "runtests.py", f"--settings={settings}", "--parallel=1", "--noinput", "-v", "2", *labels]


def apply_script(patch: str) -> str:
    quoted = shlex.quote(patch)
    return f"git apply --check {quoted} && git apply {quoted}"


def eval_sandbox_name(instance_id: str, attempt: str) -> str:
    return slug(f"eval-{instance_id}-{attempt[-8:]}")[:128]


def _count(results: dict[str, str], labels: Sequence[str]) -> dict[str, int]:
    return {"passed": sum(results[label] == "passed" for label in labels), "total": len(labels)}


def not_run(reason: str) -> dict[str, Any]:
    return {"status": "not_run", "reason": reason, "resolved": None}


async def run_hidden_tests(
    backend: SandboxBackend,
    row: Instance,
    *,
    image: str,
    archive: Path,
    evaluation_patch: str,
    name: str,
    output_dir: Path | None,
    timeout: float = DEFAULT_TEST_TIMEOUT,
    quality: q.QualityTools | None = None,
) -> dict[str, Any]:
    """Grade one evaluation patch against the row's hidden tests. Returns the `tests` record.

    With `quality` (the image then is the quality image), the touched Python files are
    also analysed before and after the patch; that record is returned under "quality".
    """
    record: dict[str, Any] = {"image": image, "sandbox": name, "resolved": None}
    files = q.touched_python_files(list(patch_paths(evaluation_patch)))
    analysis: dict[str, Any] = {}

    def quality_record(reason: str | None = None) -> dict[str, Any] | None:
        if quality is None:
            return None
        if reason:
            return q.quality_not_run(reason, quality)
        if not files:
            return q.summarize(quality, files, {"findings": [], "errors": {}, "truncated": False},
                               {"findings": [], "errors": {}, "truncated": False})
        if "before" not in analysis or "after" not in analysis:
            return q.quality_not_run(analysis.get("error", "the analysis did not finish"), quality)
        return q.summarize(quality, files, analysis["before"], analysis["after"])

    def with_quality(result: dict[str, Any], reason: str | None = None) -> dict[str, Any]:
        measured = quality_record(reason)
        return result if measured is None else {**result, "quality": measured}

    overlap = sorted(set(patch_paths(evaluation_patch)) & set(row.test_patch_paths()))
    if overlap:  # the sanitizer drops these; never let them through
        return with_quality(
            {**record, "status": "error", "reason": f"evaluation patch touches test_patch files: {overlap}"},
            "the evaluation patch touches test_patch files",
        )
    labels = list(dict.fromkeys([*row.fail_to_pass, *row.pass_to_pass]))
    groups = split_labels(labels)
    runs: list[dict[str, Any]] = []
    record["runs"] = runs
    async with execution_sandbox(
        backend, name, image, network=NO_NETWORK, max_duration=timeout * len(groups) + SANDBOX_GRACE
    ) as sandbox:

        async def analyse(when: str) -> None:
            if quality is None or not files or "error" in analysis:
                return
            result = await backend.exec(
                sandbox,
                [f"{q.QUALITY_ENV}/bin/python", "-I", "-c", q.ANALYSIS_SCRIPT],
                user=GUEST_USER,
                cwd=GUEST_WORKSPACE,
                timeout=STEP_TIMEOUT,
                stdin=q.analysis_input(files),
            )
            try:
                if result.exit_code != 0:
                    raise q.QualityError(
                        f"exited {result.exit_code}: {(result.stderr or result.stdout).strip()[-500:]}"
                    )
                analysis[when] = q.parse_analysis(result.stdout)
            except q.QualityError as exc:
                analysis["error"] = f"{when} the patch: {exc}"

        async def step(script: str, user: str, cwd: str, stdin: bytes | None = None) -> str | None:
            result = await backend.exec(
                sandbox, ["sh", "-c", script], user=user, cwd=cwd, timeout=STEP_TIMEOUT, stdin=stdin
            )
            if result.exit_code == 0:
                return None
            return f"exited {result.exit_code}: {(result.stderr or result.stdout).strip()[-1000:]}"

        await backend.copy_in(sandbox, archive, GUEST_ARCHIVE)
        steps: list[tuple[str, str, str, str, bytes | None, str]] = [
            ("prepare", PREPARE_SCRIPT, "root", "/", None, "setup_failed"),
            ("write test patch", f"cat > {TEST_PATCH} && chmod 0644 {TEST_PATCH}", "root", "/",
             row.test_patch.encode(), "setup_failed"),
            ("write evaluation patch", f"cat > {EVALUATION_PATCH} && chmod 0644 {EVALUATION_PATCH}", "root", "/",
             evaluation_patch.encode(), "setup_failed"),
            ("provision", provision_script(row.base_commit), GUEST_USER, GUEST_WORKSPACE, None, "setup_failed"),
            ("apply test patch", apply_script(TEST_PATCH), GUEST_USER, GUEST_WORKSPACE, None, "setup_failed"),
            ("apply evaluation patch", apply_script(EVALUATION_PATCH), GUEST_USER, GUEST_WORKSPACE, None,
             "patch_failed"),
        ]
        if any(settings == SPATIALITE_SETTINGS for settings, _ in groups):
            steps.append(("spatialite settings", SPATIALITE_SCRIPT, GUEST_USER, TESTS_DIR, None, "setup_failed"))
        for label, script, user, cwd, stdin, failure in steps:
            if label == "apply evaluation patch":
                await analyse("before")
            problem = await step(script, user, cwd, stdin)
            if problem:
                return with_quality(
                    {**record, "status": failure, "reason": f"{label} {problem}",
                     "resolved": False if failure == "patch_failed" else None},
                    f"{label} failed",
                )
        await analyse("after")

        for settings, group in groups:
            suffix = "" if settings == SQLITE_SETTINGS else f"-{settings}"
            stdout = OutputLog(output_dir / f"tests{suffix}.stdout" if output_dir else None)
            stderr = OutputLog(output_dir / f"tests{suffix}.stderr" if output_dir else None)
            started = time.time()
            try:
                result = await backend.stream(
                    sandbox,
                    runner_command(settings, group),
                    user=GUEST_USER,
                    cwd=TESTS_DIR,
                    timeout=timeout,
                    on_stdout=stdout.write,
                    on_stderr=stderr.write,
                    env={"HOME": f"/home/{GUEST_USER}", "USER": GUEST_USER, "PYTHONPATH": GUEST_WORKSPACE},
                )
            finally:
                stdout.close()
                stderr.close()
            runs.append({
                "settings": settings,
                "labels": len(group),
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
                "error": result.error,
                "seconds": round(time.time() - started, 3),
                "stdout": stdout.summary(),
                "stderr": stderr.summary(),
            })

    return with_quality({**record, **summarize(row, runs, output_dir)})


def summarize(row: Instance, runs: list[dict[str, Any]], output_dir: Path | None) -> dict[str, Any]:
    """Parse the runs' output (unittest reports on stderr) into per-test results and a verdict."""
    labels = list(dict.fromkeys([*row.fail_to_pass, *row.pass_to_pass]))
    text = ""
    for run in runs:
        for stream in ("stderr", "stdout"):
            path = run[stream].get("path")
            if path and Path(path).exists():
                text += Path(path).read_text(errors="replace") + "\n"
    results = parse_unittest(text, labels)
    summary: dict[str, Any] = {
        "fail_to_pass": _count(results, row.fail_to_pass),
        "pass_to_pass": _count(results, row.pass_to_pass),
        "results": results,
    }
    if any(run["timed_out"] for run in runs):
        return {**summary, "status": "timed_out", "resolved": None,
                "reason": "the test run passed its deadline"}
    if any(run["exit_code"] is None for run in runs):
        reason = "; ".join(run["error"] or "no exit status" for run in runs if run["exit_code"] is None)
        return {**summary, "status": "error", "resolved": None, "reason": reason}
    resolved = all(status == "passed" for status in results.values())
    if all(status == "missing" for status in results.values()) and any(run["exit_code"] for run in runs):
        # The runner failed before reporting any test, e.g. Django no longer imports.
        return {**summary, "status": "runner_failed", "resolved": False,
                "reason": "the test runner reported no tests"}
    return {**summary, "status": "completed", "resolved": resolved}


def describe_tests(tests: dict[str, Any]) -> str:
    status = tests["status"]
    if status in ("not_run", "setup_failed", "patch_failed", "error"):
        return f"{status.replace('_', ' ')}: {str(tests.get('reason', ''))[:300]}"
    counts = (
        f"FAIL_TO_PASS {tests['fail_to_pass']['passed']}/{tests['fail_to_pass']['total']}, "
        f"PASS_TO_PASS {tests['pass_to_pass']['passed']}/{tests['pass_to_pass']['total']}"
    )
    verdict = {True: "resolved", False: "unresolved", None: status.replace("_", " ")}[tests["resolved"]]
    if status not in ("completed",) and tests["resolved"] is not None:
        verdict += f" ({status.replace('_', ' ')})"
    not_passed = [f"{test_id} {result}" for test_id, result in tests["results"].items() if result != "passed"]
    tail = f"; not passed: {', '.join(not_passed[:3])}" + (" …" if len(not_passed) > 3 else "") if not_passed else ""
    return f"{verdict} ({counts}){tail}"


def print_tests(tests: dict[str, Any], prefix: str, out: TextIO) -> None:
    print(f"{prefix} tests {describe_tests(tests)}", file=out)

