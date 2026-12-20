# ADR-0013 — Persist evaluation evidence in SQLite

## Status

Proposed

## Date

2026-12-18

## Context

Local experiments on Apple Silicon need durable records so a reviewer can return to a task, inspect its tool calls and compare agent versions without repeating inference.

## Decision

Use SQLite as the framework's initial local results store. Let only trusted framework code access it. Associate task and dataset identity, agent and model configuration, sandbox and tool versions, attempt observations, submission evidence, test results and derived scores. Keep enough context to reconstruct which conditions produced a result.

## Rationale

Local comparisons need relationships between configurations, attempts and individual observations. SQLite allows those queries without requiring a separate database service for the framework.

## Alternatives considered

Reject retaining only terminal logs or summary exports. Defer a shared database service until concurrency or CI requirements justify one. A gateway's internal storage is a separate selection concern.

## Consequences

### Benefits

Historical attempts remain available for investigation, rescoring and per-task comparisons.

### Costs and limitations

Large artifacts and concurrent writes may require a different storage layout as runs scale. Saved traces can include sensitive repository or prompt content.

## Security and evaluation integrity

Never mount the database in a sandbox or give a gateway direct write access. Treat event content as data, use parameterized writes, bound input sizes and exclude credentials. Prevent attempts from retrieving other attempts' records.

## Open questions

Until the results store exists, `grade` writes JSONL files: `var/runs/<run-id>/run.json` describes the run, and `attempts.jsonl` holds one record per task with both patches inline. Each task also gets its own directory with `submission.patch`, `evaluation.patch`, the dataset's `golden.patch` and `test.patch` (written on the host once the evaluation is complete, for review; recorded under `references` by size and sha256), `inference.jsonl`, the agent's stdout and stderr, and the hidden tests' `tests.stdout` and `tests.stderr` (`src/agent_evaluation/records.py`). The hidden-test results are stored on the attempt record under `tests`: status, reason, `resolved`, `FAIL_TO_PASS` and `PASS_TO_PASS` counts, one result per label, and per run the settings, exit code, deadline, duration and output digests. The `inference` key summarizes the gateway's calls (ADR-0006). The `quality` key holds the code-quality and convention analysis (ADR-0011): status, tool versions and where the pins came from, the files analysed, new-finding counts per component and up to 50 new findings; `run.json` → `quality` says whether it ran. At the end of a run, `summary.json` holds one row per task and the run totals: tasks, submitted, tested, resolved, calls, tokens, cost and cost per resolved task. It is derived from `attempts.jsonl` and can be rebuilt from it. Should these files be imported into SQLite later, or kept as the store of record?

What schema and migration strategy should be used? Which large artifacts belong outside SQLite? What retention, redaction, backup and concurrent-write policies are appropriate?

## Related decisions

- [ADR-0001 — Trusted host orchestration](0001-trusted-host-orchestration.md)
- [ADR-0006 — Observe agent execution and tool calls](0006-agent-execution-observability.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
