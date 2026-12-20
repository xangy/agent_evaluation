from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from agent_evaluation.agents import AgentDefinitionError, load_agent, parse_agent, render
from agent_evaluation.dataset import DatasetError, load_dataset, patch_paths
from agent_evaluation import grade

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
# The suite uses its own frozen agent and gateway definitions, so editing the
# examples in agents/ or the models in gateway/gateway.toml never breaks a test.
AGENTS = FIXTURES / "agents"
GATEWAY_TOML = FIXTURES / "gateway.toml"
SHIPPED_AGENTS = sorted((ROOT / "agents").glob("*.toml"))
MODEL = "test-model"
# Three real rows, frozen; benchmarks/dataset.jsonl is managed elsewhere and may change.
DATASET = FIXTURES / "dataset.jsonl"
ROWS = 3


def agent_path(name: str) -> str:
    return str(AGENTS / f"{name}.toml")


def gateway_path(tmp_path: Path) -> str:
    """The gateway's build files from gateway/, with the test configuration."""
    import shutil

    target = tmp_path / "gateway-config"
    if not target.exists():
        shutil.copytree(ROOT / "gateway", target, ignore=shutil.ignore_patterns("gateway.toml", "__pycache__"))
        shutil.copy(GATEWAY_TOML, target / "gateway.toml")
    return str(target / "gateway.toml")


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
    assert len(dataset.instances) == ROWS
    assert all(len(i.base_commit) == 40 for i in dataset.instances)


def test_shipped_dataset_is_valid():
    # Only that it loads; its rows are the dataset repository's to change.
    path = ROOT / "benchmarks" / "dataset.jsonl"
    if not path.exists():
        pytest.skip("no benchmarks/dataset.jsonl")
    assert load_dataset(path).instances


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


@pytest.mark.parametrize("path", SHIPPED_AGENTS + sorted(AGENTS.glob("*.toml")), ids=lambda p: f"{p.parent.name}/{p.name}")
def test_agent_definitions_load_and_render(path):
    # Only that each definition is valid; versions and models are the user's to change.
    agent = load_agent(str(path), AGENTS)
    assert agent.version in agent.rendered_install_commands()[0]
    agent.rendered_files("http://g", "t", "m")
    agent.rendered_gateway_env("http://g", "t", "m")
    # Debian trixie's npm 9.2 crashes in `npm ls --long` on uninstalled optional
    # per-platform packages; --json reports them without failing.
    assert "npm ls" not in agent.inventory or "--long" not in agent.inventory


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


def test_env_key_depends_on_dockerfile_base_image_cutoff_and_requirements():
    from agent_evaluation.images import env_key

    base = env_key(_task(), "r1", "d1")
    assert base == env_key(_task(base_commit="b" * 40), "r1", "d1")  # commit alone does not matter
    assert base != env_key(_task(), "r2", "d1")
    assert base != env_key(_task(), "r1", "d2")
    assert base != env_key(_task(requirements_cutoff="2026-01-01T00:00:00Z"), "r1", "d1")
    assert base != env_key(_task(base_image="python:3.13.1-slim-trixie"), "r1", "d1")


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


CHECK_OK = '{"check": "list models with attempt token", "ok": true}\n'


SUBMISSION = b"""diff --git a/django/utils/text.py b/django/utils/text.py
--- a/django/utils/text.py
+++ b/django/utils/text.py
@@ -1,2 +1,2 @@
 import re
-old = 1
+new = 2
"""


