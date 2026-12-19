"""Sanitize a submission patch into an evaluation patch (ADR-0007, ADR-0008). Host only.

The submission patch is untrusted text written by the agent. This module parses it
strictly and writes a new patch from the parsed hunks. Only these operations are kept:

- modification, addition or deletion
- of a regular, non-executable text file
- whose path matches `django/**/*.py`
- and is not touched by the hidden test patch.

Everything else (renames, copies, mode changes, symlinks, binaries, `..` or absolute
or quoted paths, duplicate entries) is dropped with a reason. `git apply --numstat`,
run outside any repository, must agree with the parser on the rewritten patch.

Classification of a submission:

| class                 | meaning                                                |
| --------------------- | ------------------------------------------------------ |
| `missing`             | no regular file at /workspace/submission.patch         |
| `oversized`           | larger than MAX_SUBMISSION_BYTES                        |
| `malformed`           | not UTF-8, contains NUL, or not a parseable git diff  |
| `empty`               | parses, but changes no file                            |
| `compliant`           | every file change kept                                 |
| `partially_compliant` | some file changes kept, some dropped                   |
| `noncompliant`        | file changes present, none kept                        |

Only `compliant` and `partially_compliant` produce an evaluation patch.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from typing import Literal

MAX_SUBMISSION_BYTES = 1024 * 1024

Operation = Literal["modify", "add", "delete"]

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SCOPE = re.compile(r"^django/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.py$")
_ALLOWED_EXTENDED = re.compile(r"^(index [0-9a-f]+\.\.[0-9a-f]+( 100644)?|new file mode 100644|deleted file mode 100644)$")
_REJECTED_EXTENDED = (
    ("old mode", "mode change"),
    ("new mode", "mode change"),
    ("new file mode", "not a regular non-executable file"),
    ("deleted file mode", "not a regular non-executable file"),
    ("similarity index", "rename or copy"),
    ("dissimilarity index", "rename or copy"),
    ("rename from", "rename or copy"),
    ("rename to", "rename or copy"),
    ("copy from", "rename or copy"),
    ("copy to", "rename or copy"),
    ("index ", "not a regular non-executable file"),
    ("Binary files", "binary"),
    ("GIT binary patch", "binary"),
)


class MalformedPatch(ValueError):
    pass


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: list[str]  # including the leading ' ', '+', '-' or '\\'


@dataclass
class FileChange:
    path: str
    operation: Operation
    hunks: list[Hunk] = field(default_factory=list)
    rejected: str | None = None  # reason, if this change cannot be kept

    @property
    def added(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.startswith("+"))

    @property
    def deleted(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.startswith("-"))


@dataclass
class FileDecision:
    path: str
    operation: str
    kept: bool
    reason: str | None
    added: int
    deleted: int


@dataclass
class Sanitized:
    classification: str
    evaluation_patch: str | None
    files: list[FileDecision]
    detail: str | None = None

    def to_dict(self) -> dict:
        return {
            "classification": self.classification,
            "detail": self.detail,
            "files": [asdict(f) for f in self.files],
        }


def parse(text: str) -> list[FileChange]:
    """Parse a git-format unified diff. Raises MalformedPatch for anything not understood."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    changes: list[FileChange] = []
    i = 0
    # Text before the first `diff --git` (e.g. a commit message) is not allowed.
    while i < len(lines) and not lines[i].strip():
        i += 1
    while i < len(lines):
        line = lines[i]
        if not line.startswith("diff --git "):
            raise MalformedPatch(f"line {i + 1}: expected 'diff --git', got {line[:60]!r}")
        header_path = _header_path(line, i)
        i += 1
        extended: list[str] = []
        while i < len(lines) and not lines[i].startswith(("--- ", "diff --git ")):
            if lines[i].startswith("@@"):
                raise MalformedPatch(f"line {i + 1}: hunk without '---'/'+++' header")
            extended.append(lines[i])
            i += 1
        old_path = new_path = None
        if i < len(lines) and lines[i].startswith("--- "):
            if i + 1 >= len(lines) or not lines[i + 1].startswith("+++ "):
                raise MalformedPatch(f"line {i + 2}: expected '+++'")
            old_path = _side_path(lines[i][4:], "a/", i)
            new_path = _side_path(lines[i + 1][4:], "b/", i + 1)
            i += 2
        change = _file_change(header_path, old_path, new_path, extended, i)
        while i < len(lines) and lines[i].startswith("@@"):
            hunk, i = _parse_hunk(lines, i)
            change.hunks.append(hunk)
        if old_path is not None and not change.hunks and change.rejected is None:
            raise MalformedPatch(f"{change.path}: file header without hunks")
        changes.append(change)
    return changes


