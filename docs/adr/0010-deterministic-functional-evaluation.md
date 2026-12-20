# ADR-0010 — Evaluate functional behavior before and after hidden tests

## Status

Proposed

## Date

2026-12-18

## Context

The [Django benchmark](../../benchmarks/README.md) labels tests expected to change from failing to passing and tests expected to stay passing. Some labeled tests are introduced by the hidden patch and cannot run against the original test suite.

## Decision

Evaluate the candidate in two clean states derived from the same base.

1. **Existing tests.** Apply the evaluation patch to the base and run applicable upstream tests. Record regressions against the corresponding base behavior where available.
2. **Hidden-test grading.** Restore clean state. Apply `test_patch` first, then the filtered evaluation patch, preserving the benchmark's file exclusions. Run all labeled IDs and retain each outcome. An instance is resolved under the benchmark rule only when every `FAIL_TO_PASS` and `PASS_TO_PASS` test passes.

Follow the documented grading environment and runner settings, including the unprivileged `bench` user, offline execution, single-worker mode and SpatiaLite settings for GIS tests. Keep the upstream check separate from the benchmark verdict.

**Implementation (2026-12-19).** Phase 2, the hidden-test grading, comes first; phase 1 follows.
- **Command.** `PYTHONPATH=/workspace python runtests.py --settings=test_sqlite --parallel=1 --noinput -v 2 <labels>` from `/workspace/tests`. `gis_tests` labels run separately with `test_spatialite`, which is generated from `test_sqlite.py` with the SpatiaLite backend. The output is streamed to `tests.stdout` and `tests.stderr`, 32 MiB each, and parsed on the host.
- **Per-label results:** `passed`, `failed`, `error`, `skipped` or `missing`, from unittest's verbose lines and its `FAIL:`/`ERROR:` summary headers. When a label is reported twice, the worst result wins.
  - `expected failure` counts as passed; `unexpected success` as failed.
  - A label never reported, e.g. because `setUpClass` failed, is `missing`.
  - Only `passed` counts toward resolution.
- **Statuses:**

| Status | Meaning | `resolved` |
| --- | --- | --- |
| `completed` | The tests ran to the end | true only if every label passed |
| `runner_failed` | The runner exited non-zero without reporting any test, e.g. Django no longer imports | false |
| `patch_failed` | `git apply --check` rejected the evaluation patch | false |
| `timed_out` | The run passed `--test-timeout` (default 30 min) | null |
| `setup_failed` | Provisioning or `test_patch` failed | null |
| `error` | The sandbox failed | null |
| `not_run` | No evaluation patch (classification given as the reason) | null |

`null` means no benchmark verdict was measured. Scoring decides how to count it (ADR-0012).

## Rationale

An upstream regression and a failure to solve the new task answer different questions. Separate states prevent artifacts from an earlier test run influencing a later one.

## Alternatives considered

Reject running the hidden IDs in both phases. Reject using only a process exit code or a count of passed tests, which can hide missing IDs.

## Consequences

### Benefits

Per-test evidence supports task-level comparisons and investigation of regressions without requiring a textual match to the golden patch.

### Costs and limitations

Multiple test runs increase cost. Flaky tests and changes in native libraries may still cause variation. Control and record the environment to investigate differences.

## Security and evaluation integrity

Missing, skipped or unobserved required tests cannot establish a pass. Preserve runner failures separately from assertion failures. Do not assume that guest-generated output proves resistance to deliberate manipulation.

## Open questions

Which existing tests should run? How will baseline results be verified or reused? `evaluate` leaves out tasks with an infrastructure failure on either side (a framework error, a failed gateway check or a provider failure) and names them (ADR-0012). How should flakes and test timeouts affect comparisons?

## Related decisions

- [ADR-0002 — Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md)
- [ADR-0009 — Rebuild the candidate in an independent environment](0009-independent-evaluation-environment.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
