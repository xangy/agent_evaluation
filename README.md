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

## Comparing a harness against your baseline

Runs are compared against a **baseline**: a run of the harness you use today (agent, version, model and configuration). Only code is involved; no model judges the results.

```sh
uv sync                  # once, to install the commands
uv run baseline          # choose your baseline from the graded runs
uv run evaluate          # choose a candidate run and compare it with the baseline
uv run baseline --show   # print the current baseline
```

Both commands list the runs as readable options, such as `codex-0.179.0-deepseek-v4-flash (tested on 19/12/2026 16:23 hours UTC; 5 tasks, 3 resolved)`. They also accept a number from the list, a run id or a unique prefix of one. `evaluate` names the baseline above its list and does not offer it.

**What the report shows** for the baseline and the candidate, side by side, with no combined score:
- tasks resolved, with the tasks each side gained or lost;
- compliance with the submission rules (only `django/**/*.py`), including any files dropped;
- tokens: new and cached input, output, reasoning, the largest context and the number of model calls;
- cost: total, per task, per resolved task, and the median task-by-task ratio. Price is shown, not weighted: whether a more expensive model is worth it is your call;
- time: total and median agent time, time waiting for the model, and time spent outside model calls;
- tool use: the number of tool calls and, for runs graded after the gateway began logging them, the calls per tool name;
- why attempts ended without a submission.

**Which tasks are compared:**
- Only the tasks both runs graded. If the candidate also graded other tasks, the report says the datasets differ and ignores them.
- If the candidate lacks some of the baseline's tasks, or the two runs share none, the report gives the `grade` command that grades the candidate on the baseline's tasks.
- A task where either run hit an infrastructure failure, such as a provider error or a framework error, is shown but not counted. If the candidate was the side that failed, the same command grades it again.

The baseline choice is stored in `var/baseline.json`. Reports are saved as Markdown and JSON in `var/reports/`.

**Score.** The report starts with a weighted score per run, using the weights in `scoring.toml`: functional correctness 55, regression prevention 15, code quality 10, repository conventions 10, cost efficiency 7 and execution efficiency 3.
- Code quality and repository conventions are not measured yet, so the most a run can score is 80.
- A task without a submission scores 0 on correctness and regressions.
- Cost and time are relative to the other run, on the tasks where both runs submitted a patch.
- Change the weights in `scoring.toml` (they must add up to 1), or point to another file with `--scoring`. Scores are recomputed each time, with no new runs.

In a terminal, `evaluate` draws the report with [rich](https://github.com/Textualize/rich): aligned tables, with gains in green and losses in red. When the output is piped or redirected, or with `--plain`, it prints the same report as Markdown. `--no-save` skips the saved files.
