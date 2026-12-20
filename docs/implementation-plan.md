# Implementation plan

This plan implements the [evaluation flow and trust boundaries](adr/README.md#evaluation-flow-and-trust-boundaries) for the local Django benchmark. It resolves the placement the diagram leaves open, fixes the toolchain, orders the work and names the ADR changes it needs. Items marked **Spike** need hands-on checks before the related ADR is accepted.

Status: draft for discussion, 2026-12-18. Updated 2026-12-19: microsandbox replaces Docker Sandboxes and Apple `container`; one execution-sandbox image per environment and agent version, with the source copied in per task. Updated 2026-12-20: quality checks run during `grade` (M6), `baseline` and `evaluate` compare two runs with a weighted score (M8), each model can use its own provider's key, and each task directory gets the golden and test patches for review. Sections 1–8 keep the plan as drafted; the status notes in section 9 say what was built.

## 1. Priorities

The first deliverable is the **agent execution environment**, built by the orchestrator:

1. For an agent version, the orchestrator builds the **execution-sandbox image**: the benchmark environment (`benchmarks/Dockerfile` with the row's `base_image` and `requirements_cutoff`) plus the requested agent version installed at build time. Rows that need the same environment share it.
2. For each row, the orchestrator starts a microVM from that image, copies in the Django source at the row's `base_commit`, and asks the agent to solve the row's `problem_statement`.
3. All agent inference goes through the **inference gateway** from the first run. The gateway is the source of inference data and the common point every agent connects to.
4. Swapping agents means building another image with a different agent and version. The per-agent differences fit in a small **agent config** (section 4), not code.
5. After the run, the guest is kept for **manual inspection** of the submitted patch and the working tree, then destroyed on request.

Automatic grading, quality checks and scoring follow. Until the grader exists, results are inspected by hand only.

## 2. Scope of the first release

- 21 instances in `benchmarks/dataset.jsonl`, all Django 6.2 on `python:3.12.16-slim-trixie` with `requirements_cutoff` `2026-11-23T14:37:15Z`. No labeled test is under `gis_tests`.
- One machine: macOS 27 on Apple Silicon with 8 CPUs and 16 GiB of memory. One attempt at a time.
- Agents: Claude Code first, then a second agent that uses a different provider API (Codex or OpenCode) to prove that swapping agents needs only a new image and config. Agent, model and capabilities are experiment parameters.
- Deterministic checks only. No model-based judging.

## 3. Component placement

```mermaid
flowchart LR
    subgraph host["Trusted host (macOS)"]
        O["Orchestrator: grade / evaluate<br/>Python 3.12, uv"]
        AD["Podman builds + agent definitions"]
        F["Submission processor<br/>pure parsing, no execution"]
        D[("SQLite + artifact store")]
        S["Benchmark store<br/>dataset, source archives"]
    end
    subgraph gw["Gateway sandbox (microsandbox)"]
        G["Inference gateway<br/>holds provider keys"]
    end
    subgraph agent["Execution sandbox (microsandbox microVM)"]
        A["Agent + /workspace copy"]
    end
    subgraph grader["Evaluation sandbox (microsandbox, no network)"]
        T["Test and quality runners"]
    end
    P["Model providers"]
    H(["Reviewer"])
    A -- "gateway port only" --> G --> P
    O --- AD
    O -- "SDK: create / copy / exec" --> A
    A -. "copy out submission" .-> O
    H -. "inspect via msb exec, token revoked" .-> A
    O --> F
    O -- "copy in inputs" --> T
    T -. "copy out results" .-> O
    G -. "inference spool" .-> O
    O --> D
```

| Diagram node | Placement | Reason |
| --- | --- | --- |
| Orchestrator, benchmark store, SQLite, scoring | Host Python process | ADR-0001, ADR-0013 |
| Image builds | Podman on the host (`podman machine`) | Builds `benchmarks/Dockerfile` unchanged. Only builds run there; agent and candidate code never do. |
| Coding agent | microsandbox microVM from the execution-sandbox image; no host mounts; no network until the gateway rule is added | Own kernel per sandbox (libkrun), Python SDK, deny-by-default networking |
| Inference gateway | Its own microsandbox sandbox, reached from the agent sandbox through microsandbox's host profile on one port | Keeps keys out of the agent guest and out of the orchestrator. The only destination the agent guest can reach (S3). |
| Submission checks and extraction | Host, as pure parsing with no candidate execution | Patches are text. `git apply --check` runs only in the evaluation sandbox. |
| Evaluation guest | microsandbox microVM per attempt, `Network.none()`, for the hidden tests and the quality analysis | Same backend and image family as the agent guest, without the agent, plus the analysis tools (ADR-0011) |

Podman's machine is one shared VM, so it is used only to build images (ADR-0003). Docker Sandboxes and Apple `container` are no longer planned.

## 4. Execution-sandbox image and agent configuration

### Images

| Image | Built from | Shared by |
| --- | --- | --- |
| `localhost/django-bench-env:<env-key>` | `benchmarks/Dockerfile`, unchanged, with the row's `BASE_IMAGE` and `REQUIREMENTS_CUTOFF`; build context holds only `tests/requirements/py3.txt` | every row with the same environment key |
| `localhost/execution-sandbox:<env-key>-<agent>-<version>-<agent-hash>` | generated Dockerfile: environment + the agent from `agents/<agent>.toml` | the same rows, per agent version |

`env-key` is a hash of the content of `benchmarks/Dockerfile`, `base_image`, `requirements_cutoff` and the sha256 of `py3.txt` at `base_commit`, so editing the Dockerfile gives new tags and a rebuild. `<agent-hash>` does the same for the generated agent Dockerfile. All 21 current rows share one key, so they need one environment image and one execution-sandbox image per agent version. The image is exported with `podman save` and loaded into microsandbox once; microsandbox stores layers by content.

For each row, the history-free source archive (`https://github.com/<repo>/archive/<sha>.tar.gz`, 10.7 MB, sha256 recorded on first download) is copied into a fresh microVM, unpacked into `/workspace` as `bench`, and committed once so `git diff` works without upstream history.

The task is not baked into the image. At run time the orchestrator copies in `TASK.md` with the row's `problem_statement` and the submission rules.

Builds have network access; the running guest does not, apart from the gateway. Every image digest and source archive sha256 is recorded.

### Safeguards

1. **Only public fields leave the host.** The orchestrator reads `dataset.jsonl` and passes on `base_commit`, `base_image`, `requirements_cutoff` and `problem_statement` only. The file itself, `patch`, `test_patch`, `FAIL_TO_PASS`, `PASS_TO_PASS`, `pr_url` and `issue_url` never enter a build context or a guest.
2. **No Django history in the guest.** A `git clone` of `django/django` would contain the later commits that hold the reference fix. The source comes from the history-free archive of `base_commit`, checked against its recorded sha256.
3. **The grader uses the environment image without the agent** (with the analysis tools added), and applies only the evaluation patch (ADR-0009).

### Agent definitions

The per-agent details the orchestrator needs (version, Debian dependencies, install commands, version check, gateway wiring, headless command, outputs to collect) live in one TOML file per agent under [`agents/`](../agents/README.md), read with the standard `tomllib`. Initial files: `claude-code.toml` (2.1.352) and `codex.toml` (0.179.0). Since added: `opencode.toml`, `claude-code-anthropic.toml` and `codex-openai.toml` (the provider's own API), and `codex-gpt-6-2-astra.toml`. A definition may name its model. The experiment configuration names the agent, version, model and budget.

## 5. Fixed toolchain

Pin these versions and record them with every attempt. Upgrade one component at a time, following ADR-0014.

### Host applications

| Tool | Version | Role |
| --- | --- | --- |
| macOS | 27.2.1 (arm64) | Host |
| uv | 0.14.0 | Python and dependency management, lockfile |
| Python | 3.12 (`.python-version`) | Orchestrator |
| git | 2.54.0 | Host-side patch checks |
| microsandbox | 0.8.5 (Python package; bundles `msb` and libkrunfw) | Execution, evaluation and gateway sandboxes |
| Podman | 6.2.1 | Image builds only |

`pyproject.toml` pins `uv_build>=0.13.17,<0.14.0` while the installed uv is 0.14.0. That works because the build backend is fetched separately. Bump it when the project is first packaged.

### Host Python libraries

| Library | Use |
| --- | --- |
| standard `sqlite3` | Results store. Numbered SQL migrations tracked with `PRAGMA user_version`. No ORM. |
| `pydantic` 2.x | Planned for validated, size-bounded models; not adopted. Dataclasses with explicit checks do this so far. |
| standard `argparse` | Three commands: `grade`, `baseline` and `evaluate` |
| `microsandbox` 0.8.5 | Sandbox lifecycle, file copy and exec through its async SDK |
| `rich` | The `evaluate` report in the terminal |
| dev: `pytest`, `hypothesis` | Tests. Property-based fuzzing of the patch parser and output parsers. Only `pytest` is in use so far. |
| dev: `ruff`, `pyright` | Lint and type checks for the framework |

Extraction is a security boundary, so our own strict parser decides what is accepted. Host-side `git apply --numstat --summary -z`, run without a repository and without applying, cross-checks it. Disagreement makes the change ambiguous, so it is not forwarded.

### Guest images

| Image | Built from | Contents |
| --- | --- | --- |
| `localhost/django-bench-env:<env-key>` | `benchmarks/Dockerfile` | Python 3.12.16, Django test dependencies at the cutoff, GDAL/PROJ/SpatiaLite, git, user `bench` |
| `localhost/execution-sandbox:<env-key>-<agent>-<version>-<agent-hash>` | environment + agent layer (section 4), loaded into microsandbox | Environment and the requested agent version. No source, no framework code, no keys, no hidden fields. |
| `localhost/inference-gateway:litellm-<version>-<hash>` | `gateway/Containerfile`: `python:3.12.16-slim-trixie` + LiteLLM from a hash-pinned lock + the evaluation hooks | Gateway only (section 6). No configuration or keys; `grade` writes them at start. |
| `localhost/django-bench-eval:<env-key>-<tools-key>` | `django-bench-env` plus a virtual environment in `/opt/quality` | The repository's black, isort and flake8 at the versions in `.pre-commit-config.yaml` at `base_commit`, and the framework's ruff, radon and pylint (ADR-0011). Used for the evaluation microVM. |

Resolve every `FROM` to a digest at build time and store the digests. Build with network access. Run evaluation sandboxes with `Network.none()`.

## 6. Inference gateway

The gateway is part of the experiment, not only a credential proxy. It must:

- **Pass through native provider APIs.** Anthropic Messages for Claude Code, OpenAI Responses or Chat Completions for Codex and others. Use passthrough, not translation between APIs, so the gateway does not change agent behaviour.
- **Support streaming** (SSE) without buffering the whole response.
- **Identify the attempt** from a per-attempt token issued by the orchestrator, revoked when the agent exits.
- **Enforce the experiment's capabilities.** Allowed models, refusal of provider-side tools (web search, web fetch, code execution), a per-attempt spend or token budget.
- **Record inference data** as an append-only JSONL spool on a host directory: attempt, request time, latency and time to first token, provider, requested and served model, input, output and cache token counts, cost estimate, status, retries and stop reason. Full request and response bodies go to separate spool files, so they land in the artifact store rather than SQLite. The gateway never writes to SQLite.
- **Fail closed.** If the gateway stops, the agent has no route out.

**Selected (2026-12-19): LiteLLM proxy 1.113.2** in its own microsandbox microVM (`gateway/`, `src/agent_evaluation/gateway.py`):

- **Supply chain.** LiteLLM's PyPI releases were compromised in March 2026 (1.82.7, 1.82.8) and October 2026 (1.107.0). To limit the risk:
  - The image installs a hash-pinned lock with `--no-deps`.
  - The release was at least a week old when pinned, and the lock excludes anything newer.
  - LiteLLM is not in the orchestrator's environment.
  - The microVM can connect only to its models' `api_base` hosts. A compromised LiteLLM can therefore send the keys it holds only to those providers.
- **Tokens.** A `custom_auth` hook (`gateway/eval_gateway.py`) checks per-attempt tokens against `tokens.json`, which `grade` writes into the microVM. The file holds sha256, attempt, model grant, expiry and optional request and cost limits. Revoking a token means removing its entry. There is no Postgres; LiteLLM's virtual keys would need one.
- **Routes.** The hook accepts inference routes only. It refuses admin, key-management and pass-through routes (`/anthropic/*` forwards with the provider key) for every token.
- **Pre-call hook.** It refuses ungranted models, provider-side tools, request fields that reach outside the request, and content the provider would fetch from a URL (ADR-0005).
- **Records.** A success and failure logger writes one JSONL line per call to `/var/lib/gateway/inference/<attempt>.jsonl`. `grade` copies the file to `var/runs/<run-id>/<instance>/inference.jsonl` after the attempt; there is no host mount.
- **Network.**
  - The gateway port is published on `127.0.0.1`.
  - Agent microVMs may connect only to `host.microsandbox.internal:<port>`, with no DNS.
  - The gateway microVM may connect only to its `api_base` hosts, and gets DNS only if one of them is a domain.
- **Provider keys** come from the shell that runs `grade`, are passed only to the LiteLLM process, and are listed by variable name in `gateway/gateway.toml`.
- **Models (2026-12-19).** All three agents (Claude Code, Codex, OpenCode) use the same gateway model.
  - The default is OpenRouter's `deepseek/deepseek-v4-flash-0731`, a dated id so the model can't change between runs.
  - Alternatives: an OpenRouter free model, and `local-coder` on Ollama at `192.168.1.37:11434`. The 16 GB Ollama server ran out of memory at about 20k tokens of context.
  - LiteLLM translates the agents' APIs to the provider's chat API, which is an exception to the passthrough rule above. Hosted models (`anthropic/…`, `openai/…`) would use native routes.
- **Since 2026-12-20.** Claude Code can use `claude-opus-5-5` on Anthropic's API and Codex `gpt-6.2-astra` on OpenAI's, with no translation; OpenRouter stays available for every agent. The gateway serves only the run's model, needs only that model's key, and may connect only to that model's host (ADR-0005).

Not done yet:
- Request and response bodies are not recorded.
- Streaming and time to first token are not measured.
- Usage counters are in memory and reset if the gateway restarts.
- The cost budget uses LiteLLM's cost estimate, which is zero for Ollama and may be zero for OpenRouter models missing from LiteLLM's price table.

Alternatives considered:
1. **Bifrost** (Go, single binary). Kept as the fallback if LiteLLM fails the acceptance tests.
2. **microsandbox's destination-bound secrets** are the baseline only. They keep the key out of the guest but cannot enforce models, refuse tools or produce per-request usage data, and cannot serve as the common interface for swapping agents. They could later keep the real key out of the gateway microVM too, with TLS interception.
3. Envoy AI Gateway is deferred. It assumes Kubernetes and Envoy Gateway.

`grade` checks part of this from inside every agent microVM before the agent would run:
- the gateway lists the model for the attempt token;
- an unknown token and an admin route are refused;
- Ollama, provider hosts and `1.1.1.1` cannot be reached directly;
- public DNS does not resolve.

`--smoke` adds one tiny inference request in the agent's API.

Acceptance tests: Claude Code and the second agent both work through it with streaming; auxiliary model calls behave as configured; server-side tools and wrong models are refused; the budget cap triggers; recorded usage matches the provider's usage fields; a revoked token is refused; stopping the gateway breaks connectivity instead of opening it.

## 7. Trust boundary controls

Each arrow in the diagram maps to one mechanism and at least one negative test in the security suite.

| Transfer | Mechanism | Must be verified |
| --- | --- | --- |
| O → A: base snapshot and public instructions | `Sandbox.create` with no volumes, then `fs.copy_from_host` of the history-free source archive and `TASK.md` only (section 4). | No host path mounted. No Django history in the guest. `test_patch`, labels, golden patch, PR URL and the dataset file absent from the build context and the guest. |
| A ↔ G: authorized inference only | microsandbox network policy with default deny and one allow rule for the gateway on the host profile (`host.microsandbox.internal:<port>`). | Direct provider, DNS, PyPI, GitHub and host services blocked. Gateway admin API unreachable. |
| G ↔ P: credential added outside guest | Provider keys only in the gateway VM | Unauthorized requests refused and logged. No key in guest environment, files or traces. |
| A → F: submission patch | After the agent exits, the host fetches `/workspace/submission.patch` with `fs.copy_to_host`. Size cap 1 MiB. The workspace diff is collected separately as evidence only. | Oversized, missing, symlinked or non-UTF-8 submissions are classified, never followed. |
| Reviewer → A: manual inspection | After collection, the orchestrator revokes the attempt's gateway token, stops the agent process and leaves the guest running with the same network policy. The reviewer uses `msb exec`. The orchestrator destroys it afterwards. | The inspected guest cannot reach the gateway. Collected evidence was taken before inspection, so reviewer actions do not change it. |
| F → B: evaluation patch | The host parser accepts only modifications, additions and deletions of regular text files matching `django/**/*.py`. It drops paths touched by `test_patch`. It rejects renames, copies, mode changes, symlinks, binaries, `..` and absolute paths. The filtered patch is rewritten from parsed hunks. | Fuzz corpus of hostile patches |
| O → B: base snapshot | Inputs copied into a fresh evaluation sandbox per check. | No inputs from other attempts |
| O → T: hidden patch and labels | Added only to the inputs directory of the hidden-test check | Absent from the existing-test and quality checks |
| T, Q → O: evidence | Raw stdout, stderr, exit status and a JSON summary copied out of the sandbox. Host parses with size limits. | A missing label means not passed. Runner crashes stored separately from failures. |
| A → O: agent events | stdout of the agent config's command via SDK `exec`, stored raw and parsed as untrusted | Truncation and gaps recorded |
| G → O: inference data | Gateway spool directory, ingested by the orchestrator | Every record attributed to an attempt by token |
| O → D: controlled writes | Single writer, parameterized SQL, transactions per stage | — |

Host-measured observations — wall time, guest lifetime, sandbox metrics and network logs, gateway records — are stored apart from agent-reported events (ADR-0006, ADR-0012).

## 8. Spikes

Run in this order. S1–S3 and S6 block the first milestone.

| ID | Question | Exit criterion | Affects |
| --- | --- | --- | --- |
| S1 | Does `msb load` accept the `podman save` docker-archive, and does `Sandbox.create` find it by tag with `PullPolicy.NEVER`? Can `exec` run as `bench`? Are `cpus`, `memory` and `max_duration` enforced, and does `destroy` remove the overlay? Does the agent honour the gateway URL? | `grade --instance …` creates, provisions and deletes a microVM. `msb ls` shows nothing afterwards. The agent completes a trivial prompt through the gateway. | ADR-0003, ADR-0004 |
| S2 | Gateway acceptance tests for LiteLLM 1.113.2 (section 6) | All acceptance tests pass; otherwise try Bifrost | ADR-0005, ADR-0014 |
| S3 | Can the execution sandbox reach exactly the gateway port on the host profile, and nothing else on the host or the internet? | Port scans and DNS probes from the guest blocked, apart from the gateway | ADR-0005 |
| S6 | What do Claude Code's `stream-json` and the second agent's event output expose (tool calls, results, denials, usage)? | Documented mapping to `AgentEvent` | ADR-0006 |
| S4 | Does an evaluation sandbox with `Network.none()` and copied-in inputs behave as required? | Network probes fail. Limits enforced. Nothing left after destroy. | ADR-0003, ADR-0009 |
| S5 | Does the benchmark reproduce with golden and empty patches? | Golden: all 21 resolved. Empty: every `FAIL_TO_PASS` fails. Two runs agree. | ADR-0002, ADR-0010 |

The sandbox this plan was drafted in could not reach the Podman machine or boot microsandbox VMs. S1, S3 and S4 must be run from a normal terminal.

## 9. Milestones

**M0 — Skeleton and toolchain.** Package layout `src/agent_evaluation/{dataset,agents,sources,images,runner,sandbox,gateway,submission,grading,quality,store,scoring,grade,evaluate}`. `var/` (gitignored) for source archives, build contexts, temporary image archives, artifacts, gateway spool and the database. `grade` preflight checks the tool versions in section 5. Spikes S1, S2, S3, S6.

**M1 — Agent execution environment, one agent.** The first usable slice:

- Done: `grade AGENT.toml` builds the environment and execution-sandbox images once, then for each row creates a microVM, copies in and commits the history-free source, and deletes it (`--dry-run` prints the steps).
- Done on 2026-12-19:
  - the gateway microVM with per-attempt tokens;
  - the task text from public fields;
  - the agent run with a deadline, with stdout and stderr captured;
  - collection of `/workspace/submission.patch` only;
  - per-attempt `inference.jsonl`;
  - JSONL records in `var/runs/<run-id>/`.
- Still open:
  - a disclosure check on the problem statement;
  - parsing agent events;
  - collecting the workspace diff, if wanted (ADR-0007).
- Minimal store (later; JSONL records for now): `attempts`, `agent_configs`, `artifacts`, `agent_events`, `inference_calls`, `network_events`, `submissions`.
- Manual inspection: an option to keep the microVM after collection, with the `msb exec` command printed, then destroy it. A startup sweep removes sandboxes left over from crashed runs.

Exit: one attempt on one instance runs end to end, inference data is recorded per request, and the reviewer can open the guest and examine the agent's patch by hand. Running Django's tests is left to the grading milestones.

**M2 — Second agent.** A Codex or OpenCode config that uses an OpenAI-style API through the same gateway. Smoke tests for both. Exit: the same instance runs with either agent by changing only the agent file passed to `grade`. Status 2026-12-19: `agents/codex.toml` (OpenAI Responses) and `agents/opencode.toml` 1.19.6 (Chat Completions) added. OpenCode's own free models need the OpenCode client to call opencode.ai directly, so OpenCode uses the gateway's models like the other agents.

**M3 — Submission processing (ADR-0007, ADR-0008).** Done on 2026-12-19, apart from Hypothesis fuzzing, the hostile corpus and `inspect`: `submission.py`, run by `grade` after each attempt; the 21 golden patches give 18 compliant and 3 partially compliant (`AUTHORS` dropped). Strict parser, git cross-check, classification (`missing`, `oversized`, `malformed`, `empty`, `compliant`, `partially_compliant`, `noncompliant`), per-file decisions, filtered patch regeneration. Hypothesis fuzzing and a hostile corpus. The three golden patches with `AUTHORS` edits come out partially compliant with the code intact. `inspect` shows the classification.

**M4 — Grader (ADR-0009, ADR-0010).** Spike S4. Evaluation sandbox from the environment image; run script executed as `bench`: unpack, `git apply --check`, apply, run the benchmark's documented test command. Unittest output parser keyed on test ID, with a `missing` state. Phase 1, existing tests: test apps containing labeled IDs by default, full suite as a profile, base results cached and run twice to mark flakes. Phase 2, hidden tests. Exit gate: S5. Status 2026-12-19: phase 2 runs inside `grade` after each attempt (`evaluation.py`), in a microVM from the environment image with no network. Tests: parser and flow. Phase 1, S4 and S5 are still open; the benchmark dataset itself is validated in its own repository. Grading needs no separate command; `evaluate` became the comparison command (M8).

**M5 — Store completion (ADR-0013).** Remaining tables: `datasets`, `instances`, `environments`, `experiments`, `stages`, `submission_files`, `test_runs`, `test_results`, `quality_runs`, `diagnostics`, `scores` (with `scoring_rule_version`). Content-addressed blobs in `var/artifacts/`. WAL mode, one writer.

**M6 — Quality checks (ADR-0011).** black `--check --diff`, isort `--check-only --diff` and flake8 with Django's `setup.cfg`, scoped to files touched by the evaluation patch, base and candidate in separate evaluation sandboxes. Diagnostics matched and classified as introduced, resolved, existing or uncertain. Type checking deferred: Django ships no annotations. Status 2026-12-20: done differently, as ADR-0011 records. The analysis runs in the hidden-test microVM, before and after the evaluation patch, not in separate sandboxes. It adds ruff, radon and pylint duplicate-code as a separate code-quality component, counts added suppression comments, and matches findings without line numbers. Findings are introduced or not; resolved findings are not scored.

**M7 — Security suite.** Automated negative tests for every row in section 7, including the inspection row. Run on every toolchain or agent version change. Parts that protect the agent guest and gateway are written during M1, not left until here.

**M8 — Scoring and comparison (ADR-0012).** Versioned scoring rules over stored observations. Matched-task comparison of two agent configs: per-task gains and regressions, resolve rate, pass@k, inference tokens, cost and latency from the gateway, time, and introduced diagnostics. Missing evidence stays distinct from zero. Status 2026-12-20: `baseline` chooses a run as the baseline, and `evaluate` compares a candidate run with it on matched tasks, ending with a weighted score from `scoring.toml` (ADR-0012). pass@k and versioned scores in a store are still open.

## 10. Proposed ADR updates

| ADR | Change |
| --- | --- |
| README | Note the image builds on the host side and the reviewer inspection path |
| 0003 | Name the backend: microsandbox for the execution, evaluation and gateway sandboxes. Record that Podman's shared VM only builds images. Starting limits: agent 4 CPU / 6 GiB / 60 min; grader 4 CPU / 6 GiB / 30 min per check. Allow an inspection hold after collection, ending in destruction. |
| 0004 | Deliver the workspace by copy, never by mount. Add the synthetic single-commit git repository. The history-free source is copied into each sandbox; the agent is installed at image build time. |
| 0005 | The gateway is mandatory for every agent and is the shared interface to providers. Native-API passthrough, per-attempt tokens, its own VM. Product chosen by S2. |
| 0006 | Sources: raw agent events (parsed per agent config), gateway inference records, sandbox network logs, host timings. |
| 0007 | `/workspace/submission.patch`, `git diff` unified format, 1 MiB cap. Missing or unusable means no functional grading. Workspace diff stored as evidence only. |
| 0008 | Parse on host with a strict parser and git cross-check. Supported operations: modify, add and delete regular `.py` text files. |
| 0010 | Existing-test selection, baseline caching and the double run for flakes |
| 0011 | Django's pinned black, isort and flake8, scoped to touched files. Type checking deferred. |
| 0013 | Schema outline, content-addressed artifact store, gateway spool ingestion |
| 0014 | Record the evaluation of microsandbox (beta, Apache-2.0) against Docker Sandboxes, and of the chosen gateway |
| 0015 (added) | Execution-sandbox images: environment key, agent installed at build time at the requested version, source copied per task, public fields only, per-agent config and smoke test |
| 0016 (added) | Reproducible toolchain: version and digest pinning, `grade` preflight check, per-attempt recording of every component version |

ADR-0003, ADR-0004, ADR-0005 (gateway selected, controls listed), ADR-0014, ADR-0015 and ADR-0016 were revised or added on 2026-12-19. ADR-0006 to ADR-0013 were revised on 2026-12-19 and 2026-12-20 as each part was built. Not done from this table: the inspection hold (0003, README), the workspace diff (0007), existing-test selection (0010) and the store schema (0013). Each ADR moves to Accepted only after its spikes pass.

## 11. Risks

| Risk | Mitigation |
| --- | --- |
| Inference spend starts before automatic grading exists | Per-attempt budget in the gateway. One or two instances until M4. |
| Manual inspection mixes human actions with agent evidence | Collect all evidence and revoke the token before the reviewer gets access. Mark inspected attempts in the store. |
| An agent cannot use a custom base URL, or calls extra endpoints | Found by the agent's smoke test. Such an agent is not supported until the gateway can serve it. |
| microsandbox is beta and may change incompatibly | Pin 0.8.5. Keep it behind the `SandboxBackend` interface. Run the security suite on every upgrade. The gateway enforces controls independently. |
| 16 GiB of memory limits concurrency | One agent guest plus the gateway at a time. Measure in S1. |
| Large `PASS_TO_PASS` sets (1,428 for `django__django-16681`) slow hidden grading with `--parallel=1` | Accept for the benchmark verdict. Record durations. |
| Candidate code tampers with tests in-process | Acknowledged in ADR-0009. Keep raw output. |
