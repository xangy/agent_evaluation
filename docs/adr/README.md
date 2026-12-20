# Architecture decision records

This framework measures how changes to coding agents affect correctness, engineering quality, resource use and behavior on matched tasks. These records describe the proposed architecture for the initial local Django benchmark. They document design intent ahead of implementation.

## Review order

Read 0001–0013 in the order an attempt progresses, with 0015 alongside 0004. Observations are collected throughout the run. Records 0014 and 0016 apply whenever a component is selected, upgraded or reconsidered.

| ADR | Phase | Decision | Status |
| --- | --- | --- | --- |
| [0001](0001-trusted-host-orchestration.md) | Preparation | [Trusted host orchestration](0001-trusted-host-orchestration.md) | Proposed |
| [0002](0002-benchmark-artifact-separation.md) | Preparation | [Separate public and privileged benchmark artifacts](0002-benchmark-artifact-separation.md) | Proposed |
| [0003](0003-disposable-microvm-isolation.md) | Preparation | [Isolate attempts in disposable microVMs](0003-disposable-microvm-isolation.md) | Proposed |
| [0004](0004-agent-workspace-provisioning.md) | Agent execution | [Provision the agent workspace](0004-agent-workspace-provisioning.md) | Proposed |
| [0005](0005-restricted-network-and-inference-access.md) | Agent execution | [Restrict network access to authorized inference](0005-restricted-network-and-inference-access.md) | Proposed |
| [0006](0006-agent-execution-observability.md) | Agent execution | [Observe agent execution and tool calls](0006-agent-execution-observability.md) | Proposed |
| [0007](0007-agent-patch-submission.md) | Submission | [Require an explicit agent submission](0007-agent-patch-submission.md) | Proposed |
| [0008](0008-submission-validation-and-extraction.md) | Submission | [Validate submissions and extract permitted changes](0008-submission-validation-and-extraction.md) | Proposed |
| [0009](0009-independent-evaluation-environment.md) | Evaluation | [Rebuild the candidate in an independent environment](0009-independent-evaluation-environment.md) | Proposed |
| [0010](0010-deterministic-functional-evaluation.md) | Evaluation | [Evaluate functional behavior before and after hidden tests](0010-deterministic-functional-evaluation.md) | Proposed |
| [0011](0011-deterministic-code-quality-evaluation.md) | Evaluation | [Compare code quality against the base snapshot](0011-deterministic-code-quality-evaluation.md) | Proposed |
| [0012](0012-observation-and-scoring-separation.md) | Results | [Separate observations from scoring](0012-observation-and-scoring-separation.md) | Proposed |
| [0013](0013-evaluation-data-persistence.md) | Results | [Persist evaluation evidence in SQLite](0013-evaluation-data-persistence.md) | Proposed |
| [0014](0014-third-party-component-selection.md) | Cross-cutting | [Select and reassess third-party components](0014-third-party-component-selection.md) | Proposed |
| [0015](0015-execution-sandbox-images.md) | Preparation | [Build shared execution-sandbox images](0015-execution-sandbox-images.md) | Proposed |
| [0016](0016-reproducible-toolchain.md) | Cross-cutting | [Pin and record the toolchain](0016-reproducible-toolchain.md) | Proposed |

## Evaluation flow and trust boundaries

```mermaid
flowchart TD
    subgraph host["Trusted host"]
        O["Orchestrator and benchmark store"]
        D[("SQLite observations")]
        C["Scoring and comparison"]
        D --> C
    end
    subgraph agent["Disposable agent microVM"]
        A["Coding agent and working tree"]
    end
    G["Trusted inference gateway"]
    P["Assigned external model provider"]
    F["Framework submission checks and extraction"]
    subgraph grader["Independent offline evaluation microVM"]
        B["Clean base states"]
        T["Existing tests and hidden-test grading"]
        Q["Base and candidate quality checks"]
        B --> T
        B --> Q
    end
    O -->|Base snapshot and public instructions| A
    A <-->|Authorized inference only| G
    G <-->|Provider credential added outside guest| P
    A -->|Submission patch| F
    F -->|Evaluation patch| B
    O -->|Base snapshot| B
    O -->|Hidden patch and labels for grading only| T
    A -->|Agent events| O
    G -->|Inference usage| O
    F -->|Compliance observations| O
    T -->|Test evidence| O
    Q -->|Diagnostics| O
    O -->|Controlled writes| D
```

Arrows represent controlled data transfers. The host initiates artifact collection. Guests have no general access to host services or SQLite. Both guests and the gateway run as microsandbox microVMs (ADR-0003); images are built with Podman on the host (ADR-0015). The diagram leaves the physical placement of the gateway and submission processor open.

## Patch glossary

| Artifact | Origin and purpose |
| --- | --- |
| Golden patch | The upstream implementation in the dataset's `patch` field. Kept for reference and benchmark validation. Never enters a microVM; once the evaluation is complete, the host writes it as `golden.patch` next to the attempt's patches, for review. |
| Submission patch | The agent's original untrusted deliverable, retained for compliance review. Written by the agent to `/workspace/submission.patch`; stored as `var/runs/<run-id>/<instance>/submission.patch`. |
| Evaluation patch | The framework's sanitized implementation changes, still untrusted and applied only inside the grader. Stored as `evaluation.patch` next to the submission patch. |
| Hidden test patch | The dataset's `test_patch` field, introduced for the hidden grading phase only. Written as `test.patch` next to the attempt's patches after the evaluation. |

The [benchmark instructions](../../benchmarks/README.md) define the labeled grading run. The framework adds a stricter submission scope, an existing-test phase and separate code quality observations.

## Review and revision

Review one decision at a time. Check the rationale, alternatives, costs and security assumptions. Resolve objections in the proposed record, then update its status here and in the record when accepted. An open implementation question can remain if it does not change the decision.

| Status | Meaning |
| --- | --- |
| Proposed | Ready for review. |
| Accepted | Approved as an architectural decision. |
| Deprecated | No longer applicable, with no replacement. |
| Superseded | Replaced by a later decision. |

Keep existing numbers stable. Assign each new ADR the next unused number. When replacing an accepted decision, preserve its reasoning, mark it superseded and link both records to each other. Record why a decision was retired if it has no replacement.
