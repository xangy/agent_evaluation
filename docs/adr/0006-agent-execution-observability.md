# ADR-0006 — Observe agent execution and tool calls

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

Two agents can produce equally correct patches while taking very different paths. Comparing skills, instructions and MCP integrations requires knowing which tools were used and what happened.

## Decision

Associate tool-call observations with each task attempt. Preserve the agent version and configuration, model details, inference usage, timing, resource consumption and errors. Retain the source and ordering of available events. Distinguish requests, execution reports and outcomes when the underlying interfaces expose them.

What is recorded per attempt so far:

- **The agent's stdout and stderr.** The host reads them as they arrive and writes them to `agent.stdout` and `agent.stderr`, up to 32 MiB each. The deadline is enforced by the orchestrator: SIGTERM, 10 more seconds of reading, then kill. So a run stopped at its deadline keeps its output. The first Claude Code run showed why this matters: its output was lost when the sandbox's own exec timeout fired.
- **The gateway's per-call records.** These are in `inference.jsonl`. Each record also says how the model's reply ended (`finish_reason`) and the types of its output items, without their content. This shows why an agent stopped, for example after an empty reply. Each record also has `cached_tokens` and `reasoning_tokens` when the provider reports them; when it does not, they are `null`, not 0. The attempt record summarizes the calls:
  - token, cost and call totals, with failed calls grouped by error message;
  - the largest context sent (`max_prompt_tokens`);
  - model time, from each call's start and end, because LiteLLM's `response_time` covers only the time to the first chunk of a streamed reply;
  - the time the agent spent outside model calls (`tool_time_s`);
  - a count of finish reasons and output item types, and how the last reply ended.
  - the names of the tools each reply called, never their arguments. Names are reduced to a safe, short identifier, and they are each agent's own, such as `exec_command` or `Bash`. `grade` prints the most common errors, so a failing model server is visible at once.

Parsing the agent's events (`run.output`) is still to come.

## Rationale

A model can request a shell command that the harness denies. A proxy record alone cannot tell us whether that command ran. Agent events and sandbox observations provide complementary evidence.

## Alternatives considered

Reject relying on the final patch or inference logs alone. Defer a common event schema until the capabilities of the selected agents have been examined.

## Consequences

### Benefits

Reviewers can investigate why a change affected tool usage, cost, speed or correctness. Source records can support later metrics.

### Costs and limitations

Agents expose different levels of detail. An incomplete trace cannot establish that a tool was never used. Long outputs also increase storage requirements.

## Security and evaluation integrity

Treat guest-reported events as untrusted. Separate them from independently measured observations. Record gaps and redactions so missing data is visible. Keep secrets out of stored traces and bound incoming data.

## Open questions

Which native events will each agent expose? How should calls, retries and results be correlated? What argument and output detail should be retained?

## Related decisions

- [ADR-0005 — Restrict network access to authorized inference](0005-restricted-network-and-inference-access.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
- [ADR-0013 — Persist evaluation evidence in SQLite](0013-evaluation-data-persistence.md)
