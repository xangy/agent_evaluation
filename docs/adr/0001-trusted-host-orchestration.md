# ADR-0001 — Trusted host orchestration

## Status

Proposed

## Date

2026-12-18

## Context

An experiment compares agent configurations on the same tasks. Each attempt needs an authoritative record of the inputs, limits and evaluation conditions, even if the agent crashes or produces misleading output.

## Decision

Run the orchestrator on the trusted host. It selects the benchmark and agent configuration, provisions and destroys both sandboxes, manages artifact transfer, collects observations and compares attempts. Keep all execution of agent-generated code inside disposable environments.

## Rationale

The framework needs control over timeouts, cleanup and evidence independently of the process being measured.

## Alternatives considered

Reject agent-managed grading and persistence. An agent that controls its own test inputs or results could change what counts as success. Defer CI scheduling until local attempts are independently verifiable.

## Consequences

### Benefits

An interrupted or unsuccessful attempt can still contribute evidence about reliability and resource use.

### Costs and limitations

The host becomes responsible for cleanup on failure and for associating every artifact with the correct attempt.

## Security and evaluation integrity

Keep control interfaces, credentials and the results store outside both guests. Treat patches, logs and result messages as untrusted data. Never invoke commands embedded in observations or import candidate modules on the host.

## Open questions

How should interrupted attempts resume or terminate? Which agent and sandbox interfaces will support local execution and later CI?

## Related decisions

- [ADR-0002 — Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md)
- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0013 — Persist evaluation evidence in SQLite](0013-evaluation-data-persistence.md)
