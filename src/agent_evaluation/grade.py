"""`grade AGENT.toml`: evaluate one agent on every task in the dataset.

Done so far, for each dataset row:

1. build the environment image (`benchmarks/Dockerfile`) and the execution-sandbox
   image (environment + the agent from the definition), shared by every row
   with the same environment key;
2. create a disposable microVM from it with no network and no host mounts;
3. copy in the history-free Django source at `base_commit` and make one base commit;
4. destroy the microVM.

Still to come, between steps 3 and 4: run the agent through the inference gateway
and collect `solution.patch`, events and inference data. After that: sanitize the
patch (ADR-0008), grade it in an offline evaluation sandbox (ADR-0009, ADR-0010)
and store the observations (ADR-0013).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TextIO

from agent_evaluation.agents import AgentDefinition, AgentDefinitionError, load_agent
from agent_evaluation.dataset import Dataset, DatasetError, Instance, load_dataset
from agent_evaluation.images import (
    GUEST_USER,
    GUEST_WORKSPACE,
    ImageBuilder,
    env_key,
    env_tag,
    execution_sandbox_tag,
    slug,
)
from agent_evaluation.runner import CommandError, DryRunRunner, Runner
from agent_evaluation.sandbox import (
    DryRunBackend,
    MicrosandboxBackend,
    SandboxBackend,
    SandboxError,
    execution_sandbox,
)
from agent_evaluation.sources import Fetch, SourceError, download_source, fetch_requirements, http_fetch

DEFAULT_DATASET = Path("benchmarks/dataset.jsonl")
DEFAULT_AGENTS = Path("agents")
DEFAULT_VAR = Path("var")
BENCHMARK_DOCKERFILE = Path("benchmarks/Dockerfile")
GUEST_ARCHIVE = "/tmp/source.tar.gz"
PROVISION_TIMEOUT = 600


class PreflightError(RuntimeError):
    """A required tool is missing or not ready."""


@dataclass
class Environment:
    key: str
    env_tag: str
    sandbox_tag: str
    context: Path  # build context holding tests/requirements/py3.txt
    rows: list[Instance] = field(default_factory=list)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="grade",
        description="Evaluate one agent on every task in the dataset.",
    )
    parser.add_argument("agent", help="agent definition, e.g. agents/codex.toml (or a name in agents/)")
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="benchmark JSONL file")
    parser.add_argument("--var", type=Path, default=DEFAULT_VAR, help="working directory for caches and builds")
    parser.add_argument("--version", help="exact agent version; overrides the definition's default")
    parser.add_argument(
        "--instance",
        action="append",
        dest="instances",
        metavar="ID",
        help="only this instance_id (repeatable); default: every row",
    )
    parser.add_argument("--dry-run", action="store_true", help="print builds and sandbox operations without running them")
    parser.add_argument("--full", action="store_true", help="print each complete dataset row as JSON")
    return parser


def main(
    argv: Sequence[str] | None = None,
    out: TextIO = sys.stdout,
    *,
    runner: Runner | None = None,
    backend: SandboxBackend | None = None,
    fetch: Fetch = http_fetch,
) -> int:
    args = build_parser().parse_args(argv)
    try:
        agent = load_agent(args.agent, DEFAULT_AGENTS).with_version(args.version)
        dataset = load_dataset(args.dataset)
        rows = select(dataset, args.instances)
    except (AgentDefinitionError, DatasetError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if runner is None:
        runner = DryRunRunner(out) if args.dry_run else Runner()
    try:
        if backend is None:
            backend = DryRunBackend(out) if args.dry_run else MicrosandboxBackend()
        print(f"agent    {agent.name} {agent.version} ({agent.path})", file=out)
        print(
            f"dataset  {dataset.path} (sha256 {dataset.sha256[:12]}, "
            f"{len(rows)} of {len(dataset.instances)} rows)",
            file=out,
        )
        if not runner.dry_run:
            preflight(runner, out)
        environments = resolve_environments(rows, agent, args.var, fetch)
        print_environments(environments, out)
        build_images(environments, agent, runner, args.var, out)
        asyncio.run(load_images(environments, backend, ImageBuilder(runner, BENCHMARK_DOCKERFILE), args.var, out))
        failures = asyncio.run(
            run_tasks(environments, rows, agent, backend, args.var, fetch, out, full=args.full, dry_run=runner.dry_run)
        )
    except (PreflightError, CommandError, SourceError, SandboxError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if failures:
        print(f"{len(failures)} of {len(rows)} tasks failed: {', '.join(failures)}", file=out)
        return 1
    return 0


def main_entry() -> None:
    sys.exit(main())


def select(dataset: Dataset, instance_ids: Sequence[str] | None) -> tuple[Instance, ...]:
    if not instance_ids:
        return dataset.instances
    return tuple(dataset.get(instance_id) for instance_id in instance_ids)


def describe(row: Instance, *, full: bool = False) -> str:
    if full:
        return json.dumps(asdict(row), ensure_ascii=False)
    return (
        f"{row.instance_id} (base_commit {row.base_commit[:12]}, {row.base_image}, "
        f"{len(row.fail_to_pass)} FAIL_TO_PASS, {len(row.pass_to_pass)} PASS_TO_PASS)"
    )


def preflight(runner: Runner, out: TextIO) -> None:
    try:
        podman = runner.run(["podman", "version", "--format", "{{.Client.Version}}"]).stdout.strip()
    except CommandError as exc:
        raise PreflightError(f"podman is required to build images: {exc}") from exc
    if runner.run(["podman", "info", "--format", "{{.Host.Arch}}"], check=False).returncode != 0:
        raise PreflightError("podman cannot reach its machine; start it with: podman machine start")
    print(f"tools    podman {podman}, microsandbox {MicrosandboxBackend.version()}", file=out)


def resolve_environments(
    rows: Sequence[Instance], agent: AgentDefinition, var: Path, fetch: Fetch
) -> dict[str, Environment]:
    """Group rows by environment key. Only public fields are used."""
    environments: dict[str, Environment] = {}
    for row in rows:
        task = row.public_task()
        requirements = fetch_requirements(task, var, fetch)
        key = env_key(task, requirements.sha256)
        if key not in environments:
            environments[key] = Environment(
                key, env_tag(key), execution_sandbox_tag(key, agent), requirements.context
            )
        environments[key].rows.append(row)
    return environments


def print_environments(environments: dict[str, Environment], out: TextIO) -> None:
    print(
        f"images   {len(environments)} environment, {len(environments)} execution-sandbox",
        file=out,
    )
    for environment in environments.values():
        print(f"  {environment.env_tag}  ({len(environment.rows)} tasks)", file=out)
        print(f"  {environment.sandbox_tag}", file=out)


def build_images(
    environments: dict[str, Environment], agent: AgentDefinition, runner: Runner, var: Path, out: TextIO
) -> None:
    builder = ImageBuilder(runner, BENCHMARK_DOCKERFILE)
    for environment in environments.values():
        task = environment.rows[0].public_task()
        if builder.exists(environment.env_tag):
            print(f"build    {environment.env_tag} exists", file=out)
        else:
            print(f"build    {environment.env_tag}", file=out)
            builder.build_env(task, environment.env_tag, environment.context)
        if builder.exists(environment.sandbox_tag):
            print(f"build    {environment.sandbox_tag} exists", file=out)
        else:
            print(f"build    {environment.sandbox_tag}", file=out)
            build_dir = var / "builds" / slug(environment.sandbox_tag)
            builder.build_execution_sandbox(environment.env_tag, agent, environment.sandbox_tag, build_dir)


async def load_images(
    environments: dict[str, Environment],
    backend: SandboxBackend,
    builder: ImageBuilder,
    var: Path,
    out: TextIO,
) -> None:
    for environment in environments.values():
        tag = environment.sandbox_tag
        if await backend.image_exists(tag):
            print(f"load     {tag} already in microsandbox", file=out)
            continue
        print(f"load     {tag}", file=out)
        archive = var / "images" / f"{slug(tag)}.tar"
        try:
            builder.export(tag, archive)
            await backend.load_image(archive, tag)
        finally:
            if not builder.runner.dry_run:
                archive.unlink(missing_ok=True)


async def run_tasks(
    environments: dict[str, Environment],
    rows: Sequence[Instance],
    agent: AgentDefinition,
    backend: SandboxBackend,
    var: Path,
    fetch: Fetch,
    out: TextIO,
    *,
    full: bool = False,
    dry_run: bool = False,
) -> list[str]:
    image_for = {row.instance_id: env.sandbox_tag for env in environments.values() for row in env.rows}
    failures: list[str] = []
    for number, row in enumerate(rows, start=1):
        prefix = f"[{number}/{len(rows)}]"
        print(f"{prefix} using this {describe(row, full=full)}.", file=out)
        try:
            await run_task(row, image_for[row.instance_id], agent, backend, var, fetch, out, prefix, dry_run)
        except (SourceError, SandboxError, OSError) as exc:
            print(f"{prefix} failed: {exc}", file=out)
            failures.append(row.instance_id)
        except Exception as exc:  # microsandbox raises its own exception types
            if type(exc).__module__.startswith("microsandbox"):
                print(f"{prefix} failed: {type(exc).__name__}: {exc}", file=out)
                failures.append(row.instance_id)
            else:
                raise
    return failures


async def run_task(
    row: Instance,
    image: str,
    agent: AgentDefinition,
    backend: SandboxBackend,
    var: Path,
    fetch: Fetch,
    out: TextIO,
    prefix: str,
    dry_run: bool,
) -> None:
    task = row.public_task()
    if dry_run:
        archive = var / "sources" / f"{task.base_commit}.tar.gz"
    else:
        archive = download_source(task, var, fetch)
    name = sandbox_name(task.instance_id, agent)
    async with execution_sandbox(backend, name, image) as sandbox:
        await backend.copy_in(sandbox, archive, GUEST_ARCHIVE)
        result = await backend.exec(
            sandbox,
            ["sh", "-c", provision_script(task.base_commit)],
            user=GUEST_USER,
            cwd=GUEST_WORKSPACE,
            timeout=PROVISION_TIMEOUT,
        )
        if result.exit_code != 0:
            raise SandboxError(f"provisioning {name} exited {result.exit_code}: {result.stderr.strip()[-500:]}")
        print(f"{prefix} microVM {name} created for {task.instance_id} ({agent.name} {agent.version})", file=out)
        # Next: run the agent on the task here.
    print(f"{prefix} microVM {name} deleted", file=out)


def sandbox_name(instance_id: str, agent: AgentDefinition) -> str:
    return slug(f"exec-{instance_id}-{agent.name}-{agent.version}")[:128]


def provision_script(base_commit: str) -> str:
    """Unpack the history-free source into the workspace and make one base commit."""
    message = shlex.quote(f"Base {base_commit}")
    return (
        f"tar -xzf {GUEST_ARCHIVE} -C {GUEST_WORKSPACE} --strip-components=1"
        " && git init -q"
        " && git add -A"
        f" && git -c user.name=benchmark -c user.email=benchmark@invalid commit -qm {message}"
        " && git gc -q"
    )
