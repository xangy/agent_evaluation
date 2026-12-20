# ADR-0004 — Provision the agent workspace

## Status

Proposed

## Date

2026-12-18, revised 2026-12-19

## Context

A realistic Django workflow needs source inspection, experiments and local tests. Workspace edits made during exploration can differ considerably from the final solution.

## Decision

Provide a writable copy of Django at `base_commit`, including existing upstream tests, alongside the problem statement and task instructions. Allow temporary tests, scripts and arbitrary workspace edits inside the guest.

Deliver the workspace by copy, never by mount:

1. Download GitHub's history-free archive of `base_commit` (`https://github.com/<repo>/archive/<sha>.tar.gz`) to the host. Record its sha256 on first download and check every later use against the record.
2. Copy the archive into the freshly created guest.
3. As the unprivileged `bench` user, unpack it into `/workspace` and create a new Git repository with one base commit, so the agent can use `git diff` without upstream history.

The agent and the development dependencies come from the execution-sandbox image (ADR-0015), not from the workspace. The task text (ADR-0007) is not written into the workspace: it reaches the agent as its prompt, on stdin or as the last argument, as the agent definition's `run.prompt` says.

## Rationale

Agents should be able to test hypotheses locally. The explicit submission determines which edits the framework considers for grading. Copying the source per task keeps one shared image per environment and agent version instead of one image per task.

## Alternatives considered

Reject mounting the framework checkout or passing a repository with Git history. A clone of `django/django` contains the later commits that hold the reference fix. Removing all upstream tests would also remove ordinary development feedback. Baking the source into a per-task image was considered: it makes each image self-describing, but costs one build and one image load per task.

## Consequences

### Benefits

Agents can run existing tests and create regression tests of their own without automatically submitting those changes. Source archives are about 11 MB each and are cached on the host.

### Costs and limitations

Each attempt spends a few seconds copying, unpacking and committing the source. The first run needs network access to GitHub. Offline development requires advance preparation of dependencies and tools. Missing dependencies can affect comparisons.

## Security and evaluation integrity

Keep hidden tests, grading labels, the golden patch, prior attempts, host credentials and framework source out of the guest. Only public dataset fields are used to prepare the workspace. A checksum mismatch stops the task instead of using an unverified archive.

## Open questions

GitHub may regenerate archives with different bytes for the same commit. Should a mismatch fall back to `git archive` from a host mirror? How will problem statements be checked for links to the solving change? Which agent-specific setup steps are required for each toolchain?

## Related decisions

- [ADR-0002 — Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md)
- [ADR-0003 — Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md)
- [ADR-0007 — Require an explicit agent submission](0007-agent-patch-submission.md)
- [ADR-0015 — Build shared execution-sandbox images](0015-execution-sandbox-images.md)