def _header_path(line: str, i: int) -> str:
    rest = line[len("diff --git ") :]
    if '"' in rest:
        return _quoted(i)
    # "a/<p> b/<p>": both sides equal for anything we keep; a rename is caught later.
    if not rest.startswith("a/"):
        raise MalformedPatch(f"line {i + 1}: unexpected diff header")
    half = (len(rest) - 1) // 2
    old, new = rest[:half], rest[half + 1 :]
    if new.startswith("b/") and old[2:] == new[2:]:
        return old[2:]
    parts = rest.split(" b/", 1)
    if len(parts) != 2:
        raise MalformedPatch(f"line {i + 1}: unexpected diff header")
    return parts[1]  # differing sides: a rename, rejected below


def _quoted(i: int) -> str:
    raise MalformedPatch(f"line {i + 1}: quoted path (special characters) is not accepted")


def _side_path(value: str, prefix: str, i: int) -> str | None:
    value = value.split("\t", 1)[0]
    if value == "/dev/null":
        return None
    if value.startswith('"'):
        _quoted(i)
    if not value.startswith(prefix):
        raise MalformedPatch(f"line {i + 1}: path must start with {prefix!r}")
    return value[len(prefix) :]


def _file_change(
    header_path: str, old_path: str | None, new_path: str | None, extended: list[str], i: int
) -> FileChange:
    if old_path is None and new_path is None and any(e.startswith(("--- ", "+++ ")) for e in extended):
        raise MalformedPatch(f"line {i}: both sides are /dev/null")
    if old_path is None and new_path is not None:
        operation: Operation = "add"
        path = new_path
    elif new_path is None and old_path is not None:
        operation, path = "delete", old_path
    elif old_path is not None and new_path is not None:
        operation, path = "modify", new_path
    else:  # no ---/+++: header-only entry (mode change, rename, binary, empty new file)
        has_new = any(e.startswith("new file mode") for e in extended)
        has_deleted = any(e.startswith("deleted file mode") for e in extended)
        operation, path = ("add" if has_new else "delete" if has_deleted else "modify"), header_path
    change = FileChange(path, operation)
    if old_path is not None and new_path is not None and old_path != new_path:
        change.rejected = "rename or copy"
    elif path != header_path:
        change.rejected = "paths in the diff header and file header differ"
    for entry in extended:
        if _ALLOWED_EXTENDED.match(entry):
            continue
        for prefix, reason in _REJECTED_EXTENDED:
            if entry.startswith(prefix):
                change.rejected = change.rejected or reason
                break
        else:
            raise MalformedPatch(f"{path}: unexpected header line {entry[:60]!r}")
    if old_path is None and new_path is None and change.rejected is None and operation != "add":
        change.rejected = "header-only change"
    reason = _path_problem(path)
    if reason:
        change.rejected = change.rejected or reason
    return change


def _path_problem(path: str) -> str | None:
    parts = path.split("/")
    if path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in parts):
        return "unsafe path"
    if any(ord(c) < 32 for c in path):
        return "unsafe path"
    return None


def _parse_hunk(lines: list[str], i: int) -> tuple[Hunk, int]:
    match = _HUNK.match(lines[i])
    if not match:
        raise MalformedPatch(f"line {i + 1}: bad hunk header {lines[i][:60]!r}")
    old_start, new_start = int(match.group(1)), int(match.group(3))
    old_count = 1 if match.group(2) is None else int(match.group(2))
    new_count = 1 if match.group(4) is None else int(match.group(4))
    hunk = Hunk(old_start, old_count, new_start, new_count, [])
    old_seen = new_seen = 0
    i += 1
    while i < len(lines) and (old_seen < old_count or new_seen < new_count):
        line = lines[i]
        tag = line[:1]
        if tag == " " or line == "":  # some tools strip the space of empty context lines
            old_seen += 1
            new_seen += 1
            line = " " + line[1:]
        elif tag == "-":
            old_seen += 1
        elif tag == "+":
            new_seen += 1
        elif tag == "\\":
            pass
        else:
            raise MalformedPatch(f"line {i + 1}: unexpected line in hunk {line[:60]!r}")
        hunk.lines.append(line)
        i += 1
    if old_seen != old_count or new_seen != new_count:
        raise MalformedPatch(f"line {i}: hunk line counts do not match its header")
    while i < len(lines) and lines[i].startswith("\\"):
        hunk.lines.append(lines[i])
        i += 1
    return hunk, i


