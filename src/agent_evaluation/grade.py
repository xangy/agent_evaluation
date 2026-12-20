"""`grade AGENT.toml`: evaluate one agent on every task in the dataset.

Done so far, for each dataset row:

1. build the environment image (`benchmarks/Dockerfile`) and the execution-sandbox
   image (environment + the agent from the definition), shared by every row
   with the same environment key;
2. start the inference gateway (LiteLLM in its own microVM, `gateway/gateway.toml`);
3. create a disposable microVM with no host mounts, whose only network route is
   the gateway, and give it a token valid for this attempt only;
4. copy in the history-free Django source at `base_commit` and make one base commit;
5. check from inside the microVM that the gateway answers and nothing else does
   (`--smoke` also sends one tiny inference request);
6. run the agent on the public task (`attempt.TASK_TEMPLATE`) until it exits or
   `--agent-timeout` passes;
7. collect /workspace/submission.patch, and nothing else, from the microVM;
8. revoke the token, copy the attempt's inference log out of the gateway and
   destroy the microVM;
9. sanitize the submission patch into the evaluation patch (ADR-0008);
10. run the hidden tests against the evaluation patch in a fresh, offline
    evaluation microVM built from the quality image (the environment image plus
    the analysis tools; the environment image itself with --no-quality), and measure
    the new code-quality and convention findings there (evaluation.py, quality.py);
11. once the evaluation is complete, write the dataset's golden.patch and test.patch
    next to the agent's patches for review, and append the attempt to
    `var/runs/<run-id>/attempts.jsonl` (see records.py).

The gateway is destroyed after the last task.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import secrets
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TextIO

from agent_evaluation.agents import AgentDefinition, AgentDefinitionError, load_agent
from agent_evaluation.attempt import TASK_TEMPLATE, collect_submission, render_task, run_agent
from agent_evaluation.dataset import Dataset, DatasetError, Instance, load_dataset, patch_paths
from agent_evaluation.evaluation import (
    DEFAULT_TEST_TIMEOUT,
    GRADED_CLASSIFICATIONS,
    MAX_TEST_TIMEOUT,
    eval_sandbox_name,
    not_run,
    print_tests,
    run_hidden_tests,
)
from agent_evaluation.gateway import (
    GATEWAY_DIR,
    GUEST_CHECK,
    Gateway,
    GatewayConfig,
    GatewayError,
    HttpGet,
    gateway_tag,
    guest_check_env,
    http_status,
    inference_gateway,
    litellm_version,
    load_gateway_config,
    provider_env,
)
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
from agent_evaluation.notes import RULES_VERSION, describe_notes, diagnose
from agent_evaluation.quality import (
    QualityTools, describe_quality, quality_not_run, quality_tag, quality_tools,
    render_quality_dockerfile,
)
from agent_evaluation.records import RunRecorder, file_info, inference_summary, new_run_id, sha256, utc
from agent_evaluation.sources import (
    GUEST_ARCHIVE,
    Fetch,
    SourceError,
    download_source,
    fetch_requirements,
    http_fetch,
    provision_script,
)
from agent_evaluation.submission import sanitize

DEFAULT_DATASET = Path("benchmarks/dataset.jsonl")
DEFAULT_AGENTS = Path("agents")
DEFAULT_VAR = Path("var")
BENCHMARK_DOCKERFILE = Path("benchmarks/Dockerfile")
DEFAULT_GATEWAY = GATEWAY_DIR / "gateway.toml"
PROVISION_TIMEOUT = 600
CHECK_TIMEOUT = 600
DEFAULT_AGENT_TIMEOUT = 60 * 60
MAX_AGENT_TIMEOUT = 6 * 60 * 60
SANDBOX_GRACE = 30 * 60  # provisioning, checks and collection around the agent run


class PreflightError(RuntimeError):
    """A required tool is missing or not ready."""


@dataclass
class Environment:
    key: str
    env_tag: str
    sandbox_tag: str
    context: Path  # build context holding tests/requirements/py3.txt
    rows: list[Instance] = field(default_factory=list)
    # instance_id -> (quality image, its tools); empty when quality is not measured
    quality: dict[str, tuple[str, QualityTools]] = field(default_factory=dict)

    def quality_images(self) -> dict[str, QualityTools]:
        return {tag: tools for tag, tools in self.quality.values()}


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
    parser.add_argument("--gateway", type=Path, default=DEFAULT_GATEWAY, help="inference gateway configuration")
    parser.add_argument("--model", help="model the agent uses, a name from the gateway configuration")
    parser.add_argument(
        "--smoke", action="store_true", help="also send one tiny inference request through the gateway per task"
    )
    parser.add_argument(
        "--agent-timeout",
        type=float,
        default=DEFAULT_AGENT_TIMEOUT,
        metavar="SECONDS",
        help=f"deadline for each agent run (default {DEFAULT_AGENT_TIMEOUT})",
    )
    parser.add_argument(
        "--test-timeout",
        type=float,
        default=DEFAULT_TEST_TIMEOUT,
        metavar="SECONDS",
        help=f"deadline for each hidden-test run (default {DEFAULT_TEST_TIMEOUT})",
    )
    parser.add_argument(
        "--no-tests", action="store_true", help="do not run the hidden tests on the evaluation patch"
    )
    parser.add_argument(
        "--no-quality",
        action="store_true",
        help="do not measure code quality and repository conventions of the evaluation patch",
    )
    parser.add_argument(
        "--check-only", action="store_true", help="only check the sandbox and gateway; do not run the agent"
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
    environ: dict[str, str] | None = None,
    http_get: HttpGet = http_status,
) -> int:
    args = build_parser().parse_args(argv)
    environ = dict(os.environ) if environ is None else environ
    try:
        agent = load_agent(args.agent, DEFAULT_AGENTS).with_version(args.version)
        dataset = load_dataset(args.dataset)
        rows = select(dataset, args.instances)
        gateway_config = load_gateway_config(args.gateway)
        model, model_source = choose_model(args.model, agent, gateway_config)
        keys = {} if args.dry_run else provider_env(gateway_config.serving(model), environ)
        gateway_image = gateway_tag(args.gateway.parent)
        if not 0 < args.agent_timeout <= MAX_AGENT_TIMEOUT:
            raise GatewayError(f"--agent-timeout must be between 1 and {MAX_AGENT_TIMEOUT} seconds")
        if not 0 < args.test_timeout <= MAX_TEST_TIMEOUT:
            raise GatewayError(f"--test-timeout must be between 1 and {MAX_TEST_TIMEOUT} seconds")
    except (AgentDefinitionError, DatasetError, GatewayError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if runner is None:
        runner = DryRunRunner(out) if args.dry_run else Runner()
    try:
        if backend is None:
            backend = DryRunBackend(out) if args.dry_run else MicrosandboxBackend()
        print(f"agent    {agent.name} {agent.version} ({agent.path}), model {model} (from {model_source})", file=out)
        print(
            f"dataset  {dataset.path} (sha256 {dataset.sha256[:12]}, "
            f"{len(rows)} of {len(dataset.instances)} rows)",
            file=out,
        )
        if not runner.dry_run:
            preflight(runner, out)
        tests = not (args.no_tests or args.check_only)
        environments = resolve_environments(rows, agent, args.var, fetch, quality=tests and not args.no_quality)
        print_environments(environments, out)
        builder = ImageBuilder(runner, BENCHMARK_DOCKERFILE)
        build_images(environments, agent, runner, args.var, out)
        build_gateway_image(builder, gateway_image, args.gateway.parent, out)
        tags = [environment.sandbox_tag for environment in environments.values()] + [gateway_image]
        if tests:  # evaluation microVMs use the environment image, without the agent
            for environment in environments.values():
                tags += list(environment.quality_images()) or [environment.env_tag]
        recorder = None
        if not args.check_only:
            recorder = RunRecorder(args.var / "runs", new_run_id(agent.name, agent.version, model), runner.dry_run)
            recorder.start(
                run_metadata(agent, model, dataset, rows, environments, gateway_config, gateway_image, args)
                | {"model_source": model_source}
            )
            print(f"run      {recorder.dir}", file=out)
        run = Run(
            agent,
            model,
            gateway_config,
            backend,
            args.var,
            fetch,
            out,
            args.full,
            args.smoke,
            runner.dry_run,
            recorder,
            args.agent_timeout,
            tests,
            args.test_timeout,
        )
        failures = asyncio.run(
            run_all(run, environments, rows, builder, tags, gateway_image, keys, http_get)
        )
    except (PreflightError, CommandError, SourceError, SandboxError, GatewayError, ImportError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if run.recorder is not None:
        totals = run.recorder.write_summary(run.records)["totals"]
        print(describe_totals(totals), file=out)
        if not run.dry_run:
            print(f"summary  {run.recorder.dir / 'summary.json'}", file=out)
    if run.tests:
        print(f"resolved {len(run.resolved)} of {len(rows)} tasks" + (f": {', '.join(run.resolved)}" if run.resolved else ""),
              file=out)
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
    rows: Sequence[Instance],
    agent: AgentDefinition,
    var: Path,
    fetch: Fetch,
    dockerfile: Path = BENCHMARK_DOCKERFILE,
    *,
    quality: bool = False,
) -> dict[str, Environment]:
    """Group rows by environment key. Only public fields are used.

    With `quality`, each row also gets the quality image for its base commit's linter pins.
    """
    dockerfile_sha256 = hashlib.sha256(dockerfile.read_bytes()).hexdigest()
    environments: dict[str, Environment] = {}
    for row in rows:
        task = row.public_task()
        requirements = fetch_requirements(task, var, fetch)
        key = env_key(task, requirements.sha256, dockerfile_sha256)
        if key not in environments:
            environments[key] = Environment(
                key, env_tag(key), execution_sandbox_tag(key, agent), requirements.context
            )
        environments[key].rows.append(row)
        if quality:
            tools = quality_tools(task, var, fetch)
            environments[key].quality[row.instance_id] = (quality_tag(key, tools), tools)
    return environments


def print_environments(environments: dict[str, Environment], out: TextIO) -> None:
    print(
        f"images   {len(environments)} environment, {len(environments)} execution-sandbox",
        file=out,
    )
    for environment in environments.values():
        print(f"  {environment.env_tag}  ({len(environment.rows)} tasks)", file=out)
        print(f"  {environment.sandbox_tag}", file=out)
        for tag, tools in environment.quality_images().items():
            versions = ", ".join(f"{name} {version}" for name, version in tools.versions.items())
            print(f"  {tag}  ({versions}; conventions from {tools.source})", file=out)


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
        for tag, tools in environment.quality_images().items():
            if builder.exists(tag):
                print(f"build    {tag} exists", file=out)
            else:
                print(f"build    {tag}", file=out)
                builder.build_generated(
                    render_quality_dockerfile(environment.env_tag, tools), tag, var / "builds" / slug(tag)
                )


def build_gateway_image(builder: ImageBuilder, tag: str, gateway_dir: Path, out: TextIO) -> None:
    if builder.exists(tag):
        print(f"build    {tag} exists", file=out)
    else:
        print(f"build    {tag}", file=out)
        builder.build_gateway(tag, gateway_dir)


@dataclass
class Run:
    """What every task in one `grade` run shares."""

    agent: AgentDefinition
    model: str
    gateway_config: GatewayConfig
    backend: SandboxBackend
    var: Path
    fetch: Fetch
    out: TextIO
    full: bool = False
    smoke: bool = False
    dry_run: bool = False
    recorder: RunRecorder | None = None  # None: --check-only, the agent does not run
    agent_timeout: float = DEFAULT_AGENT_TIMEOUT
    tests: bool = True  # run the hidden tests on each evaluation patch
    test_timeout: float = DEFAULT_TEST_TIMEOUT
    resolved: list[str] = field(default_factory=list)
    records: list[dict[str, object]] = field(default_factory=list)


def choose_model(requested: str | None, agent: AgentDefinition, gateway_config: GatewayConfig) -> tuple[str, str]:
    """--model, else the agent definition's `model`, else the gateway's default_model."""
    if requested:
        name, source = requested, "--model"
    elif agent.model:
        name, source = agent.model, f"model in {agent.path}"
    else:
        name, source = gateway_config.default_model, f"default_model in {gateway_config.path}"
    try:
        return gateway_config.model(name).name, source
    except GatewayError as exc:
        raise GatewayError(f"{exc} (from {source})") from exc


def run_metadata(
    agent: AgentDefinition,
    model: str,
    dataset: Dataset,
    rows: Sequence[Instance],
    environments: dict[str, Environment],
    gateway_config: GatewayConfig,
    gateway_image: str,
    args: argparse.Namespace,
) -> dict[str, object]:
    return {
        "started_at": utc(time.time()),
        "agent": {
            "name": agent.name,
            "version": agent.version,
            "definition": str(agent.path),
            "definition_sha256": sha256(agent.path.read_bytes()),
            "provider_api": agent.provider_api,
            "output": agent.output,
        },
        "model": model,
        "litellm_model": gateway_config.model(model).litellm_model,
        "dataset": {"path": str(dataset.path), "sha256": dataset.sha256, "instances": [r.instance_id for r in rows]},
        "images": {
            "environments": {e.key: e.env_tag for e in environments.values()},
            "execution_sandboxes": [e.sandbox_tag for e in environments.values()],
            "quality": sorted({tag for e in environments.values() for tag in e.quality_images()}),
            "gateway": gateway_image,
        },
        "gateway": {
            "config": str(gateway_config.path),
            "config_sha256": sha256(gateway_config.path.read_bytes()),
            "litellm": litellm_version(gateway_config.path.parent),
        },
        "task_template_sha256": sha256(TASK_TEMPLATE.encode()),
        "agent_timeout": args.agent_timeout,
        "tests": {
            "enabled": not (args.no_tests or args.check_only),
            "timeout": args.test_timeout,
            "command": "PYTHONPATH=/workspace python runtests.py --settings=test_sqlite --parallel=1 --noinput -v 2 "
            "<FAIL_TO_PASS and PASS_TO_PASS>; gis_tests with test_spatialite",
        },
        "quality": {
            "enabled": any(e.quality for e in environments.values()),
            "tools": {
                tag: tools.describe() for e in environments.values() for tag, tools in e.quality_images().items()
            },
        },
        "microsandbox": DryRunBackend.version(),
    }


async def run_all(
    run: Run,
    environments: dict[str, Environment],
    rows: Sequence[Instance],
    builder: ImageBuilder,
    tags: Sequence[str],
    gateway_image: str,
    keys: dict[str, str],
    http_get: HttpGet,
) -> list[str]:
    await load_images(tags, run.backend, builder, run.var, run.out)
    if not run.dry_run and http_get(f"{run.gateway_config.host_url()}/health/liveliness", 2.0) != 0:
        raise GatewayError(
            f"something already listens on {run.gateway_config.host_url()}; stop it or change port in "
            f"{run.gateway_config.path}"
        )
    async with inference_gateway(
        # The gateway serves only this run's model; the agent checks still cover every model server.
        run.backend, run.gateway_config.serving(run.model), gateway_image, keys, run.out,
        dry_run=run.dry_run, http_get=http_get,
    ) as gateway:
        return await run_tasks(run, gateway, environments, rows)


async def load_images(
    tags: Sequence[str],
    backend: SandboxBackend,
    builder: ImageBuilder,
    var: Path,
    out: TextIO,
) -> None:
    for tag in tags:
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
    run: Run,
    gateway: Gateway,
    environments: dict[str, Environment],
    rows: Sequence[Instance],
) -> list[str]:
    out = run.out
    image_for = {row.instance_id: env for env in environments.values() for row in env.rows}
    failures: list[str] = []
    for number, row in enumerate(rows, start=1):
        prefix = f"[{number}/{len(rows)}]"
        print(f"{prefix} using this {describe(row, full=run.full)}.", file=out)
        try:
            await run_task(run, gateway, row, image_for[row.instance_id], prefix)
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


async def run_task(run: Run, gateway: Gateway, row: Instance, environment: Environment, prefix: str) -> None:
    """One attempt. With a recorder, its record is appended even if the attempt fails."""
    record: dict[str, object] = {
        "instance_id": row.instance_id,
        "base_commit": row.base_commit,
        "agent": run.agent.name,
        "agent_version": run.agent.version,
        "model": run.model,
        "image": environment.sandbox_tag,
        "started_at": utc(time.time()),
    }
    try:
        await attempt_task(run, gateway, row, environment, prefix, record)
        if "evaluation" in record and run.recorder is not None and not run.dry_run:
            record["references"] = write_references(row, run.recorder.task_dir(row.instance_id))
    except BaseException as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        record["ended_at"] = utc(time.time())
        add_notes(run, record, prefix)
        run.records.append(record)
        if run.recorder is not None:
            run.recorder.append(record)


async def attempt_task(
    run: Run, gateway: Gateway, row: Instance, environment: Environment, prefix: str, record: dict[str, object]
) -> None:
    agent, backend, out = run.agent, run.backend, run.out
    image = environment.sandbox_tag
    task = row.public_task()
    if run.dry_run:
        archive = run.var / "sources" / f"{task.base_commit}.tar.gz"
    else:
        archive = download_source(task, run.var, run.fetch)
    name = sandbox_name(task.instance_id, agent)
    attempt = f"{name}-{secrets.token_hex(4)}"
    task_dir = run.recorder.task_dir(task.instance_id) if run.recorder else run.var / "attempts" / attempt
    record.update(attempt_id=attempt, sandbox=name)
    token = await gateway.issue(attempt, (run.model,))
    collected = None
    try:
        async with execution_sandbox(
            backend,
            name,
            image,
            network=run.gateway_config.agent_network(),
            max_duration=run.agent_timeout + SANDBOX_GRACE,
        ) as sandbox:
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
            await check_gateway(run, sandbox, token, prefix)
            record["gateway_check"] = "passed"
            if run.recorder is not None:
                print(f"{prefix} agent {agent.name} running (deadline {run.agent_timeout:g}s)", file=out)
                outcome = await run_agent(
                    backend,
                    sandbox,
                    agent,
                    task_text=render_task(task),
                    gateway_url=run.gateway_config.guest_url(),
                    token=token,
                    model=run.model,
                    timeout=run.agent_timeout,
                    output_dir=None if run.dry_run else task_dir,
                    progress=lambda line: print(f"{prefix} agent {line}", file=out, flush=True),
                )
                record["agent_run"] = agent_summary(outcome, agent.output)
                print(f"{prefix} agent {describe_outcome(outcome)}", file=out)
                collected = await collect_submission(backend, sandbox, task_dir / "submission.patch")
        print(f"{prefix} microVM {name} deleted", file=out)
    finally:
        await gateway.revoke(token)
        log = task_dir / "inference.jsonl"
        if not await gateway.collect(attempt, log) and not run.dry_run and run.recorder is not None:
            log.parent.mkdir(parents=True, exist_ok=True)
            log.touch()  # every attempt has an inference log, empty if it made no calls
        if log.exists():
            summary = inference_summary(log)
            summary["tool_time_s"] = tool_time(record.get("agent_run"), summary)
            record["inference"] = summary
            print(f"{prefix} inference log {log} ({describe_inference(summary)})", file=out)
            for error in summary["errors"][:3]:
                print(f"{prefix}   {error['count']}x {error['error'][:200]}", file=out)
    if collected is None:
        return
    record.update(evaluate_submission(row, collected, task_dir, prefix, out))
    if not run.tests:
        return
    # The agent's microVM is gone by now: one microVM at a time besides the gateway.
    evaluation = record["evaluation"]
    quality_image = environment.quality.get(row.instance_id)
    if evaluation["classification"] not in GRADED_CLASSIFICATIONS:
        tests = not_run(f"evaluation patch {evaluation['classification']}")
        if quality_image:
            record["quality"] = quality_not_run(f"evaluation patch {evaluation['classification']}", quality_image[1])
    else:
        eval_name = eval_sandbox_name(task.instance_id, attempt)
        print(f"{prefix} tests running in microVM {eval_name} (deadline {run.test_timeout:g}s)", file=out, flush=True)
        try:
            tests = await run_hidden_tests(
                backend,
                row,
                image=quality_image[0] if quality_image else environment.env_tag,
                archive=archive,
                evaluation_patch=evaluation["patch"],
                name=eval_name,
                output_dir=None if run.dry_run else task_dir,
                timeout=run.test_timeout,
                quality=quality_image[1] if quality_image else None,
            )
        except BaseException as exc:
            record["tests"] = {"status": "error", "reason": f"{type(exc).__name__}: {exc}", "resolved": None}
            if quality_image:
                record["quality"] = quality_not_run(f"{type(exc).__name__}: {exc}", quality_image[1])
            raise
        print(f"{prefix} microVM {eval_name} deleted", file=out)
        if "quality" in tests:
            record["quality"] = tests.pop("quality")
    record["tests"] = tests
    print_tests(tests, prefix, out)
    if "quality" in record:
        print(f"{prefix} quality {describe_quality(record['quality'])}", file=out)
    if tests["resolved"]:
        run.resolved.append(row.instance_id)


def add_notes(run: Run, record: dict[str, object], prefix: str) -> None:
    """Derived notes on how the attempt ended; never allowed to lose the record."""
    if run.recorder is None or run.dry_run:
        return
    try:
        notes = diagnose(record, run.recorder.task_dir(str(record["instance_id"])))
    except Exception as exc:  # a rule bug must not cost the attempt its record
        record["notes"] = {"rules_version": RULES_VERSION, "error": f"{type(exc).__name__}: {exc}", "items": []}
        return
    record["notes"] = {"rules_version": RULES_VERSION, "items": notes}
    if notes:
        print(f"{prefix} notes {describe_notes(notes)}", file=run.out)


def tool_time(agent_run: object, inference: dict[str, object]) -> float | None:
    """Agent time spent outside model calls (commands, tests); None if either side is unknown."""
    duration = agent_run.get("duration_s") if isinstance(agent_run, dict) else None
    model_time = inference.get("model_time_s")
    if not isinstance(duration, (int, float)) or not isinstance(model_time, (int, float)):
        return None
    return round(max(duration - model_time, 0.0), 3)


def tokens(count: float) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.2f} M"
    if count >= 1_000:
        return f"{count / 1_000:.0f} k"
    return f"{count:g}"


def describe_inference(summary: dict[str, object]) -> str:
    parts = [
        f"{summary['calls']} calls",
        f"{summary['failures']} failed",
        f"${summary['response_cost']:.4f}",
        f"{tokens(summary['prompt_tokens'])} prompt / {tokens(summary['completion_tokens'])} completion tokens",
    ]
    if summary.get("max_prompt_tokens"):
        parts.append(f"peak context {tokens(summary['max_prompt_tokens'])}")
    if summary.get("last_finish_reason") is not None:
        parts.append(f"last reply {summary['last_finish_reason']}")
    return ", ".join(parts)


def describe_totals(totals: dict[str, object]) -> str:
    text = (
        f"cost ${totals['cost']:.4f}, {tokens(totals['prompt_tokens'])} prompt / "
        f"{tokens(totals['completion_tokens'])} completion tokens in {totals['calls']} calls"
    )
    if totals["cost_per_resolved"] is not None:
        text += f", ${totals['cost_per_resolved']:.4f} per resolved task"
    return text


def agent_summary(outcome, output_format: str) -> dict[str, object]:
    return {
        "exit_code": outcome.exit_code,
        "timed_out": outcome.timed_out,
        "error": outcome.error,
        "duration_s": round(outcome.ended_at - outcome.started_at, 3),
        "output_format": output_format,
        "stdout": outcome.stdout,
        "stderr": outcome.stderr,
    }


def describe_outcome(outcome) -> str:
    took = f"{outcome.ended_at - outcome.started_at:.0f}s"
    if outcome.timed_out:
        return f"stopped at the deadline after {took}"
    if outcome.exit_code is None:
        return f"failed after {took}: {outcome.error}"
    return f"exited {outcome.exit_code} after {took}"


REFERENCE_FILES = (("golden.patch", "patch"), ("test.patch", "test_patch"))


def write_references(row: Instance, task_dir: Path) -> dict[str, object]:
    """The dataset's golden patch and test patch, next to the agent's patches, for review.

    Written on the host once the evaluation is complete, after the evaluation microVM is
    gone: the golden patch never enters a microVM, and the agent's microVM never sees
    var/. Recorded by size and sha256 only; the content is in the dataset.
    """
    references: dict[str, object] = {}
    for name, field_name in REFERENCE_FILES:
        data = getattr(row, field_name).encode()
        path = task_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        references[name.replace(".", "_")] = file_info(path, data)
    return references


def evaluate_submission(row: Instance, collected, task_dir: Path, prefix: str, out: TextIO) -> dict[str, object]:
    """Record the submission patch and sanitize it into the evaluation patch."""
    submission: dict[str, object] = {"status": collected.status}
    if collected.size is not None:
        submission["bytes"] = collected.size
    if collected.data is not None:
        submission.update(file_info(task_dir / "submission.patch", collected.data))
        submission["patch"] = collected.data.decode("utf-8", errors="replace")
    data = collected.data if collected.status == "file" else None
    if collected.status == "oversized":
        result = sanitize(b"x" * (collected.size or 0))  # classified by size only; nothing was copied
    else:
        result = sanitize(data, set(patch_paths(row.test_patch)))
    evaluation: dict[str, object] = result.to_dict()
    if collected.status in ("symlink", "not-a-file"):
        evaluation["detail"] = f"/workspace/submission.patch is a {collected.status.replace('-', ' ')}"
    if result.evaluation_patch is not None:
        path = task_dir / "evaluation.patch"
        path.write_text(result.evaluation_patch)
        evaluation.update(file_info(path, result.evaluation_patch.encode()))
        evaluation["patch"] = result.evaluation_patch
    kept = sum(1 for f in result.files if f.kept)
    print(
        f"{prefix} submission {collected.status}"
        + (f" ({collected.size} bytes)" if collected.size is not None else "")
        + f", evaluation {result.classification} ({kept} of {len(result.files)} files kept)",
        file=out,
    )
    return {"submission": submission, "evaluation": evaluation}


async def check_gateway(run: Run, sandbox: object, token: str, prefix: str) -> None:
    """Check from inside the microVM that only the gateway is reachable (ADR-0005)."""
    env = guest_check_env(run.gateway_config, token, run.model, run.agent.provider_api, smoke=run.smoke)
    result = await run.backend.exec(
        sandbox, ["python3", "-c", GUEST_CHECK], user=GUEST_USER, cwd=GUEST_WORKSPACE, timeout=CHECK_TIMEOUT, env=env
    )
    if run.dry_run:
        return
    for line in result.stdout.splitlines():
        try:
            check = json.loads(line)
        except json.JSONDecodeError:
            continue
        details = {k: v for k, v in check.items() if k not in ("check", "ok")}
        mark = "ok  " if check.get("ok") else "FAIL"
        print(f"{prefix}   {mark} {check.get('check')} {json.dumps(details)[:300]}", file=run.out)
    if result.exit_code != 0:
        raise SandboxError(f"gateway check failed in the microVM: {result.stderr.strip()[-500:] or 'see FAIL above'}")


def sandbox_name(instance_id: str, agent: AgentDefinition) -> str:
    return slug(f"exec-{instance_id}-{agent.name}-{agent.version}")[:128]

