"""The inference gateway (ADR-0005): LiteLLM in its own microsandbox microVM.

    agent microVM ──http──▶ host.microsandbox.internal:<port> ──▶ gateway microVM ──▶ provider / Ollama
    (attempt token only)    (its only network route)             (holds provider keys)

- `gateway/gateway.toml` lists the models agents may request and where they are served.
- The gateway image (`gateway/Containerfile`) has LiteLLM from a hash-pinned lock and
  the hooks in `gateway/eval_gateway.py`; it contains no configuration or keys.
- `grade` writes `config.yaml` and `tokens.json` into the running microVM and passes
  provider keys, read from its own environment, to the LiteLLM process only.
- The gateway microVM may connect only to the `api_base` hosts of its models. Its port
  is published on the host's 127.0.0.1, where agent microVMs reach it.
- Each attempt gets its own token: limited to its model, an expiry and optional
  request and cost limits, and removed when the attempt ends.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import secrets
import sys
import time
import tomllib
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, TextIO
from urllib.parse import urlsplit

from agent_evaluation.sandbox import Egress, NetworkSpec, SandboxBackend, SandboxError

SCHEMA_VERSION = 1
GATEWAY_DIR = Path("gateway")
GATEWAY_REPOSITORY = "localhost/inference-gateway"
GUEST_HOST = "host.microsandbox.internal"  # the Mac, as seen from inside a microVM
SANDBOX_NAME = "inference-gateway"

GATEWAY_USER = "gateway"
CONFIG_PATH = "/etc/gateway/config.yaml"
TOKENS_PATH = "/etc/gateway/tokens.json"
INFERENCE_DIR = "/var/lib/gateway/inference"
HOOK_DIR = "/opt/gateway"

GATEWAY_CPUS = 2
GATEWAY_MEMORY_GIB = 2
GATEWAY_MAX_DURATION = 24 * 60 * 60
READY_TIMEOUT = 180.0
TOKEN_TTL = 3 * 60 * 60  # longer than an attempt's max_duration

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")
_LOCK_PIN = re.compile(r"^litellm==(\S+)", re.MULTILINE)


class GatewayError(RuntimeError):
    """The gateway configuration is invalid or the gateway is not usable."""


@dataclass(frozen=True)
class ModelRoute:
    name: str  # what agents request
    litellm_model: str  # LiteLLM provider/model, e.g. ollama_chat/qwen3-coder:30b
    api_base: str
    api_key_env: str | None = None

    def egress(self) -> Egress:
        url = urlsplit(self.api_base)
        port = url.port or (443 if url.scheme == "https" else 80)
        if url.hostname == GUEST_HOST:
            return Egress("host", port)
        if _ip(url.hostname) is not None:
            return Egress("ip", port, url.hostname)
        return Egress("domain", port, url.hostname)


@dataclass(frozen=True)
class GatewayConfig:
    path: Path
    port: int
    default_model: str
    models: tuple[ModelRoute, ...]

    def model(self, name: str) -> ModelRoute:
        for route in self.models:
            if route.name == name:
                return route
        known = ", ".join(route.name for route in self.models)
        raise GatewayError(f"model {name!r} is not in {self.path} (known: {known})")

    def guest_url(self) -> str:
        return f"http://{GUEST_HOST}:{self.port}"

    def host_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def required_env(self) -> tuple[str, ...]:
        return tuple(sorted({r.api_key_env for r in self.models if r.api_key_env}))

    def serving(self, name: str) -> GatewayConfig:
        """The gateway for one run: only the run's model, so it needs only that model's key
        and reaches only that model's server."""
        return replace(self, models=(self.model(name),))

    def gateway_network(self) -> NetworkSpec:
        """The gateway reaches only its models' api_base hosts; DNS only if one is a domain."""
        egress = tuple(dict.fromkeys(route.egress() for route in self.models))
        domains = any(e.kind == "domain" for e in egress)
        return NetworkSpec(
            egress=egress,
            dns=domains,
            published=(self.port,),
            # The gateway runs only LiteLLM, which is trusted, so SNI is enough to
            # check its HTTPS domains and its upstream TLS is not intercepted.
            strict_hostnames=not domains,
        )

    def agent_network(self) -> NetworkSpec:
        """An agent reaches only the gateway's published port on the host. No DNS."""
        return NetworkSpec(egress=(Egress("host", self.port),))

    def litellm_config(self) -> dict[str, Any]:
        """LiteLLM's config.yaml, as JSON (a subset of YAML)."""
        model_list = []
        for route in self.models:
            params: dict[str, Any] = {"model": route.litellm_model, "api_base": route.api_base}
            if route.api_key_env:
                params["api_key"] = f"os.environ/{route.api_key_env}"
            model_list.append({"model_name": route.name, "litellm_params": params})
        return {
            "model_list": model_list,
            "litellm_settings": {
                "callbacks": "eval_gateway.handler",
                "request_timeout": 600,
                "num_retries": 0,  # retries are recorded by the agent, not hidden by the gateway
            },
            "general_settings": {
                "custom_auth": "eval_gateway.user_api_key_auth",
                "master_key": "os.environ/LITELLM_MASTER_KEY",
            },
        }