class FakeBackend:
    def __init__(
        self,
        images=(),
        exit_code=0,
        copy_error=None,
        check_exit=0,
        submission=SUBMISSION,
        agent_exit=0,
        test_word=lambda test_id: "ok",
        test_exit=0,
        eval_step_failure=None,
        quality_findings=((), ()),
        quality_output=None,
    ):
        from agent_evaluation.sandbox import ExecResult

        self.images = set(images)
        self.result = ExecResult(exit_code, "", "provision failed")
        self.check = ExecResult(check_exit, CHECK_OK if check_exit == 0 else '{"check": "x", "ok": false}\n', "")
        self.copy_error = copy_error
        self.calls = []
        self.networks = {}
        self.files = {}
        self.check_envs = []
        self.started = False
        self.submission = submission  # bytes, None (missing), or "symlink"
        self.agent_exit = agent_exit
        self.agent_runs = []
        self.written = {}
        self.test_word = test_word  # unittest status word per test ID in the evaluation microVM
        self.test_exit = test_exit  # runtests exit code; None: deadline passed
        self.eval_step_failure = eval_step_failure  # text in the step script that should fail
        self.eval_scripts = []
        self.eval_stdin = {}
        self.test_runs = []
        self.quality_findings = quality_findings  # findings before and after the patch
        self.quality_output = quality_output  # raw analysis stdout, overrides quality_findings
        self.quality_runs = []

    async def image_exists(self, tag):
        return tag in self.images

    async def load_image(self, archive, tag):
        self.calls.append(("load", tag))
        self.images.add(tag)

    async def create(self, name, image, *, cpus, memory_gib, max_duration, network):
        self.calls.append(("create", name, image))
        self.networks[name] = network
        return name

    async def copy_in(self, sandbox, host_path, guest_path):
        self.calls.append(("copy", sandbox, Path(host_path).name, guest_path))
        if self.copy_error:
            raise self.copy_error

    async def copy_out(self, sandbox, guest_path, host_path):
        self.calls.append(("copy_out", sandbox, guest_path))
        Path(host_path).parent.mkdir(parents=True, exist_ok=True)
        if guest_path == "/root/submission.snapshot":
            Path(host_path).write_bytes(self.submission)
        else:
            Path(host_path).write_text('{"status": "success", "prompt_tokens": 7, "completion_tokens": 3}\n')
        return True

    async def write_file(self, sandbox, guest_path, data):
        self.calls.append(("write", sandbox, guest_path))
        self.files.setdefault(guest_path, []).append(data.decode())

    async def exec(self, sandbox, argv, *, user, cwd, timeout, env=None, stdin=None):
        from agent_evaluation.sandbox import ExecResult

        self.calls.append(("exec", sandbox, user, cwd))
        script = argv[2] if argv[:2] == ["sh", "-c"] else ""
        if sandbox.startswith("eval-") and argv[0] == "/opt/quality/bin/python":
            self.quality_runs.append({"user": user, "cwd": cwd, "stdin": json.loads(stdin),
                                      "after": [script for script, _, _ in self.eval_scripts]})
            if self.quality_output is not None:
                return ExecResult(0, self.quality_output, "")
            findings = self.quality_findings[min(len(self.quality_runs), 2) - 1]
            return ExecResult(0, json.dumps({"files": [], "tools": {}, "findings": list(findings)}), "")
        if sandbox.startswith("eval-"):
            self.eval_scripts.append((script, user, cwd))
            if stdin is not None:
                self.eval_stdin[script.split()[2]] = stdin.decode()
            if self.eval_step_failure and self.eval_step_failure in script:
                return ExecResult(1, "", "error: patch failed: django/utils/text.py:1")
            return ExecResult(0, "", "")
        if sandbox == "inference-gateway":
            if argv[0] == "python3":
                self.egress_envs = getattr(self, "egress_envs", []) + [dict(env)]
                return ExecResult(0, '{"check": "reach model server", "ok": true, "host": "openrouter.ai"}\n', "")
            return ExecResult(0, "", "")
        if argv[0] == "python3":
            self.check_envs.append(dict(env))
            return self.check
        if script == "kill -KILL -1":
            return ExecResult(0, "", "")
        if "cat > " in script:
            self.written[script.rsplit(" ", 1)[1]] = stdin.decode()
            return ExecResult(0, "", "")
        if "submission.snapshot" in script:
            if self.submission is None:
                return ExecResult(0, "missing\n", "")
            if self.submission == "symlink":
                return ExecResult(0, "symlink\n", "")
            return ExecResult(0, f"file {len(self.submission)}\n", "")
        return self.result

    async def stream(self, sandbox, argv, *, user, cwd, timeout, on_stdout, on_stderr, env=None, stdin=None):
        from agent_evaluation.sandbox import StreamResult

        self.calls.append(("stream", sandbox, user, cwd))
        if sandbox.startswith("eval-"):
            labels = [a for a in argv[7:]]
            self.test_runs.append({"argv": list(argv), "env": dict(env), "user": user, "cwd": cwd, "timeout": timeout})
            for label in labels:
                name = label.rsplit(".", 1)[1]
                on_stderr(f"{name} ({label}) ... {self.test_word(label)}\n".encode())
            if self.test_exit is None:
                return StreamResult(None, True, f"deadline of {timeout:g}s passed")
            return StreamResult(self.test_exit, False)
        self.agent_runs.append(
            {"argv": list(argv), "env": dict(env), "stdin": stdin, "user": user, "cwd": cwd, "timeout": timeout}
        )
        on_stdout(b'{"type": "turn.')
        on_stdout(b'completed"}\n')
        on_stderr(b"retrying after 529\nagent log\n")
        if self.agent_exit is None:
            return StreamResult(None, True, f"deadline of {timeout:g}s passed")
        return StreamResult(self.agent_exit, False)

    async def start(self, sandbox, argv, *, user, cwd, env=None):
        self.calls.append(("start", sandbox, user, tuple(argv)))
        self.start_env = dict(env)
        self.started = True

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


def _grade(tmp_path, monkeypatch, *args, runner=None, backend=None, fetch=None, environ=None, port_busy=False):
    monkeypatch.chdir(ROOT)
    out = io.StringIO()
    runner = runner or FakeRunner()
    backend = backend or FakeBackend()

    def http_get(url, timeout):  # LiteLLM answers once the gateway process is started
        return 200 if backend.started or port_busy else 0

    code = grade.main(
        [agent_path("codex"), "--var", str(tmp_path / "var"), "--gateway", gateway_path(tmp_path), "--dataset", str(DATASET), *args],
        out=out,
        runner=runner,
        backend=backend,
        fetch=fetch or fake_fetch(),
        environ=environ if environ is not None else {"OPENROUTER_API_KEY": "sk-or-test"},
        http_get=http_get,
    )
    return code, out.getvalue(), runner, backend


def exec_creates(backend):
    return [c for c in backend.ops("create") if c[1].startswith("exec-")]


def test_grade_builds_once_and_cleans_up_every_sandbox(tmp_path, monkeypatch):
    code, out, runner, backend = _grade(tmp_path, monkeypatch)
    assert code == 0
    assert "images   1 environment, 1 execution-sandbox" in out
    # environment, execution sandbox, gateway, and the quality image for evaluation
    assert len(runner.commands("podman", "build")) == 4
    assert len(runner.commands("podman", "save")) == 3  # the environment image itself is not loaded
    assert len(backend.ops("load")) == 3
    assert len(exec_creates(backend)) == ROWS
    evals = [c for c in backend.ops("create") if c[1].startswith("eval-")]
    assert len(evals) == ROWS and all(c[2].startswith("localhost/django-bench-eval:") for c in evals)
    assert len(backend.ops("create")) == len(backend.ops("destroy")) == 2 * ROWS + 1  # and the gateway
    assert out.count(" created for ") == ROWS and out.count(" deleted") == 2 * ROWS
    assert out.count(" tests resolved ") == ROWS and f"resolved {ROWS} of {ROWS} tasks" in out
    assert backend.calls[-1] == ("destroy", "inference-gateway")
    task = [c for c in backend.calls if c[0] != "load" and c[1] != "inference-gateway"]
    assert ("exec", "inference-gateway", "root", "/") in backend.calls  # chown/chmod of config and tokens
    name = task[0][1]
    assert [c[0] for c in task[:3]] == ["create", "copy", "exec"]
    assert task[task.index(("destroy", name)) - 1] == ("copy_out", name, "/root/submission.snapshot")
    assert task[0][2].startswith("localhost/execution-sandbox:") and "-codex-0.179.0-" in task[0][2]
    assert task[1][3] == "/tmp/source.tar.gz"
    assert task[2] == ("exec", name, "bench", "/workspace")
    dockerfiles = sorted((tmp_path / "var" / "builds").glob("*/Dockerfile"))
    assert len(dockerfiles) == 2
    assert "@openai/codex@0.179.0" in dockerfiles[1].read_text()
    assert "/opt/quality/bin/pip install" in dockerfiles[0].read_text()


