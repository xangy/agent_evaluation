from __future__ import annotations

import json

import pytest

from agent_evaluation import quality as q
from agent_evaluation.dataset import PublicTask
from agent_evaluation.sources import SourceError

PRECOMMIT = """\
repos:
  - repo: https://github.com/psf/black-pre-commit-mirror
    rev: 26.5.1
    hooks:
      - id: black
        exclude: \\.py-tpl$
  - repo: https://github.com/adamchainz/blacken-docs
    rev: 1.20.0
    hooks:
      - id: blacken-docs
  - repo: https://github.com/PyCQA/isort
    rev: "8.0.1"
    hooks:
      - id: isort
  - repo: https://github.com/PyCQA/flake8
    rev: v7.3.0
    hooks:
      - id: flake8
"""


def _task(commit="a" * 40):
    return PublicTask(
        instance_id="django__django-1", repo="django/django", base_commit=commit, base_image="python:3.12-slim",
        requirements_cutoff="2026-01-01T00:00:00Z", problem_statement="x",
    )


def _finding(tool="flake8", code="E501", message="line too long", path="django/x.py", category="conventions",
             line=1, value=None):
    return {"category": category, "tool": tool, "path": path, "code": code, "message": message, "line": line,
            "value": value}


def test_precommit_pins_are_read_per_repository():
    assert q.parse_precommit(PRECOMMIT) == {"black": "26.5.1", "isort": "8.0.1", "flake8": "7.3.0"}
    assert q.parse_precommit("repos:\n  - repo: https://github.com/psf/black\n    rev: 24.1.0\n") == {"black": "24.1.0"}
    # Not a version: never reaches pip.
    assert q.parse_precommit("repos:\n  - repo: https://github.com/PyCQA/flake8\n    rev: 7.0; rm -rf /\n") == {}


def test_quality_tools_come_from_the_base_commit_and_are_cached(tmp_path):
    fetched = []

    def fetch(url, max_bytes):
        fetched.append(url)
        return PRECOMMIT.encode()

    task = _task()
    tools = q.quality_tools(task, tmp_path, fetch)
    assert fetched == [f"https://raw.githubusercontent.com/django/django/{'a' * 40}/.pre-commit-config.yaml"]
    assert tools.conventions == {"black": "26.5.1", "flake8": "7.3.0", "isort": "8.0.1"}
    assert tools.source == f".pre-commit-config.yaml at {'a' * 40}"
    assert tools.versions["ruff"] == q.QUALITY_VERSIONS["ruff"]
    assert q.quality_tools(task, tmp_path, fetch) == tools and len(fetched) == 1  # cached under var/precommit


def test_quality_tools_fall_back_to_defaults(tmp_path):
    def fails(url, max_bytes):
        raise SourceError("404")

    tools = q.quality_tools(_task(), tmp_path, fails)
    assert tools.conventions == q.DEFAULT_CONVENTION_VERSIONS
    assert tools.source == "framework defaults for black, flake8, isort"
    partial = q.quality_tools(_task("b" * 40), tmp_path, lambda url, n: b"repos:\n- repo: https://github.com/PyCQA/isort\n  rev: 5.0.0\n")
    assert partial.conventions["isort"] == "5.0.0" and partial.source == "framework defaults for black, flake8"


def test_quality_image_installs_the_tools_in_their_own_environment():
    tools = q.QualityTools({"black": "26.5.1", "flake8": "7.3.0", "isort": "8.0.1"}, "x")
    dockerfile = q.render_quality_dockerfile("localhost/django-bench-env:abc", tools)
    assert "FROM localhost/django-bench-env:abc" in dockerfile
    assert "python -m venv /opt/quality" in dockerfile
    assert "black==26.5.1 flake8==7.3.0 isort==8.0.1 ruff==" in dockerfile
    # dependencies resolved as of a fixed time, as for Django's own (benchmarks/Dockerfile)
    assert f"pip=={q.QUALITY_PIP}" in dockerfile
    assert f"--uploaded-prior-to={q.QUALITY_CUTOFF} black==" in dockerfile
    assert dockerfile.rstrip().endswith("USER bench")
    assert q.quality_tag("abc", tools) == f"localhost/django-bench-eval:abc-{tools.key}"
    other = q.QualityTools({"black": "26.5.2", "flake8": "7.3.0", "isort": "8.0.1"}, "x")
    assert other.key != tools.key
    assert tools.describe()["uploaded_prior_to"] == q.QUALITY_CUTOFF


def test_analysis_script_compiles_and_reads_its_settings():
    compile(q.ANALYSIS_SCRIPT, "analysis", "exec")
    settings = json.loads(q.analysis_input(["django/x.py"]))
    assert settings["bin"] == "/opt/quality/bin" and settings["files"] == ["django/x.py"]
    assert q.touched_python_files(["django/b.py", "django/a.py", "docs/x.txt", "django/a.py"]) == [
        "django/a.py", "django/b.py"]


