"""Fetch the public inputs of a task: `py3.txt` and the history-free source archive."""

from __future__ import annotations

import hashlib
import os
import shlex
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from agent_evaluation.dataset import PublicTask
from agent_evaluation.images import GUEST_WORKSPACE

REQUIREMENTS_URL = "https://raw.githubusercontent.com/{repo}/{commit}/tests/requirements/py3.txt"
ARCHIVE_URL = "https://github.com/{repo}/archive/{commit}.tar.gz"
REQUIREMENTS_MAX_BYTES = 1024 * 1024
ARCHIVE_MAX_BYTES = 256 * 1024 * 1024
FETCH_TIMEOUT = 120
GUEST_ARCHIVE = "/tmp/source.tar.gz"  # where the archive is copied in each microVM

Fetch = Callable[[str, int], bytes]


class SourceError(RuntimeError):
    """A source could not be fetched, or does not match what was recorded."""


def http_fetch(url: str, max_bytes: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "agent-evaluation"})
    with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT) as response:
        data = response.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise SourceError(f"{url}: larger than {max_bytes} bytes")
    return data


@dataclass(frozen=True)
class Requirements:
    sha256: str
    context: Path  # build context containing tests/requirements/py3.txt


def fetch_requirements(task: PublicTask, var: Path, fetch: Fetch = http_fetch) -> Requirements:
    """`tests/requirements/py3.txt` at `base_commit`, cached per commit and per content hash."""
    cached = var / "requirements" / f"{task.base_commit}.txt"
    if cached.is_file():
        data = cached.read_bytes()
    else:
        data = fetch(REQUIREMENTS_URL.format(repo=task.repo, commit=task.base_commit), REQUIREMENTS_MAX_BYTES)
        _atomic_write(cached, data)
    digest = hashlib.sha256(data).hexdigest()
    context = var / "contexts" / digest
    target = context / "tests" / "requirements" / "py3.txt"
    if not target.is_file():
        _atomic_write(target, data)
    return Requirements(sha256=digest, context=context)


def download_source(task: PublicTask, var: Path, fetch: Fetch = http_fetch) -> Path:
    """The source archive at `base_commit`, without history. Its sha256 is recorded on
    first download and every later use is checked against the record."""
    archive = var / "sources" / f"{task.base_commit}.tar.gz"
    record = archive.with_name(archive.name + ".sha256")
    if not archive.is_file():
        data = fetch(ARCHIVE_URL.format(repo=task.repo, commit=task.base_commit), ARCHIVE_MAX_BYTES)
        digest = hashlib.sha256(data).hexdigest()
        if record.is_file() and record.read_text().strip() != digest:
            raise SourceError(f"{archive}: downloaded sha256 {digest} does not match the record")
        _atomic_write(archive, data)
        if not record.is_file():
            _atomic_write(record, f"{digest}\n".encode())
        return archive
    digest = _file_sha256(archive)
    if not record.is_file():
        raise SourceError(f"{archive}: no sha256 record; delete the archive to download it again")
    if record.read_text().strip() != digest:
        raise SourceError(f"{archive}: sha256 {digest} does not match the record")
    return archive


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def provision_script(base_commit: str) -> str:
    """Unpack the history-free source into the workspace and make one base commit."""
    message = shlex.quote(f"Base {base_commit}")
    return (
        f"tar -xzf {GUEST_ARCHIVE} -C {GUEST_WORKSPACE} --strip-components=1"
        " && git init -q"
        " && git add -A"
        # The commit adds ~10,000 loose objects, over gc.auto (6,700), so git would start
        # `gc --auto` in the background and the `git gc` below would fail on its lock.
        # Disable automatic maintenance for the commit and pack in the foreground instead.
        " && git -c user.name=benchmark -c user.email=benchmark@invalid"
        f" -c gc.auto=0 -c maintenance.auto=false commit -qm {message}"
        " && git gc -q"
    )