def test_grade_separates_environments_by_requirements(tmp_path, monkeypatch):
    by_commit = lambda url: url.encode()  # every commit gets different requirements
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, runner, _ = _grade(tmp_path, monkeypatch, *ids, fetch=fake_fetch(by_commit))
    assert code == 0
    assert "images   2 environment, 2 execution-sandbox" in out
    assert len(runner.commands("podman", "build")) == 7  # 2 environments, 2 sandboxes, 2 quality, 1 gateway


def test_grade_skips_existing_images(tmp_path, monkeypatch):
    from agent_evaluation.images import env_key, env_tag, execution_sandbox_tag

    agent = load_agent("codex", AGENTS)
    instance = load_dataset(DATASET).get("django__django-21127")
    import hashlib

    key = env_key(
        instance.public_task(),
        hashlib.sha256(b"Django test requirements\n").hexdigest(),
        hashlib.sha256((ROOT / "benchmarks" / "Dockerfile").read_bytes()).hexdigest(),
    )
    from agent_evaluation.gateway import gateway_tag

    from agent_evaluation.quality import DEFAULT_CONVENTION_VERSIONS, QualityTools, quality_tag

    tools = QualityTools(dict(DEFAULT_CONVENTION_VERSIONS), "")
    images = {execution_sandbox_tag(key, agent), gateway_tag(), env_tag(key), quality_tag(key, tools)}
    runner = FakeRunner(existing={env_tag(key), *images})
    backend = FakeBackend(images=images)
    code, out, runner, backend = _grade(
        tmp_path, monkeypatch, "--instance", "django__django-21127", runner=runner, backend=backend
    )
    assert code == 0
    assert not runner.commands("podman", "build") and not runner.commands("podman", "save")
    assert not backend.ops("load")
    assert len(exec_creates(backend)) == 1


def test_grade_destroys_sandbox_when_provisioning_fails(tmp_path, monkeypatch):
    backend = FakeBackend(exit_code=2)
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    assert code == 1
    assert len(backend.ops("destroy")) == 2  # the task's microVM and the gateway
    assert "provisioning exec-django-django-21127-codex-0-179-0 exited 2" in out
    assert "1 of 1 tasks failed: django__django-21127" in out


def test_grade_destroys_sandbox_when_copy_raises(tmp_path, monkeypatch):
    from agent_evaluation.sandbox import SandboxError

    backend = FakeBackend(copy_error=SandboxError("copy failed"))
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, _, backend = _grade(tmp_path, monkeypatch, *ids, backend=backend)
    assert code == 1
    assert len(backend.ops("create")) == len(backend.ops("destroy")) == 3  # continues with the next task


def test_grade_rejects_tampered_source_archive(tmp_path, monkeypatch):
    instance = load_dataset(DATASET).get("django__django-21127")
    sources = tmp_path / "var" / "sources"
    sources.mkdir(parents=True)
    (sources / f"{instance.base_commit}.tar.gz").write_bytes(b"tampered")
    (sources / f"{instance.base_commit}.tar.gz.sha256").write_text("0" * 64 + "\n")
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", instance.instance_id)
    assert code == 1
    assert "does not match the record" in out
    assert not exec_creates(backend)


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
    args = [agent_path("claude-code"), "--dry-run", "--instance", "django__django-21127", "--var", str(tmp_path / "var"),
            "--gateway", gateway_path(tmp_path), "--dataset", str(DATASET)]
    assert grade.main(args, out=out, fetch=fake_fetch()) == 0
    text = out.getvalue()
    assert "$ podman build --file benchmarks/Dockerfile" in text
    assert "Sandbox.create('exec-django-django-21127-claude-code-2-1-352'" in text
    assert "network=egress host:4000, max_duration" in text  # the agent reaches only the gateway
    assert "Sandbox.create('inference-gateway'" in text
    assert "<" in text and "-byte script>" in text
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
    assert grade.main([agent_path("codex"), "--version", "latest"], out=io.StringIO()) == 2
    assert grade.main([agent_path("codex"), "--instance", "nope", "--gateway", str(GATEWAY_TOML), "--dataset", str(DATASET)], out=io.StringIO()) == 2
    assert "error:" in capsys.readouterr().err


# Inference gateway (ADR-0005)

def _gateway_config(tmp_path, body):
    from agent_evaluation.gateway import load_gateway_config

    path = tmp_path / "gateway.toml"
    path.write_text(body)
    return load_gateway_config(path)


HOSTED = """
schema_version = 1
port = 4000
default_model = "claude"

[[models]]
name = "claude"
litellm_model = "anthropic/claude-sonnet-5-5"
api_base = "https://api.anthropic.com"
api_key_env = "ANTHROPIC_API_KEY"

[[models]]
name = "local"
litellm_model = "ollama_chat/qwen3-coder:30b"
api_base = "http://host.microsandbox.internal:11434"
"""


def test_shipped_gateway_config_is_valid():
    # Only that it loads (the default is one of its models, api_bases are allowed);
    # which models it lists is the user's choice.
    from agent_evaluation.gateway import load_gateway_config

    config = load_gateway_config(ROOT / "gateway" / "gateway.toml")
    assert config.model(config.default_model)
    config.gateway_network()
    config.agent_network()


def test_gateway_config_routes_models():
    from agent_evaluation.gateway import load_gateway_config

    config = load_gateway_config(GATEWAY_TOML)
    assert config.default_model == MODEL
    assert [m.name for m in config.models] == [MODEL, "lan-model", "vendor-model"]
    assert config.model(MODEL).litellm_model == "openrouter/test-vendor/test-model"
    assert config.required_env() == ("ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")
    network = config.gateway_network()
    assert network.describe() == (
        "egress openrouter.ai:443, 192.168.1.37:11434, api.anthropic.com:443; dns; domains checked by sni; "
        "published 127.0.0.1:4000"
    )
    # A run's gateway serves, needs keys for and reaches only the run's model.
    served = config.serving("lan-model")
    assert [m.name for m in served.models] == ["lan-model"] and served.required_env() == ()
    assert served.gateway_network().describe() == "egress 192.168.1.37:11434; published 127.0.0.1:4000"
    assert [m["model_name"] for m in config.serving(MODEL).litellm_config()["model_list"]] == [MODEL]
    assert config.agent_network().describe() == "egress host:4000"
    assert config.guest_url() == "http://host.microsandbox.internal:4000"


