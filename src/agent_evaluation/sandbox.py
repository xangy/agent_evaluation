"""microVMs through microsandbox: one disposable execution sandbox per task
(ADR-0003, ADR-0004) and the inference gateway (ADR-0005).

Every microVM starts from a deny-all network policy. A `NetworkSpec` opens only
the listed TCP destinations, plain DNS if asked, and the published ports.
"""

from __future__ import annotations

import asyncio
import shlex
import sys
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Mapping, Protocol, TextIO

DEFAULT_CPUS = 4
DEFAULT_MEMORY_GIB = 6
DEFAULT_MAX_DURATION = 2 * 60 * 60
DESTROY_TIMEOUT = 60


class SandboxError(RuntimeError):
    """A sandbox operation failed."""


Sink = Callable[[bytes], None]
STOP_GRACE = 10.0  # seconds between SIGTERM and SIGKILL at the deadline


@dataclass(frozen=True)
class StreamResult:
    exit_code: int | None  # None if the command was stopped or failed to run
    timed_out: bool
    error: str | None = None


@dataclass(frozen=True)
class Egress:
    """One allowed outbound TCP destination."""

    kind: Literal["host", "domain", "ip"]  # "host": this Mac, as host.microsandbox.internal
    port: int
    target: str | None = None  # the domain name or IP address

    def describe(self) -> str:
        return f"{'host' if self.kind == 'host' else self.target}:{self.port}"


@dataclass(frozen=True)
class NetworkSpec:
    egress: tuple[Egress, ...] = ()
    dns: bool = False
    published: tuple[int, ...] = ()  # guest TCP ports published on the host's 127.0.0.1
    # microsandbox's strict mode allows a domain only if it can inspect the request's
    # authority, which for HTTPS means TLS interception. Without it, strict mode drops
    # the connection after the ClientHello. Non-strict checks the TLS SNI against the
    # guest's DNS answers instead. Use only for trusted guests such as the gateway.
    strict_hostnames: bool = True

    def describe(self) -> str:
        if not (self.egress or self.dns or self.published):
            return "none"
        parts = [f"egress {', '.join(e.describe() for e in self.egress) or 'none'}"]
        if self.dns:
            parts.append("dns")
        if not self.strict_hostnames:
            parts.append("domains checked by sni")
        if self.published:
            parts.append(f"published {', '.join(f'127.0.0.1:{p}' for p in self.published)}")
        return "; ".join(parts)


NO_NETWORK = NetworkSpec()


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    stdout: str
    stderr: str


