"""Execution sandboxes: one disposable microVM per task (ADR-0003, ADR-0004)."""

from __future__ import annotations

import shlex
import sys
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TextIO

DEFAULT_CPUS = 4
DEFAULT_MEMORY_GIB = 6
DEFAULT_MAX_DURATION = 2 * 60 * 60
DESTROY_TIMEOUT = 60


class SandboxError(RuntimeError):
    """A sandbox operation failed."""


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str


class SandboxBackend(Protocol):
    async def image_exists(self, tag: str) -> bool: ...
    async def load_image(self, archive: Path, tag: str) -> None: ...
    async def create(self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float) -> Any: ...
    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None: ...
    async def exec(self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, timeout: float) -> ExecResult: ...
    async def destroy(self, sandbox: Any) -> None: ...


class MicrosandboxBackend:
    """microsandbox SDK. Sandboxes have no network and no host mounts."""

    def __init__(self) -> None:
        import microsandbox

        self.ms = microsandbox

    @staticmethod
    def version() -> str:
        from importlib.metadata import version

        return version("microsandbox")

    async def image_exists(self, tag: str) -> bool:
        try:
            await self.ms.Image.get(tag)
        except self.ms.ImageNotFoundError:
            return False
        return True

    async def load_image(self, archive: Path, tag: str) -> None:
        handles = await self.ms.Image.load(str(archive), tag=tag)
        if not handles:
            raise SandboxError(f"loading {archive} produced no image")

    async def create(self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float) -> Any:
        ms = self.ms
        return await ms.Sandbox.create(
            name,
            image=image,
            cpus=cpus,
            memory=ms.Size.gib(memory_gib),
            network=ms.Network.none(),
            pull_policy=ms.PullPolicy.NEVER,
            max_duration=max_duration,
            replace=True,  # a sandbox left over from an interrupted run with the same name
        )

    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None:
        await sandbox.fs.copy_from_host(str(host_path), guest_path)

    async def exec(self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, timeout: float) -> ExecResult:
        output = await sandbox.exec(argv[0], list(argv[1:]), user=user, cwd=cwd, timeout=timeout)
        return ExecResult(output.exit_code, output.stdout_text, output.stderr_text)

    async def destroy(self, sandbox: Any) -> None:
        await sandbox.destroy(force=True, timeout=DESTROY_TIMEOUT)


class DryRunBackend:
    """Prints sandbox operations instead of performing them."""

    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out

    @staticmethod
    def version() -> str:
        try:
            return MicrosandboxBackend.version()
        except Exception:
            return "not installed"

    def _say(self, text: str) -> None:
        print(f"  > {text}", file=self.out)

    async def image_exists(self, tag: str) -> bool:
        return False

    async def load_image(self, archive: Path, tag: str) -> None:
        self._say(f"microsandbox Image.load({str(archive)!r}, tag={tag!r})")

    async def create(self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float) -> Any:
        self._say(
            f"microsandbox Sandbox.create({name!r}, image={image!r}, cpus={cpus}, "
            f"memory={memory_gib} GiB, network=none, max_duration={max_duration:g}s)"
        )
        return name

    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None:
        self._say(f"copy {host_path} -> {sandbox}:{guest_path}")

    async def exec(self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, timeout: float) -> ExecResult:
        self._say(f"exec in {sandbox} as {user} in {cwd}: {shlex.join(argv)}")
        return ExecResult(0, "", "")

    async def destroy(self, sandbox: Any) -> None:
        self._say(f"destroy {sandbox}")


@asynccontextmanager
async def execution_sandbox(
    backend: SandboxBackend,
    name: str,
    image: str,
    *,
    cpus: int = DEFAULT_CPUS,
    memory_gib: int = DEFAULT_MEMORY_GIB,
    max_duration: float = DEFAULT_MAX_DURATION,
) -> AsyncIterator[Any]:
    """Create a sandbox and always destroy it, including on errors and cancellation."""
    sandbox = await backend.create(name, image, cpus=cpus, memory_gib=memory_gib, max_duration=max_duration)
    try:
        yield sandbox
    finally:
        await backend.destroy(sandbox)
