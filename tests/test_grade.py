from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agent_evaluation.agents import AgentDefinitionError, load_agent, parse_agent, render
from agent_evaluation.dataset import DatasetError, load_dataset, patch_paths
from agent_evaluation import grade

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "benchmarks" / "dataset.jsonl"
AGENTS = ROOT / "agents"


@pytest.fixture(scope="module")
def dataset():
    return load_dataset(DATASET)


def _row(**changes):
    row = json.loads(DATASET.read_text().splitlines()[1])
    row.update(changes)
    return row


def _write(tmp_path: Path, *rows) -> Path:
    path = tmp_path / "dataset.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


# Dataset


def test_loads_every_instance(dataset):
    assert len(dataset.instances) == 21
    assert all(len(i.base_commit) == 40 for i in dataset.instances)


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"base_commit": "HEAD"}, "base_commit"),
        ({"instance_id": "../escape"}, "instance_id"),
        ({"base_image": "python:latest; rm -rf /"}, "base_image"),
        ({"FAIL_TO_PASS": []}, "FAIL_TO_PASS"),
        ({"PASS_TO_PASS": "x"}, "PASS_TO_PASS"),
        ({"requirements_cutoff": "yesterday"}, "requirements_cutoff"),
    ],
)
def test_rejects_invalid_rows(tmp_path, changes, message):
    with pytest.raises(DatasetError, match=message):
        load_dataset(_write(tmp_path, _row(**changes)))


def test_rejects_duplicate_ids(tmp_path):
    with pytest.raises(DatasetError, match="duplicate"):
        load_dataset(_write(tmp_path, _row(), _row()))


def test_patch_paths_include_both_sides():
    patch = "diff --git a/old.py b/new.py\nsimilarity index 90%\n"
    assert patch_paths(patch) == ("old.py", "new.py")


# Agent definitions


@pytest.mark.parametrize("name", ["claude-code", "codex"])
def test_shipped_agents_load(name):
    agent = load_agent(name, AGENTS)
    assert agent.name == name
    assert agent.version in agent.rendered_install_commands()[0]


@pytest.mark.parametrize("name", ["claude-code", "codex"])
def test_shipped_agents_inventory_avoids_npm9_long_crash(name):
    # Debian trixie's npm 9.2 crashes in `npm ls --long` on uninstalled optional
    # per-platform packages; --json reports them without failing.
    agent = load_agent(name, AGENTS)
    assert "--long" not in agent.inventory and "--json" in agent.inventory


def test_version_override_must_be_exact():
    agent = load_agent("claude-code", AGENTS)
    assert agent.with_version("2.1.400").version == "2.1.400"
    for bad in ("latest", "^2.1.0", "2.x", "2.1.0 && curl evil"):
        with pytest.raises(AgentDefinitionError):
            agent.with_version(bad)


def test_render_placeholders():
    assert render("{a}-{{b}}", {"a": "1"}, frozenset({"a"})) == "1-{b}"
    with pytest.raises(AgentDefinitionError, match="not allowed"):
        render("{attempt_token}", {"attempt_token": "t"}, frozenset({"version"}))
    with pytest.raises(AgentDefinitionError, match="brace"):
        render("{ oops", {}, frozenset())


def test_token_placeholder_rejected_in_install_commands():
    import tomllib

    data = tomllib.loads((AGENTS / "claude-code.toml").read_text())
    data["install"]["commands"] = ["echo {attempt_token}"]
    with pytest.raises(AgentDefinitionError, match="not allowed"):
        parse_agent(data, Path("bad.toml"))


# Images


def _task(**changes):
    from agent_evaluation.dataset import PublicTask

    fields = dict(
        instance_id="django__django-1",
        repo="django/django",
        base_commit="a" * 40,
        base_image="python:3.12.16-slim-trixie",
        requirements_cutoff="2026-11-23T14:37:15Z",
        problem_statement="statement",
    )
    fields.update(changes)
    return PublicTask(**fields)


def test_env_key_depends_on_base_image_cutoff_and_requirements():
    from agent_evaluation.images import env_key

    base = env_key(_task(), "r1")
    assert base == env_key(_task(base_commit="b" * 40), "r1")  # commit alone does not matter
    assert base != env_key(_task(), "r2")
    assert base != env_key(_task(requirements_cutoff="2026-01-01T00:00:00Z"), "r1")
    assert base != env_key(_task(base_image="python:3.13.1-slim-trixie"), "r1")


