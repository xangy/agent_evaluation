# ADR-0015 — Build shared execution-sandbox images

## Status

Proposed

## Date

2026-12-19

## Context

Every task needs the Django test environment and the agent under evaluation, at the version the experiment requests. A benchmark may grow to 100 tasks or more. Building one image per task multiplies build time and disk use, while installing dependencies inside every guest needs network access and minutes per task.

## Decision

Build two images with Podman for each environment key and agent version, plus one quality image per environment key and set of analysis tools, and one gateway image:

| Image | Built from |
| --- | --- |
| `localhost/django-bench-env:<env-key>` | `benchmarks/Dockerfile`, unchanged, with the row's `BASE_IMAGE` and `REQUIREMENTS_CUTOFF`. The build context holds only `tests/requirements/py3.txt` from `base_commit`. |
| `localhost/execution-sandbox:<env-key>-<agent>-<version>-<agent-hash>` | A generated Dockerfile: the environment image plus the agent from `agents/<agent>.toml` |
| `localhost/django-bench-eval:<env-key>-<tools-key>` | A generated Dockerfile: the environment image plus the analysis tools in `/opt/quality` (ADR-0011). Used for the evaluation microVM. `<tools-key>` is a hash of the tool versions and the ruff rule selection. |
| `localhost/inference-gateway:litellm-<version>-<hash>` | `gateway/Containerfile` with the hash-pinned LiteLLM lock and the evaluation hooks (ADR-0005). `<hash>` covers the Containerfile, the lock and `eval_gateway.py`. |

The environment key is a hash of the content of `benchmarks/Dockerfile`, `base_image`, `requirements_cutoff` and the sha256 of `py3.txt`. Tasks with the same key share both images. When the Dockerfile changes, for example because new benchmark tasks need other system packages, every environment and execution-sandbox tag changes and the next `grade` rebuilds them. The `<agent-hash>` is a hash of the generated agent Dockerfile, so changing an agent's packages or install commands without changing its version also gives a new tag. The old images stay in Podman and microsandbox until they are removed.

Agent definitions are TOML files with an exact version, Debian packages, install commands, a version check and an inventory command. The build fails unless the installed agent reports the requested version. The inventory is saved in the image as JSON (`npm ls --global --all --json`).

Export the images a run needs with `podman save` and load them into microsandbox once per run. Copy the source in per task (ADR-0004).

## Rationale

All 21 current tasks share one `py3.txt`, `base_image` and cutoff, so they need one environment image and one execution-sandbox image per agent version. For 100 tasks the estimated peak disk use is about 8 GB, against about 9 GB for per-task images exported in batches and about 28 GB exported at once. Peak memory does not depend on the number of tasks, because tasks run one at a time.

## Alternatives considered

Reject baking the source into one image per task: 100 builds and loads, with only the source layer differing. Reject installing `py3.txt` inside each guest: minutes per task, PyPI and Debian access during setup, and results that depend on registry availability. Reject Docker Sandboxes kits, which are experimental and require an `agent` user (ADR-0003).

## Consequences

### Benefits

Swapping or upgrading an agent means one new image built on the cached environment. A dry run reports how many images a dataset needs before anything is built.

### Costs and limitations

The first build per environment downloads and compiles the test dependencies. Each extra environment key adds its pip layer, about 0.5–1 GB. Tools in the agent's dependency chain can break builds: Debian trixie's npm 9.2 crashes on `npm ls --long`, so inventories use `--json`.

## Security and evaluation integrity

Only public fields reach a build context: `base_image`, `requirements_cutoff` and `py3.txt` at `base_commit`. Images contain no Django source, no hidden fields, no framework code and no credentials. Builds have network access; running guests do not.

## Open questions

Should image digests and inventories be stored with each attempt (ADR-0016)? When should unused images be pruned from Podman and microsandbox?

## Related decisions

- [ADR-0002 — Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md)
- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0004 — Provision the agent workspace](0004-agent-workspace-provisioning.md)
- [ADR-0016 — Pin and record the toolchain](0016-reproducible-toolchain.md)