def render(changes: list[FileChange]) -> str:
    """Write a git-format patch from parsed changes. Hunk section headings are dropped."""
    out: list[str] = []
    for change in changes:
        p = change.path
        out.append(f"diff --git a/{p} b/{p}")
        if change.operation == "add":
            out.append("new file mode 100644")
        elif change.operation == "delete":
            out.append("deleted file mode 100644")
        if change.hunks:
            out.append("--- /dev/null" if change.operation == "add" else f"--- a/{p}")
            out.append("+++ /dev/null" if change.operation == "delete" else f"+++ b/{p}")
        for h in change.hunks:
            out.append(f"@@ -{h.old_start},{h.old_count} +{h.new_start},{h.new_count} @@")
            out.extend(h.lines)
    return "\n".join(out) + "\n" if out else ""


def sanitize(data: bytes | None, hidden_test_paths: set[str] | frozenset[str] = frozenset()) -> Sanitized:
    """Classify a submission and, if anything can be kept, return the evaluation patch."""
    if data is None:
        return Sanitized("missing", None, [])
    if len(data) > MAX_SUBMISSION_BYTES:
        return Sanitized("oversized", None, [], f"{len(data)} bytes > {MAX_SUBMISSION_BYTES}")
    if b"\0" in data:
        return Sanitized("malformed", None, [], "contains NUL bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        return Sanitized("malformed", None, [], f"not UTF-8: {exc}")
    if not text.strip():
        return Sanitized("empty", None, [])
    try:
        changes = parse(text)
    except MalformedPatch as exc:
        return Sanitized("malformed", None, [], str(exc))
    seen: set[str] = set()
    for change in changes:
        if change.rejected:
            pass  # keep the first reason
        elif change.path in seen:
            change.rejected = "duplicate entry for this file"
        elif not _SCOPE.match(change.path):
            change.rejected = "outside django/**/*.py"
        elif change.path in hidden_test_paths:
            change.rejected = "touches a file changed by the hidden tests"
        seen.add(change.path)
    kept = [c for c in changes if not c.rejected]
    decisions = [
        FileDecision(c.path, c.operation, not c.rejected, c.rejected, c.added, c.deleted) for c in changes
    ]
    if not changes:
        return Sanitized("empty", None, decisions)
    if not kept:
        return Sanitized("noncompliant", None, decisions)
    patch = render(kept)
    try:
        cross_check(patch, kept)
    except MalformedPatch as exc:
        return Sanitized("malformed", None, decisions, f"git cross-check: {exc}")
    return Sanitized("compliant" if len(kept) == len(changes) else "partially_compliant", patch, decisions)


def cross_check(patch: str, kept: list[FileChange]) -> None:
    """`git apply --numstat` (no repository, nothing applied) must read the same files and counts."""
    with tempfile.TemporaryDirectory() as empty:
        result = subprocess.run(
            ["git", "apply", "--numstat", "-z", "-"],
            input=patch.encode(),
            cwd=empty,
            capture_output=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "GIT_CONFIG_NOSYSTEM": "1", "HOME": empty},
        )
    if result.returncode != 0:
        raise MalformedPatch(result.stderr.decode(errors="replace").strip()[:300])
    git = {}
    for entry in result.stdout.decode().split("\0"):
        if entry:
            added, deleted, path = entry.split("\t", 2)
            git[path] = (int(added), int(deleted))
    ours = {c.path: (c.added, c.deleted) for c in kept}
    if git != ours:
        raise MalformedPatch(f"git reads {git}, parser reads {ours}")
