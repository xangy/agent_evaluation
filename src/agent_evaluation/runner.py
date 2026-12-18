"""Run host commands (Podman) as argument lists, never through a shell."""

from __future__ import annotations

import shlex
import subprocess
import sys
from collections.abc import Sequence
from typing import TextIO

DEFAULT_TIMEOUT = 2 * 60 * 60  # image builds can take a while


class CommandError(RuntimeError):
    def __init__(self, argv: Sequence[str], returncode: int, stderr: str) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr = stderr
        tail = stderr.strip().splitlines()[-5:]
        detail = ("\n  " + "\n  ".join(tail)) if tail else ""
        super().__init__(f"command failed ({returncode}): {shlex.join(argv)}{detail}")


class Runner:
    """Runs commands and returns their result."""

    dry_run = False

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        timeout: float | None = DEFAULT_TIMEOUT,
        stream: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        """Run `argv`. With `stream`, output goes to the terminal instead of being captured."""
        try:
            result = subprocess.run(
                list(argv),
                check=False,
                text=True,
                timeout=timeout,
                stdout=None if stream else subprocess.PIPE,
                stderr=None if stream else subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise CommandError(argv, 127, f"{argv[0]}: not found") from exc
        if check and result.returncode != 0:
            raise CommandError(argv, result.returncode, result.stderr or "")
        return result


class DryRunRunner(Runner):
    """Prints commands instead of running them. Every command 'fails' when not checked,
    so existence probes report missing and the full plan is shown."""

    dry_run = True

    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out

    def run(
        self,
        argv: Sequence[str],
        *,
        check: bool = True,
        timeout: float | None = DEFAULT_TIMEOUT,
        stream: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        print(f"  $ {shlex.join(argv)}", file=self.out)
        return subprocess.CompletedProcess(list(argv), 0 if check else 1, "", "")
