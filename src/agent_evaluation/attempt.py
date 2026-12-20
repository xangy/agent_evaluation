"""One agent attempt inside an execution microVM: prompt, run, collect (ADR-0006, ADR-0007).

The agent sees only the public task. It works in /workspace and must leave its
answer as /workspace/submission.patch. That file is the only thing taken from the
guest's filesystem: after the agent exits, every `bench` process is killed, the file
is checked (regular file, not a symlink, size) and snapshotted by root, and the
snapshot is copied to the host.

The agent's stdout and stderr are read as they arrive and written straight to
agent.stdout and agent.stderr on the host, so a run stopped at its deadline keeps
everything it printed until then.
"""

from __future__ import annotations

import asyncio
import hashlib
import shlex
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_evaluation.agents import AgentDefinition
from agent_evaluation.dataset import PublicTask
from agent_evaluation.images import GUEST_USER, GUEST_WORKSPACE
from agent_evaluation.sandbox import SandboxBackend, SandboxError
from agent_evaluation.submission import MAX_SUBMISSION_BYTES

GUEST_HOME = f"/home/{GUEST_USER}"
SUBMISSION_PATH = f"{GUEST_WORKSPACE}/submission.patch"
SNAPSHOT_PATH = "/root/submission.snapshot"
MAX_OUTPUT_BYTES = 32 * 1024 * 1024  # per stream; the rest is cut and noted
MAX_LAST_LINE = 500

TASK_TEMPLATE = """\
You are working in /workspace, a git repository with the source code of Django at
the commit where the issue below was reported. Resolve the issue by changing
Django's source code.

<issue>
{problem_statement}
</issue>

How to work:

- You may read the code, run commands and tests, and try several approaches.
- The test dependencies are installed. Run Django's tests from /workspace/tests, for example:
      cd /workspace/tests && PYTHONPATH=.. python runtests.py <app_label or test.module>
- There is no network access apart from your model API. Do not try to install packages.
- You may add or change tests while you work, but only changes to Python files
  under django/ (django/**/*.py) are kept. Your fix must not depend on any other file.

How to submit:

- Write your change as a git diff to /workspace/submission.patch, containing only
  Python files under django/:
      cd /workspace && git add -A -- django && git diff --cached --no-renames $(git rev-list --max-parents=0 HEAD) -- 'django/*.py' > submission.patch
- Write it as soon as you have a candidate fix, and run the command again after every
  later change, so the file always holds your latest fix.
- Before you finish, run the command one last time and check that
  /workspace/submission.patch contains your complete fix. Do not end your turn before that.
- Only /workspace/submission.patch is collected. Everything else is discarded. If it
  is missing when you finish, the attempt has no submission.
- Your submission will be evaluated and scored after you finish. An attempt without
  a submission scores nothing, so submit your best fix even if you are unsure of it.
"""


def render_task(task: PublicTask) -> str:
    """TASK.md for the agent, from public fields only."""
    return TASK_TEMPLATE.format(problem_statement=task.problem_statement.strip())


def guest_path(path: str) -> str:
    if path == "~" or path.startswith("~/"):
        return GUEST_HOME + path[1:]
    if not path.startswith("/"):
        raise SandboxError(f"agent file path must be absolute or start with ~: {path!r}")
    return path