def test_gateway_network_and_config_for_hosted_models(tmp_path):
    from agent_evaluation.sandbox import Egress

    config = _gateway_config(tmp_path, HOSTED)
    network = config.gateway_network()
    assert network.egress == (Egress("domain", 443, "api.anthropic.com"), Egress("host", 11434))
    assert network.dns and network.published == (4000,)
    assert not network.strict_hostnames
    assert not config.agent_network().dns
    assert config.agent_network().strict_hostnames
    litellm = config.litellm_config()
    assert litellm["model_list"][0]["litellm_params"]["api_key"] == "os.environ/ANTHROPIC_API_KEY"
    assert litellm["general_settings"]["custom_auth"] == "eval_gateway.user_api_key_auth"
    assert config.required_env() == ("ANTHROPIC_API_KEY",)


@pytest.mark.parametrize(
    "change, message",
    [
        (('api_base = "https://api.anthropic.com"', 'api_base = "http://api.anthropic.com"'), "plain http"),
        (('api_base = "https://api.anthropic.com"', 'api_base = "http://8.8.8.8"'), "plain http"),
        (('default_model = "claude"', 'default_model = "nope"'), "is not in"),
        (('name = "local"', 'name = "claude"'), "duplicate"),
        (('api_key_env = "ANTHROPIC_API_KEY"', 'api_key_env = "sk-ant-123"'), "environment variable name"),
        (("port = 4000", "port = 80"), "port must be"),
    ],
)
def test_gateway_config_rejects(tmp_path, change, message):
    from agent_evaluation.gateway import GatewayError

    with pytest.raises(GatewayError, match=message):
        _gateway_config(tmp_path, HOSTED.replace(*change))


def test_provider_keys_come_from_the_shell(tmp_path):
    from agent_evaluation.gateway import GatewayError, provider_env

    config = _gateway_config(tmp_path, HOSTED)
    with pytest.raises(GatewayError, match="set ANTHROPIC_API_KEY"):
        provider_env(config, {})
    assert provider_env(config, {"ANTHROPIC_API_KEY": "k", "OTHER": "x"}) == {"ANTHROPIC_API_KEY": "k"}


def test_gateway_tag_follows_image_inputs(tmp_path):
    import shutil

    from agent_evaluation.gateway import gateway_tag

    copy = tmp_path / "gateway"
    shutil.copytree(ROOT / "gateway", copy)
    before = gateway_tag(copy)
    assert before.startswith("localhost/inference-gateway:litellm-1.113.2-")
    (copy / "eval_gateway.py").write_text((copy / "eval_gateway.py").read_text() + "\n# changed\n")
    assert gateway_tag(copy) != before


def test_grade_gives_each_attempt_its_own_token_and_revokes_it(tmp_path, monkeypatch):
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, _, backend = _grade(tmp_path, monkeypatch, *ids)
    assert code == 0
    # The gateway reaches only the run's model server, port published; LiteLLM runs as `gateway`.
    assert backend.networks["inference-gateway"].describe() == (
        "egress openrouter.ai:443; dns; domains checked by sni; published 127.0.0.1:4000"
    )
    assert backend.start_env["OPENROUTER_API_KEY"] == "sk-or-test"
    start = backend.ops("start")[0]
    assert start[2] == "gateway" and start[3][:3] == ("litellm", "--config", "/etc/gateway/config.yaml")
    assert backend.start_env["PYTHONPATH"] == "/opt/gateway"
    # Each agent microVM reaches only the gateway, with its own token.
    tokens = [env["GW_TOKEN"] for env in backend.check_envs]
    assert len(set(tokens)) == 2
    for env in backend.check_envs:
        assert env["GW_URL"] == "http://host.microsandbox.internal:4000"
        assert env["GW_MODEL"] == MODEL and env["GW_API"] == "openai-responses"
        # Every model server in gateway.toml stays unreachable from the agent, not only the run's.
        assert {"192.168.1.37:11434", "openrouter.ai:443", "api.anthropic.com:443"} <= set(env["GW_BLOCKED"].split(","))
    for name, network in backend.networks.items():
        if name.startswith("exec-"):
            assert network.describe() == "egress host:4000"
    # tokens.json holds only digests, and is empty once every attempt has ended.
    documents = backend.files["/etc/gateway/tokens.json"]
    assert all(token not in document for token in tokens for document in documents)
    assert json.loads(documents[-1]) == {"tokens": {}}
    assert len(documents) == 1 + 2 * 2  # empty at start, then issue and revoke per attempt
    logs = list((tmp_path / "var" / "runs").glob("*/*/inference.jsonl"))
    assert len(logs) == 2 and "inference log" in out


def test_grade_fails_task_when_gateway_check_fails(tmp_path, monkeypatch):
    backend = FakeBackend(check_exit=1)
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    assert code == 1
    assert "FAIL x" in out and "gateway check failed" in out
    assert len(backend.ops("destroy")) == 2
    assert json.loads(backend.files["/etc/gateway/tokens.json"][-1]) == {"tokens": {}}


def test_grade_smoke_and_model_options(tmp_path, monkeypatch):
    args = ["--instance", "django__django-21127", "--smoke", "--model", "lan-model"]  # any configured model
    code, _, _, backend = _grade(tmp_path, monkeypatch, *args)
    assert code == 0 and backend.check_envs[0]["GW_SMOKE"] == "1"
    code, _, _, _ = _grade(tmp_path, monkeypatch, "--model", "unknown")
    assert code == 2


def test_grade_refuses_busy_gateway_port(tmp_path, monkeypatch, capsys):
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", port_busy=True)
    assert code == 2
    assert "already listens on http://127.0.0.1:4000" in capsys.readouterr().err
    assert not backend.ops("create")


def test_grade_requires_provider_keys(tmp_path, monkeypatch, capsys):
    path = tmp_path / "gateway"
    import shutil

    shutil.copytree(ROOT / "gateway", path)
    (path / "gateway.toml").write_text(HOSTED)
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--gateway", str(path / "gateway.toml"))
    assert code == 2
    assert "set ANTHROPIC_API_KEY" in capsys.readouterr().err
    assert not backend.calls


