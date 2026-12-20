"""Code quality and repository conventions of an evaluation patch (ADR-0011).

Measured in the evaluation microVM during `grade`, on the Python files the evaluation
patch touches, once before the patch is applied and once after. Only what the patch
newly introduces counts:

- repository conventions: the repository's own linters with its own configuration
  (black, isort and flake8, read from `.flake8` and `pyproject.toml` in the checkout),
  at the versions pinned in `.pre-commit-config.yaml` at the task's base commit;
- both: comments the patch adds that silence a check (`# noqa`, `# fmt: off` or `skip`,
  `# isort: skip`, `# pylint: disable=`), counted with the tool they silence;
- code quality: checks the repository does not configure, at versions pinned here:
  ruff with a fixed rule set for likely bugs and needless complexity (style is left to
  flake8), radon for functions above a complexity threshold, and pylint's duplicate-code
  check against the touched files' sibling modules.

The tools live in their own virtual environment (/opt/quality) in an evaluation image
built on the environment image, so they cannot change the packages Django's tests run
with. They are installed when the image is built; the analysis runs offline. None of the
tools imports or runs the code it reads. Their output comes from a microVM that holds
candidate code, so the host caps and validates it before use.

Findings are matched before and after the patch by tool, file, code and message, not by
line number, because the patch moves lines. A finding is new if it appears more often
after the patch than before.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_evaluation.dataset import PublicTask
from agent_evaluation.sources import Fetch, SourceError, _atomic_write

QUALITY_REPOSITORY = "localhost/django-bench-eval"
QUALITY_ENV = "/opt/quality"
PRECOMMIT_URL = "https://raw.githubusercontent.com/{repo}/{commit}/.pre-commit-config.yaml"
PRECOMMIT_MAX_BYTES = 256 * 1024

# The repository's own linters: pre-commit repository -> package. Used when the pins
# cannot be read from the base commit.
CONVENTION_REPOS = {
    "black": ("psf/black-pre-commit-mirror", "psf/black"),
    "isort": ("pycqa/isort",),
    "flake8": ("pycqa/flake8",),
}
DEFAULT_CONVENTION_VERSIONS = {"black": "26.12.0", "isort": "9.0.2", "flake8": "7.5.0"}
# The framework's own quality tools.
QUALITY_VERSIONS = {"ruff": "0.17.8", "radon": "6.0.1", "pylint": "4.2.0"}
# As for Django's test dependencies (benchmarks/Dockerfile): pip installs only what was on
# PyPI at this time, so the tools' own dependencies (pylint's astroid, for example) are the
# same on every rebuild. It must be later than every tool version above and every pin a
# base commit can name; a later pin fails the image build. Move it deliberately (ADR-0016).
QUALITY_CUTOFF = "2026-12-18T00:00:00Z"
QUALITY_PIP = "26.3.1"  # the first pip with --uploaded-prior-to is 26.3, as in benchmarks/Dockerfile
# Ruff rules for likely bugs and needless complexity. Style (E, W) and pyflakes (F) are
# flake8's, so they count as conventions, not twice.
RUFF_SELECT = ("B", "C4", "SIM", "PERF", "PLE", "PLW")
COMPLEXITY_THRESHOLD = 10  # radon rank C and worse
DUPLICATE_MIN_LINES = 6
MAX_SIBLINGS = 200
TOOL_TIMEOUT = 300
MAX_OUTPUT_BYTES = 4 * 1024 * 1024
MAX_FINDINGS = 2000
MAX_RECORDED_FINDINGS = 50

CATEGORIES = {"conventions": "repository_conventions", "quality": "code_quality"}
_VERSION = re.compile(r"^[0-9]+(\.[0-9]+)*([.-]?[A-Za-z0-9]+)*$")


class QualityError(RuntimeError):
    """The analysis could not run, or its output is not usable."""


@dataclass(frozen=True)
class QualityTools:
    conventions: dict[str, str]  # black, isort, flake8 -> version
    source: str  # where the convention versions came from

    @property
    def versions(self) -> dict[str, str]:
        return {**self.conventions, **QUALITY_VERSIONS}

    @property
    def key(self) -> str:
        text = json.dumps(
            {"versions": self.versions, "ruff": RUFF_SELECT, "cutoff": QUALITY_CUTOFF, "pip": QUALITY_PIP},
            sort_keys=True,
        )
        return hashlib.sha256(text.encode()).hexdigest()[:12]

    def describe(self) -> dict[str, Any]:
        return {"versions": self.versions, "conventions_from": self.source, "uploaded_prior_to": QUALITY_CUTOFF}


def parse_precommit(text: str) -> dict[str, str]:
    """black/isort/flake8 versions from a .pre-commit-config.yaml (only `repo:` and `rev:`)."""
    found: dict[str, str] = {}
    repo: str | None = None
    for line in text.splitlines():
        stripped = line.strip().lstrip("-").strip()
        if stripped.startswith("repo:"):
            repo = stripped.split(":", 1)[1].strip().strip("'\"").lower().rstrip("/")
        elif stripped.startswith("rev:") and repo:
            rev = stripped.split(":", 1)[1].strip().strip("'\"")
            rev = rev[1:] if rev.startswith("v") else rev
            for tool, names in CONVENTION_REPOS.items():
                if any(repo.endswith("/" + name) or repo.endswith(name) for name in names) and _VERSION.match(rev):
                    found.setdefault(tool, rev)
            repo = None
    return found


def quality_tools(task: PublicTask, var: Path, fetch: Fetch) -> QualityTools:
    """The tools for a task: the base commit's pinned linters, else the defaults."""
    cached = var / "precommit" / f"{task.base_commit}.yaml"
    try:
        if cached.is_file():
            data = cached.read_bytes()
        else:
            data = fetch(PRECOMMIT_URL.format(repo=task.repo, commit=task.base_commit), PRECOMMIT_MAX_BYTES)
            _atomic_write(cached, data)
        pinned = parse_precommit(data.decode("utf-8", errors="replace"))
    except (OSError, SourceError, ValueError):
        pinned = {}
    if set(pinned) == set(CONVENTION_REPOS):
        return QualityTools(dict(sorted(pinned.items())), f".pre-commit-config.yaml at {task.base_commit}")
    merged = {**DEFAULT_CONVENTION_VERSIONS, **pinned}
    missing = ", ".join(sorted(set(CONVENTION_REPOS) - set(pinned)))
    return QualityTools(dict(sorted(merged.items())), f"framework defaults for {missing}")


