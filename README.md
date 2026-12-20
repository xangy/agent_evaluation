# agent-evaluation

Evaluates coding-agent harnesses (agent, version, model and configuration) on the Django benchmark in `benchmarks/`. Design: [`docs/adr/`](docs/adr/README.md) and [`docs/implementation-plan.md`](docs/implementation-plan.md). Agent definitions: [`agents/`](agents/README.md).

1. `grade` runs a harness on benchmark tasks and records the results.
2. `baseline` marks the graded run of the harness you use today.
3. `evaluate` compares another graded run with that baseline and scores both.

## Setup

Requirements:
- Tested on an Apple Silicon Mac with macOS 14 or later. Linux with KVM should work but is untested; on x86_64, regenerate the gateway's lock for that platform ([`gateway/README.md`](gateway/README.md#upgrading-litellm)). Intel Macs cannot run microsandbox's microVMs.
- [uv](https://docs.astral.sh/uv/).
- [Podman](https://podman.io/), with a running machine on macOS. `grade` builds its images with Podman; `baseline` and `evaluate` do not need it. Docker cannot replace it.

```sh
brew install podman      # on Linux, your distribution's podman package; no machine needed
podman machine init      # macOS, once
podman machine start     # macOS, after each restart
uv sync                  # Python 3.12, the project's dependencies and its commands
```

`uv sync` also installs microsandbox, which ships its own microVM runtime: it needs no Docker, Podman or other daemon to run the microVMs.

The commands below use `uv run`. To type them without it, activate the environment once per shell. For example, to compare Codex with Claude Code on five tasks:

```sh
source .venv/bin/activate
export OPENROUTER_API_KEY=...   # both agents use the gateway's default model, on OpenRouter
grade agents/claude-code.toml --instance django__django-21127 --instance django__django-21869 \
  --instance django__django-22258 --instance django__django-22340 --instance django__django-22348
grade agents/codex.toml --instance django__django-21127 --instance django__django-21869 \
  --instance django__django-22258 --instance django__django-22340 --instance django__django-22348
baseline                        # choose the claude-code run
evaluate                        # choose the codex run: the report compares it with Claude Code
```

## Benchmark

The tasks in [`benchmarks/`](benchmarks/README.md) come from [django_bench](https://github.com/xangy/django_bench), which builds them from merged `django/django` pull requests. `benchmarks/dataset.jsonl` holds one task per line, and `benchmarks/Dockerfile` builds their test environment.

To grade on fewer tasks, or on newer ones, rebuild the dataset with django_bench and copy its `dataset.jsonl` and `Dockerfile` over the ones in `benchmarks/`. To keep the current dataset as well, save the new one elsewhere and pass it to `grade` with `--dataset`.

## Grade a harness

```sh
uv run grade agents/codex.toml --instance django__django-21127
```

For each task, `grade` does the following:
- It runs the agent in a microVM whose only network route is an inference gateway ([`gateway/`](gateway/README.md)).
- It keeps only the agent's `django/**/*.py` changes.
- It runs the hidden tests on them in a fresh, offline microVM, and measures the code quality and repository conventions of the files it touched.

Each run is recorded in `var/runs/<run-id>/`. Each task's directory holds the agent's `submission.patch`, the `evaluation.patch` that was graded and, once the evaluation is complete, the dataset's `golden.patch` and `test.patch`, so you can compare them by hand. It also holds the agent's output and the test logs.

Prerequisites:
- Podman with a running machine ([Setup](#setup)). `grade` stops with "podman is required to build images" if it is missing, and asks you to run `podman machine start` if the machine is stopped.
- The API key of the provider that serves the harness's model, exported in the shell. Only that one is needed (next section).
- Port 4000 free on `127.0.0.1`.

### Models and API keys

A harness's model is a name from [`gateway/gateway.toml`](gateway/README.md). Each name says which provider serves it and which key it needs. `grade` asks for that key only, and gives it only to the gateway, never to the agent.

| Harness | Model | Provider | Key |
| --- | --- | --- | --- |
| `agents/claude-code-anthropic.toml` | `claude-opus-5-5` | Anthropic | `ANTHROPIC_API_KEY` |
| `agents/codex-openai.toml` | `gpt-6.2-astra` | OpenAI | `OPENAI_API_KEY` |
| `agents/codex.toml`, `agents/claude-code.toml`, `agents/opencode.toml` | `glm-5.3-flash` (the gateway default) | OpenRouter | `OPENROUTER_API_KEY` |
| any agent with `--model local-coder` | `local-coder` | Ollama on your network | none |

```sh
export ANTHROPIC_API_KEY=...        # only the key your harness needs
uv run grade agents/claude-code-anthropic.toml --instance django__django-21127
```

OpenRouter is optional. To use another model or provider, add it to `gateway/gateway.toml` and pass `--model`, or set `model` in an agent definition ([`agents/`](agents/README.md)). Use a key made for this project, with a spending limit at the provider.

Examples:

```sh
uv run grade agents/codex.toml                                  # every task in the dataset
uv run grade agents/codex.toml --instance django__django-21127 --instance django__django-22348
uv run grade agents/codex.toml --model glm-5.3-flash            # another model from gateway/gateway.toml
uv run grade agents/claude-code.toml --version 2.1.352          # another agent version
uv run grade agents/codex.toml --dry-run                        # print what would run, run nothing
```

Options:
- `--instance ID` (repeatable): grade only these tasks. Default: every task.
- `--model NAME`: a model from `gateway/gateway.toml`. Default: the agent definition's `model`, then the gateway's `default_model`.
- `--version`: the exact agent version, instead of the definition's default.
- `--agent-timeout SECONDS` (default 3600): deadline for each agent run.
- `--test-timeout SECONDS` (default 1800): deadline for each hidden-test run.
- `--no-tests`: do not run the hidden tests.
- `--no-quality`: do not measure code quality and conventions.
- `--smoke`: also send one tiny inference request through the gateway for each task.
- `--check-only`: only check the sandbox and the gateway; do not run the agent.
- `--dry-run`: print the builds and sandbox operations without running them.
- `--dataset` (default `benchmarks/dataset.jsonl`), `--gateway` (default `gateway/gateway.toml`) and `--var` (default `var/`).
- `--full`: print each dataset row in full, as JSON.

## Compare a harness with your baseline

**1. Choose the baseline** (the harness you use today):

```sh
uv run baseline
```

It lists the graded runs and asks for a number:

```
Which run is the harness you use today?
  1. codex-0.179.0-deepseek-v4-flash (tested on 19/12/2026 16:23 hours UTC; 5 tasks, 3 resolved)
  2. claude-code-2.1.352-deepseek-v4-flash (tested on 19/12/2026 16:43 hours UTC; 5 tasks, 2 resolved)
  ...
```

Type the number of your baseline. The choice is kept until you run `uv run baseline` again.

**2. Grade the candidate** on the same tasks as the baseline, with `uv run grade` as above.

**3. Evaluate the candidate:**

```sh
uv run evaluate
```

It names the baseline and asks which run to evaluate:

```
You will be evaluating against this baseline:
  codex-0.179.0-deepseek-v4-flash (tested on 19/12/2026 16:23 hours UTC; 5 tasks, 3 resolved)

Which run do you want to evaluate?
  1. claude-code-2.1.352-deepseek-v4-flash (tested on 19/12/2026 16:43 hours UTC; 5 tasks, 2 resolved)
  ...
```

Type the number of the candidate. `evaluate` only reads the recorded runs (no microVM, no model, no API key), so you can run it as often as you like.

**The report** compares the two runs on the tasks both graded:
- tasks resolved, and tasks gained or lost;
- compliance with the `django/**/*.py` rule;
- tokens, cost, time and tool use;
- new code-quality and convention findings;
- why attempts ended without a patch.

If the runs share no task, or the candidate lacks some of the baseline's tasks, the report gives the `grade` command to run. Tasks where either side hit an infrastructure failure are shown but not counted.

**The score** closes the report, out of 100 per run, using the weights in `scoring.toml`:

| Component | Weight |
| --- | ---: |
| Functional correctness | 55 |
| Regression prevention | 15 |
| Code quality | 10 |
| Repository conventions | 10 |
| Cost efficiency | 7 |
| Execution efficiency | 3 |

Edit the weights and run `uv run evaluate` again; no new grading is needed. A component neither run measured (for example, quality against a baseline graded before it existed) is shown as not measured.

The report is saved as Markdown and JSON in `var/reports/`, and its last lines give the paths.

## Tests

```sh
uv run pytest
```
