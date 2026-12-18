# agent-evaluation

Evaluates coding agents on the Django benchmark in `benchmarks/`. Design: [`docs/adr/`](docs/adr/README.md) and [`docs/implementation-plan.md`](docs/implementation-plan.md). Agent definitions: [`agents/`](agents/README.md).

Commands: `grade` and `evaluate`.

`grade AGENT.toml` builds the execution-sandbox image for the agent and, for each dataset row, creates a microVM with the Django source at `base_commit`, then deletes it. The agent run between the two is not implemented yet.

Prerequisites: Podman with a running machine (`podman machine start`). microsandbox is a Python dependency and ships its own runtime.

```sh
uv run grade agents/codex.toml --dry-run                      # print builds and sandbox operations only
uv run grade agents/codex.toml --instance django__django-21127
uv run grade agents/claude-code.toml --version 2.1.352        # every row
uv run pytest
```

Options: `--instance ID` (repeatable), `--version`, `--dataset` (default `benchmarks/dataset.jsonl`), `--var` (default `var/`, gitignored: caches, build contexts, temporary image archives), `--dry-run`, `--full`.
