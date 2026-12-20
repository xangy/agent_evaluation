# ADR-0002 — Separate public and privileged benchmark artifacts

## Status

Proposed

## Date

2026-12-18

## Context

Each row in the [Django benchmark](../../benchmarks/README.md) combines a task description with the upstream solution, grading tests and expected outcomes. Copying the row into the agent workspace would reveal the answer.

## Decision

Keep the complete dataset under host control. Select the problem statement and prepare a history-free snapshot at `base_commit` for the agent. Reserve `test_patch`, `FAIL_TO_PASS` and `PASS_TO_PASS` for grading. Keep the golden `patch` separate from candidate grading. Preserve the existing dataset and its original patches.

## Rationale

An upstream change can include material outside the submission rules. Three current golden patches include `AUTHORS` acknowledgements. This does not require regenerating the benchmark or relaxing the agent's submission rule.

## Alternatives considered

Reject handing the agent a full record with instructions to ignore private fields. Reject rewriting historical PRs solely to conform to the candidate policy.

## Consequences

### Benefits

Alternative implementations can satisfy the tests without matching the golden diff. The same source record can support future benchmark validation.

### Costs and limitations

Preparing snapshots and checking task descriptions for accidental solution disclosure require work beyond reading JSONL.

## Security and evaluation integrity

Distribute explicitly selected inputs. Keep PR metadata, historical results and reference material out of the workspace. A public PR may already have appeared in model training data, so isolation cannot establish novelty.

## Open questions

How will dataset revisions and snapshot identities be verified? How should problem statements containing links to related PRs be reviewed?

## Related decisions

- [ADR-0004 — Provision the agent workspace](0004-agent-workspace-provisioning.md)
- [ADR-0007 — Require an explicit agent submission](0007-agent-patch-submission.md)
- [ADR-0010 — Evaluate functional behavior before and after hidden tests](0010-deterministic-functional-evaluation.md)
