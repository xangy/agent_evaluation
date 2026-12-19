# agent-evaluation

Evaluates coding agents on the Django benchmark in `benchmarks/`. Design: [`docs/adr/`](docs/adr/README.md) and [`docs/implementation-plan.md`](docs/implementation-plan.md). Agent definitions: [`agents/`](agents/README.md).

Commands: `grade` and `evaluate`.

`grade AGENT.toml` does the following:
- It builds the execution-sandbox image for the agent and the inference gateway image.
- It starts the gateway, which is LiteLLM in its own microVM ([`gateway/`](gateway/README.md)).
- For each dataset row, it creates a microVM with the Django source at `base_commit`. The gateway is the microVM's only network route.
- It checks from inside the microVM that only the gateway is reachable.
- It runs the agent on the problem statement until it exits or `--agent-timeout` passes.
- It collects only `/workspace/submission.patch`, deletes the microVM, and sanitizes the submission patch into the evaluation patch.
- It records the attempt in `var/runs/<run-id>/`: `run.json`, `attempts.jsonl` (one line per task, both patches inline), and per task `submission.patch`, `evaluation.patch`, `inference.jsonl`, `agent.stdout` and `agent.stderr`.

Grading the evaluation patch is not implemented yet.

Prerequisites:
- Podman with a running machine (`podman machine start`).
- `OPENROUTER_API_KEY` exported in the shell. The default model in `gateway/gateway.toml` is served by OpenRouter; `--model local-coder` uses the Ollama server instead and needs no key.
- Port 4000 free on `127.0.0.1`.

microsandbox is a Python dependency and ships its own runtime.

```sh
uv run grade agents/codex.toml --dry-run                      # print builds and sandbox operations only
uv run grade agents/codex.toml --instance django__django-21127
uv run grade agents/claude-code.toml --instance django__django-21127 --smoke   # plus one tiny inference call
uv run grade agents/claude-code.toml --version 2.1.352        # every row
uv run pytest
```

Options:
- `--instance ID` (repeatable).
- `--version`.
- `--model` (a name from `gateway/gateway.toml`; defaults to its `default_model`).
- `--gateway` (default `gateway/gateway.toml`).
- `--smoke`.
- `--agent-timeout SECONDS` (default 3600).
- `--check-only` (check the sandbox and gateway; do not run the agent).
- `--dataset` (default `benchmarks/dataset.jsonl`).
- `--var` (default `var/`, gitignored: caches, build contexts, temporary image archives, `attempts/<id>/inference.jsonl`).
- `--dry-run`.
- `--full`.
