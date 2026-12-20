# Agent definitions

Each file here tells the orchestrator how to add one coding agent to the execution microVM that holds the Django repository at `base_commit`. The orchestrator reads it with the standard `tomllib`. A file describes one harness: the agent, its configuration and, optionally, its model. The task instructions and limits belong to the benchmark run, and are the same for every harness.

## Fields

| Field | Required | Meaning |
| --- | --- | --- |
| `schema_version` | yes | Format version of this file. Currently `1`. |
| `name` | yes | Agent identifier used on the CLI (`--agent`) and in the results store |
| `version` | yes | Exact agent version installed by default. `--version` on the CLI overrides it. Ranges, tags and `latest` are rejected. |
| `model` | no | The harness's model: a name from `gateway/gateway.toml`. `grade` uses `--model` if given, then this, then the gateway's `default_model`. `run.json` records the model and where it came from (`model_source`). |
| `provider_api` | yes | API the agent speaks to the gateway: `anthropic-messages`, `openai-responses` or `openai-chat` |
| `install.apt_packages` | no | Debian packages the agent needs, installed from the base image's Debian release |
| `install.commands` | yes | Shell commands run as root during the image build. `{version}` is replaced with the requested version. |
| `install.verify` | yes | Command run as the agent user after installation. Its output must contain the requested version, or the build fails. |
| `install.inventory` | no | Command whose output lists everything installed. Saved in the image as `/etc/agent-packages.txt` and in the results store. |
| `install.network` | yes | Hosts the installation needs. Only the build uses the network. The running guest reaches only the gateway. |
| `run.env` | no | Fixed environment variables for the agent process |
| `run.gateway_env` | no | Environment variables that point the agent at the gateway. Placeholders: `{gateway_url}` (`http://host.microsandbox.internal:<port>`), `{attempt_token}` (valid for this attempt only), `{model}` (a model name from `gateway/gateway.toml`). |
| `run.files` | no | Files written into the guest before the agent starts, as `path = content`. Paths may start with `~`, the agent user's home. Content may use the same placeholders. |
| `run.command` | yes | Headless command, run in `/workspace` as the agent user. Placeholder: `{model}`. |
| `run.prompt` | yes | How the task reaches the agent: `stdin` (contents of `TASK.md` piped in) or `argument` (appended as the last argument) |
| `run.output` | yes | Name of the agent's stdout event format. Stdout is stored raw. A parser for the format can be added later. |
| `run.collect` | no | Guest paths copied to the host after the run, such as session transcripts |

Placeholders are replaced by the orchestrator. Any other `{...}` text is an error; write a literal brace as `{{` or `}}`. The provider key never appears in these files or in the guest; `{attempt_token}` is a per-attempt gateway token that the orchestrator revokes when the agent exits.

## How the orchestrator uses a definition

**Build.** `grade` builds two images with Podman (`src/agent_evaluation/images.py`):

| Image | Built from | Shared by |
| --- | --- | --- |
| `localhost/django-bench-env:<env-key>` | `benchmarks/Dockerfile`, unchanged | every task with the same `benchmarks/Dockerfile`, `base_image`, `requirements_cutoff` and `py3.txt` |
| `localhost/execution-sandbox:<env-key>-<agent>-<version>-<agent-hash>` | the generated Dockerfile below | the same tasks, per agent version |

The environment already provides Python, git and the unprivileged user `bench`. The generated layer adds the agent:

```dockerfile
FROM localhost/django-bench-env:<env-key>
USER root
RUN apt-get update \
 && apt-get install -y --no-install-recommends <install.apt_packages> \
 && rm -rf /var/lib/apt/lists/*
RUN <install.commands, with {version} replaced>
RUN <install.inventory> > /etc/agent-packages.txt
RUN mkdir -p /workspace && chown bench:bench /workspace
USER bench
RUN <install.verify> | tee /tmp/agent-version && grep -qF -- <version> /tmp/agent-version
WORKDIR /workspace
```

The image is exported with `podman save` and loaded into microsandbox once. For each task, a microVM is created from it with no host mounts and one network route, to the inference gateway. The history-free source archive at `base_commit` is copied in, unpacked into `/workspace` as `bench`, and committed once, so `git diff` works without upstream history. `~` in this file means `/home/bench`.

**Run.** In the microVM, as `bench`, in `/workspace`:

1. Write `run.files`, as `bench`.
2. Start `run.command` with `run.env` and `run.gateway_env`. Pass the task text (`TASK_TEMPLATE` in `src/agent_evaluation/attempt.py`: the problem statement plus the working and submission rules) as set by `run.prompt`. The run ends when the agent exits or `grade --agent-timeout` passes.
3. Read stdout and stderr as they arrive and write them straight to `agent.stdout` (raw events of type `run.output`) and `agent.stderr`, up to 32 MiB each. `grade` prints a progress line every minute. At the deadline the agent gets SIGTERM, its output is read for 10 more seconds, then it is killed. Output printed before the deadline is kept.
4. Kill every `bench` process. Check that `/workspace/submission.patch` is a regular file of at most 1 MiB, snapshot it as root, and copy the snapshot to the host. Nothing else is taken from the guest's filesystem; `run.collect` is not used yet.
5. Revoke the token and copy the attempt's inference log out of the gateway.
6. Destroy the microVM. The hidden tests then run in a separate evaluation microVM built from the environment image, without the agent (ADR-0009). Nothing from the agent's microVM is reused except the evaluation patch.

**Record.** With every attempt the store keeps the definition file's sha256, the resolved version, the `verify` output, the inventory and the image digest.

## Adding an agent

Copy an existing file, change the fields, then run the agent's smoke test: build the image, check that the guest reaches the gateway and nothing else, run a trivial prompt and collect a patch.