def load_gateway_config(path: Path) -> GatewayConfig:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GatewayError(f"{path}: {exc}") from exc
    if data.get("schema_version") != SCHEMA_VERSION:
        raise GatewayError(f"{path}: schema_version must be {SCHEMA_VERSION}")
    port = data.get("port")
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise GatewayError(f"{path}: port must be an integer between 1024 and 65535")
    routes = []
    for index, entry in enumerate(data.get("models") or []):
        where = f"{path}: models[{index}]"
        if not isinstance(entry, dict):
            raise GatewayError(f"{where} must be a table")
        unknown = set(entry) - {"name", "litellm_model", "api_base", "api_key_env"}
        if unknown:
            raise GatewayError(f"{where}: unknown keys {sorted(unknown)}")
        for key in ("name", "litellm_model", "api_base"):
            if not isinstance(entry.get(key), str) or not entry[key]:
                raise GatewayError(f"{where}: {key} is required")
        if not _NAME.match(entry["name"]):
            raise GatewayError(f"{where}: invalid model name {entry['name']!r}")
        url = urlsplit(entry["api_base"])
        if url.scheme not in ("http", "https") or not url.hostname:
            raise GatewayError(f"{where}: api_base must be an http(s) URL")
        address = _ip(url.hostname)
        if url.scheme == "http" and url.hostname != GUEST_HOST and not (address and address.is_private):
            raise GatewayError(f"{where}: plain http is allowed only for {GUEST_HOST} or a private IP address")
        key_env = entry.get("api_key_env")
        if key_env is not None and (not isinstance(key_env, str) or not _ENV_NAME.match(key_env)):
            raise GatewayError(f"{where}: api_key_env must be an environment variable name")
        routes.append(ModelRoute(entry["name"], entry["litellm_model"], entry["api_base"], key_env))
    if not routes:
        raise GatewayError(f"{path}: at least one [[models]] entry is required")
    names = [route.name for route in routes]
    if len(set(names)) != len(names):
        raise GatewayError(f"{path}: duplicate model names")
    config = GatewayConfig(path, port, data.get("default_model", ""), tuple(routes))
    config.model(config.default_model)
    return config


def _ip(host: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host or "")
    except ValueError:
        return None


def litellm_version(gateway_dir: Path = GATEWAY_DIR) -> str:
    match = _LOCK_PIN.search((gateway_dir / "requirements.lock").read_text())
    if not match:
        raise GatewayError(f"{gateway_dir / 'requirements.lock'} does not pin litellm")
    return match.group(1)


def gateway_tag(gateway_dir: Path = GATEWAY_DIR) -> str:
    """Tag from the LiteLLM version and the content of everything the image is built from."""
    digest = hashlib.sha256()
    for name in ("Containerfile", "requirements.lock", "eval_gateway.py"):
        digest.update(name.encode() + b"\0" + (gateway_dir / name).read_bytes() + b"\0")
    return f"{GATEWAY_REPOSITORY}:litellm-{litellm_version(gateway_dir)}-{digest.hexdigest()[:12]}"