def test_analysis_output_is_validated_and_capped():
    with pytest.raises(q.QualityError, match="not JSON"):
        q.parse_analysis("garbage")
    with pytest.raises(q.QualityError, match="no findings"):
        q.parse_analysis('{"findings": 3}')
    with pytest.raises(q.QualityError, match="larger than"):
        q.parse_analysis("x" * (q.MAX_OUTPUT_BYTES + 1))
    data = {
        "tools": {"ruff": {"exit": 2, "error": "boom"}, "black": {"exit": 0}},
        "findings": [_finding(message="m" * 1000, line=True), {"category": "other"}, "x",
                     *[_finding() for _ in range(q.MAX_FINDINGS + 5)]],
    }
    parsed = q.parse_analysis("noise\n" + json.dumps(data))
    assert parsed["errors"] == {"ruff": "boom"} and parsed["truncated"]
    assert len(parsed["findings"]) == q.MAX_FINDINGS - 2
    assert len(parsed["findings"][0]["message"]) == 300 and parsed["findings"][0]["line"] is None


def test_new_findings_ignore_line_numbers_and_count_growth():
    long_line = _finding(line=10)
    before = [long_line, _finding(tool="radon", code="complexity", category="quality", value=12)]
    after = [
        _finding(line=14),  # the same finding, moved by the patch
        _finding(line=20),  # one more of the same kind
        _finding(tool="radon", code="complexity", category="quality", value=15),  # made more complex
        _finding(tool="ruff", code="SIM102", category="quality", message="nested if"),
    ]
    new = q.new_findings(before, after)
    assert [(f["tool"], f.get("line")) for f in new] == [("flake8", 20), ("radon", 1), ("ruff", 1)]
    assert new[1]["before"] == 12
    assert q.new_findings([_finding(value=15, category="quality")], [_finding(value=12, category="quality")]) == []
    assert q.describe_finding(new[1]) == "`django/x.py:1` radon complexity line too long (15, was 12)"


def test_quality_record_counts_new_findings_per_component():
    tools = q.QualityTools(dict(q.DEFAULT_CONVENTION_VERSIONS), "defaults")
    before = {"findings": [_finding()], "errors": {}, "truncated": False}
    after = {"findings": [_finding(), _finding(line=5), _finding(tool="ruff", code="B006", category="quality")],
             "errors": {}, "truncated": False}
    record = q.summarize(tools, ["django/x.py"], before, after)
    assert record["status"] == "completed" and record["reason"] is None
    assert record["new"] == {"repository_conventions": 1, "code_quality": 1}
    assert record["before"] == {"conventions": 1} and record["after"] == {"conventions": 2, "quality": 1}
    assert record["tools"]["versions"]["black"] == q.DEFAULT_CONVENTION_VERSIONS["black"]
    assert q.describe_quality(record).startswith("conventions +1, code quality +1 new findings in 1 file")
    failed = q.summarize(tools, ["django/x.py"], before, {**after, "errors": {"pylint": "crash"}})
    assert failed["status"] == "error" and "after pylint: crash" in failed["reason"]


SUPPRESSED = '''import os  # noqa: F401
x = 1  # NOQA
s = "# noqa: E501 inside a string does not count"
y = [1,2]  # fmt: skip
# fmt: off
import sys  # isort:skip
def g():  # pylint: disable=too-many-branches, R0801
    pass  # ruff: noqa: SIM102 B006
z = 1  # noqa:E501,E203 # fmt: skip
'''


def test_suppression_comments_are_found_with_the_tool_they_silence():
    assert q.find_suppressions(SUPPRESSED) == [
        (1, "flake8", "noqa: F401", "conventions"),
        (2, "flake8", "noqa", "conventions"),
        (4, "black", "fmt: skip", "conventions"),
        (5, "black", "fmt: off", "conventions"),
        (6, "isort", "isort: skip", "conventions"),
        (7, "pylint", "pylint: disable=r0801,too-many-branches", "quality"),
        (8, "ruff", "ruff: noqa: B006,SIM102", "quality"),
        (9, "flake8", "noqa: E203,E501", "conventions"),
        (9, "black", "fmt: skip", "conventions"),
    ]
    # A file that does not tokenize is read line by line, each comment once.
    assert q.find_suppressions("def broken(:\n    x  # noqa\n") == [(2, "flake8", "noqa", "conventions")]
    assert q.find_suppressions("# a comment about noqa-free code\nx = 1\n") == []


def test_analysis_script_embeds_the_suppression_scanner():
    assert q.ANALYSIS_SCRIPT.startswith("def find_suppressions(text):")
    namespace: dict = {}
    exec(compile(q.ANALYSIS_SCRIPT.split("\nimport json, os, re, subprocess, sys")[0], "scanner", "exec"), namespace)
    assert namespace["find_suppressions"](SUPPRESSED) == q.find_suppressions(SUPPRESSED)


def test_an_added_suppression_is_a_new_finding():
    before = [_finding(tool="flake8", code="suppression", message="# noqa: F401", line=3)]
    after = [_finding(tool="flake8", code="suppression", message="# noqa: F401", line=5),
             _finding(tool="black", code="suppression", message="# fmt: off", line=9)]
    assert [f["message"] for f in q.new_findings(before, after)] == ["# fmt: off"]