def quality_tag(env_key: str, tools: QualityTools) -> str:
    return f"{QUALITY_REPOSITORY}:{env_key}-{tools.key}"


def render_quality_dockerfile(env_tag: str, tools: QualityTools) -> str:
    packages = " ".join(f"{name}=={version}" for name, version in tools.versions.items())
    return "\n".join([
        "# Generated by agent_evaluation.quality: the environment image plus the analysis tools,",
        "# in their own virtual environment so Django's test environment is unchanged.",
        f"FROM {env_tag}",
        "USER root",
        f"RUN python -m venv {QUALITY_ENV} \\",
        f" && {QUALITY_ENV}/bin/pip install --no-cache-dir --disable-pip-version-check pip=={QUALITY_PIP} \\",
        f" && {QUALITY_ENV}/bin/pip install --no-cache-dir --disable-pip-version-check \\",
        f"      --uploaded-prior-to={QUALITY_CUTOFF} {packages} \\",
        f" && {QUALITY_ENV}/bin/pip freeze > /etc/quality-packages.txt",
        "USER bench",
        "",
    ])


def find_suppressions(text):
    """Comments that silence a check: (line, tool, directive, category), in file order.

    Runs on the host in tests and, embedded in ANALYSIS_SCRIPT, in the evaluation microVM;
    so it uses only the standard library and no names from this module. Only comment
    tokens are read, so a directive inside a string does not count. A file that does not
    tokenize (a syntax error, already a finding) is read line by line instead.
    """
    import io
    import re as _re
    import tokenize

    patterns = (
        # As the tools read them: the directive right after a `#`; a comment may hold several.
        # flake8 and ruff: `# noqa`, `# noqa: E501,F401`, file-wide `# flake8: noqa`, `# ruff: noqa`
        (_re.compile(r"#\s*(?:(flake8|ruff)\s*:\s*)?noqa\b(?:\s*:\s*([A-Z]+[0-9]+(?:[\s,]+[A-Z]+[0-9]+)*))?",
                     _re.IGNORECASE), "noqa"),
        (_re.compile(r"#\s*fmt\s*:\s*(off|skip)\b", _re.IGNORECASE), "black"),
        (_re.compile(r"#\s*isort\s*:\s*(skip_file|skip|off)\b", _re.IGNORECASE), "isort"),
        (_re.compile(r"#\s*pylint\s*:\s*(disable(?:-next)?)\s*=\s*([\w\-]+(?:\s*,\s*[\w\-]+)*)",
                     _re.IGNORECASE), "pylint"),
    )

    try:
        comments = [(t.start[0], t.string) for t in tokenize.generate_tokens(io.StringIO(text).readline)
                    if t.type == tokenize.COMMENT]
    except (tokenize.TokenError, SyntaxError):  # IndentationError is a SyntaxError
        comments = [(number, line[line.index("#"):]) for number, line in enumerate(text.splitlines(), start=1)
                    if "#" in line]

    found = []
    for number, comment in comments:
        for pattern, tool in patterns:
            for match in pattern.finditer(comment):
                if tool == "noqa":
                    scope = (match.group(1) or "").lower()
                    codes = sorted(set(_re.split(r"[\s,]+", match.group(2).upper()))) if match.group(2) else []
                    directive = (f"{scope}: noqa" if scope else "noqa") + (f": {','.join(codes)}" if codes else "")
                    # A bare or flake8 noqa silences the repository's linters; ruff's, ours.
                    found.append((number, "ruff" if scope == "ruff" else "flake8", directive,
                                  "quality" if scope == "ruff" else "conventions"))
                elif tool == "pylint":
                    names = sorted({n.strip().lower() for n in match.group(2).split(",") if n.strip()})
                    found.append((number, "pylint", f"pylint: {match.group(1).lower()}={','.join(names)}",
                                  "quality"))
                else:
                    found.append((number, tool, f"{tool if tool == 'isort' else 'fmt'}: {match.group(1).lower()}",
                                  "conventions"))
    return found


