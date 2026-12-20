# ADR-0007 — Require an explicit agent submission

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

An agent may need to change tests while developing a solution. The experiment also needs a way to measure whether the agent follows delivery instructions.

## Decision

Before every task, instruct the agent to submit a patch containing only changes to Django Python source matching `django/**/*.py`, including files directly under `django/`. Permit temporary development files elsewhere. Preserve the original submission patch as untrusted evidence, separate from the filtered evaluation patch.

**What the agent is told.** The task text (`TASK_TEMPLATE` in `src/agent_evaluation/attempt.py`) contains:
- the problem statement;
- how to run Django's tests;
- that there is no network apart from the model API;
- that only `django/**/*.py` changes are kept;
- the exact command that writes the submission patch: `git add -A -- django && git diff --cached --no-renames <root commit> -- 'django/*.py' > /workspace/submission.patch`. With `--no-renames`, a moved file arrives as a deletion plus an addition, which are both accepted.
- to write the submission patch as soon as it has a candidate fix, rerun the command after every later change, and not end its turn before a final check. Only the agent writes the submission. The framework never makes a diff of the workspace for it, so an agent that stops before submitting has no submission. The instructions also tell the agent that its submission will be evaluated and scored, and that an attempt without one scores nothing. They don't describe the framework. The first Codex run with DeepSeek V4 Flash fixed the issue but ended its turn without submitting.

**Delivery.** The submission patch is `/workspace/submission.patch`, a git-format unified diff of at most 1 MiB. After the agent exits or its deadline passes:
1. Every process of the agent user is killed.
2. The file is checked: it must be a regular file, not a symlink.
3. It is snapshotted by root and copied to the host.

Nothing else is taken from the guest's filesystem. If the patch is missing or unusable, the attempt is recorded as such. The workspace is not searched for another answer.

## Rationale

The submission records what the agent chose to deliver. Scoring every workspace edit would penalize legitimate debugging and test writing.

## Alternatives considered

Reject deriving the normal submission from all workspace changes. Reject trusting the agent's claim that its patch complies. The framework independently checks the actual submission.

## Consequences

### Benefits

Instruction following can be measured independently of problem solving. A temporary file absent from the patch incurs no submission violation.

### Costs and limitations

An agent can leave correct work in the workspace and still submit an unusable patch. The submission is a distinct source of failure.

## Security and evaluation integrity

Use a controlled transfer of the designated artifact. The file is data and must never be executed on the host. Record whether a usable submission arrived before interpreting its contents.

## Open questions

Should the workspace diff be kept as evidence, for example for reviewing agents that fail to submit? It is not collected now.

## Related decisions

- [ADR-0004 — Provision the agent workspace](0004-agent-workspace-provisioning.md)
- [ADR-0008 — Validate submissions and extract permitted changes](0008-submission-validation-and-extraction.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
