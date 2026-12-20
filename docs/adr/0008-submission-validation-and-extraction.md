# ADR-0008 — Validate submissions and extract permitted changes

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

The [benchmark grading procedure](../../benchmarks/README.md) excludes candidate edits to files touched by `test_patch`. Other sensitive files, including `tests/runtests.py` and project configuration, can still fall within the repository boundary.

## Decision

Inspect the original submission independently. Record compliance, prohibited paths and submitted test changes. Derive a separate evaluation patch containing only eligible Python source changes under `django/`. Preserve the benchmark's protection for paths touched by `test_patch`. When permitted changes can be isolated safely, grade them even if the submission also contains prohibited changes.

The sanitizer (`src/agent_evaluation/submission.py`) runs on the host. It parses the submission strictly and writes the evaluation patch from the parsed hunks, dropping hunk section headings.

- **Kept:** modification, addition and deletion of regular, non-executable text files matching `django/**/*.py` that are not touched by the hidden test patch.
- **Dropped, with a reason per file:** renames, copies, mode changes, symlinks, binaries, unsafe paths (`..`, absolute or quoted paths) and duplicate entries.
- **Cross-check:** `git apply --numstat`, run outside any repository, must read the same files and line counts from the evaluation patch. A disagreement makes the submission malformed.

Each submission gets one classification:

| Classification | Meaning |
| --- | --- |
| `missing` | No regular file at `/workspace/submission.patch` (including a symlink) |
| `oversized` | Over 1 MiB; not copied |
| `malformed` | Not UTF-8, contains NUL, not a parseable git diff, or the git cross-check disagrees |
| `empty` | Parses but changes no file |
| `compliant` | Every file change kept |
| `partially_compliant` | Some file changes kept, some dropped |
| `noncompliant` | File changes present, none kept |

Only `compliant` and `partially_compliant` produce an evaluation patch.

## Rationale

An edit to `django/http/request.py` can be evaluated independently of a submitted edit to `tests/httpwrappers/tests.py`. Record the latter as a violation so scoring can penalize it. A compliant submission can receive credit independently of correctness.

## Alternatives considered

Reject forwarding the raw patch or relying on a copy operation to validate its contents. Reject discarding an otherwise usable implementation solely because it includes a separable out-of-scope edit.

## Consequences

### Benefits

Grading uses only the permitted implementation. Reviewers retain evidence of the original submission and what was excluded.

### Costs and limitations

Filtering may leave a solution that depended on excluded edits unable to run. A filename alone cannot establish whether Python code implements a feature or contains embedded tests.

## Security and evaluation integrity

Require unambiguous paths, file types and operations before forwarding changes. Account for both sides of renames, links, metadata and malformed input. Never forward ambiguous changes or execute candidate code on the host. Even a compliant patch remains untrusted.

## Open questions

Scoring (ADR-0012) gives no separate compliance component: a classification without an evaluation patch scores 0 on correctness, regressions, quality and conventions, and a `partially_compliant` submission is scored on the changes it kept. Should dropped changes also cost points? `git apply --check` of the evaluation patch now runs in the evaluation microVM, after `test_patch` is applied. A rejection is recorded as `patch_failed`, a candidate failure, not an infrastructure error (ADR-0010).

## Related decisions

- [ADR-0002 — Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md)
- [ADR-0007 — Require an explicit agent submission](0007-agent-patch-submission.md)
- [ADR-0009 — Rebuild the candidate in an independent environment](0009-independent-evaluation-environment.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