def test_microsandbox_network_is_deny_by_default():
    pytest.importorskip("microsandbox")
    from agent_evaluation.gateway import load_gateway_config
    from agent_evaluation.sandbox import NO_NETWORK, MicrosandboxBackend

    backend = MicrosandboxBackend()
    config = load_gateway_config(GATEWAY_TOML)
    agent = backend.network(config.agent_network())._to_dict()
    policy = agent["custom_policy"]
    assert policy["default_egress"] == policy["default_ingress"] == "deny"
    assert policy["rules"] == [
        {"action": "allow", "direction": "egress", "destination_kind": "group", "destination": "host",
         "protocol": "tcp", "port": "4000"}
    ]
    assert "ports" not in agent or not agent["ports"]
    assert backend.network(config.agent_network()).strict
    assert not backend.network(config.gateway_network()).strict
    gateway = backend.network(config.gateway_network())._to_dict()
    assert gateway["ports"] == [{"host_port": 4000, "guest_port": 4000, "bind": "127.0.0.1", "protocol": "tcp"}]
    assert {"action": "allow", "direction": "ingress", "protocol": "tcp", "port": "4000"} in (
        gateway["custom_policy"]["rules"]
    )
    assert backend.network(NO_NETWORK)._to_dict()["custom_policy"]["default_egress"] == "deny"


def test_lan_model_source_is_an_ip_rule(tmp_path):
    from agent_evaluation.sandbox import Egress

    config = _gateway_config(tmp_path, HOSTED.replace('"http://host.microsandbox.internal:11434"', '"http://192.168.1.37:11434"'))
    assert Egress("ip", 11434, "192.168.1.37") in config.gateway_network().egress


def test_microsandbox_ip_rule():
    pytest.importorskip("microsandbox")
    from agent_evaluation.sandbox import Egress, MicrosandboxBackend, NetworkSpec

    rules = MicrosandboxBackend().network(NetworkSpec(egress=(Egress("ip", 11434, "192.168.1.37"),)))._to_dict()
    assert rules["custom_policy"]["rules"] == [
        {"action": "allow", "direction": "egress", "destination_kind": "ip", "destination": "192.168.1.37",
         "protocol": "tcp", "port": "11434"}
    ]