class SandboxBackend(Protocol):
    async def image_exists(self, tag: str) -> bool: ...
    async def load_image(self, archive: Path, tag: str) -> None: ...
    async def create(
        self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float, network: NetworkSpec
    ) -> Any: ...
    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None: ...
    async def copy_out(self, sandbox: Any, guest_path: str, host_path: Path) -> bool: ...
    async def write_file(self, sandbox: Any, guest_path: str, data: bytes) -> None: ...
    async def exec(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult: ...
    async def stream(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        on_stdout: Sink,
        on_stderr: Sink,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> StreamResult: ...
    async def start(
        self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, env: Mapping[str, str] | None = None
    ) -> None: ...
    async def destroy(self, sandbox: Any) -> None: ...


class MicrosandboxBackend:
    """microsandbox SDK. No host mounts; network only as given by a NetworkSpec."""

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

    def network(self, spec: NetworkSpec) -> Any:
        ms = self.ms
        if spec == NO_NETWORK:
            return ms.Network.none()
        rules: list[Any] = list(ms.Rule.allow_dns()) if spec.dns else []
        for egress in spec.egress:
            if egress.kind == "host":
                destination = ms.Destination.group(ms.DestGroup.HOST)
            elif egress.kind == "ip":
                destination = ms.Destination.ip(egress.target)
            else:
                destination = ms.Destination.domain(egress.target)
            rules.append(ms.Rule.allow(protocol=ms.Protocol.TCP, port=egress.port, destination=destination))
        for port in spec.published:
            rules.append(ms.Rule.allow(direction=ms.Direction.INGRESS, protocol=ms.Protocol.TCP, port=port))
        policy = ms.NetworkPolicy(default_egress=ms.Action.DENY, default_ingress=ms.Action.DENY, rules=tuple(rules))
        ports = [ms.PortBinding(host_port=port, guest_port=port, bind="127.0.0.1") for port in spec.published]
        return ms.Network(policy=policy, ports=ports, strict=spec.strict_hostnames)

    async def create(
        self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float, network: NetworkSpec
    ) -> Any:
        ms = self.ms
        return await ms.Sandbox.create(
            name,
            image=image,
            cpus=cpus,
            memory=ms.Size.gib(memory_gib),
            network=self.network(network),
            pull_policy=ms.PullPolicy.NEVER,
            max_duration=max_duration,
            replace=True,  # a sandbox left over from an interrupted run with the same name
        )

    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None:
        await sandbox.fs.copy_from_host(str(host_path), guest_path)

    async def copy_out(self, sandbox: Any, guest_path: str, host_path: Path) -> bool:
        if not await sandbox.fs.exists(guest_path):
            return False
        host_path.parent.mkdir(parents=True, exist_ok=True)
        await sandbox.fs.copy_to_host(guest_path, str(host_path))
        return True

    async def write_file(self, sandbox: Any, guest_path: str, data: bytes) -> None:
        await sandbox.fs.write(guest_path, data)

    async def exec(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult:
        output = await sandbox.exec(
            argv[0], list(argv[1:]), user=user, cwd=cwd, timeout=timeout, env=env, stdin=stdin
        )
        return ExecResult(output.exit_code, output.stdout_text, output.stderr_text)

    async def stream(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        on_stdout: Sink,
        on_stderr: Sink,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> StreamResult:
        """Run a command, handing its output to the sinks as it arrives.

        The deadline is enforced here, not by microsandbox, so output written before
        it is kept: at the deadline the command gets SIGTERM, its output is read for
        STOP_GRACE more seconds, then it is killed.
        """
        kinds = self.ms.ExecEventType
        handle = await sandbox.exec_stream(argv[0], list(argv[1:]), user=user, cwd=cwd, env=env, stdin=stdin)
        state: dict[str, Any] = {"code": None, "failed": None}

        async def pump() -> None:
            async for event in handle:
                kind = event.event_type
                if kind == kinds.STDOUT and event.data:
                    on_stdout(event.data)
                elif kind == kinds.STDERR and event.data:
                    on_stderr(event.data)
                elif kind == kinds.EXITED:
                    state["code"] = event.code
                elif kind in (kinds.FAILED, kinds.STDIN_ERROR):
                    state["failed"] = f"{kind}: {(event.data or b'').decode(errors='replace')[:300]}"

        reader = asyncio.ensure_future(pump())
        try:
            await asyncio.wait_for(asyncio.shield(reader), timeout)
        except asyncio.TimeoutError:
            await _quietly(handle.signal(15))
            try:
                await asyncio.wait_for(asyncio.shield(reader), STOP_GRACE)
            except asyncio.TimeoutError:
                await _quietly(handle.kill())
                reader.cancel()
            return StreamResult(None, True, f"deadline of {timeout:g}s passed")
        finally:
            if not reader.done():
                reader.cancel()
        if state["code"] is None and state["failed"] is None:
            code, _ = await handle.wait()
            state["code"] = code
        return StreamResult(state["code"], False, state["failed"])

    async def start(
        self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, env: Mapping[str, str] | None = None
    ) -> None:
        await sandbox.exec_detached(argv[0], list(argv[1:]), user=user, cwd=cwd, env=env)

    async def destroy(self, sandbox: Any) -> None:
        await sandbox.destroy(force=True, timeout=DESTROY_TIMEOUT)


async def _quietly(awaitable: Any) -> None:
    """For best-effort signals to a process that may already be gone."""
    try:
        await awaitable
    except Exception:
        pass


def _short(argv: Sequence[str]) -> str:
    return shlex.join(a if len(a) <= 400 and "\n" not in a else f"<{len(a)}-byte script>" for a in argv)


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

    async def create(
        self, name: str, image: str, *, cpus: int, memory_gib: int, max_duration: float, network: NetworkSpec
    ) -> Any:
        self._say(
            f"microsandbox Sandbox.create({name!r}, image={image!r}, cpus={cpus}, "
            f"memory={memory_gib} GiB, network={network.describe()}, max_duration={max_duration:g}s)"
        )
        return name

    async def copy_in(self, sandbox: Any, host_path: Path, guest_path: str) -> None:
        self._say(f"copy {host_path} -> {sandbox}:{guest_path}")

    async def copy_out(self, sandbox: Any, guest_path: str, host_path: Path) -> bool:
        self._say(f"copy {sandbox}:{guest_path} -> {host_path}")
        return False

    async def write_file(self, sandbox: Any, guest_path: str, data: bytes) -> None:
        self._say(f"write {sandbox}:{guest_path} ({len(data)} bytes)")

    async def exec(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> ExecResult:
        names = f" with {', '.join(sorted(env))}" if env else ""
        fed = f" < {len(stdin)} bytes" if stdin is not None else ""
        self._say(f"exec in {sandbox} as {user} in {cwd}{names}: {_short(argv)}{fed}")
        return ExecResult(0, "missing\n", "")  # a dry run never has a submission

    async def stream(
        self,
        sandbox: Any,
        argv: Sequence[str],
        *,
        user: str,
        cwd: str,
        timeout: float,
        on_stdout: Sink,
        on_stderr: Sink,
        env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
    ) -> StreamResult:
        names = f" with {', '.join(sorted(env))}" if env else ""
        fed = f" < {len(stdin)} bytes" if stdin is not None else ""
        self._say(f"stream in {sandbox} as {user} in {cwd}{names}, deadline {timeout:g}s: {_short(argv)}{fed}")
        return StreamResult(0, False)

    async def start(
        self, sandbox: Any, argv: Sequence[str], *, user: str, cwd: str, env: Mapping[str, str] | None = None
    ) -> None:
        names = f" with {', '.join(sorted(env))}" if env else ""
        self._say(f"start in {sandbox} as {user} in {cwd}{names}: {shlex.join(argv)}")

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
    network: NetworkSpec = NO_NETWORK,
) -> AsyncIterator[Any]:
    """Create a sandbox and always destroy it, including on errors and cancellation."""
    sandbox = await backend.create(
        name, image, cpus=cpus, memory_gib=memory_gib, max_duration=max_duration, network=network
    )
    try:
        yield sandbox
    finally:
        await backend.destroy(sandbox)
