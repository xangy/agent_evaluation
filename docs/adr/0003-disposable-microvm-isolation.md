# ADR-0003 — Isolate attempts in disposable microVMs

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

Both the coding agent and the submitted implementation can execute arbitrary code. Running later attempts in a reused writable environment can expose earlier solutions and change test outcomes.

## Decision

Use a fresh microVM with a separate kernel for generation and another for evaluation on every attempt. Run both with microsandbox (Apache-2.0, pinned at 0.8.5), driven through its Python SDK. Each sandbox is a libkrun microVM with its own Linux kernel, on Hypervisor.framework on macOS and KVM on Linux.

Enforce CPU, memory and elapsed-time limits outside agent control. Start with 4 CPUs and 6 GiB for the agent guest. Its maximum duration is the agent's deadline (`--agent-timeout`, default 1 hour) plus 30 minutes for provisioning, checks and collection. Create guests with no host mounts and no network; ADR-0005 adds the gateway-only rule. Destroy each guest and its writable state after its work, including on failure, timeout and interruption.

Build images with Podman on the host. Its machine is one shared VM, so it only builds images and never runs agent or candidate code.

## Rationale

Generation and grading need different inputs and different network permissions. Independent guest lifecycles let the framework enforce those differences and bound resource use.

microsandbox runs standard OCI images unchanged, loads images saved by Podman, stores layers once by content and gives each sandbox a copy-on-write overlay. Its SDK lets the orchestrator create, copy into, exec in and destroy a guest without parsing CLI output. The same backend can serve the agent, evaluation and gateway guests.

## Alternatives considered

Reject a shared-kernel container as the sole isolation boundary. Reject resetting the agent's working directory and reusing its VM for grading. A process or writable state can survive outside the repository.

Docker Sandboxes (`sbx` v0.57) was evaluated and not chosen. Custom images must provide an `agent` user with UID 1000 and home `/home/agent`, so the benchmark image would need rewriting. Building images in sbx relies on kits, which are marked experimental. Control is through its CLI only.

Reject one Podman machine per attempt as too slow and memory-heavy for local runs. Apple `container` was considered for grading only, and is dropped in favour of one backend for all guests.

## Consequences

### Benefits

Attempts start without writable caches, processes or files inherited from earlier runs. Shared image layers are stored once, so a run over many tasks does not multiply disk use.

### Costs and limitations

Fresh boots and per-task provisioning cost time. microsandbox is beta software and may change incompatibly, so the orchestrator keeps it behind a small backend interface. A sandbox left over from an interrupted run is replaced when a sandbox with the same name is created; an orphan sweep is still needed.

## Security and evaluation integrity

Both guests require host isolation. Exclude host mounts, control sockets and credentials. Verify limit enforcement and complete cleanup on the pinned version. A separate kernel cannot defend against a VMM or hypervisor escape, and it cannot guarantee safe artifact handling or honest test output. Guests run as root by default; run agent and candidate code as the unprivileged `bench` user.

## Open questions

Are `cpus`, `memory` and `max_duration` enforced as configured, and does `destroy` remove every overlay? What concurrency is practical on a 16 GiB machine and later in CI?

## Related decisions

- [ADR-0001 — Trusted host orchestration](0001-trusted-host-orchestration.md)
- [ADR-0005 — Restrict network access to authorized inference](0005-restricted-network-and-inference-access.md)
- [ADR-0009 — Rebuild the candidate in an independent environment](0009-independent-evaluation-environment.md)
- [ADR-0014 — Select and reassess third-party components](0014-third-party-component-selection.md)
- [ADR-0015 — Build shared execution-sandbox images](0015-execution-sandbox-images.md)
