# ADR-0014 — Select and reassess third-party components

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

Isolation, inference mediation and telemetry are security-sensitive responsibilities. Implementing every component in the framework would expand the code and release processes we must secure.

## Decision

Prefer mature, community-reviewed open-source components where they meet the required controls. Evaluate active maintenance, external contributions, user feedback, licensing, real deployments, tests, release integrity and incident response. Apply the same criteria when reassessing dependencies. Record each selection and its evidence here.

## Rationale

Review how maintainers detect, acknowledge, contain and disclose incidents. Examine the time to remediation, root-cause analysis, preventive changes and recurrence. Public reports and third-party reviews add evidence. A formal audit is optional under this project's community-review criterion.

## Alternatives considered

Reject ranking projects solely by popularity, certification or number of disclosed incidents. Defer custom infrastructure until existing options have been tested against concrete requirements.

## Selections

| Component | Selected | Evidence | Gaps |
| --- | --- | --- | --- |
| MicroVM backend (ADR-0003) | microsandbox 0.8.5 | Apache-2.0. In December 2026: about 9.5k GitHub stars, about 29 contributors to the latest release, releases every one to two weeks. Runs standard OCI images, deduplicates layers, has a Python SDK, deny-by-default networking. Image load, create and destroy worked on this project's first run. | The README calls it beta. Incident-response history not yet reviewed. Limit enforcement not yet verified. |
| Code-quality analysis (ADR-0011) | ruff 0.17.8, radon 6.0.1 and pylint 4.2.0, chosen by the framework; black, isort and flake8 at the versions the task's repository pins | Widely used, open source, check-only modes, none imports the code it reads. Installed only in the quality image, never on the host or in the agent's image. | Their dependencies (for example pylint's astroid) are not pinned one by one. As for Django's test dependencies, pip installs only what was on PyPI at a fixed cutoff (`QUALITY_CUTOFF`, ADR-0016), so rebuilds resolve the same set. The set is saved in the image (`/etc/quality-packages.txt`) but not recorded with the run. Packages are not hash-checked. |
| Image builder | Podman 6.2.1 | Widely deployed, open source. Builds `benchmarks/Dockerfile` unchanged. | Its machine is one shared VM, so it is limited to building images (ADR-0003). |
| Inference gateway (ADR-0005) | LiteLLM proxy 1.113.2 (MIT), selected 2026-12-19 | Serves Anthropic Messages and OpenAI Responses. Has custom-auth and logging hooks. Runs without a database. | PyPI compromises in March 2026 (1.82.7, 1.82.8) and October 2026 (1.107.0). Mitigations: an exact, hash-pinned lock of a release at least a week old; installed only in the gateway image; outbound traffic limited to the configured providers; upgraded only deliberately (`gateway/README.md`). Acceptance tests (trial S2) pending. Bifrost is the fallback; Envoy AI Gateway is deferred. |

Docker Sandboxes (`sbx` v0.57) was evaluated as the microVM backend and not selected. Custom images must be rewritten for its `agent` user, image builds depend on experimental kits, and it is controlled through its CLI only.

## Consequences

### Benefits

The project can focus on evaluation and benefit from shared maintenance while keeping selection decisions open to revision.

### Costs and limitations

Community activity cannot guarantee safety. Version changes, commercial feature restrictions and deployment dependencies can affect suitability over time. A beta backend may require code changes on upgrade.

## Security and evaluation integrity

Test the relevant version and deployment against the required isolation, credential and provider controls. Record gaps and trade-offs. A component's reputation cannot substitute for verifying the combined system.

## Open questions

How has microsandbox handled reported vulnerabilities? Which gateway passes the acceptance tests on Apple Silicon and in future CI?

## Related decisions

- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0005 — Restrict network access to authorized inference](0005-restricted-network-and-inference-access.md)
- [ADR-0006 — Observe agent execution and tool calls](0006-agent-execution-observability.md)
- [ADR-0016 — Pin and record the toolchain](0016-reproducible-toolchain.md)
