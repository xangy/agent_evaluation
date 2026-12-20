# ADR-0012 — Separate observations from scoring

## Status

Proposed

## Date

2026-12-18

## Context

The experiment may reward a compliant patch, penalize submitted tests and compare runtime, cost and quality. The relative value of these outcomes may change after data collection.

## Decision

Retain original observations and their provenance independently from classifications, scores and comparison reports. Associate derived results with the scoring rules used. Compare configurations on matched tasks and expose individual gains and regressions alongside aggregate results.

`grade` records observations only: the hidden-test verdict, the new code-quality and convention findings (ADR-0011), and inference usage, cost and timing on each attempt record and in `summary.json`. It applies no weights. Scores are derived by `evaluate` and name their scoring rules.

Each attempt without a usable submission also gets `notes`: why no patch was submitted, with a suggestion for the agent's setup or instructions (`src/agent_evaluation/notes.py`).
- **Agent-neutral:** fixed rules read only what every agent leaves behind: the gateway's last model calls, the agent's exit code, timeout and last output lines, and the submission status. No model summarizes the logs, and no agent's own event format is parsed.
- **One reason per attempt,** checked in this order:
  1. `submission_unusable`
  2. `agent_timed_out`
  3. `no_model_calls`
  4. `model_call_failed`, a provider failure, kept apart from the agent's own failures
  5. `reply_truncated`
  6. `empty_reply_after_tool`, with how long the tool ran
  7. `empty_reply`
  8. `agent_failed`
  9. `ended_with_message`
  10. `ended_without_submission`
- Notes carry a `rules_version` and never change the benchmark verdict. They can be recomputed from the kept files when the rules improve. `summary.json` counts them per run, so a grading report can show how often each agent ends without a submission, and why.

**Comparison against a baseline.** Runs are not scored one at a time. The user chooses a baseline run of the harness they use today (`baseline`), and `evaluate` compares a candidate run with it on the tasks both runs graded (`src/agent_evaluation/compare.py`).
- The report places observations side by side: resolved tasks (with gains and losses per task), compliance, tokens (new and cached input, output), cost, time, tool calls and the reasons attempts ended without a submission.
- It is computed with code only. The observations are shown as measured, and the weighted score below sits alongside them; it never replaces them.
- Tasks with an infrastructure failure on either side are shown but not counted. Comparison data is derived, and is rebuilt from the runs' files each time.

**Weighted score.** `evaluate` adds a score per run, from weights in `scoring.toml` (`src/agent_evaluation/scoring.py`). The report names the file and its sha256, so changing a weight needs no new runs.

| Component | Weight | Per task (0–1) |
| --- | ---: | --- |
| Functional correctness | 55% | 1 if every target test (FAIL_TO_PASS) passes: pass@1 |
| Regression prevention | 15% | Share of existing tests (PASS_TO_PASS) still passing; later also ADR-0010's phase-1 tests |
| Code quality | 10% | 1 / (1 + new findings): ruff bug and complexity rules, radon complexity, pylint duplicate code (ADR-0011) |
| Repository conventions | 10% | 1 / (1 + new findings): the repository's black, isort and flake8 at its pinned versions and configuration |
| Cost efficiency | 7% | Relative to the other run: the cheaper run scores 1, the other cheaper / its own |
| Execution efficiency | 3% | The same, for agent time |

Rules:
- **No double counting.** Target tests and existing tests are scored apart, so a regression costs only regression points.
- **Submitting is the agent's choice.** The task instructions tell the agent that its submission is scored, without describing the framework. A task without a submission scores 0 on correctness and regressions.
- **Cost and time** are compared only on tasks where both runs submitted a patch. Comparing an attempt with one that gave up would reward its cost for nothing. The framework sets no budget: agents may spend as they see fit, and spending limits belong to the provider.
- **Code quality and conventions** score 0 when the patch never reached the analysis: no submission, not graded, or it does not apply. A failed analysis is not a measured zero; the task is left out of that component for both runs, and the report names it.
- **Each component is the mean over the tasks where both runs have a value,** and a run's score is the weighted sum. A component neither run measured is shown as such, for example code quality against a baseline graded before ADR-0011. The report then states the most a run can score (80 without quality and conventions). The total is not rescaled.
- **The report ends with the score,** after the observations, because a terminal leaves the reader at the bottom. Its last line gives both totals and the number of tasks they cover, including any not counted after an infrastructure failure. The score section names any task the candidate lost, and states how many points one task's correctness is worth (55 / number of tasks), so a small sample is visible.

## Rationale

A submission can violate the instructions and still pass every required test after extraction. Both facts remain useful under different scoring policies.

## Alternatives considered

Reject storing a single weighted score or only aggregate counts. Either would force expensive reruns when weights change and could hide regressions on previously solved tasks.

## Consequences

### Benefits

Existing evidence can support revised scores and additional analyses without repeating model calls when the needed observations were captured.

### Costs and limitations

Detailed observations require more storage. Repeated scoring cannot recover missing measurements or distinguish stochastic variation without enough attempts.

## Security and evaluation integrity

Keep untrusted reports distinguishable from framework measurements. Missing evidence must remain distinguishable from a measured zero. Preserve the benchmark verdict when applying separate quality or compliance weights.

## Open questions

What weights and penalties should apply? How many attempts are needed for comparison? How should pass@k, uncertainty, costs and incomplete runs be reported?

## Related decisions

- [ADR-0006 — Observe agent execution and tool calls](0006-agent-execution-observability.md)
- [ADR-0008 — Validate submissions and extract permitted changes](0008-submission-validation-and-extraction.md)
- [ADR-0010 — Evaluate functional behavior before and after hidden tests](0010-deterministic-functional-evaluation.md)
- [ADR-0011 — Compare code quality against the base snapshot](0011-deterministic-code-quality-evaluation.md)
- [ADR-0013 — Persist evaluation evidence in SQLite](0013-evaluation-data-persistence.md)