# Runs in the evaluation microVM with /opt/quality/bin/python, in /workspace, offline.
# Reads its settings as JSON on stdin and prints its findings as JSON on stdout.
_ANALYSIS_MAIN = r'''
import json, os, re, subprocess, sys

cfg = json.load(sys.stdin)
BIN = cfg["bin"]
files = [f for f in cfg["files"] if os.path.isfile(f)]
out = {"files": files, "tools": {}, "findings": []}


def add(category, tool, path, code, message, line=None, value=None):
    out["findings"].append({"category": category, "tool": tool, "path": os.path.relpath(path),
                            "code": str(code), "message": str(message)[:300], "line": line, "value": value})


def run(name, args, ok=(0, 1)):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=cfg["timeout"])
    except Exception as exc:
        out["tools"][name] = {"error": f"{type(exc).__name__}: {exc}"[:500]}
        return None
    out["tools"][name] = {"exit": proc.returncode}
    if proc.returncode not in ok:
        out["tools"][name]["error"] = (proc.stderr or proc.stdout)[-500:]
    return proc


if files:
    # A suppression the patch adds is a finding: it hides what the tools would report.
    for path in files:
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError as exc:
            out["tools"]["suppressions"] = {"error": f"{path}: {exc}"[:500]}
            continue
        for line, tool, directive, category in find_suppressions(text):
            add(category, tool, path, "suppression", f"# {directive}", line)

    proc = run("flake8", [f"{BIN}/flake8", "--format=%(path)s::%(row)d::%(code)s::%(text)s", *files])
    for line in (proc.stdout if proc else "").splitlines():
        parts = line.split("::", 3)
        if len(parts) == 4:
            add("conventions", "flake8", parts[0], parts[2], parts[3], int(parts[1]) if parts[1].isdigit() else None)

    # black exits 123 when it cannot parse a file; that is a finding, not a tool failure.
    proc = run("black", [f"{BIN}/black", "--check", *files], ok=(0, 1, 123))
    for line in (proc.stderr if proc else "").splitlines():
        match = re.match(r"would reformat (.+)$", line.strip())
        if match:
            add("conventions", "black", match.group(1), "format", "would reformat this file")
        match = re.match(r"error: cannot format (.+?): ", line.strip())
        if match:
            add("conventions", "black", match.group(1), "parse", "cannot parse this file")

    proc = run("isort", [f"{BIN}/isort", "--check-only", *files])
    for line in ((proc.stderr + proc.stdout) if proc else "").splitlines():
        match = re.match(r"ERROR: (.+?) Imports are incorrectly sorted", line.strip())
        if match:
            add("conventions", "isort", match.group(1), "imports", "imports are incorrectly sorted or formatted")

    proc = run("ruff", [f"{BIN}/ruff", "check", "--isolated", "--no-cache", "--select", ",".join(cfg["ruff_select"]),
                        "--output-format", "json", *files])
    try:
        for item in json.loads(proc.stdout) if proc and proc.stdout.strip() else []:
            add("quality", "ruff", item.get("filename", ""), item.get("code"), item.get("message", ""),
                (item.get("location") or {}).get("row"))
    except ValueError:
        out["tools"]["ruff"]["error"] = "unreadable output"

    proc = run("radon", [f"{BIN}/radon", "cc", "--json", *files], ok=(0,))
    try:
        blocks = json.loads(proc.stdout) if proc and proc.stdout.strip() else {}
        for path, items in blocks.items():
            for item in items if isinstance(items, list) else []:
                if item.get("complexity", 0) > cfg["complexity"]:
                    name = ".".join(p for p in (item.get("classname"), item.get("name")) if p)
                    add("quality", "radon", path, "complexity", f"{name} is above complexity {cfg['complexity']}",
                        item.get("lineno"), item["complexity"])
    except ValueError:
        out["tools"]["radon"]["error"] = "unreadable output"

    touched = {os.path.relpath(f) for f in files}
    siblings = sorted({os.path.join(os.path.dirname(f), name) for f in files
                       for name in os.listdir(os.path.dirname(f) or ".") if name.endswith(".py")})[: cfg["max_siblings"]]
    proc = run("pylint", [f"{BIN}/pylint", "--rcfile=/dev/null", "--disable=all", "--enable=duplicate-code",
                          f"--min-similarity-lines={cfg['duplicate_lines']}", "--score=n", "--persistent=n",
                          # Docstring stripping misreads a line starting with \"\"\" that closes another
                          # string (as in django/utils/text.py) and then skips the rest of the file.
                          "--ignore-docstrings=n",
                          "--output-format=json", *sorted(set(siblings) | touched)], ok=range(0, 32))
    try:
        for item in json.loads(proc.stdout) if proc and proc.stdout.strip() else []:
            if item.get("message-id") != "R0801":
                continue
            text = item.get("message", "")
            # Modules are named by dotted path or by bare name, depending on packages.
            ranges = re.findall(r"==([\w.]+):\[(\d+):(\d+)\]", text)
            modules = sorted({module for module, _, _ in ranges})
            lines = max((int(end) - int(start) for _, start, end in ranges), default=0)
            for path in sorted(touched):
                dotted = path[:-3].replace("/", ".")
                if any(m == dotted or dotted.endswith("." + m) for m in modules):
                    add("quality", "pylint", path, "R0801",
                        f"similar lines shared by {' and '.join(modules)}", None, lines)
    except ValueError:
        out["tools"]["pylint"]["error"] = "unreadable output"

print(json.dumps(out))
'''
ANALYSIS_SCRIPT = inspect.getsource(find_suppressions) + _ANALYSIS_MAIN


