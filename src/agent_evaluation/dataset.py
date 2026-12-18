"""Load and validate benchmark instances from a JSONL dataset (ADR-0002)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

MAX_LINE_BYTES = 16 * 1024 * 1024

_INSTANCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_TAG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*:[A-Za-z0-9_][A-Za-z0-9_.-]*$")
_DIFF_HEADER = re.compile(r"^diff --git a/(\S+) b/(\S+)$", re.MULTILINE)

_STRING_FIELDS = (
    "instance_id",
    "repo",
    "base_commit",
    "problem_statement",
    "version",
    "python_version",
    "requirements_cutoff",
    "base_image",
    "issue_url",
    "pr_url",
    "patch",
    "test_patch",
    "created_at",
)
_LIST_FIELDS = ("FAIL_TO_PASS", "PASS_TO_PASS")


class DatasetError(ValueError):
    """The dataset file or one of its rows is invalid."""


@dataclass(frozen=True)
class PublicTask:
    """The only instance fields allowed to leave the host for the agent guest."""

    instance_id: str
    repo: str
    base_commit: str
    base_image: str
    requirements_cutoff: str
    problem_statement: str


@dataclass(frozen=True)
class Instance:
    """A complete benchmark row. Privileged fields stay on the host."""

    instance_id: str
    repo: str
    issue_id: int
    base_commit: str
    problem_statement: str
    version: str
    python_version: str
    requirements_cutoff: str
    base_image: str
    issue_url: str
    pr_url: str
    patch: str
    test_patch: str
    created_at: str
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...]

    def public_task(self) -> PublicTask:
        return PublicTask(
            instance_id=self.instance_id,
            repo=self.repo,
            base_commit=self.base_commit,
            base_image=self.base_image,
            requirements_cutoff=self.requirements_cutoff,
            problem_statement=self.problem_statement,
        )

    @property
    def test_ids(self) -> tuple[str, ...]:
        return self.fail_to_pass + self.pass_to_pass

    def test_patch_paths(self) -> tuple[str, ...]:
        """Paths touched by the hidden test patch, which a candidate may not change."""
        return patch_paths(self.test_patch)


@dataclass(frozen=True)
class Dataset:
    path: Path
    sha256: str
    instances: tuple[Instance, ...]

    def get(self, instance_id: str) -> Instance:
        for instance in self.instances:
            if instance.instance_id == instance_id:
                return instance
        raise DatasetError(f"instance {instance_id!r} not found in {self.path}")


def patch_paths(patch: str) -> tuple[str, ...]:
    """Return every path named on either side of the patch's `diff --git` headers."""
    paths: dict[str, None] = {}
    for old, new in _DIFF_HEADER.findall(patch):
        paths[old] = None
        paths[new] = None
    return tuple(paths)


def load_dataset(path: Path) -> Dataset:
    data = path.read_bytes()
    instances: list[Instance] = []
    seen: set[str] = set()
    for number, raw in enumerate(data.splitlines(), start=1):
        if not raw.strip():
            continue
        if len(raw) > MAX_LINE_BYTES:
            raise DatasetError(f"{path}:{number}: line exceeds {MAX_LINE_BYTES} bytes")
        try:
            row = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DatasetError(f"{path}:{number}: invalid JSON: {exc}") from exc
        instance = _parse_row(row, f"{path}:{number}")
        if instance.instance_id in seen:
            raise DatasetError(f"{path}:{number}: duplicate instance_id {instance.instance_id!r}")
        seen.add(instance.instance_id)
        instances.append(instance)
    if not instances:
        raise DatasetError(f"{path}: no instances")
    return Dataset(path=path, sha256=hashlib.sha256(data).hexdigest(), instances=tuple(instances))


def _parse_row(row: object, where: str) -> Instance:
    if not isinstance(row, dict):
        raise DatasetError(f"{where}: row is not a JSON object")
    for field in _STRING_FIELDS:
        if not isinstance(row.get(field), str):
            raise DatasetError(f"{where}: field {field!r} must be a string")
    if not isinstance(row.get("issue_id"), int) or isinstance(row.get("issue_id"), bool):
        raise DatasetError(f"{where}: field 'issue_id' must be an integer")
    for field in _LIST_FIELDS:
        value = row.get(field)
        if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
            raise DatasetError(f"{where}: field {field!r} must be a list of non-empty strings")

    if not _INSTANCE_ID.match(row["instance_id"]):
        raise DatasetError(f"{where}: unsafe instance_id {row['instance_id']!r}")
    if not _COMMIT.match(row["base_commit"]):
        raise DatasetError(f"{where}: base_commit must be a 40-character lowercase hex SHA")
    if not _IMAGE_TAG.match(row["base_image"]):
        raise DatasetError(f"{where}: base_image must be an exact name:tag")
    try:
        datetime.fromisoformat(row["requirements_cutoff"])
    except ValueError as exc:
        raise DatasetError(f"{where}: requirements_cutoff is not an ISO 8601 timestamp") from exc
    if not row["FAIL_TO_PASS"]:
        raise DatasetError(f"{where}: FAIL_TO_PASS is empty")
    if not row["test_patch"].strip():
        raise DatasetError(f"{where}: test_patch is empty")

    return Instance(
        instance_id=row["instance_id"],
        repo=row["repo"],
        issue_id=row["issue_id"],
        base_commit=row["base_commit"],
        problem_statement=row["problem_statement"],
        version=row["version"],
        python_version=row["python_version"],
        requirements_cutoff=row["requirements_cutoff"],
        base_image=row["base_image"],
        issue_url=row["issue_url"],
        pr_url=row["pr_url"],
        patch=row["patch"],
        test_patch=row["test_patch"],
        created_at=row["created_at"],
        fail_to_pass=tuple(row["FAIL_TO_PASS"]),
        pass_to_pass=tuple(row["PASS_TO_PASS"]),
    )