def test_execution_sandbox_dockerfile():
    from agent_evaluation.images import render_agent_dockerfile

    agent = load_agent("claude-code", AGENTS).with_version("2.1.400")
    dockerfile = render_agent_dockerfile("localhost/django-bench-env:abc", agent)
    assert dockerfile.splitlines()[2] == "FROM localhost/django-bench-env:abc"
    assert "@anthropic-ai/claude-code@2.1.400" in dockerfile
    assert "grep -qF -- 2.1.400" in dockerfile
    assert dockerfile.index("USER root") < dockerfile.index("npm install") < dockerfile.index("USER bench")
    assert "WORKDIR /workspace" in dockerfile
    assert "git clone" not in dockerfile


# grade AGENT.toml, with fake Podman, fake microsandbox and fake downloads


class FakeRunner:
    dry_run = False

    def __init__(self, existing=(), fail=()):
        self.existing = set(existing)
        self.fail = set(fail)
        self.calls = []

    def run(self, argv, *, check=True, timeout=None, stream=False):
        import subprocess

        from agent_evaluation.runner import CommandError

        argv = list(argv)
        self.calls.append(argv)
        code = 0
        if argv[:3] == ["podman", "image", "exists"]:
            code = 0 if argv[3] in self.existing else 1
        if tuple(argv[:2]) in self.fail:
            code = 125
        if check and code:
            raise CommandError(argv, code, "boom")
        return subprocess.CompletedProcess(argv, code, "6.2.1\n", "")

    def commands(self, *prefix):
        return [c for c in self.calls if c[: len(prefix)] == list(prefix)]


class FakeBackend:
    def __init__(self, images=(), exit_code=0, copy_error=None):
        from agent_evaluation.sandbox import ExecResult

        self.images = set(images)
        self.result = ExecResult(exit_code, "", "provision failed")
        self.copy_error = copy_error
        self.calls = []

    async def image_exists(self, tag):
        return tag in self.images

    async def load_image(self, archive, tag):
        self.calls.append(("load", tag))
        self.images.add(tag)

    async def create(self, name, image, *, cpus, memory_gib, max_duration):
        self.calls.append(("create", name, image))
        return name

    async def copy_in(self, sandbox, host_path, guest_path):
        self.calls.append(("copy", sandbox, Path(host_path).name, guest_path))
        if self.copy_error:
            raise self.copy_error

    async def exec(self, sandbox, argv, *, user, cwd, timeout):
        self.calls.append(("exec", sandbox, user, cwd))
        return self.result

    async def destroy(self, sandbox):
        self.calls.append(("destroy", sandbox))

    def ops(self, kind):
        return [c for c in self.calls if c[0] == kind]


def fake_fetch(requirements=lambda url: b"Django test requirements\n"):
    def fetch(url, max_bytes):
        if url.endswith("py3.txt"):
            return requirements(url)
        return b"archive for " + url.encode()

    return fetch


def _grade(tmp_path, monkeypatch, *args, runner=None, backend=None, fetch=None):
    monkeypatch.chdir(ROOT)
    out = io.StringIO()
    runner = runner or FakeRunner()
    backend = backend or FakeBackend()
    code = grade.main(
        ["agents/codex.toml", "--var", str(tmp_path / "var"), *args],
        out=out,
        runner=runner,
        backend=backend,
        fetch=fetch or fake_fetch(),
    )
    return code, out.getvalue(), runner, backend


def test_grade_builds_once_and_cleans_up_every_sandbox(tmp_path, monkeypatch):
    code, out, runner, backend = _grade(tmp_path, monkeypatch)
    assert code == 0
    assert "images   1 environment, 1 execution-sandbox" in out
    assert len(runner.commands("podman", "build")) == 2
    assert len(runner.commands("podman", "save")) == 1
    assert len(backend.ops("load")) == 1
    assert len(backend.ops("create")) == len(backend.ops("destroy")) == 21
    assert out.count(" created for ") == out.count(" deleted") == 21
    first = backend.calls[1:5]
    name = first[0][1]
    assert [c[0] for c in first] == ["create", "copy", "exec", "destroy"]
    assert first[0][2].startswith("localhost/execution-sandbox:") and first[0][2].endswith("-codex-0.179.0")
    assert first[1][3] == "/tmp/source.tar.gz"
    assert first[2] == ("exec", name, "bench", "/workspace")
    dockerfiles = list((tmp_path / "var" / "builds").glob("*/Dockerfile"))
    assert len(dockerfiles) == 1 and "@openai/codex@0.179.0" in dockerfiles[0].read_text()


