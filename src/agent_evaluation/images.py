"""Image names and Podman builds.

Two images per environment key:

- `localhost/django-bench-env:<env-key>`: `benchmarks/Dockerfile`, unchanged.
- `localhost/execution-sandbox:<env-key>-<agent>-<version>-<agent-hash>`: the agent on top.

The environment key covers the content of `benchmarks/Dockerfile`, `base_image`,
`requirements_cutoff` and the content of `py3.txt`, so tasks that need the same
environment share both images, and editing the Dockerfile gives new tags. The
agent hash covers the generated agent Dockerfile, so changing an agent's packages
or install commands without changing its version also gives a new tag.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from pathlib import Path

from agent_evaluation.agents import AgentDefinition
from agent_evaluation.dataset import PublicTask
from agent_evaluation.runner import Runner

ENV_REPOSITORY = "localhost/django-bench-env"
SANDBOX_REPOSITORY = "localhost/execution-sandbox"
GUEST_USER = "bench"  # created by benchmarks/Dockerfile
GUEST_WORKSPACE = "/workspace"


def env_key(task: PublicTask, requirements_sha256: str, dockerfile_sha256: str) -> str:
    material = f"{dockerfile_sha256}\n{task.base_image}\n{task.requirements_cutoff}\n{requirements_sha256}"
    return hashlib.sha256(material.encode()).hexdigest()[:12]


def env_tag(key: str) -> str:
    return f"{ENV_REPOSITORY}:{key}"


def agent_layer_hash(key: str, agent: AgentDefinition) -> str:
    """Hash of the generated agent Dockerfile, without its comments (which name the file path)."""
    lines = [line for line in render_agent_dockerfile(env_tag(key), agent).splitlines() if not line.startswith("#")]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:12]


def execution_sandbox_tag(key: str, agent: AgentDefinition) -> str:
    return f"{SANDBOX_REPOSITORY}:{key}-{agent.name}-{agent.version}-{agent_layer_hash(key, agent)}"


def slug(text: str) -> str:
    """Letters, digits and single hyphens; safe for file and sandbox names."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^A-Za-z0-9]+", "-", text)).strip("-").lower()


def render_agent_dockerfile(base_tag: str, agent: AgentDefinition) -> str:
    lines = [
        f"# Execution sandbox: {agent.name} {agent.version} on {base_tag}",
        f"# Generated from {agent.path}; do not edit.",
        f"FROM {base_tag}",
        "USER root",
    ]
    if agent.apt_packages:
        packages = " ".join(shlex.quote(p) for p in agent.apt_packages)
        lines.append(
            "RUN apt-get update \\\n"
            f" && apt-get install -y --no-install-recommends {packages} \\\n"
            " && rm -rf /var/lib/apt/lists/*"
        )
    lines += [f"RUN {command}" for command in agent.rendered_install_commands()]
    if agent.inventory:
        lines.append(f"RUN {agent.inventory} > /etc/agent-packages.txt")
    lines += [
        f"RUN mkdir -p {GUEST_WORKSPACE} && chown {GUEST_USER}:{GUEST_USER} {GUEST_WORKSPACE}",
        f"USER {GUEST_USER}",
        f"RUN {agent.verify} | tee /tmp/agent-version"
        f" && grep -qF -- {shlex.quote(agent.version)} /tmp/agent-version",
        f"WORKDIR {GUEST_WORKSPACE}",
        "",
    ]
    return "\n".join(lines)


class ImageBuilder:
    """Builds and exports images with Podman."""

    def __init__(self, runner: Runner, benchmark_dockerfile: Path) -> None:
        self.runner = runner
        self.benchmark_dockerfile = benchmark_dockerfile

    def exists(self, tag: str) -> bool:
        return self.runner.run(["podman", "image", "exists", tag], check=False).returncode == 0

    def build_env(self, task: PublicTask, tag: str, context: Path) -> None:
        self.runner.run(
            [
                "podman", "build",
                "--file", str(self.benchmark_dockerfile),
                "--build-arg", f"BASE_IMAGE={task.base_image}",
                "--build-arg", f"REQUIREMENTS_CUTOFF={task.requirements_cutoff}",
                "--tag", tag,
                str(context),
            ],
            stream=True,
        )

    def build_execution_sandbox(self, base_tag: str, agent: AgentDefinition, tag: str, build_dir: Path) -> None:
        dockerfile = build_dir / "Dockerfile"
        if not self.runner.dry_run:
            build_dir.mkdir(parents=True, exist_ok=True)
            dockerfile.write_text(render_agent_dockerfile(base_tag, agent))
        self.runner.run(
            ["podman", "build", "--file", str(dockerfile), "--tag", tag, str(build_dir)],
            stream=True,
        )

    def build_generated(self, dockerfile_text: str, tag: str, build_dir: Path) -> None:
        """Build a generated Dockerfile with an empty context, e.g. the quality image (quality.py)."""
        dockerfile = build_dir / "Dockerfile"
        if not self.runner.dry_run:
            build_dir.mkdir(parents=True, exist_ok=True)
            dockerfile.write_text(dockerfile_text)
        self.runner.run(
            ["podman", "build", "--file", str(dockerfile), "--tag", tag, str(build_dir)],
            stream=True,
        )

    def build_gateway(self, tag: str, gateway_dir: Path) -> None:
        self.runner.run(
            ["podman", "build", "--file", str(gateway_dir / "Containerfile"), "--tag", tag, str(gateway_dir)],
            stream=True,
        )

    def export(self, tag: str, archive: Path) -> None:
        if not self.runner.dry_run:
            archive.parent.mkdir(parents=True, exist_ok=True)
            archive.unlink(missing_ok=True)
        self.runner.run(["podman", "save", "--format", "docker-archive", "--output", str(archive), tag])