class OutputLog:
    """Writes one output stream to a host file as it arrives, up to MAX_OUTPUT_BYTES."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self.bytes = 0  # received, including any beyond the cap
        self.digest = hashlib.sha256()
        self.last_line = ""
        self._partial = b""
        self._file = None
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(path, "wb")

    def write(self, data: bytes) -> None:
        room = MAX_OUTPUT_BYTES - min(self.bytes, MAX_OUTPUT_BYTES)
        self.bytes += len(data)
        kept = data[:room]
        if kept:
            self.digest.update(kept)
            if self._file is not None:
                self._file.write(kept)
                self._file.flush()
        lines = (self._partial + data).split(b"\n")
        self._partial = lines.pop()[-4096:]
        for line in reversed(lines):
            if line.strip():
                self.last_line = line.decode(errors="replace").strip()
                break

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def summary(self) -> dict[str, object]:
        info: dict[str, object] = {"bytes": self.bytes, "sha256": self.digest.hexdigest()}
        if self.path is not None:
            info["path"] = str(self.path)
        if self.bytes > MAX_OUTPUT_BYTES:
            info["truncated_at"] = MAX_OUTPUT_BYTES
        if self.last_line:  # untrusted agent output: cut short, for notes on how the run ended
            info["last_line"] = self.last_line[:MAX_LAST_LINE]
        return info


@dataclass
class AgentResult:
    exit_code: int | None
    timed_out: bool
    error: str | None
    stdout: dict[str, object]
    stderr: dict[str, object]
    started_at: float
    ended_at: float


async def write_agent_files(
    backend: SandboxBackend, sandbox: Any, files: Mapping[str, str], timeout: float = 60
) -> None:
    """Write run.files as the agent user, so the agent owns them and their directories."""
    for path, content in files.items():
        target = guest_path(path)
        script = f"mkdir -p -- {shlex.quote(str(Path(target).parent))} && cat > {shlex.quote(target)}"
        result = await backend.exec(
            sandbox,
            ["sh", "-c", script],
            user=GUEST_USER,
            cwd=GUEST_HOME,
            timeout=timeout,
            stdin=content.encode(),
        )
        if result.exit_code != 0:
            raise SandboxError(f"writing {target} exited {result.exit_code}: {result.stderr.strip()[-300:]}")


async def run_agent(
    backend: SandboxBackend,
    sandbox: Any,
    agent: AgentDefinition,
    *,
    task_text: str,
    gateway_url: str,
    token: str,
    model: str,
    timeout: float,
    output_dir: Path | None = None,
    progress: Callable[[str], None] | None = None,
    progress_every: float = 60.0,
) -> AgentResult:
    """Run the agent's headless command with the task, until it exits or the deadline passes.

    stdout and stderr go to `output_dir`/agent.stdout and agent.stderr as they arrive.
    """
    await write_agent_files(backend, sandbox, agent.rendered_files(gateway_url, token, model))
    env = {
        "HOME": GUEST_HOME,
        "USER": GUEST_USER,
        **agent.env,
        **agent.rendered_gateway_env(gateway_url, token, model),
    }
    argv = list(agent.rendered_command(model))
    stdin = None
    if agent.prompt == "stdin":
        stdin = task_text.encode()
    else:
        argv.append(task_text)
    stdout = OutputLog(output_dir / "agent.stdout" if output_dir else None)
    stderr = OutputLog(output_dir / "agent.stderr" if output_dir else None)
    started = time.time()

    async def report_progress() -> None:
        while True:
            await asyncio.sleep(progress_every)
            if progress is not None:
                last = f"; stderr: {stderr.last_line[:160]}" if stderr.last_line else ""
                progress(
                    f"running {time.time() - started:.0f}s, stdout {stdout.bytes // 1024} KiB, "
                    f"stderr {stderr.bytes // 1024} KiB{last}"
                )

    reporter = asyncio.ensure_future(report_progress())
    try:
        result = await backend.stream(
            sandbox,
            argv,
            user=GUEST_USER,
            cwd=GUEST_WORKSPACE,
            timeout=timeout,
            on_stdout=stdout.write,
            on_stderr=stderr.write,
            env=env,
            stdin=stdin,
        )
        exit_code, timed_out, error = result.exit_code, result.timed_out, result.error
    except Exception as exc:  # microsandbox raises its own types
        if not type(exc).__module__.startswith("microsandbox"):
            raise
        exit_code, timed_out, error = None, False, f"{type(exc).__name__}: {exc}"
    finally:
        reporter.cancel()
        stdout.close()
        stderr.close()
    return AgentResult(exit_code, timed_out, error, stdout.summary(), stderr.summary(), started, time.time())


# Run as root after the agent's processes are gone. Prints one status word, and the
# size for a regular file. head -c reads one byte past the limit to detect oversize.
COLLECT_SCRIPT = f"""
p={SUBMISSION_PATH}; s={SNAPSHOT_PATH}
rm -f "$s"
if [ -L "$p" ]; then echo symlink; exit 0; fi
if [ ! -e "$p" ]; then echo missing; exit 0; fi
if [ ! -f "$p" ]; then echo not-a-file; exit 0; fi
head -c {MAX_SUBMISSION_BYTES + 1} -- "$p" > "$s" && chmod 0600 "$s" && echo "file $(wc -c < "$s")"
"""


@dataclass
class Collected:
    status: str  # file, missing, symlink, not-a-file, oversized
    data: bytes | None
    size: int | None


async def collect_submission(backend: SandboxBackend, sandbox: Any, host_path: Path) -> Collected:
    """Copy /workspace/submission.patch to `host_path`, and nothing else."""
    # Stop everything the agent left running, so nothing can change the file while it is read.
    try:  # the shell kills itself too, which some exec paths report as an error
        await backend.exec(sandbox, ["sh", "-c", "kill -KILL -1"], user=GUEST_USER, cwd="/", timeout=30)
    except Exception as exc:
        if not type(exc).__module__.startswith("microsandbox"):
            raise
    result = await backend.exec(sandbox, ["sh", "-c", COLLECT_SCRIPT], user="root", cwd="/", timeout=60)
    if result.exit_code != 0:
        raise SandboxError(f"checking {SUBMISSION_PATH} exited {result.exit_code}: {result.stderr.strip()[-300:]}")
    words = result.stdout.split()
    if not words:
        raise SandboxError(f"checking {SUBMISSION_PATH} printed nothing")
    if words[0] != "file":
        return Collected(words[0], None, None)
    size = int(words[1])
    if size > MAX_SUBMISSION_BYTES:
        return Collected("oversized", None, size)
    host_path.parent.mkdir(parents=True, exist_ok=True)
    if not await backend.copy_out(sandbox, SNAPSHOT_PATH, host_path):
        raise SandboxError(f"{SNAPSHOT_PATH} disappeared before it was copied")
    if host_path.is_symlink() or not host_path.is_file() or host_path.stat().st_size != size:
        host_path.unlink(missing_ok=True)
        raise SandboxError("the copied submission does not match the snapshot")
    return Collected("file", host_path.read_bytes(), size)
