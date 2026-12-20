# ADR-0016 — Pin and record the toolchain

## Status

Proposed

## Date

2026-12-19

## Context

A comparison between agent configurations is only meaningful if everything else stays the same. Floating versions of the sandbox backend, build tools, base images or agents can change results between runs without anyone noticing.

## Decision

Pin every component that affects an attempt, and refuse ranges:

| Component | Pinned by |
| --- | --- |
| Python dependencies, including microsandbox 0.8.5 | `uv.lock` |
| Agents | Exact versions in `agents/<agent>.toml` or `--version`. Ranges, tags and `latest` are rejected. |
| Python and Debian base | The dataset's exact `base_image` tag |
| Django test dependencies | The dataset's `requirements_cutoff` (`pip install --uploaded-prior-to`) |
| Django source | The archive sha256 recorded on first download |
| Inference gateway | `gateway/requirements.lock`, an exact, hash-pinned LiteLLM lock (ADR-0014) |
| Analysis tools | ruff, radon and pylint versions in `src/agent_evaluation/quality.py`; black, isort and flake8 from `.pre-commit-config.yaml` at the task's base commit, with framework defaults when a pin cannot be read (ADR-0011). Their dependencies are fixed as for Django's: pip 26.3.1 installs only what was on PyPI at `QUALITY_CUTOFF` (`--uploaded-prior-to`, 2026-12-18T00:00:00Z). The cutoff is part of the quality image tag. A base commit that pins a version released after it fails the image build, and the cutoff is moved deliberately. |
| Host tools | Podman version checked and printed by `grade` before it builds |

Record with every attempt: tool versions, image digests, the agent definition's sha256, the agent's reported version and its package inventory, and the dataset sha256.

## Rationale

Pinning prevents silent drift. Recording makes any remaining drift visible, for example Debian security updates between rebuilds of the same `base_image` tag.

## Alternatives considered

Reject floating versions for convenience. Reject pinning base images by digest only, which would drop the dataset's documented build rule; record digests alongside the tags instead.

## Consequences

### Benefits

Differences between runs can be traced to a recorded change.

### Costs and limitations

Upgrades are deliberate, one component at a time (ADR-0014). Until the results store exists, `run.json` records part of this per run: the agent definition's sha256, the dataset sha256, the image tags, the gateway configuration's sha256 and LiteLLM version, the task text's sha256, the microsandbox version, and the analysis tool versions with their cutoff. Image digests, the agent's package inventory and the quality image's resolved packages are not recorded yet.

## Security and evaluation integrity

A pinned version is not a verified version. Re-run the security checks whenever a pin changes.

## Open questions

Should base images be resolved to digests at build time and reused across rebuilds?

## Related decisions

- [ADR-0013 — Persist evaluation evidence in SQLite](0013-evaluation-data-persistence.md)
- [ADR-0014 — Select and reassess third-party components](0014-third-party-component-selection.md)
- [ADR-0015 — Build shared execution-sandbox images](0015-execution-sandbox-images.md)