def test_editing_benchmark_dockerfile_changes_image_tags(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    agent = load_agent("codex", AGENTS)
    rows = load_dataset(DATASET).instances[:1]
    dockerfile = tmp_path / "Dockerfile"
    dockerfile.write_bytes((ROOT / "benchmarks" / "Dockerfile").read_bytes())
    before = grade.resolve_environments(rows, agent, tmp_path / "var", fake_fetch(), dockerfile)
    dockerfile.write_text(dockerfile.read_text() + "RUN true\n")
    after = grade.resolve_environments(rows, agent, tmp_path / "var", fake_fetch(), dockerfile)
    (old,), (new,) = before.values(), after.values()
    assert old.env_tag != new.env_tag and old.sandbox_tag != new.sandbox_tag


def test_agent_definition_changes_change_the_sandbox_tag(tmp_path):
    import dataclasses
    import shutil

    from agent_evaluation.images import execution_sandbox_tag

    agent = load_agent("codex", AGENTS)
    tag = execution_sandbox_tag("k", agent)
    assert tag.startswith("localhost/execution-sandbox:k-codex-0.179.0-")
    assert execution_sandbox_tag("k", agent.with_version("0.180.0")) != tag
    changed = dataclasses.replace(agent, apt_packages=(*agent.apt_packages, "ripgrep"))
    assert execution_sandbox_tag("k", changed) != tag
    copy = tmp_path / "elsewhere.toml"  # the same definition at another path keeps the tag
    shutil.copy(AGENTS / "codex.toml", copy)
    assert execution_sandbox_tag("k", load_agent(str(copy), AGENTS)) == tag


def test_provisioning_packs_in_the_foreground_only():
    script = grade.provision_script("a" * 40)
    commit, gc = script.index(" commit -qm "), script.index("git gc -q")
    assert "-c gc.auto=0 -c maintenance.auto=false" in script[:commit] and commit < gc


# The agent run, collection, sanitizing and records


def _run_dir(tmp_path):
    (run,) = (tmp_path / "var" / "runs").iterdir()
    return run


def _records(tmp_path):
    return [json.loads(line) for line in (_run_dir(tmp_path) / "attempts.jsonl").read_text().splitlines()]


def test_grade_runs_agent_and_records_both_patches(tmp_path, monkeypatch):
    instance = load_dataset(DATASET).get("django__django-21127")
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", instance.instance_id)
    assert code == 0
    (run,) = backend.agent_runs
    # The agent gets the public problem statement and the submission rules, and nothing hidden.
    prompt = run["stdin"].decode()
    assert instance.problem_statement.strip() in prompt
    assert "/workspace/submission.patch" in prompt and "django/**/*.py" in prompt
    for hidden in (instance.patch, instance.test_patch, *instance.fail_to_pass, instance.pr_url):
        assert hidden not in prompt
    assert run["user"] == "bench" and run["cwd"] == "/workspace"
    assert run["argv"][:4] == ["codex", "exec", "--model", MODEL]
    assert run["env"]["EVAL_GATEWAY_TOKEN"] == backend.check_envs[0]["GW_TOKEN"]
    assert 'base_url = "http://host.microsandbox.internal:4000/v1"' in backend.written["/home/bench/.codex/config.toml"]

    run_dir = _run_dir(tmp_path)
    metadata = json.loads((run_dir / "run.json").read_text())
    assert metadata["agent"]["version"] == "0.179.0" and metadata["model"] == MODEL
    assert metadata["dataset"]["instances"] == [instance.instance_id]
    (record,) = _records(tmp_path)
    assert record["instance_id"] == instance.instance_id and record["run_id"] == run_dir.name
    assert record["gateway_check"] == "passed" and record["agent_run"]["exit_code"] == 0
    assert record["submission"]["status"] == "file"
    assert record["submission"]["patch"] == SUBMISSION.decode()
    assert record["evaluation"]["classification"] == "compliant"
    assert record["evaluation"]["patch"].startswith("diff --git a/django/utils/text.py")
    assert record["inference"]["calls"] == 1 and record["inference"]["prompt_tokens"] == 7
    task_dir = run_dir / instance.instance_id
    assert (task_dir / "submission.patch").read_bytes() == SUBMISSION
    assert (task_dir / "evaluation.patch").read_text() == record["evaluation"]["patch"]
    assert (task_dir / "agent.stdout").read_text() == '{"type": "turn.completed"}\n'
    assert "submission file" in out and "evaluation compliant (1 of 1 files kept)" in out


def test_grade_drops_out_of_scope_changes(tmp_path, monkeypatch):
    extra = b"""diff --git a/tests/utils_tests/test_text.py b/tests/utils_tests/test_text.py
--- a/tests/utils_tests/test_text.py
+++ b/tests/utils_tests/test_text.py
@@ -1 +1 @@
-a
+b
"""
    backend = FakeBackend(submission=SUBMISSION + extra)
    code, _, _, _ = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    (record,) = _records(tmp_path)
    assert code == 0 and record["evaluation"]["classification"] == "partially_compliant"
    files = {f["path"]: f for f in record["evaluation"]["files"]}
    assert files["tests/utils_tests/test_text.py"]["kept"] is False
    assert "tests/utils_tests" not in record["evaluation"]["patch"]


@pytest.mark.parametrize("submission, status, classification", [(None, "missing", "missing"), ("symlink", "symlink", "missing")])
def test_grade_records_attempts_without_a_usable_submission(tmp_path, monkeypatch, submission, status, classification):
    backend = FakeBackend(submission=submission)
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    (record,) = _records(tmp_path)
    assert code == 0  # the agent not submitting is a result, not a failure of grade
    assert record["submission"] == {"status": status}
    assert record["evaluation"]["classification"] == classification
    assert not (_run_dir(tmp_path) / "django__django-21127" / "submission.patch").exists()
    assert not [c for c in backend.calls if c[0] == "copy_out" and c[2] == "/root/submission.snapshot"]
    (reason,) = record["notes"]["items"]  # why there is no usable submission, from the end of the logs
    assert reason["code"] == ("submission_unusable" if submission else "ended_without_submission")


def test_grade_does_not_copy_oversized_submissions(tmp_path, monkeypatch):
    backend = FakeBackend(submission=b"x" * (1024 * 1024 + 1))
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    (record,) = _records(tmp_path)
    assert record["submission"]["status"] == "oversized" and record["evaluation"]["classification"] == "oversized"
    assert not [c for c in backend.calls if c[0] == "copy_out" and c[2] == "/root/submission.snapshot"]


def test_grade_records_failed_attempts_too(tmp_path, monkeypatch):
    backend = FakeBackend(exit_code=2)
    code, _, _, _ = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", backend=backend)
    (record,) = _records(tmp_path)
    assert code == 1 and "provisioning" in record["error"] and "submission" not in record


def test_grade_check_only_does_not_run_the_agent(tmp_path, monkeypatch):
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", "--check-only")
    assert code == 0 and not backend.agent_runs
    assert not (tmp_path / "var" / "runs").exists()


def test_grade_claude_code_gets_the_prompt_and_gateway_env(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    backend = FakeBackend()
    args = [agent_path("claude-code"), "--instance", "django__django-21127", "--var", str(tmp_path / "var"),
            "--gateway", gateway_path(tmp_path), "--dataset", str(DATASET)]
    code = grade.main(args, out=io.StringIO(), runner=FakeRunner(), backend=backend, fetch=fake_fetch(),
                      environ={"OPENROUTER_API_KEY": "sk-or-test"},
                      http_get=lambda url, t: 200 if backend.started else 0)
    assert code == 0
    (run,) = backend.agent_runs
    assert run["argv"][0] == "claude" and run["stdin"]
    assert run["env"]["ANTHROPIC_BASE_URL"] == "http://host.microsandbox.internal:4000"
    assert run["env"]["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == MODEL
    assert run["env"]["HOME"] == "/home/bench"


def test_agents_turn_off_provider_side_web_tools():
    import tomllib

    codex = load_agent("codex", AGENTS).rendered_files("http://g", "t", "m")["~/.codex/config.toml"]
    assert tomllib.loads(codex)["web_search"] == "disabled"
    claude = load_agent("claude-code", AGENTS).rendered_files("http://g", "t", "m")["~/.claude/settings.json"]
    assert json.loads(claude)["permissions"]["deny"] == ["WebSearch", "WebFetch"]


def test_timed_out_agent_keeps_its_output_and_submission(tmp_path, monkeypatch):
    backend = FakeBackend(agent_exit=None)
    code, out, _, backend = _grade(
        tmp_path, monkeypatch, "--instance", "django__django-21127", "--agent-timeout", "900", backend=backend
    )
    (record,) = _records(tmp_path)
    assert code == 0 and backend.agent_runs[0]["timeout"] == 900
    run = record["agent_run"]
    assert run["timed_out"] and run["exit_code"] is None and "deadline of 900s" in run["error"]
    task_dir = _run_dir(tmp_path) / "django__django-21127"
    assert (task_dir / "agent.stdout").read_bytes() == b'{"type": "turn.completed"}\n'
    assert (task_dir / "agent.stderr").read_text() == "retrying after 529\nagent log\n"
    assert run["stdout"]["bytes"] == 27 and run["stderr"]["path"].endswith("agent.stderr")
    assert record["submission"]["status"] == "file"  # collected even after the deadline
    assert "agent stopped at the deadline" in out


def test_output_log_caps_and_tracks_last_line(tmp_path, monkeypatch):
    from agent_evaluation import attempt

    monkeypatch.setattr(attempt, "MAX_OUTPUT_BYTES", 10)
    log = attempt.OutputLog(tmp_path / "out")
    log.write(b"first line\nsec")
    log.write(b"ond line\n")
    log.close()
    assert (tmp_path / "out").read_bytes() == b"first line"
    assert log.last_line == "second line"
    assert log.summary()["bytes"] == 23 and log.summary()["truncated_at"] == 10


def test_inference_failures_are_grouped_and_printed(tmp_path, monkeypatch):
    from agent_evaluation.records import inference_summary

    log = tmp_path / "inference.jsonl"
    calls = [{"status": "success", "prompt_tokens": 5}] + [{"status": "failure", "error": "Insufficient Memory"}] * 3
    log.write_text("".join(json.dumps(c) + "\n" for c in calls))
    summary = inference_summary(log)
    assert summary["calls"] == 4 and summary["failures"] == 3
    assert summary["errors"] == [{"error": "Insufficient Memory", "count": 3}]


def test_microsandbox_stream_stops_at_deadline_and_keeps_output():
    import asyncio

    pytest.importorskip("microsandbox")
    from agent_evaluation import sandbox as sandbox_module
    from agent_evaluation.sandbox import MicrosandboxBackend

    backend = MicrosandboxBackend()
    kinds = backend.ms.ExecEventType

    class Event:
        def __init__(self, kind, data=None, code=None):
            self.event_type, self.data, self.code = kind, data, code

    class Handle:
        def __init__(self, events, hang):
            self.events, self.hang, self.signals, self.killed = list(events), hang, [], False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.events:
                return self.events.pop(0)
            if self.hang:
                await asyncio.sleep(3600)
            raise StopAsyncIteration

        async def signal(self, sig):
            self.signals.append(sig)

        async def kill(self):
            self.killed = True

        async def wait(self):
            return 0, True

    class Guest:
        def __init__(self, handle):
            self.handle = handle

        async def exec_stream(self, cmd, args, **kwargs):
            self.kwargs = kwargs
            return self.handle

    def run(handle, timeout):
        out, err = [], []
        result = asyncio.run(
            backend.stream(Guest(handle), ["claude"], user="bench", cwd="/workspace", timeout=timeout,
                           on_stdout=out.append, on_stderr=err.append, stdin=b"task")
        )
        return result, b"".join(out), b"".join(err)

    original = sandbox_module.STOP_GRACE
    sandbox_module.STOP_GRACE = 0.05
    try:
        hung = Handle([Event(kinds.STDOUT, b"partial"), Event(kinds.STDERR, b"retrying")], hang=True)
        result, out, err = run(hung, 0.05)
        assert result.timed_out and result.exit_code is None
        assert out == b"partial" and err == b"retrying"
        assert hung.signals == [15] and hung.killed

        done = Handle([Event(kinds.STDOUT, b"ok"), Event(kinds.EXITED, code=3)], hang=False)
        result, out, _ = run(done, 5)
        assert result == sandbox_module.StreamResult(3, False, None) and out == b"ok"
    finally:
        sandbox_module.STOP_GRACE = original


def test_grade_opencode_gets_the_task_as_an_argument(tmp_path, monkeypatch):
    monkeypatch.chdir(ROOT)
    backend = FakeBackend()
    instance = load_dataset(DATASET).get("django__django-21127")
    args = [agent_path("opencode"), "--instance", instance.instance_id, "--var", str(tmp_path / "var"),
            "--gateway", gateway_path(tmp_path), "--dataset", str(DATASET)]
    code = grade.main(args, out=io.StringIO(), runner=FakeRunner(), backend=backend, fetch=fake_fetch(),
                      environ={"OPENROUTER_API_KEY": "sk-or-test"}, http_get=lambda url, t: 200 if backend.started else 0)
    assert code == 0
    (run,) = backend.agent_runs
    assert run["argv"][:6] == ["opencode", "run", "--model", f"gateway/{MODEL}", "--format", "json"]
    assert instance.problem_statement.strip() in run["argv"][-1] and run["stdin"] is None
    assert run["env"]["OPENCODE_DISABLE_FREE_MODELS"] == "1" and run["env"]["EVAL_GATEWAY_TOKEN"]
    config = json.loads(backend.written["/home/bench/.config/opencode/opencode.json"])
    assert config["providers"]["gateway"]["settings"] == {
        "baseURL": "http://host.microsandbox.internal:4000/v1",
        "apiKey": "{env:EVAL_GATEWAY_TOKEN}",
    }
    assert {"action": "websearch", "resource": "*", "effect": "deny"} in config["permissions"]
    assert backend.check_envs[0]["GW_API"] == "openai-chat"


def test_grade_needs_the_key_of_the_run_model_only(tmp_path, monkeypatch, capsys):
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", environ={})
    err = capsys.readouterr().err
    assert code == 2 and "set OPENROUTER_API_KEY" in err and "model test-model" in err and not backend.calls
    # A provider's own key is enough for its model; other providers' keys are neither needed nor passed.
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", "--model", "vendor-model",
                                 environ={"ANTHROPIC_API_KEY": "sk-ant-test"})
    assert code == 0
    assert backend.start_env["ANTHROPIC_API_KEY"] == "sk-ant-test" and "OPENROUTER_API_KEY" not in backend.start_env
    assert backend.networks["inference-gateway"].describe().startswith("egress api.anthropic.com:443; dns")
    code, _, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", "--model", "lan-model",
                                 environ={})
    assert code == 0 and "OPENROUTER_API_KEY" not in backend.start_env  # a local model needs no key
    code, _, _, _ = _grade(tmp_path, monkeypatch, "--dry-run", "--instance", "django__django-21127", environ={})
    assert code == 0  # a dry run needs no key


def test_gateway_checks_its_own_egress_at_start(tmp_path, monkeypatch):
    code, out, _, backend = _grade(tmp_path, monkeypatch, "--instance", "django__django-21127", "--check-only")
    assert code == 0
    (env,) = backend.egress_envs
    assert json.loads(env["EGRESS"]) == [{"host": "openrouter.ai", "port": 443, "tls": True}]
    assert "gateway    ok   reach model server" in out


def test_inference_summary_observes_timing_context_and_endings(tmp_path):
    from agent_evaluation.records import inference_summary

    log = tmp_path / "inference.jsonl"
    calls = [
        {"status": "success", "prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110,
         "response_cost": 0.001, "start_time": 1000.0, "end_time": 1004.0, "response_time": 0.5,
         "finish_reason": "completed", "output": ["reasoning", "function_call"], "model": "openrouter/x",
         "cached_tokens": None},
        {"status": "success", "prompt_tokens": 300, "completion_tokens": 5, "total_tokens": 305,
         "response_cost": 0.002, "start_time": 1010.0, "end_time": 1012.5, "response_time": 0.4,
         "finish_reason": "completed", "output": ["message"], "model": "openrouter/x", "cached_tokens": 96},
        {"status": "failure", "error": "rate limited", "start_time": 1020.0, "end_time": 1021.0},
    ]
    log.write_text("".join(json.dumps(c) + "\n" for c in calls) + "not json\n")
    summary = inference_summary(log)
    assert summary["calls"] == 3 and summary["failures"] == 1
    assert summary["prompt_tokens"] == 400 and summary["total_tokens"] == 415
    assert summary["cached_tokens"] == 96 and summary["reasoning_tokens"] is None
    assert summary["max_prompt_tokens"] == 300
    assert summary["model_time_s"] == 7.5  # call wall time, not time to first chunk
    assert summary["span_s"] == 21.0 and summary["first_call_at"].endswith("Z")
    assert summary["finish_reasons"] == {"completed": 2} and summary["last_finish_reason"] == "completed"
    assert summary["output_items"] == {"reasoning": 1, "function_call": 1, "message": 1}
    assert summary["models"] == ["openrouter/x"]


def test_inference_summary_of_empty_log_keeps_missing_values_missing(tmp_path):
    from agent_evaluation.records import inference_summary

    log = tmp_path / "inference.jsonl"
    log.touch()
    summary = inference_summary(log)
    assert summary["calls"] == 0 and summary["response_cost"] == 0
    for key in ("cached_tokens", "max_prompt_tokens", "model_time_s", "span_s", "last_finish_reason"):
        assert summary[key] is None


def test_grade_writes_run_summary_with_cost_per_resolved_task(tmp_path, monkeypatch):
    ids = ["--instance", "django__django-21127", "--instance", "django__django-21194"]
    code, out, _, backend = _grade(tmp_path, monkeypatch, *ids)
    assert code == 0
    records = _records(tmp_path)
    assert all("tool_time_s" in record["inference"] for record in records)
    assert all(record["notes"]["rules_version"] == 2 for record in records)
    summary = json.loads((_run_dir(tmp_path) / "summary.json").read_text())
    totals = summary["totals"]
    assert totals["tasks"] == 2 and totals["resolved"] == 2 and totals["submitted"] == 2
    assert totals["calls"] == sum(record["inference"]["calls"] for record in records)
    assert totals["cost_per_resolved"] == pytest.approx(totals["cost"] / 2)
    assert [task["instance_id"] for task in summary["tasks"]] == ["django__django-21127", "django__django-21194"]
    assert summary["tasks"][0]["resolved"] is True
    assert "per resolved task" in out and "summary.json" in out


def test_run_summary_without_resolved_tasks_has_no_cost_per_resolved():
    from agent_evaluation.records import run_summary

    records = [{"instance_id": "a", "inference": {"calls": 3, "response_cost": 0.5}, "tests": {"status": "not_run", "resolved": None}}]
    totals = run_summary(records)["totals"]
    assert totals["cost"] == 0.5 and totals["resolved"] == 0 and totals["tested"] == 0
    assert totals["cost_per_resolved"] is None


def test_tool_time_is_agent_time_outside_model_calls():
    assert grade.tool_time({"duration_s": 515.0}, {"model_time_s": 462.889}) == 52.111
    assert grade.tool_time(None, {"model_time_s": 1.0}) is None
    assert grade.tool_time({"duration_s": 5.0}, {"model_time_s": None}) is None


# The model as part of the harness


def _agent_with_model(tmp_path, model):
    path = tmp_path / "codex-with-model.toml"
    text = (AGENTS / "codex.toml").read_text().replace('name = "codex"\n', f'name = "codex-with-model"\nmodel = "{model}"\n')
    path.write_text(text)
    return str(path)


def _grade_agent(tmp_path, monkeypatch, agent, *args):
    monkeypatch.chdir(ROOT)
    backend, out = FakeBackend(), io.StringIO()
    argv = [agent, "--instance", "django__django-21127", "--var", str(tmp_path / "var"),
            "--gateway", gateway_path(tmp_path), "--dataset", str(DATASET), *args]
    code = grade.main(argv, out=out, runner=FakeRunner(), backend=backend, fetch=fake_fetch(),
                      environ={"OPENROUTER_API_KEY": "sk-or-test"}, http_get=lambda url, t: 200 if backend.started else 0)
    return code, out.getvalue(), backend


def test_agent_definition_model_is_used_unless_model_option_overrides_it(tmp_path, monkeypatch):
    agent = _agent_with_model(tmp_path, "lan-model")
    code, out, backend = _grade_agent(tmp_path, monkeypatch, agent)
    assert code == 0 and backend.agent_runs[0]["argv"][:4] == ["codex", "exec", "--model", "lan-model"]
    assert "model lan-model (from model in " in out
    (run_dir,) = (tmp_path / "var" / "runs").iterdir()
    metadata = json.loads((run_dir / "run.json").read_text())
    assert metadata["model"] == "lan-model" and metadata["model_source"].startswith("model in ")

    code, out, backend = _grade_agent(tmp_path / "override", monkeypatch, agent, "--model", MODEL)
    assert code == 0 and backend.agent_runs[0]["argv"][3] == MODEL and "(from --model)" in out


def test_agent_without_model_uses_the_gateway_default(tmp_path, monkeypatch):
    code, out, _ = _grade_agent(tmp_path, monkeypatch, agent_path("codex"))
    assert code == 0 and f"model {MODEL} (from default_model in " in out


def test_agent_model_missing_from_gateway_is_an_error(tmp_path, monkeypatch, capsys):
    code, _, backend = _grade_agent(tmp_path, monkeypatch, _agent_with_model(tmp_path, "not-configured"))
    assert code == 2 and not backend.calls
    err = capsys.readouterr().err
    assert "not-configured" in err and "(from model in " in err


@pytest.mark.parametrize("path", SHIPPED_AGENTS, ids=lambda p: p.name)
def test_shipped_agent_models_are_in_the_shipped_gateway(path):
    from agent_evaluation.gateway import load_gateway_config

    agent = load_agent(str(path), AGENTS)
    if agent.model:
        assert load_gateway_config(ROOT / "gateway" / "gateway.toml").model(agent.model)