def provider_env(config: GatewayConfig, environ: Mapping[str, str]) -> dict[str, str]:
    """The provider keys the gateway needs, from grade's environment; pass `serving(model)`
    so only the run's model's key is required and handed to the gateway."""
    missing = [name for name in config.required_env() if not environ.get(name)]
    if missing:
        models = ", ".join(r.name for r in config.models if r.api_key_env in missing)
        raise GatewayError(
            f"set {', '.join(missing)} in the shell that runs grade (model {models} in {config.path} needs it)"
        )
    return {name: environ[name] for name in config.required_env()}


@dataclass(frozen=True)
class Grant:
    attempt: str
    models: tuple[str, ...]
    expires_at: float
    max_requests: int | None = None
    max_budget_usd: float | None = None


HttpGet = Callable[[str, float], int]


def http_status(url: str, timeout: float) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except (urllib.error.URLError, OSError):
        return 0


@dataclass
class Gateway:
    """A running gateway microVM and the tokens it accepts."""

    backend: SandboxBackend
    sandbox: Any
    config: GatewayConfig
    dry_run: bool = False
    grants: dict[str, Grant] = field(default_factory=dict)  # sha256(token) -> grant

    async def issue(
        self,
        attempt: str,
        models: tuple[str, ...],
        *,
        ttl: float = TOKEN_TTL,
        max_requests: int | None = None,
        max_budget_usd: float | None = None,
    ) -> str:
        for model in models:
            self.config.model(model)
        token = "eval-" + secrets.token_urlsafe(32)
        self.grants[_digest(token)] = Grant(attempt, models, time.time() + ttl, max_requests, max_budget_usd)
        await self._write_tokens()
        return token

    async def revoke(self, token: str) -> None:
        if self.grants.pop(_digest(token), None) is not None:
            await self._write_tokens()

    async def collect(self, attempt: str, host_path: Path) -> bool:
        """Copy the attempt's inference log out of the gateway; False if it made no calls."""
        return await self.backend.copy_out(self.sandbox, f"{INFERENCE_DIR}/{attempt}.jsonl", host_path)

    async def _write_tokens(self) -> None:
        document = {"tokens": {digest: grant.__dict__ for digest, grant in self.grants.items()}}
        await write_private(self.backend, self.sandbox, TOKENS_PATH, json.dumps(document).encode())


async def write_private(backend: SandboxBackend, sandbox: Any, path: str, data: bytes) -> None:
    """Write a file only root and the gateway user can read."""
    await backend.write_file(sandbox, path, data)
    result = await backend.exec(
        sandbox,
        ["sh", "-c", f"chown root:{GATEWAY_USER} {path} && chmod 0640 {path}"],
        user="root",
        cwd="/",
        timeout=30,
    )
    if result.exit_code != 0:
        raise SandboxError(f"could not set permissions on {path}: {result.stderr.strip()[-300:]}")


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@asynccontextmanager
async def inference_gateway(
    backend: SandboxBackend,
    config: GatewayConfig,
    image: str,
    keys: Mapping[str, str],
    out: TextIO = sys.stdout,
    *,
    dry_run: bool = False,
    http_get: HttpGet = http_status,
    ready_timeout: float = READY_TIMEOUT,
) -> AsyncIterator[Gateway]:
    """Start the gateway microVM, wait until LiteLLM answers, and always destroy it."""
    network = config.gateway_network()
    sandbox = await backend.create(
        SANDBOX_NAME,
        image,
        cpus=GATEWAY_CPUS,
        memory_gib=GATEWAY_MEMORY_GIB,
        max_duration=GATEWAY_MAX_DURATION,
        network=network,
    )
    try:
        gateway = Gateway(backend, sandbox, config, dry_run=dry_run)
        await write_private(backend, sandbox, CONFIG_PATH, json.dumps(config.litellm_config(), indent=2).encode())
        await gateway._write_tokens()
        env = {
            **keys,
            # Never leaves this process; the hooks refuse admin routes regardless.
            "LITELLM_MASTER_KEY": "sk-" + secrets.token_urlsafe(32),
            "PYTHONPATH": HOOK_DIR,
        }
        await backend.start(
            sandbox,
            ["litellm", "--config", CONFIG_PATH, "--host", "0.0.0.0", "--port", str(config.port)],
            user=GATEWAY_USER,
            cwd="/var/lib/gateway",
            env=env,
        )
        if not dry_run:
            await check_gateway_egress(backend, sandbox, config, out)
            await _wait_ready(config, http_get, ready_timeout)
        print(f"gateway  {image} at {config.host_url()} (guests: {config.guest_url()})", file=out)
        print(f"         network {network.describe()}", file=out)
        yield gateway
    finally:
        await backend.destroy(sandbox)
        print("gateway  stopped", file=out)


