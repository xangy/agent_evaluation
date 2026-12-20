# ADR-0009 — Rebuild the candidate in an independent environment

## Status

Proposed

## Date

2026-12-18

## Context

An agent can alter its environment outside the submitted patch. Grading the agent's working tree would make the result depend on hidden state and expose grading artifacts to the agent.

## Decision

Provision a fresh, disposable microVM with the same host protections as the coding guest. Restore the original Django snapshot and prepared grading dependencies. Apply the evaluation patch and hidden test patch inside the guest according to the check being run. Exclude the agent, the golden patch and all network access. Collect evidence and destroy the guest.

**Implementation (2026-12-19).** `grade` runs the check right after each attempt (`src/agent_evaluation/evaluation.py`). The agent's microVM is destroyed first, so only one task microVM runs at a time besides the gateway.
- The evaluation microVM is created from the quality image `localhost/django-bench-eval:<env-key>-<tools-key>`: the environment image without the agent layer, plus the analysis tools in their own virtual environment (ADR-0011). With `--no-quality` it is the environment image `localhost/django-bench-env:<env-key>` itself. It runs with `Network.none()`, 4 CPU and 6 GiB. Its `max_duration` is the test deadline for each test run (the `gis_tests` labels run separately) plus 10 minutes.
- It gets the same history-free archive and the same single base commit as the agent's microVM.
- Root writes `test_patch` and the evaluation patch to `/eval`. Everything else runs as `bench`, each step a separate command so a failure is attributed to its step: provisioning, applying `test_patch`, `git apply --check` and applying the evaluation patch, then the tests. The quality analysis runs just before and just after the evaluation patch is applied (ADR-0011).
- Before copying the evaluation patch in, the host checks again that it touches no `test_patch` file.
- The golden patch never enters any microVM. Once the evaluation is complete, the host writes it and `test_patch` next to the attempt's patches as `golden.patch` and `test.patch`, for review (ADR-0013).
- Only `compliant` and `partially_compliant` submissions are tested. Others are recorded as `not_run` with the classification as the reason.

## Rationale

Reconstruction lets the framework evaluate exactly what the permitted patch contributes to a known base. The grading environment has no need for model inference.

## Alternatives considered

Reject running submitted Python on the host or copying the entire development workspace into the grader. Both would undermine the isolation or reproducibility required for comparisons.

## Consequences

### Benefits

Agent processes, local edits and installed packages cannot carry over through workspace reuse.

### Costs and limitations

The framework must reproduce the environment and distinguish setup or patch-application failures from actual test outcomes.

## Security and evaluation integrity

Run checks with limited privileges and resource budgets. Treat test output as untrusted. Hidden tests stay unavailable during generation. Submitted Python running alongside them during grading may still inspect or interfere with them.

## Open questions

One microVM per attempt runs the hidden tests and the quality analysis; the quality analysis shares it because it needs the same checkout and no other isolation (ADR-0011). Should ADR-0010's phase-1 regression check get its own microVM, so that its state stays apart from the hidden tests? Is the guest's verbose test output reliable enough? Stronger defenses against deliberate in-process manipulation remain open.

## Related decisions

- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0008 — Validate submissions and extract permitted changes](0008-submission-validation-and-extraction.md)
- [ADR-0010 — Evaluate functional behavior before and after hidden tests](0010-deterministic-functional-evaluation.md)
- [ADR-0011 — Compare code quality against the base snapshot](0011-deterministic-code-quality-evaluation.md)
