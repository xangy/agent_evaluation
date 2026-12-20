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
- It runs the hidden tests against a `compliant` or `partially_compliant` evaluation patch in a fresh evaluation microVM. That microVM uses the environment image without the agent and has no network. It gets the same source, then `test_patch`, then the evaluation patch (`git apply --check` first). It runs every `FAIL_TO_PASS` and `PASS_TO_PASS` test with the benchmark's command and reads one result per test. The task is resolved only if all of them pass. The run ends with `resolved N of M tasks`.
- It records the attempt in `var/runs/<run-id>/`: `run.json`, `attempts.jsonl` (one line per task, both patches inline, test results under `tests`, model usage, cost and timing under `inference`), `summary.json` (per-task rows and run totals, including cost per resolved task and note counts). An attempt without a usable submission also gets `notes`: why no patch was submitted, from fixed rules over the end of the logs (last model calls, agent exit), for any agent, for example `empty_reply_after_tool` or `model_call_failed`, and per task `submission.patch`, `evaluation.patch`, `inference.jsonl`, `agent.stdout`, `agent.stderr`, `tests.stdout` and `tests.stderr`.

The existing-test regression check (ADR-0010, phase 1) and the code-quality checks (ADR-0011) are not implemented yet.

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
- `--model` (a name from `gateway/gateway.toml`). Without it, `grade` uses the agent definition's `model`, then the gateway's `default_model`.
- `--gateway` (default `gateway/gateway.toml`).
- `--smoke`.
- `--agent-timeout SECONDS` (default 3600).
- `--test-timeout SECONDS` (default 1800): deadline for each hidden-test run.
- `--no-tests` (stop after the evaluation patch; no evaluation microVM).
- `--check-only` (check the sandbox and gateway; do not run the agent).
- `--dataset` (default `benchmarks/dataset.jsonl`).
- `--var` (default `var/`, gitignored: caches, build contexts, temporary image archives, `attempts/<id>/inference.jsonl`).
- `--dry-run`.
- `--full`.