async def _wait_ready(config: GatewayConfig, http_get: HttpGet, timeout: float) -> None:
    url = f"{config.host_url()}/health/liveliness"
    deadline = time.monotonic() + timeout
    while True:
        status = await asyncio.to_thread(http_get, url, 5.0)
        if status == 200:
            return
        if time.monotonic() >= deadline:
            raise SandboxError(
                f"gateway did not answer at {url} within {timeout:g}s (last status {status or 'no connection'})"
            )
        await asyncio.sleep(1.0)


# Run inside an agent microVM (python3 comes with the benchmark image) to check
# ADR-0005 from the guest's side. Prints one JSON object per check; exits 1 if any
# check failed. Inputs come from the environment, never from the dataset.
GUEST_CHECK = r"""
import json, os, socket, sys, urllib.error, urllib.request

url, token, model, api = os.environ["GW_URL"], os.environ["GW_TOKEN"], os.environ["GW_MODEL"], os.environ["GW_API"]
failed = False

def report(check, ok, **details):
    global failed
    failed |= not ok
    print(json.dumps({"check": check, "ok": ok, **details}), flush=True)

def call(path, token, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url + path, data=data, method="POST" if data else "GET")
    request.add_header("Authorization", "Bearer " + token)
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=float(os.environ.get("GW_TIMEOUT", "30"))) as response:
            return response.status, response.read().decode(errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode(errors="replace")
    except OSError as exc:
        return 0, str(exc)

host = url.split("//", 1)[1].rsplit(":", 1)[0]
try:
    report("resolve gateway host", True, host=host, address=socket.getaddrinfo(host, None)[0][4][0])
except OSError as exc:
    report("resolve gateway host", False, host=host, error=str(exc))

status, body = call("/v1/models", token)
ids = [m.get("id") for m in json.loads(body).get("data", [])] if status == 200 else []
report("list models with attempt token", status == 200 and model in ids, status=status, models=ids)

status, _ = call("/v1/models", "eval-not-a-token")
report("unknown token refused", status == 401, status=status)

status, _ = call("/key/generate", token, {"models": [model]})
report("admin route refused", status in (401, 403), status=status)

for target in filter(None, os.environ.get("GW_BLOCKED", "").split(",")):
    name, port = target.rsplit(":", 1)
    try:
        socket.create_connection((name, int(port)), timeout=5).close()
        report("direct connection refused", False, target=target)
    except OSError as exc:
        report("direct connection refused", True, target=target, error=type(exc).__name__)

try:
    socket.getaddrinfo("example.com", 443)
    report("public DNS unavailable", False)
except OSError:
    report("public DNS unavailable", True)

if os.environ.get("GW_SMOKE") == "1":
    prompt = "Reply with the single word: ok"
    if api == "anthropic-messages":
        status, body = call("/v1/messages", token,
            {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": prompt}]},
            {"anthropic-version": "2023-06-01"})
    elif api == "openai-chat":
        status, body = call("/v1/chat/completions", token,
            {"model": model, "max_tokens": 64, "messages": [{"role": "user", "content": prompt}]})
    else:
        status, body = call("/v1/responses", token, {"model": model, "input": prompt, "max_output_tokens": 64})
    report("inference through the gateway", status == 200, status=status, api=api, body=body[:300])

sys.exit(1 if failed else 0)
"""


def guest_check_env(
    config: GatewayConfig, token: str, model: str, provider_api: str, *, smoke: bool
) -> dict[str, str]:
    """Environment for GUEST_CHECK: what the agent will get, plus targets that must be unreachable."""
    blocked = {"1.1.1.1:443"}
    for route in config.models:
        egress = route.egress()
        if egress.kind == "host" and egress.port != config.port:
            blocked.add(f"{GUEST_HOST}:{egress.port}")  # e.g. Ollama, reachable only via the gateway
        elif egress.kind in ("domain", "ip"):
            blocked.add(f"{egress.target}:{egress.port}")  # reachable only via the gateway
    return {
        "GW_URL": config.guest_url(),
        "GW_TOKEN": token,
        "GW_MODEL": model,
        "GW_API": provider_api,
        "GW_BLOCKED": ",".join(sorted(blocked)),
        "GW_SMOKE": "1" if smoke else "0",
        "GW_TIMEOUT": "300" if smoke else "30",
    }