def test_grade_separates_environments_by_requirements(tmp_path, monkeypatch):
    by_commit = lambda url: url.encode()  # every commit gets different requirements
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, runner, _ = _grade(tmp_path, monkeypatch, *ids, fetch=fake_fetch(by_commit))
    assert code == 0
    assert "images   2 environment, 2 execution-sandbox" in out
    assert len(runner.commands("podman", "build")) == 4


def test_grade_skips_existing_images(tmp_path, monkeypatch):
    from agent_evaluation.images import env_key, env_tag, execution_sandbox_tag

    agent = load_agent("codex", AGENTS)
    instance = load_dataset(DATASET).get("django__django-21127")
    import hashlib

    key = env_key(instance.public_task(), hashlib.sha256(b"Django test requirements\n").hexdigest())
    runner = FakeRunner(existing={env_tag(key), execution_sandbox_tag(key, agent)})
    backend = FakeBackend(images={execution_sandbox_tag(key, agent)})
    code, out, runner, backend = _grade(
        tmp_path, monkeypatch, "--instance", "django__django-21127", runner=runner, backend=backend
    )
    assert code == 0
    assert not runner.commands("podman", "build") and not runner.commands("podman", "save")
    assert not backend.ops("load")
    assert len(backend.ops("create")) == 1


def test_grade_destroys_sandbox_when_provisioning_fails(tmp_path, monkeypatch):
    backend = FakeBackend(exit_code=2)
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    assert code == 1
    assert len(backend.ops("destroy")) == 1
    assert "provisioning exec-django-django-21127-codex-0-179-0 exited 2" in out
    assert "1 of 1 tasks failed: django__django-21127" in out


def test_grade_destroys_sandbox_when_copy_raises(tmp_path, monkeypatch):
    from agent_evaluation.sandbox import SandboxError

    backend = FakeBackend(copy_error=SandboxError("copy failed"))
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, _, backend = _grade(tmp_path, monkeypatch, *ids, backend=backend)
    assert code == 1
    assert len(backend.ops("create")) == len(backend.ops("destroy")) == 2  # continues with the next task


def test_grade_rejects_tampered_source_archive(tmp_path, monkeypatch):
    instance = load_dataset(DATASET).get("django__django-21127")
    sources = tmp_path / "var" / "sources"
    sources.mkdir(parents=True)
    (sources / f"{instance.base_commit}.tar.gz").write_bytes(b"tampered")
    (sources / f"{instance.base_commit}.tar.gz.sha256").write_text("0" * 64 + "\n")
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", instance.instance_id)
    assert code == 1
    assert "does not match the record" in out
    assert not backend.ops("create")


def test_grade_records_source_sha256_on_first_download(tmp_path, monkeypatch):
    import hashlib

    instance = load_dataset(DATASET).get("django__django-21127")
    code, _, _, _ = _grade(tmp_path, monkeypatch, "--instance", instance.instance_id)
    archive = tmp_path / "var" / "sources" / f"{instance.base_commit}.tar.gz"
    record = archive.with_name(archive.name + ".sha256").read_text().strip()
    assert code == 0 and record == hashlib.sha256(archive.read_bytes()).hexdigest()


def test_grade_dry_run_executes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    out = io.StringIO()
    args = ["agents/claude-code.toml", "--dry-run", "--instance", "django__django-21127", "--var", str(tmp_path / "var")]
    assert grade.main(args, out=out, fetch=fake_fetch()) == 0
    text = out.getvalue()
    assert "$ podman build --file benchmarks/Dockerfile" in text
    assert "Sandbox.create('exec-django-django-21127-claude-code-2-1-352'" in text
    assert "network=none" in text
    assert not (tmp_path / "var" / "sources").exists()
    assert not (tmp_path / "var" / "builds").exists()


def test_grade_preflight_requires_podman_machine(tmp_path, monkeypatch, capsys):
    runner = FakeRunner(fail={("podman", "info")})
    code, _, _, backend = _grade(tmp_path, monkeypatch, runner=runner)
    assert code == 2
    assert "podman machine start" in capsys.readouterr().err
    assert not backend.calls


def test_grade_prints_full_rows(tmp_path, monkeypatch):
    code, out, _, _ = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", "--full")
    assert code == 0
    assert '[1/1] using this {"instance_id": "django__django-21127"' in out


def test_grade_rejects_bad_inputs(monkeypatch, capsys):
    monkeypatch.chdir(ROOT)
    assert grade.main(["agents/missing.toml"], out=io.StringIO()) == 2
    assert grade.main(["agents/codex.toml", "--version", "latest"], out=io.StringIO()) == 2
    assert grade.main(["agents/codex.toml", "--instance", "nope"], out=io.StringIO()) == 2
    assert "error:" in capsys.readouterr().err
