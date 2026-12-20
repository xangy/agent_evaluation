"""Load agent definitions from `agents/*.toml` (see agents/README.md)."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
PROVIDER_APIS = frozenset({"anthropic-messages", "openai-responses", "openai-chat"})
PROMPT_MODES = frozenset({"stdin", "argument"})

_EXACT_VERSION = re.compile(r"^[0-9]+(\.[0-9]+)*([-+][0-9A-Za-z.-]+)?$")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_TOKEN = re.compile(r"\{\{|\}\}|\{([A-Za-z_]+)\}|[{}]")

INSTALL_PLACEHOLDERS = frozenset({"version"})
GATEWAY_PLACEHOLDERS = frozenset({"gateway_url", "attempt_token", "model"})
COMMAND_PLACEHOLDERS = frozenset({"model"})


class AgentDefinitionError(ValueError):
    """An agent definition file is invalid."""


def render(template: str, values: Mapping[str, str], allowed: frozenset[str]) -> str:
    """Replace `{name}` placeholders. `{{` and `}}` are literal braces.

    Any placeholder outside `allowed`, or a lone brace, is an error.
    """

    def substitute(match: re.Match[str]) -> str:
        token = match.group(0)
        if token == "{{":
            return "{"
        if token == "}}":
            return "}"
        name = match.group(1)
        if name is None:
            raise AgentDefinitionError(f"unescaped brace in {template!r}")
        if name not in allowed:
            raise AgentDefinitionError(f"placeholder {{{name}}} is not allowed here: {template!r}")
        return values[name]

    return _TOKEN.sub(substitute, template)


@dataclass(frozen=True)
class AgentDefinition:
    path: Path
    name: str
    version: str
    provider_api: str
    apt_packages: tuple[str, ...]
    install_commands: tuple[str, ...]
    verify: str
    inventory: str | None
    install_network: tuple[str, ...]
    env: Mapping[str, str]
    gateway_env: Mapping[str, str]
    files: Mapping[str, str]
    command: tuple[str, ...]
    prompt: str
    output: str
    collect: tuple[str, ...]
    model: str | None = None  # the harness's model: a name from gateway/gateway.toml

    def with_version(self, version: str | None) -> AgentDefinition:
        if version is None:
            return self
        _check_version(version, f"--version for {self.name}")
        return replace(self, version=version)

    def rendered_install_commands(self) -> tuple[str, ...]:
        values = {"version": self.version}
        return tuple(render(cmd, values, INSTALL_PLACEHOLDERS) for cmd in self.install_commands)

    def rendered_gateway_env(self, gateway_url: str, attempt_token: str, model: str) -> dict[str, str]:
        values = {"gateway_url": gateway_url, "attempt_token": attempt_token, "model": model}
        return {k: render(v, values, GATEWAY_PLACEHOLDERS) for k, v in self.gateway_env.items()}

    def rendered_files(self, gateway_url: str, attempt_token: str, model: str) -> dict[str, str]:
        values = {"gateway_url": gateway_url, "attempt_token": attempt_token, "model": model}
        return {k: render(v, values, GATEWAY_PLACEHOLDERS) for k, v in self.files.items()}

    def rendered_command(self, model: str) -> tuple[str, ...]:
        return tuple(render(arg, {"model": model}, COMMAND_PLACEHOLDERS) for arg in self.command)


def load_agent(name_or_path: str, agents_dir: Path) -> AgentDefinition:
    """Load `agents_dir/<name>.toml`, or a path to a `.toml` file."""
    path = Path(name_or_path)
    if path.suffix != ".toml":
        if not _NAME.match(name_or_path):
            raise AgentDefinitionError(f"invalid agent name {name_or_path!r}")
        path = agents_dir / f"{name_or_path}.toml"
    if not path.is_file():
        available = ", ".join(sorted(p.stem for p in agents_dir.glob("*.toml"))) or "none"
        raise AgentDefinitionError(f"agent definition {path} not found (available: {available})")
    with path.open("rb") as handle:
        try:
            data = tomllib.load(handle)
        except tomllib.TOMLDecodeError as exc:
            raise AgentDefinitionError(f"{path}: {exc}") from exc
    return parse_agent(data, path)


def parse_agent(data: Mapping[str, Any], path: Path) -> AgentDefinition:
    where = str(path)
    if data.get("schema_version") != SCHEMA_VERSION:
        raise AgentDefinitionError(f"{where}: schema_version must be {SCHEMA_VERSION}")
    install = _table(data, "install", where)
    run = _table(data, "run", where)

    name = _string(data, "name", where)
    if not _NAME.match(name):
        raise AgentDefinitionError(f"{where}: name must match {_NAME.pattern}")
    version = _string(data, "version", where)
    _check_version(version, f"{where}: version")
    provider_api = _string(data, "provider_api", where)
    if provider_api not in PROVIDER_APIS:
        raise AgentDefinitionError(f"{where}: provider_api must be one of {sorted(PROVIDER_APIS)}")
    prompt = _string(run, "prompt", f"{where} [run]")
    if prompt not in PROMPT_MODES:
        raise AgentDefinitionError(f"{where}: run.prompt must be one of {sorted(PROMPT_MODES)}")

    definition = AgentDefinition(
        path=path,
        name=name,
        version=version,
        provider_api=provider_api,
        apt_packages=_strings(install, "apt_packages", where, required=False),
        install_commands=_strings(install, "commands", where, required=True),
        verify=_string(install, "verify", f"{where} [install]"),
        inventory=_optional_string(install, "inventory", f"{where} [install]"),
        install_network=_strings(install, "network", where, required=True),
        env=_string_map(run, "env", where),
        gateway_env=_string_map(run, "gateway_env", where),
        files=_string_map(run, "files", where),
        command=_strings(run, "command", where, required=True),
        prompt=prompt,
        output=_string(run, "output", f"{where} [run]"),
        collect=_strings(run, "collect", where, required=False),
        model=_optional_string(data, "model", where),
    )
    # Fail at load time on misplaced placeholders, not halfway through an attempt.
    definition.rendered_install_commands()
    definition.rendered_gateway_env("x", "x", "x")
    definition.rendered_files("x", "x", "x")
    definition.rendered_command("x")
    for value in (definition.verify, *definition.env.values(), *definition.collect):
        render(value, {}, frozenset())
    return definition


def _check_version(version: str, where: str) -> None:
    if not _EXACT_VERSION.match(version):
        raise AgentDefinitionError(f"{where} must be an exact version, got {version!r}")


def _table(data: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise AgentDefinitionError(f"{where}: missing [{key}] table")
    return value


def _string(data: Mapping[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value:
        raise AgentDefinitionError(f"{where}: {key!r} must be a non-empty string")
    return value


def _optional_string(data: Mapping[str, Any], key: str, where: str) -> str | None:
    if key not in data:
        return None
    return _string(data, key, where)


def _strings(data: Mapping[str, Any], key: str, where: str, *, required: bool) -> tuple[str, ...]:
    value = data.get(key, None if required else [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise AgentDefinitionError(f"{where}: {key!r} must be a list of non-empty strings")
    if required and not value:
        raise AgentDefinitionError(f"{where}: {key!r} must not be empty")
    return tuple(value)


def _string_map(data: Mapping[str, Any], key: str, where: str) -> Mapping[str, str]:
    value = data.get(key, {})
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise AgentDefinitionError(f"{where}: {key!r} must be a table of strings")
    return dict(value)