def analysis_input(files: list[str]) -> bytes:
    return json.dumps({
        "bin": f"{QUALITY_ENV}/bin",
        "files": files,
        "timeout": TOOL_TIMEOUT,
        "ruff_select": list(RUFF_SELECT),
        "complexity": COMPLEXITY_THRESHOLD,
        "duplicate_lines": DUPLICATE_MIN_LINES,
        "max_siblings": MAX_SIBLINGS,
    }).encode()


def touched_python_files(paths: list[str]) -> list[str]:
    return sorted({p for p in paths if p.endswith(".py")})


def parse_analysis(stdout: str) -> dict[str, Any]:
    """Validate the untrusted analysis output: size, shape and the fields kept."""
    if len(stdout.encode()) > MAX_OUTPUT_BYTES:
        raise QualityError(f"analysis output larger than {MAX_OUTPUT_BYTES} bytes")
    try:
        data = json.loads(stdout.strip().splitlines()[-1] if stdout.strip() else "")
    except (ValueError, IndexError) as exc:
        raise QualityError("analysis output is not JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise QualityError("analysis output has no findings list")
    findings = []
    for item in data["findings"][:MAX_FINDINGS]:
        if not isinstance(item, dict) or item.get("category") not in CATEGORIES:
            continue
        line, value = item.get("line"), item.get("value")
        findings.append({
            "category": item["category"],
            "tool": str(item.get("tool", ""))[:20],
            "path": str(item.get("path", ""))[:300],
            "code": str(item.get("code", ""))[:40],
            "message": str(item.get("message", ""))[:300],
            "line": line if isinstance(line, int) and not isinstance(line, bool) else None,
            # a measure (complexity, duplicated lines): a matched finding is new if it grew
            "value": value if isinstance(value, int) and not isinstance(value, bool) else None,
        })
    tools = data.get("tools") if isinstance(data.get("tools"), dict) else {}
    errors = {
        str(name)[:20]: str(info.get("error"))[:500]
        for name, info in tools.items()
        if isinstance(info, dict) and info.get("error")
    }
    return {"findings": findings, "errors": errors, "truncated": len(data["findings"]) > MAX_FINDINGS}


def _key(finding: dict[str, Any]) -> tuple[str, str, str, str, str]:
    return finding["category"], finding["tool"], finding["path"], finding["code"], finding["message"]


def new_findings(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Findings after the patch beyond those before it, matched without line numbers.

    A matched finding with a value (complexity, duplicated lines) is new if the value grew,
    e.g. a function already above the complexity threshold that the patch made more complex.
    """
    remaining: dict[tuple[str, ...], list[int | None]] = {}
    for finding in before:
        remaining.setdefault(_key(finding), []).append(finding.get("value"))
    new = []
    for finding in after:
        values = remaining.get(_key(finding))
        if not values:
            new.append(finding)
            continue
        previous = values.pop(0)
        value = finding.get("value")
        if value is not None and previous is not None and value > previous:
            new.append({**finding, "before": previous})
    return new


def summarize(tools: QualityTools, files: list[str], before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """The `quality` record of an attempt."""
    new = new_findings(before["findings"], after["findings"])
    counts = Counter(f["category"] for f in new)
    errors = {**{f"before {k}": v for k, v in before["errors"].items()}, **{f"after {k}": v for k, v in after["errors"].items()}}
    return {
        "status": "error" if errors else "completed",
        "reason": "; ".join(f"{k}: {v}" for k, v in errors.items())[:1000] or None,
        "tools": tools.describe(),
        "files": files,
        "new": {component: counts.get(category, 0) for category, component in CATEGORIES.items()},
        "before": dict(Counter(f["category"] for f in before["findings"])),
        "after": dict(Counter(f["category"] for f in after["findings"])),
        "findings": new[:MAX_RECORDED_FINDINGS],
        "truncated": before["truncated"] or after["truncated"] or len(new) > MAX_RECORDED_FINDINGS,
    }


def quality_not_run(reason: str, tools: QualityTools | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"status": "not_run", "reason": reason}
    if tools is not None:
        record["tools"] = tools.describe()
    return record


def describe_finding(finding: dict[str, Any]) -> str:
    """`path:line` tool code message (value, and what it was before the patch)."""
    where = f"{finding.get('path')}" + (f":{finding['line']}" if finding.get("line") else "")
    text = f"`{where}` {finding.get('tool')} {finding.get('code')} {str(finding.get('message'))[:120]}"
    if finding.get("value") is not None:
        was = f", was {finding['before']}" if finding.get("before") is not None else ""
        text += f" ({finding['value']}{was})"
    return text


def describe_quality(quality: dict[str, Any]) -> str:
    if quality.get("status") != "completed":
        return f"{str(quality.get('status', 'not run')).replace('_', ' ')}: {str(quality.get('reason') or '')[:300]}"
    new = quality["new"]
    by_tool = Counter(f"{f['tool']} {f['code']}" for f in quality.get("findings", []))
    detail = f" ({', '.join(f'{k} ×{v}' for k, v in by_tool.most_common(4))})" if by_tool else ""
    return (f"conventions +{new['repository_conventions']}, code quality +{new['code_quality']} "
            f"new findings in {len(quality['files'])} file{'s' * (len(quality['files']) != 1)}{detail}")