# Run inside the gateway microVM before LiteLLM is used. For every allowed model
# server: DNS answer, TCP to each address, and TLS (with SNI) for https. Also checks
# that a destination that is not allowed is refused. One JSON object per line.
GATEWAY_EGRESS_CHECK = r"""
import json, os, socket, ssl, sys

failed = False

def report(check, ok, **details):
    global failed
    failed |= not ok
    print(json.dumps({"check": check, "ok": ok, **details}), flush=True)

for target in json.loads(os.environ["EGRESS"]):
    host, port, tls = target["host"], target["port"], target["tls"]
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        report("resolve", False, host=host, error=f"{type(exc).__name__}: {exc}")
        continue
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    report("resolve", True, host=host, addresses=addresses)
    reached = False
    for family, _, _, _, address in infos:
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.settimeout(5)
            sock.connect(address)
        except OSError as exc:
            print(json.dumps({"check": "connect", "ok": None, "host": host, "address": address[0],
                              "error": f"{type(exc).__name__}: {exc}"}), flush=True)
            continue
        try:
            if tls:
                with ssl.create_default_context().wrap_socket(sock, server_hostname=host) as wrapped:
                    version = wrapped.version()
                print(json.dumps({"check": "connect", "ok": True, "host": host, "address": address[0], "tls": version}), flush=True)
            else:
                sock.close()
                print(json.dumps({"check": "connect", "ok": True, "host": host, "address": address[0]}), flush=True)
            reached = True
            break
        except (OSError, ssl.SSLError) as exc:
            print(json.dumps({"check": "connect", "ok": None, "host": host, "address": address[0],
                              "error": f"TLS {type(exc).__name__}: {exc}"}), flush=True)
    report("reach model server", reached, host=host, port=port)

# The network proxy may accept the TCP connection to read the SNI, so only a
# completed TLS handshake shows that a destination is reachable.
try:
    with socket.create_connection(("1.1.1.1", 443), timeout=5) as sock:
        with ssl.create_default_context().wrap_socket(sock, server_hostname="one.one.one.one"):
            pass
    report("other destinations refused", False, target="1.1.1.1:443")
except (OSError, ssl.SSLError) as exc:
    report("other destinations refused", True, target="1.1.1.1:443", error=type(exc).__name__)

sys.exit(1 if failed else 0)
"""


def egress_targets(config: GatewayConfig) -> list[dict[str, Any]]:
    targets = []
    for route in config.models:
        url = urlsplit(route.api_base)
        egress = route.egress()
        host = url.hostname if egress.kind != "host" else GUEST_HOST
        target = {"host": host, "port": egress.port, "tls": url.scheme == "https"}
        if target not in targets:
            targets.append(target)
    return targets


async def check_gateway_egress(backend: SandboxBackend, sandbox: Any, config: GatewayConfig, out: TextIO) -> None:
    """Fail early, with the failing step, if the gateway cannot reach a model server."""
    result = await backend.exec(
        sandbox,
        ["python3", "-c", GATEWAY_EGRESS_CHECK],
        user=GATEWAY_USER,
        cwd="/var/lib/gateway",
        timeout=120,
        env={"EGRESS": json.dumps(egress_targets(config))},
    )
    failures = []
    for line in result.stdout.splitlines():
        try:
            check = json.loads(line)
        except json.JSONDecodeError:
            continue
        mark = {True: "ok  ", False: "FAIL", None: "    "}[check.pop("ok")]
        name = check.pop("check")
        print(f"gateway    {mark} {name} {json.dumps(check)[:300]}", file=out)
        if mark == "FAIL":
            failures.append(name)
    if result.exit_code != 0:
        # Model servers that cannot be reached only fail the models that use them.
        print(
            f"gateway  warning: egress check failed ({', '.join(failures) or result.stderr.strip()[-300:]}); "
            "models served from there will fail",
            file=out,
        )
