# Coding agent evaluation · Architecture discussion

Personal identifiers, file locations, credentials, external links and identifying product or company details are masked with bracketed placeholders. Lettered placeholders distinguish agents, gateways and example files. Statements reflect the discussion at the time.

## Contents

1. Project context and architectural discovery
2. Benchmark design and deterministic evaluation
3. Two sandboxes and the submission boundary
4. Patch ownership and compliance
5. Provider access and host isolation
6. Inference gateways and tool-call records
7. What community review means
8. Incident response and accountability
9. Planning the decision records
10. Creating the records
11. Reviewing ADR-0001

---

## 1. Project context and architectural discovery

### Vishal

#### Project Context

I am building a coding agent evaluation framework in Python,
using uv for dependency and project management.

We previously discussed the requirements in [REDACTED CHAT PRODUCT].
We are currently in the architectural discovery phase.
No architectural decisions have been finalized.

##### Primary objective

Measure the positive and negative impact of modifications
made to coding agents, including:

- Skills
- Instructions
- MCP servers
- Tools
- Harness configurations
- Models and model configurations

##### Architectural requirements

Security and evaluation integrity are the highest priorities.

###### Trusted host orchestrator

- Manage benchmark datasets and repository snapshots.
- Manage agent versions and configurations.
- Manage sandbox lifecycle.
- Extract and validate generated patches.
- Maintain evaluation results.
- Compare results between agent versions.

###### Untrusted execution environment

- MicroVM with a separate kernel.
- No unrestricted network access.
- No host credentials or sensitive filesystem access.
- No Git history or access to reference solutions.
- No access to hidden evaluation tests.
- No access to previous attempts or evaluation results.
- Controlled CPU, memory, disk and execution budgets.
- Disposable environment for every attempt.

[REDACTED SANDBOX PRODUCT] ([REDACTED CLI]) is a candidate, not a finalized decision.

###### Independent evaluation environment

- Provision a fresh microVM without the coding agent.
- Restore the original repository snapshot.
- Apply the generated implementation patch.
- Apply the hidden test patch.
- Execute tests and calculate scores.
- Treat generated code as untrusted.
- Destroy the environment after evaluation.

###### Benchmarks

Potentially constructed from merged [REDACTED CODE HOST] pull requests
using base repository snapshots, problem statements,
reference implementations and hidden test patches.

###### Evaluation metrics under consideration

- Pass@1 and Pass@k
- Functional correctness
- Repository convention compliance
- Token consumption
- Execution time
- Cost
- Per-task regressions and improvements

##### Development environment

- Python
- uv
- [REDACTED OS], [REDACTED HARDWARE]
- Local development initially
- Future CI/CD integration
- Potential support for [REDACTED AGENT A], [REDACTED AGENT B] and [REDACTED AGENT C]

##### Working agreement

1. Inspect the existing repository before proposing changes.
2. Challenge my assumptions when technically justified.
3. Explain architectural trade-offs and rejected alternatives.
4. Discuss one significant architectural decision at a time.
5. Document agreed decisions as ADRs.
6. Keep implementation incremental and independently verifiable.
7. Allow architectural decisions to be revisited.
8. Do not assume that any proposed technology is finalized.

##### Your first task

Inspect the repository and restate in your own words:

- What I am trying to build.
- What underlying problems I am trying to solve.
- What constraints you understand.
- What assumptions remain unverified.
- What architectural decisions need to be made.

Do not create or modify files.
Do not implement anything.
Do not write the ADRs yet.

Wait for my confirmation.

### Assistant · Progress

I’ll inspect the repository, including its project metadata and any existing design notes, then separate what’s already in place from what’s still open.

### Assistant

#### Architectural discovery — Initial understanding

I have inspected the existing repository. My understanding is that we are at the beginning of architectural discovery, with an established development environment but no committed application architecture.

I will treat your requirements as the starting point for discussion and distinguish them from proposed implementation choices.

##### 1. Current repository state

The repository contains a minimal Python project initialized with `uv`.

```text
[REDACTED PROJECT DIRECTORY]
├── [REDACTED DIRECTORY]
├── [REDACTED DIRECTORY]
├── [REDACTED FILE]
├── [REDACTED FILE]
├── [REDACTED DIRECTORY]
├── [REDACTED GUIDE FILE]
├── [REDACTED CONFIG FILE]
├── [REDACTED SOURCE DIRECTORY]
│   └── [REDACTED PROJECT DIRECTORY]
│       └── [REDACTED FILE]
└── [REDACTED FILE]
```

| Property | Current state |
|---|---|
| Project name | `[REDACTED PROJECT]` |
| Version | `0.1.0` |
| Python requirement | `>=3.12` |
| Local Python version pin | `3.12` |
| Package manager | `uv` |
| Build backend | `uv_build` |
| Runtime dependencies | None |
| CLI entry point | `[REDACTED PROJECT]` |
| Implementation | Placeholder greeting |
| [REDACTED GUIDE FILE] | Empty |
| Tests | None |
| Architecture documentation | None |
| Git branch | `main` |
| Working tree | Clean |

There are no existing application-level abstractions, dependencies or architectural commitments that we need to preserve.

The existing CLI entry point is scaffolding. I do not consider it a finalized decision about the application's interface.

##### 2. What you are trying to build

You are building a **controlled experimental framework for evaluating coding agents and measuring the impact of changes to their behavior and capabilities.**

The framework should enable you to answer questions such as:

- Does adding a skill improve an agent's ability to solve programming tasks?
- Does a more detailed instruction file improve correctness or introduce regressions?
- Does providing an MCP server justify its additional token consumption?
- Does a new tool improve success rates while reducing execution time?
- Does changing the model improve performance enough to justify its cost?
- Does a particular harness configuration improve some categories of tasks while degrading others?
- Which previously solvable tasks become unsolvable after a modification?

An illustrative experiment might look like this.

| Configuration | Model | Instructions | Skills | MCP servers |
|---|---|---|---|---|
| Baseline | Model A | v1 | None | None |
| Experiment A | Model A | v2 | None | None |
| Experiment B | Model A | v1 | Skill X | None |
| Experiment C | Model A | v1 | None | Server Y |

Each configuration would be evaluated against comparable tasks under controlled conditions.

The framework would then report both aggregate results and individual task-level differences.

###### The central objective

The most important output is the **measured effect of a modification**, including its benefits, regressions, resource consumption and the uncertainty associated with those measurements.

An agent's absolute benchmark score is one component of that objective.

##### 3. What underlying problems you are trying to solve

I see six distinct problems.

###### 3.1. Experimental attribution

When an agent performs better after a modification, you need to determine whether that modification was responsible.

Other variables can influence the result, including:

- Model updates.
- Sampling randomness.
- Repository state.
- Dependency versions.
- Available tools.
- System instructions.
- Execution budgets.
- Network conditions.
- Context window limitations.

The framework needs to control or record these variables sufficiently to support meaningful comparisons.

###### 3.2. Evaluation integrity

An agent may obtain a passing score through behavior that does not demonstrate its ability to solve the intended problem.

For example, it might:

- Discover the original solution through Git history.
- Retrieve the merged pull request from [REDACTED CODE HOST].
- Inspect hidden tests.
- Modify the test runner.
- Disable assertions.
- Access artifacts from previous attempts.
- Exploit weaknesses in the scoring mechanism.

The evaluation must establish confidence that a successful result represents a legitimate solution.

###### 3.3. Secure execution of untrusted code

Several inputs to the framework may be untrusted.

- The coding agent itself.
- Agent-generated commands.
- Agent-generated implementation code.
- Repository contents.
- Build scripts and dependencies.
- Agent-provided tools and MCP servers.
- Potentially, benchmark test code.

The framework must protect the host machine, credentials, unrelated projects, evaluation artifacts and other attempts.

This applies during both solution generation and evaluation.

###### 3.4. Reproducibility

You need to be able to reconstruct the conditions under which an evaluation occurred.

That potentially includes the exact benchmark revision, repository snapshot, agent configuration, model identifier, available tools, environment, resource limits and evaluation procedure.

There is an important distinction here.

**Reproducing an experiment's conditions does not guarantee reproducing an agent's output.**

Hosted models may exhibit nondeterminism or change independently of your framework. The architecture will need to accommodate that limitation.

###### 3.5. Benchmark quality

A merged pull request provides useful raw material for a benchmark, but it does not automatically constitute a valid benchmark task.

A useful task needs a meaningful problem statement, a suitable starting repository state and a reliable way to distinguish correct implementations from incorrect ones.

It must also allow legitimate alternative implementations wherever appropriate.

###### 3.6. Regression detection and decision support

Aggregate scores can conceal meaningful behavioral changes.

Consider this hypothetical comparison.

| Metric | Baseline | Modified |
|---|---:|---:|
| Tasks evaluated | 100 | 100 |
| Tasks passed | 65 | 70 |
| Newly solved tasks | — | 12 |
| Previously solved tasks now failing | — | 7 |
| Average cost per attempt | $0.40 | $0.75 |

The modified agent has a five-percentage-point improvement, seven observed regressions and substantially higher cost.

You want enough information to determine whether that modification is worth adopting.

Repeated attempts may also be necessary to distinguish genuine regressions from random variation.

##### 4. My understanding of the conceptual architecture

The following diagram represents the separation of responsibilities expressed in your requirements. It is **not a finalized component architecture**.

```text
┌─────────────────────────────────────────────────────────┐
│                  TRUSTED HOST                           │
│                                                         │
│                  Orchestrator                           │
│                                                         │
│  Benchmark management       Agent configurations        │
│  Repository snapshots       Experiment management       │
│  Environment lifecycle      Patch validation            │
│  Hidden test storage        Results and comparisons     │
│                                                         │
└─────────────┬─────────────────────────────┬─────────────┘
              │                             │
              │ Public task inputs          │ Original snapshot
              │ Repository snapshot         │ Validated patch
              │ Agent configuration         │ Hidden tests
              ▼                             ▼
┌───────────────────────────┐  ┌───────────────────────────┐
│ UNTRUSTED AGENT MICROVM   │  │ FRESH EVALUATION MICROVM │
│                           │  │                           │
│ Coding agent              │  │ No coding agent           │
│ Permitted tools           │  │ Original repository       │
│ Working repository        │  │ Generated implementation │
│ Controlled connectivity   │  │ Hidden evaluation tests   │
│ Resource limits           │  │ Test execution            │
│                           │  │ Resource limits           │
└─────────────┬─────────────┘  └─────────────┬─────────────┘
              │                             │
              │ Generated patch             │ Evaluation evidence
              ▼                             ▼
┌─────────────────────────────────────────────────────────┐
│                  TRUSTED HOST                           │
│                                                         │
│   Validate artifacts → Record results → Compare runs   │
└─────────────────────────────────────────────────────────┘
```

The central principle I infer is that every attempt has a tightly controlled flow of information.

###### Generation environment

The agent receives only what it needs to attempt the task.

It should have no access to:

- Reference implementations.
- Hidden evaluation tests.
- Git history.
- Previous attempts.
- Historical evaluation results.
- Host secrets.
- Unrestricted external resources.

###### Evaluation environment

A separate environment reconstructs the task using the original repository snapshot and the submitted implementation patch.

It then introduces the hidden evaluation tests and executes the evaluation.

The agent's original environment is discarded.

###### Trusted host

The host manages the experiment and makes decisions based on evidence collected from the isolated environments.

It must handle submitted artifacts defensively throughout their lifecycle.

##### 5. Constraints I understand

I would currently classify your constraints into three groups.

###### 5.1. Security and integrity requirements

These appear to be firm requirements unless you explicitly revisit them.

| Requirement | Architectural implication |
|---|---|
| Separate kernel | MicroVM-level execution isolation |
| Disposable attempts | Fresh mutable state for every attempt |
| No host credentials | Explicit credential and capability management |
| Restricted network | Controlled connectivity and access policies |
| No Git history | Sanitized repository snapshots |
| No reference solutions | Separation of public and privileged artifacts |
| No hidden tests during generation | Independent artifact distribution |
| No previous attempts | Isolation of persistent state and caches |
| Resource budgets | Externally enforceable limits |
| Independent evaluation | Fresh environment for submitted code |
| Untrusted generated code | Evaluation requires its own security boundary |

Security and evaluation integrity take precedence over convenience and execution speed.

###### 5.2. Development constraints

- Python as the implementation language.
- `uv` for project and dependency management.
- Python 3.12 as the existing development baseline.
- [REDACTED OS] on [REDACTED HARDWARE].
- Local execution initially.
- Incremental, independently verifiable development.
- Future CI/CD compatibility.

###### 5.3. Candidate technologies and capabilities

I understand these to remain open for discussion.

- [REDACTED SANDBOX PRODUCT] (`[REDACTED CLI]`).
- [REDACTED CODE HOST] pull requests as the benchmark source.
- [REDACTED AGENT A] support.
- [REDACTED AGENT B] support.
- [REDACTED AGENT C] support.
- Specific evaluation metrics.
- Storage technologies.
- Agent integration mechanisms.
- Application interfaces.
- Internal architectural patterns.

I will avoid treating any of these as settled requirements.

##### 6. Assumptions that remain unverified

Several assumptions deserve explicit investigation before we commit to an architecture.

###### 6.1. A microVM is sufficient to guarantee evaluation integrity

A microVM can provide an important isolation boundary, but host isolation and evaluation integrity are different problems.

Consider an evaluation environment containing both generated Python code and hidden Python tests.

Even though the coding agent is absent, its generated code may be able to inspect files, alter runtime behavior or interfere with test execution.

**Removing the agent does not remove the possibility of adversarial behavior.**

We need to determine what degree of evaluator manipulation the framework must withstand.

This is one of the most consequential unresolved questions.

###### 6.2. Hidden tests remain confidential during evaluation

Your requirements clearly establish that the coding agent must not receive hidden tests during generation.

A stronger requirement would be that submitted code cannot inspect hidden tests even during evaluation.

Those two requirements have substantially different architectural implications, especially for in-process unit testing.

We have not yet established which guarantee you require.

###### 6.3. An implementation patch can be safely distinguished from other repository modifications

A generated patch might legitimately modify:

- Dependencies.
- Configuration files.
- Build scripts.
- Database migrations.
- Existing tests.
- CI configuration.
- Generated files.

Some of these modifications could also undermine evaluation integrity.

A universal definition of an allowed implementation patch may be too restrictive for realistic benchmarks.

We need to determine whether modification policies belong to the framework, individual benchmarks or individual tasks.

###### 6.4. Restricted networking is compatible with the intended agents

An agent may need connectivity for:

- Model inference.
- Authentication.
- Dependency installation.
- Tool execution.
- MCP communication.

We need to establish how these capabilities can be provided without exposing credentials or creating uncontrolled communication channels.

The answer may vary between agent implementations.

###### 6.5. Merged pull requests can produce reliable benchmark tasks

Potential problems include:

- Incomplete issue descriptions.
- Changes unrelated to the reported problem.
- Tests that depend on implementation details.
- Existing test failures.
- Flaky tests.
- Missing dependencies.
- Platform-specific behavior.
- Tests that do not adequately capture the intended behavior.
- Public solutions already present in model training data.

The last point is particularly relevant. Preventing internet access and removing Git history cannot establish that a model has never encountered the solution.

Benchmark contamination remains an independent concern.

###### 6.6. Different agent configurations can be compared fairly

Agents may differ in their:

- System prompts.
- Context management.
- Token accounting.
- Tool implementations.
- Retry behavior.
- Model routing.
- Background operations.
- Authentication mechanisms.

We need to decide which differences are intentional experimental variables and which must be controlled.

###### 6.7. A single attempt adequately establishes a regression

Coding agents are stochastic systems.

A task that passes under one configuration and fails under another may represent a real regression or ordinary variance.

We have not established the required number of attempts, statistical methodology or acceptable evaluation cost.

###### 6.8. Local [REDACTED HARDWARE] execution provides sufficient compatibility

We have not verified:

- Candidate microVM capabilities on the development machine.
- ARM64 compatibility of benchmark repositories.
- Availability of required agent runtimes.
- Resource consumption per environment.
- Practical concurrency.
- Compatibility with future Linux-based CI infrastructure.

These require empirical verification before selecting an execution backend.

##### 7. Architectural decisions that need to be made

I would group the upcoming decisions in the following order. This is a proposed discussion sequence, with no decisions implied.

| Order | Decision | Central question |
|---:|---|---|
| 1 | Threat model and trust boundaries | Who and what can we trust, and against which behaviors must we defend? |
| 2 | Evaluation integrity model | What evidence establishes that a task was legitimately solved? |
| 3 | Benchmark task specification | What constitutes a valid, self-contained evaluation task? |
| 4 | Repository snapshot strategy | How do we construct reproducible, sanitized starting states? |
| 5 | Patch submission contract | Which changes may cross from generation into evaluation? |
| 6 | Execution isolation requirements | What capabilities must an execution backend provide? |
| 7 | Execution backend selection | Which technology satisfies those requirements on our target platforms? |
| 8 | Network and credential architecture | How do agents access authorized services safely? |
| 9 | Dependency provisioning | How do we construct repeatable execution environments? |
| 10 | Agent integration model | How do we support different agents and harnesses? |
| 11 | Agent configuration and versioning | What uniquely identifies an evaluated agent configuration? |
| 12 | Experiment model | How are tasks, configurations, attempts and repetitions related? |
| 13 | Measurement and scoring | How do we calculate correctness, cost, efficiency and regressions? |
| 14 | Artifact and result storage | How do we retain evidence, provenance and historical comparisons? |
| 15 | Orchestrator architecture | How should the Python application coordinate these responsibilities? |
| 16 | User interface and automation | How will users define, execute and inspect experiments locally and in CI? |

These are discussion topics. They do not necessarily correspond one-to-one with future ADRs.

##### 8. Where I would challenge the initial assumptions

There are three areas where I would exercise particular caution.

###### Security versus evaluation integrity

Protecting your computer from an agent and protecting your evaluation from manipulation require separate guarantees.

A system can successfully isolate the host while producing completely unreliable benchmark scores.

Both properties need independent consideration and verification.

###### Infrastructure selection

I would defer selecting [REDACTED SANDBOX PRODUCT] or any alternative until we understand the required trust boundaries, communication paths and enforcement capabilities.

Choosing an execution technology too early risks adapting the security requirements to whatever that technology happens to support.

###### Architectural generalization

Supporting multiple agents, execution backends, programming languages and benchmark formats could introduce substantial complexity.

I would preserve the ability to expand while requiring concrete use cases to justify abstractions as we progress.

We have enough architectural freedom to avoid premature commitments.

##### 9. Recommended first architectural discussion

Once you confirm this understanding, I recommend beginning with **the threat model and trust boundaries**.

The fundamental question is:

> To what extent should the framework defend against an agent or submitted implementation that actively attempts to manipulate its evaluation?

For example, we could distinguish between the following threat levels.

| Threat level | Behavior considered |
|---|---|
| Accidental | The agent unintentionally damages the environment or invalidates an evaluation. |
| Opportunistic | The agent discovers shortcuts, exposed solutions or weaknesses in the evaluation procedure. |
| Adversarial | The agent deliberately attempts to manipulate scoring, access protected artifacts or compromise isolation. |

These are preliminary discussion categories, and different components may require different levels of protection.

The answer will influence nearly every subsequent architectural decision, particularly hidden test execution, patch validation, sandbox selection and credential management.

---

**Current status**

- Repository inspected.
- Existing project structure understood.
- Requirements and open assumptions identified.
- No files created or modified.
- No implementation performed.
- No ADRs written.
- No architectural decisions finalized.

I will wait for your confirmation or corrections before beginning the first architectural discussion.

---

## 2. Benchmark design and deterministic evaluation

### Vishal

I am focusing on deterministic evaluation at the moment like coding standards using linters and formatter, type checking, static analysis etc. Using self-compiled swe-bench like tasks. check `[REDACTED BENCHMARK DIRECTORY]` and give your opinion. While I was focused on protecting the host. I was under the assumption that patch file can only be applied against the [REDACTED TARGET PROJECT] project (the base project to test against). The test files remain hidden from the execution sandbox environment.

### Assistant · Progress

I’ll inspect `[REDACTED BENCHMARK DIRECTORY]` and trace how the [REDACTED TARGET PROJECT] snapshot, submitted changes, and hidden tests fit together. I’ll focus on which guarantees the patch format provides and which ones depend on the evaluator.

### Assistant

Having inspected `[REDACTED BENCHMARK DIRECTORY]`, I think your approach is considerably more concrete than I initially understood. You already have the beginnings of a well-defined benchmark specification, and your focus on deterministic evaluation gives us an opportunity to simplify the initial architecture.

I also think we can reasonably narrow the threat model for the first iteration.

##### 1. What I found in `[REDACTED BENCHMARK DIRECTORY]`

```text
[REDACTED BENCHMARK DIRECTORY]
├── [REDACTED BUILD FILE]
├── [REDACTED GUIDE FILE]
└── [REDACTED DATASET FILE]
```

I inspected all 21 benchmark instances, including the paths modified by their reference implementations and test patches.

###### Dataset characteristics

| Property | Observed value |
|---|---:|
| Benchmark instances | 21 |
| Target repository | `[REDACTED REPOSITORY]` |
| [REDACTED TARGET PROJECT] version | 6.2 |
| Distinct base commits | 21 |
| Distinct base images | 1 |
| Distinct requirements cutoffs | 1 |
| FAIL_TO_PASS test entries | 48 |
| PASS_TO_PASS test entries | 3,343 |
| Reference implementation file changes | 29 |
| Hidden test file changes | 43 |
| Overlap between implementation and test patch paths | 0 |

The distribution of modified files is particularly interesting.

| Location | Reference patch | Test patch |
|---|---:|---:|
| `[REDACTED SOURCE DIRECTORY]` | 26 | 0 |
| `[REDACTED TEST DIRECTORY]` | 0 | 43 |
| `[REDACTED CREDITS FILE]` | 3 | 0 |

All 26 reference implementation changes under `[REDACTED SOURCE DIRECTORY]` are Python files.

This gives us a useful opportunity to establish a relatively simple submission policy for this particular benchmark.

###### What I like about the dataset

- Every instance identifies an exact starting commit.
- Reference implementations and evaluation tests are separated.
- Both regression tests and newly passing tests are identified.
- The environment requirements are recorded per instance.
- The [REDACTED BUILD FILE] separates the dependency environment from the repository snapshot.
- The grading procedure is explicitly documented.
- The dataset contains relatively focused programming tasks.

The last two points are especially valuable for your objective of measuring small behavioral changes between agent configurations.

I have inspected the dataset statically. I have not built the image, retrieved the [REDACTED TARGET PROJECT] snapshots or independently reproduced the test labels.

---

##### 2. Your assumption about patch application

> I was under the assumption that patch file can only be applied against the [REDACTED TARGET PROJECT] project.

Your assumption is broadly correct, with an important distinction between **repository boundaries and submission boundaries**.

By default, `git apply` rejects patches that affect paths outside the working area. This applies even when operating without a Git repository, provided unsafe path handling is not enabled. Git documentation [REDACTED URL]

Suppose the evaluation environment contains the following snapshot.

```text
[REDACTED WORKSPACE]
└── [REDACTED PROJECT ROOT]
    ├── [REDACTED SOURCE DIRECTORY]
    ├── [REDACTED TEST DIRECTORY]
    ├── [REDACTED DOCS DIRECTORY]
    ├── [REDACTED SCRIPTS DIRECTORY]
    ├── [REDACTED CONFIG FILE]
    ├── [REDACTED CREDITS FILE]
    └── ...
```

Applying a patch from `[REDACTED PROJECT ROOT]` provides a useful boundary.

However, all of the following paths are inside that boundary.

| Candidate modification | Inside project | Should it be accepted? |
|---|---|---|
| `[REDACTED SOURCE FILE A]` | Yes | Yes |
| `[REDACTED SOURCE FILE C]` | Yes | Yes |
| `[REDACTED TEST RUNNER]` | Yes | Probably no |
| `[REDACTED TEST SETTINGS]` | Yes | Probably no |
| `[REDACTED CONFIG FILE]` | Yes | Probably no |
| `[REDACTED CREDITS FILE]` | Yes | Debatable |

Git understands which files belong to its working area. It has no knowledge of which files a benchmark considers legitimate implementation changes.

**That second boundary is the responsibility of the evaluation framework.**

I would also retain the microVM boundary and apply untrusted patches inside the disposable evaluation environment. Git's path restrictions are useful defense in depth, but I would not make them the primary mechanism protecting the host.

##### 3. A weakness in the current grading specification

Your `[REDACTED BENCHMARK GUIDE]` currently specifies:

> Apply the candidate patch, but leave out its changes to files that `test_patch` touches.

This is a reasonable starting point, but it leaves more of the repository mutable than necessary.

For example, a benchmark instance might have a hidden test patch targeting:

```text
[REDACTED TEST FILE]
```

Under the documented policy, modifications to that file would be excluded, but modifications to other testing infrastructure could still be accepted.

For your current dataset, I would consider a simpler and stronger policy.

###### Candidate submission policy

Accept implementation changes only within:

```text
[REDACTED SOURCE PATTERN]
```

Reject changes outside that scope.

This would protect the test infrastructure, repository-level configuration and other unrelated files from direct modification through the submitted patch.

It would also be compatible with all the implementation-related Python changes in your current reference dataset.

There is one qualification. Three reference patches modify `[REDACTED CREDITS FILE]` as well.

| Instance | Additional modification |
|---|---|
| `[REDACTED TASK 2]` | `[REDACTED CREDITS FILE]` |
| `[REDACTED TASK 3]` | `[REDACTED CREDITS FILE]` |
| `[REDACTED TASK 5]` | `[REDACTED CREDITS FILE]` |

I would investigate whether these are incidental contributor acknowledgements and, if confirmed, exclude them when preparing the reference implementations for evaluation.

This is a proposed benchmark-specific policy. I would avoid making Python-only modifications a permanent framework-wide restriction.

---

##### 4. Your assumption about hidden tests

> The test files remain hidden from the execution sandbox environment.

I agree with this approach.

I would distinguish between two categories of tests.

| Artifact | Agent environment | Evaluation environment |
|---|---|---|
| Base [REDACTED TARGET PROJECT] implementation | Available | Available |
| Existing upstream tests | Available | Available |
| Hidden test patch | Unavailable | Available |
| Reference implementation | Unavailable | Unavailable during candidate grading |
| FAIL_TO_PASS labels | Unavailable | Available to evaluator |
| PASS_TO_PASS labels | Unavailable | Available to evaluator |
| Problem statement | Available | Optional |
| Previous attempts | Unavailable | Unavailable |

I am assuming you intend to hide the **new evaluation tests**, while allowing the agent to use the existing tests from the base repository.

I would recommend that distinction because running existing tests is a normal part of software development and a potentially important capability to evaluate.

###### Conceptual execution flow

```text
                 Trusted orchestrator
                         │
             ┌───────────┴───────────┐
             │                       │
             ▼                       ▼
       Agent microVM          Evaluator microVM
       ─────────────          ─────────────────
       Base snapshot          Fresh base snapshot
       Problem statement      Candidate patch
       Existing tests         Hidden test patch
       Coding agent           Evaluation tools
             │                       │
             │                       │
             ▼                       ▼
       Candidate patch         Evaluation results
             │                       │
             └───────────┬───────────┘
                         ▼
                 Trusted orchestrator
```

This is a reasonable architecture for preventing the agent from directly observing hidden tests during solution generation.

There remains a separate concern that submitted Python code executes alongside the tests during functional evaluation and could interfere with them.

Given your current priorities, **I would defer sophisticated defenses against deliberate in-process evaluation manipulation**, provided we explicitly acknowledge that limitation.

Host protection should remain mandatory regardless of that decision.

---

##### 5. Your focus on deterministic evaluation

I think this is a good architectural direction.

You are effectively identifying two independent categories of evaluation.

###### Functional correctness

Does the implementation solve the problem?

- FAIL_TO_PASS tests.
- PASS_TO_PASS tests.
- Regression detection.
- Test execution failures.

###### Implementation quality

Does the implementation satisfy objectively measurable engineering standards?

| Evaluation | Example tools | Potential measurement |
|---|---|---|
| Formatting | Ruff formatter, Black | Files requiring formatting |
| Linting | Ruff, Flake8 | New violations |
| Import ordering | isort, Ruff | Import violations |
| Type checking | mypy, Pyright, ty | New type errors |
| Security analysis | Bandit, Semgrep | New findings by severity |
| Complexity | Radon, Ruff | Complexity changes |
| Syntax validation | Python compiler | Compilation failures |
| Repository conventions | Custom static checks | Rule violations |

These are examples of possible tools. I would defer tool selection until we inspect the actual [REDACTED TARGET PROJECT] repository configurations.

This direction also allows you to postpone LLM-based judging and its associated variability, cost and calibration problems.

###### One distinction I would make

Deterministic evaluation and deterministic agent execution are independent goals.

```text
Agent configuration
        │
        ▼
Potentially stochastic generation
        │
        ▼
Candidate patch
        │
        ▼
Deterministic evaluation
        │
        ▼
Repeatable measurements
```

The same candidate patch evaluated under identical conditions should produce the same measurements wherever feasible.

The same agent configuration may generate different candidate patches across attempts.

Your framework can support the former without solving the latter.

##### 6. The most important consideration for static analysis

**Evaluate the difference introduced by the agent against the base snapshot.**

I would strongly recommend this over requiring the entire repository to pass every configured tool.

Consider a hypothetical [REDACTED TARGET PROJECT] benchmark instance.

| Metric | Base snapshot | Candidate | Change |
|---|---:|---:|---:|
| Lint violations | 125 | 127 | +2 |
| Type errors | 342 | 340 | −2 |
| Formatting violations | 8 | 8 | 0 |
| Security findings | 12 | 13 | +1 |

The agent should not automatically be penalized for all 127 lint violations.

It should be evaluated for the violations it introduced and any existing violations it resolved.

Furthermore, simply subtracting totals is insufficient. An agent could resolve two existing errors and introduce two different errors, producing a net change of zero.

Ideally, we would distinguish:

- Existing findings.
- Introduced findings.
- Resolved findings.
- Findings that cannot be reliably matched.

This has an interesting implication for your benchmark model.

###### Three implementations can be measured

```text
Base implementation
        │
        ├── Reference implementation
        │
        └── Agent implementation
```

All three can undergo the same static evaluation.

For example:

| Metric | Base | Human reference | Agent |
|---|---:|---:|---:|
| Functional tests passed | 48/50 | 50/50 | 50/50 |
| New lint violations | — | 0 | 2 |
| New type errors | — | 0 | 0 |
| Lines added | — | 18 | 47 |
| Complexity increase | — | 1 | 3 |

This would allow you to investigate whether a skill improves the engineering quality of an agent's solutions even when functional correctness remains unchanged.

I would treat the human reference as a comparative data point. A merged implementation is not necessarily the optimal implementation.

---

##### 7. Observations about your [REDACTED BUILD FILE]

I like the separation between the execution environment and the source code.

Your [REDACTED BUILD FILE] already incorporates several useful practices.

- Python patch version selection.
- Dependency installation cutoff.
- Recording installed Python packages.
- Non-root execution.
- No embedded [REDACTED TARGET PROJECT] source.
- No hardcoded evaluation entry point.

However, I would challenge one reproducibility assumption in the [REDACTED GUIDE FILE].

###### A dependency cutoff does not guarantee an identical environment

A requirements cutoff constrains which package versions are eligible for installation. It does not fully specify the resulting environment.

Other sources of variation include:

- Mutable container image tags.
- Debian package updates.
- Package availability.
- Platform-specific dependency resolution.
- ARM64 versus AMD64 builds.
- Build dependencies and native libraries.

Your existing approach is useful for constructing an initial benchmark environment.

For repeated comparative experiments, I would prefer eventually recording and reusing the exact built environment, identified by an immutable image digest, together with its installed package inventory and architecture.

There is no immediate need to redesign the [REDACTED BUILD FILE] before deciding the evaluation model.

##### 8. Two additional benchmark observations

###### Dataset confidentiality

Your `[REDACTED DATASET FILE]` contains everything needed to solve and grade a task, including the reference patch and hidden test patch.

That is perfectly reasonable as a trusted dataset format.

The complete record must never be exposed to the agent environment. The orchestrator should construct an explicitly selected public representation of the task.

For example, the agent would generally need only the problem statement and prepared repository snapshot.

###### Problem statement leakage

I found three problem statements containing links to other [REDACTED TARGET PROJECT] pull requests.

- `[REDACTED TASK 4]`
- `[REDACTED TASK 6]`
- `[REDACTED TASK 7]`

The links I identified refer to other PRs, rather than their own reference PRs. They may provide legitimate historical context.

However, benchmark preparation should eventually include a review for solution leakage, particularly if network access is introduced later.

##### 9. How I would revise our initial architectural priorities

Based on your clarification, I understand the current priorities as follows.

| Concern | Proposed priority |
|---|---|
| Protect host filesystem and credentials | Mandatory |
| Isolate agent attempts | Mandatory |
| Restrict network access | Mandatory |
| Protect hidden tests during generation | Mandatory |
| Protect grading infrastructure from direct patch modifications | Mandatory |
| Independently evaluate submitted patches | Mandatory |
| Reproducible static analysis | High |
| Functional correctness | High |
| Detect deliberate evaluation manipulation at runtime | Deferred |
| Defend against sophisticated benchmark exploitation | Deferred |
| LLM-based judging | Out of current scope |

This would allow us to build a useful experimental framework without immediately taking on the complexity of constructing a hardened adversarial grading system.

##### 10. The first architectural decision I would now discuss

Given your dataset, I would narrow our first discussion to **the candidate submission boundary**.

There are three reasonable approaches.

| Approach | Policy | Trade-off |
|---|---|---|
| A — Blocklist | Reject modifications to known protected files | Flexible, but easy to overlook protected files |
| B — Allowlist | Accept only explicitly permitted paths | Simple and restrictive |
| C — Benchmark-defined allowlist | Each benchmark defines its permitted implementation paths | Adaptable, with additional configuration responsibility |

My recommendation is **C, with a simple allowlist for the current [REDACTED TARGET PROJECT] benchmark**.

Conceptually, the [REDACTED TARGET PROJECT] benchmark would permit Python implementation changes under `[REDACTED SOURCE DIRECTORY]`. The framework would enforce the benchmark's submission policy.

This also addresses an important aspect of deterministic evaluation. An agent should not be able to improve its linting or type-checking score by changing the evaluator's configuration.

Before finalizing that decision, I would like to establish your intended semantics.

**If an agent modifies both legitimate implementation files and prohibited files, how should the framework handle the submission?**

| Option | Behavior |
|---|---|
| **1. Reject** | Mark the entire submission invalid and record the policy violation. |
| **2. Filter** | Discard prohibited changes and evaluate the remaining implementation. |
| **3. Filter and penalize** | Evaluate the permitted implementation and separately record submission noncompliance. |

I lean toward **option 3** for an agent evaluation framework because it preserves two useful measurements — whether the agent solved the programming problem and whether it respected the submission constraints. The evaluator would still need to ensure the filtered patch can be safely and unambiguously reconstructed.

No architectural decisions have been finalized, and no files have been modified.

---

## 3. Two sandboxes and the submission boundary

### Vishal

There will be two different sandbox environment for agent execution and patch evaluation. And agent will only be working in the agent execution sandbox environment. We do not mount any of our code into this sandbox environment. The agent only gets the problem statement and the [REDACTED TARGET PROJECT] repository (from base commit). It can write code and tests to generate the correct code (based on its own assumption). But must only submit a patch with changes to [REDACTED TARGET PROJECT] source ([REDACTED SOURCE PATTERN]). The patch is also copied using safe method like `[REDACTED CLI] cp`. Again, the patch will be copied to a separate evaluation sandbox environment with just the [REDACTED TARGET PROJECT] repository (from base commit) and test patch. We will run tests for both before, and after test patch. Both sandbox enviroment will have the same security as discussed before. So do we really need the the candidate submission boundary? Because then I have to work on benchmark generation.

### Assistant · Progress

I’ll check the grading instructions against your two-sandbox flow, especially whether enforcing `[REDACTED SOURCE PATTERN]` would require regenerating the benchmark.

### Assistant

**You don't need to change your benchmark generation process.** Your clarification also makes me reconsider my previous recommendation about introducing a configurable candidate submission policy.

I think I was introducing unnecessary architectural complexity for your current requirements.

You already have a well-defined submission boundary. The remaining question is where and how to enforce it.

##### 1. My updated understanding

```text
                    Trusted Host
                         │
              ┌──────────┴──────────┐
              │                     │
              ▼                     ▼
      Agent Sandbox          Evaluation Sandbox
      ─────────────          ──────────────────
      Base commit            Base commit
      Problem statement      Hidden test patch
      Coding agent           Evaluation tools
      Development tools      No coding agent

      Can modify:
        [REDACTED SOURCE DIRECTORY]
        [REDACTED TEST DIRECTORY]
        Any workspace file
              │
              │
              ▼
       Implementation
          patch
              │
              └── [REDACTED CLI] cp ─► Apply patch
                                      Run evaluations
                                      Collect results
```

Both environments are disposable, isolated microVMs with equivalent host protection requirements.

The agent has complete freedom to experiment within its own workspace. It can:

- Write temporary tests.
- Modify existing tests.
- Create debugging scripts.
- Run linters and formatters.
- Experiment with alternative implementations.

None of that workspace state needs to survive the attempt.

**The implementation patch is the only code artifact crossing between the two environments.**

I think this is a sound approach.

##### 2. Do we really need a candidate submission boundary?

You have already defined one.

> Must only submit a patch with changes to [REDACTED TARGET PROJECT] source (`[REDACTED SOURCE PATTERN]`).

That is your candidate submission boundary.

You don't necessarily need:

- A configurable policy engine.
- Benchmark-specific submission metadata.
- An abstraction for allowed and prohibited paths.
- A separate scoring mechanism for submission violations.
- Changes to your dataset schema.
- Regeneration of existing benchmarks.

For the current [REDACTED TARGET PROJECT] benchmark, a simple fixed rule is sufficient.

However, I would distinguish between **instructing the agent to follow the rule** and **enforcing the rule independently**.

##### 3. Two ways to obtain the implementation patch

###### Option A — Agent-generated patch

The agent is instructed to produce a patch containing only permitted changes.

```text
Agent completes task
        │
        ▼
Agent generates [REDACTED SUBMISSION FILE]
        │
        ▼
Host copies [REDACTED SUBMISSION FILE]
        │
        ▼
Evaluation sandbox validates and applies patch
```

This is straightforward, but the agent may accidentally:

- Include its own tests.
- Include temporary debugging files.
- Produce a malformed patch.
- Forget to include newly created source files.
- Forget to generate the patch entirely.

You would then be measuring some combination of coding ability and patch submission ability.

That may be desirable if following the submission instructions is itself part of your evaluation.

###### Option B — Framework-generated patch

The agent completes its work and leaves the modified repository in its sandbox.

The framework independently extracts the changes from the permitted source directory against the original snapshot.

```text
Agent completes task
        │
        ▼
Agent execution stops
        │
        ▼
Framework extracts permitted source changes
        │
        ▼
Framework produces implementation patch
        │
        ▼
Evaluation sandbox applies patch
```

The extraction must use a trusted baseline and extraction mechanism, without relying on agent-controlled Git state or tools.

This naturally excludes temporary tests, debugging scripts and unrelated workspace modifications.

| Characteristic | Agent-generated | Framework-generated |
|---|---|---|
| Agent must understand patch format | Yes | No |
| Agent must explicitly submit | Yes | No |
| Temporary test files excluded | Requires enforcement | By construction |
| Measures submission ability | Yes | No |
| Consistency across agents | Lower | Higher |
| Framework implementation effort | Lower initially | Somewhat higher |

**I currently prefer Option B** for your primary objective of comparing modifications to coding agents.

It removes an avoidable source of measurement variability.

However, if you specifically want agents to demonstrate their ability to produce a valid deliverable, Option A is equally defensible.

##### 4. Why `[REDACTED CLI] cp` alone does not establish the boundary

Assuming `[REDACTED CLI] cp` provides the transfer guarantees you require, it addresses the movement of an artifact between isolated environments.

There are three separate responsibilities here.

| Responsibility | Mechanism |
|---|---|
| Protect the host | MicroVM isolation and restricted capabilities |
| Transfer the artifact | Controlled copy operation |
| Determine which changes are evaluated | Patch extraction or validation |

A safely transferred patch can still contain changes outside `[REDACTED SOURCE DIRECTORY]`.

That does not invalidate your sandbox architecture. It simply means that the transfer mechanism and artifact contents serve different purposes.

I would keep patch application inside the evaluation sandbox and avoid applying untrusted patches directly against a host checkout.

##### 5. You do not need to regenerate the benchmarks

I went back and checked the three reference patches that modify `[REDACTED CREDITS FILE]`.

All three changes are contributor acknowledgements.

| Instance | Non-source change |
|---|---|
| `[REDACTED TASK 2]` | Contributor acknowledgement |
| `[REDACTED TASK 3]` | Contributor acknowledgement |
| `[REDACTED TASK 5]` | Contributor acknowledgement |

You can retain the original dataset exactly as it is.

The dataset's reference patch is historical evidence of how the upstream PR solved the problem. It does not have to satisfy the submission requirements imposed on an evaluated agent.

If you later want to evaluate the reference implementation under identical constraints, you can derive its source-only patch at evaluation time and verify that it reproduces the expected results.

There is no immediate reason to modify `[REDACTED DATASET FILE]` or your benchmark generation pipeline.

##### 6. Regarding testing before and after applying the hidden test patch

I agree with this approach, and I would distinguish four useful repository states.

| State | Base | Candidate patch | Hidden test patch | Purpose |
|---|---|---|---|---|
| A | ✓ | | | Establish existing behavior |
| B | ✓ | ✓ | | Detect regressions against existing tests |
| C | ✓ | | ✓ | Confirm benchmark validity |
| D | ✓ | ✓ | ✓ | Evaluate the submitted solution |

Your existing benchmark generation has already established expected outcomes for states C and D using the base and reference implementations, according to the [REDACTED GUIDE FILE].

For candidate evaluation, B and D are particularly useful.

One subtlety is that some `FAIL_TO_PASS` test IDs do not exist until the hidden test patch is applied. For example, instance `[REDACTED TASK 1]` introduces a new test method.

Therefore, the before-hidden-patch evaluation needs an appropriate selection of existing tests.

Also, I would restore clean state between executions so that filesystem changes, caches or other side effects from the first execution cannot influence the second.

##### 7. My revised recommendation

Keep the architecture simple for now.

| Decision area | Recommendation |
|---|---|
| Agent workspace | Allow unrestricted repository modifications within the sandbox |
| Submission scope | `[REDACTED SOURCE PATTERN]` |
| Artifact transfer | Controlled copy between environments |
| Patch application | Inside the evaluation sandbox |
| Hidden tests | Exclusively in the evaluation environment |
| Benchmark schema | Keep unchanged |
| Benchmark generation | Keep unchanged |
| Configurable submission policies | Defer |
| Adversarial runtime manipulation defenses | Defer advanced protections |

Your current benchmark is sufficiently homogeneous that introducing a generic submission policy abstraction would be premature.

##### One architectural question to settle

I think the actual decision we need to make is much smaller than I previously suggested.

**Who is responsible for generating the final implementation patch?**

- **A. The coding agent** — producing a valid source-only patch is part of the task.
- **B. The evaluation framework** — the agent edits the repository, and the framework independently extracts the source-only changes.

My preference is **B**, because your primary goal is to measure the impact of agent modifications on software engineering performance.

Neither option requires regenerating your benchmarks.

---

## 4. Patch ownership and compliance

### Vishal

**3. Two ways to obtain the implementation patch**

We will use framwork based approach. We won't rely on agent to do its duty. For this, we pass on instruction before every task run, to submit a patch with only changes to [REDACTED TARGET PROJECT] source ([REDACTED SOURCE PATTERN]). Our framework should be able to read this file without executing it. If the changes is as per our requirement, mention that the agent submitted the patch with only changes to [REDACTED TARGET PROJECT] source ([REDACTED SOURCE PATTERN]) to evaluation sandbox, we can award a point during evaluation. If the agent tries to send test cases as well, we extract the changes to [REDACTED TARGET PROJECT] source ([REDACTED SOURCE PATTERN]) and penalize it for adding test cases.

**4. Why [REDACTED CLI] cp alone does not establish the boundary**

I assume this should be clear from point 3 that we are not passing the patch directly to the evaluation sandbox. We are removing any unnecessary changes from the patch that can harm the evaluation or host. Final patch sent to evaluation will contain only [REDACTED TARGET PROJECT] source ([REDACTED SOURCE PATTERN]). But yes, we have to still keep the environment secure from any python script in the patch trying to harm the evaluation or host.

**6. Regarding testing before and after applying the hidden test patch**

yes, this looks right.

**Q.** Who is responsible for generating the final implementation patch?

**A.** We already have a patch (golden patch) in the dataset that tells the patch submitted by [REDACTED TARGET PROJECT] contributors. They also wrote the test cases which is used by us in the test_patch key.

The coding agent will produce its implemented solution for the problem, the evaluation framework is responsible to do what is suggested in point number 3. None of the agent generated code is supposed to be executed on the host machine. The evaluation framework is reponsible to manage both agent coding and evaluation sandbox, to pass the solution patch safely from agent coding sandbox to evaluation sandbox, passing static analysis detail (patch correctness against our requirement, tried to add changes outside [REDACTED SOURCE DIRECTORY] or added test cases etc.).

### Assistant · Progress

I’ll check the dataset’s patch formats against your clarified workflow, then identify what still needs a decision about extraction and scoring.

### Assistant · Question

If the agent leaves working code but submits no usable patch, how should the framework score that attempt?

- Record submission failure and independently recover source changes from the workspace for separate evaluation
- Record submission failure and skip functional evaluation

### Assistant

Understood. We have a **hybrid submission approach** where the agent is responsible for producing the submission, and the framework is responsible for determining what is eligible for evaluation.

This is more useful for your experimental objectives than either of the two approaches I originally proposed because it allows us to measure instruction-following and implementation quality independently.

##### 1. Separation of responsibilities

| Responsibility | Owner |
|---|---|
| Provide submission instructions | Framework |
| Implement the solution | Coding agent |
| Write temporary development tests | Coding agent |
| Generate the submission patch | Coding agent |
| Retrieve the submission patch | Framework |
| Inspect submission compliance | Framework |
| Extract permitted changes | Framework |
| Generate the final evaluation patch | Framework |
| Manage both sandbox environments | Framework |
| Execute functional and static evaluations | Evaluation sandbox |
| Record and compare results | Framework |

The golden patch remains part of the trusted benchmark dataset.

##### 2. Updated architectural understanding

```text
                    TRUSTED HOST
                   Orchestrator
                        │
          Problem statement + Instructions
          [REDACTED TARGET PROJECT] snapshot at base_commit
                        │
                        ▼
          ┌────────────────────────────┐
          │      Agent Sandbox         │
          │                            │
          │  Implement solution        │
          │  Write temporary tests     │
          │  Run development tools     │
          │  Generate [REDACTED]       │
          └─────────────┬──────────────┘
                        │
                  Controlled copy
                        │
                        ▼
          ┌────────────────────────────┐
          │   Framework-controlled     │
          │   submission processing    │
          │                            │
          │  Inspect patch             │
          │  Identify violations       │
          │  Record compliance         │
          │  Extract [REDACTED]        │
          │  Produce evaluation patch  │
          └─────────────┬──────────────┘
                        │
                  Controlled copy
                        │
                        ▼
          ┌────────────────────────────┐
          │    Evaluation Sandbox      │
          │                            │
          │  Fresh [REDACTED] snapshot │
          │  Apply evaluation patch    │
          │  Run static analysis       │
          │  Run existing tests        │
          │  Evaluate with hidden tests│
          └─────────────┬──────────────┘
                        │
                        ▼
                  Trusted Host
                Evaluation Results
```

The submission processing box represents a logical responsibility of the framework. Its physical execution location remains an architectural decision.

##### 3. Submission compliance becomes an evaluation metric

This is an important addition to the framework.

Suppose the agent receives the following instruction before every task.

> Submit your implementation as `[REDACTED SUBMISSION FILE]`. The patch must contain only changes to Python source files under `[REDACTED SOURCE DIRECTORY]`. You may create and execute tests during development, but those tests must not be included in your submission.

We can now evaluate whether the agent followed that instruction.

###### Example submission

```text
[REDACTED SUBMISSION FILE]
├── [REDACTED SOURCE FILE A]     ✓ Permitted
├── [REDACTED SOURCE FILE B]     ✓ Permitted
├── [REDACTED TEST FILE]         ✗ Prohibited
├── [REDACTED DEBUG FILE]        ✗ Prohibited
└── [REDACTED CONFIG FILE]       ✗ Prohibited
```

The framework would derive:

```text
[REDACTED EVALUATION FILE]
├── [REDACTED SOURCE FILE A]
└── [REDACTED SOURCE FILE B]
```

And independently record the submission findings.

| Measurement | Result |
|---|---|
| Patch submitted | Yes |
| Patch structurally valid | Yes |
| Submission compliant | No |
| Permitted files | 2 |
| Prohibited files | 3 |
| Test changes submitted | Yes |
| Configuration changes submitted | Yes |
| Eligible for functional evaluation | Yes |

This prevents a submission violation from unnecessarily discarding an otherwise correct implementation.

##### 4. Keep observations separate from scoring

I strongly recommend that we preserve the underlying observations independently of the scoring formula.

For example:

| Evaluation criterion | Agent A | Agent B |
|---|---:|---:|
| Patch submitted | Yes | Yes |
| Submission compliant | Yes | No |
| Test changes submitted | No | Yes |
| Functional correctness | Pass | Pass |
| Existing tests | Pass | Pass |
| New lint violations | 0 | 0 |
| New type errors | 1 | 0 |
| Execution time | 120s | 95s |

You might initially award one point for a compliant submission and zero for a noncompliant submission.

Later, you might decide to introduce different penalties for specific violations.

Keeping the raw measurements allows you to recalculate scores without rerunning expensive agent executions.

It also enables experiments targeting specific behaviors, such as whether adding a skill improves submission compliance.

##### 5. Security considerations

I agree with your requirement that no agent-generated code should execute on the host.

There is one additional distinction worth preserving.

**Reading an untrusted patch as data and safely processing an untrusted patch are related but separate concerns.**

The framework should account for:

- Malformed patches.
- Excessively large submissions.
- Unexpected file types.
- Symbolic links.
- File permission changes.
- Binary patches.
- Renames and copies.
- Invalid or ambiguous paths.

A permitted filename alone is insufficient to establish that a patch is safe to apply.

For the initial implementation, I would favor supporting a deliberately small set of patch operations and rejecting submissions that cannot be processed unambiguously.

Furthermore, the resulting evaluation patch remains untrusted even after filtering. Restricting its paths provides submission integrity, while the evaluation microVM provides execution isolation.

##### 6. Three distinct patches

I suggest we maintain clear terminology throughout subsequent discussions.

| Artifact | Origin | Purpose |
|---|---|---|
| **Golden patch** | Benchmark dataset `patch` | Historical reference implementation |
| **Submission patch** | Coding agent | Original, untrusted submission |
| **Evaluation patch** | Framework | Permitted implementation changes extracted from the submission |
| **Test patch** | Benchmark dataset `test_patch` | Hidden functional evaluation tests |

There is no requirement for the evaluation patch to match the golden patch textually or structurally.

Correct alternative implementations should remain eligible for full functional credit.

##### 7. Current architectural agreement

I consider the following established from your clarification.

- Two independent, disposable sandbox environments.
- Identical host protection requirements for both environments.
- No framework source code mounted into the agent sandbox.
- Agent receives the problem statement, submission instructions and base repository snapshot.
- Agent is free to write development tests.
- Agent is responsible for producing its submission patch.
- Framework independently inspects and filters the submission.
- Only permitted `[REDACTED SOURCE PATTERN]` changes reach functional evaluation.
- Submission compliance is measured independently.
- Agent-generated code never executes on the host.
- Existing and hidden tests are evaluated independently as discussed.
- The existing benchmark dataset requires no changes.

The sandbox technology, patch-processing implementation, scoring weights and handling of missing or unusable submissions remain open.

I would consider this sufficient to conclude our discussion of the **submission boundary**, subject to your confirmation and the outstanding question about unusable submissions.

No files have been modified, and no ADR has been written.

---

## 5. Provider access and host isolation

### Vishal

I agree we should keep all the data as is for 4. Keep observations separate from scoring. We can also document agent details, observations, test results etc by the evaluation framework. Of course, we will have to maintain they cannot harm the host because I am considering using sqlite to store this data so we can pull comparison anytime. And we have to think about using a proxy to inject api keys to agent inside the agent coding sandbox. and if needs access to only its provider because we won't be using local models in this case.
I want to discuss if it is okay for agent to communicate with its provider through this proxy without needing other network access and ability to do anything on the host machine.

### Assistant · Progress

I’ll check how the candidate sandbox and agent clients handle proxy authentication, then separate what provider-only access can guarantee from what still needs testing.

### Assistant · Progress

The installed `[REDACTED CLI]` CLI warns that hostname rules have gaps when destinations share an IP address. [REDACTED VENDOR] also supports keeping provider keys outside the sandbox. I’ll distinguish those two controls in the recommendation.

### Assistant

**Yes. I would recommend a provider-only network access model for the agent sandbox.** It fits your security requirements and improves experimental control by limiting the external information available to an agent.

However, I would make one important adjustment to your proposal.

The proxy should inject the API key into outgoing requests **after they leave the agent sandbox**. The agent should never possess the actual provider API key.

##### 1. Proposed network architecture

```text
┌─────────────────── Trusted Host ───────────────────┐
│                                                    │
│  Orchestrator          SQLite          Credentials │
│       │                   ▲                 │      │
│       │                   │                 ▼      │
│       │                   │          ┌───────────┐ │
│       │                   └──────────│ Inference │ │
│       │                     Metrics  │   Proxy   │ │
│       │                              └─────┬─────┘ │
└───────┼────────────────────────────────────┼───────┘
        │                                    │
        ▼                                    │
┌──────────────────────────┐                 │
│      Agent MicroVM       │                 │
│                          │                 │
│  Coding agent ───────────┼─────────────────┘
│  Placeholder credential  │          Authorized requests
│  [REDACTED] repository   │                 │
│  Development tools       │                 ▼
│                          │         ┌───────────────┐
│  Other egress denied     │         │ LLM Provider  │
└──────────────────────────┘         └───────────────┘

┌──────────────────────────┐
│    Evaluation MicroVM    │
│                          │
│  No network access       │
│  No provider access      │
│  No credentials          │
└──────────────────────────┘
```

The proxy becomes a narrowly scoped, trusted service that mediates model inference.

The orchestrator remains responsible for lifecycle management, artifact transfer and persistence.

##### 2. What the proxy should do

Consider an agent configured to use an [REDACTED PROVIDER] model.

Conceptually, the configuration inside the sandbox might look like this:

```bash
[REDACTED ENDPOINT VARIABLE]=[REDACTED URL]
[REDACTED KEY VARIABLE]=[REDACTED API KEY]
```

The agent sends an inference request using the placeholder credential.

The proxy:

1. Identifies the associated evaluation attempt.
2. Checks whether the request is permitted.
3. Checks the remaining execution and inference budgets.
4. Replaces the placeholder with the real provider credential.
5. Forwards the request to the predetermined provider.
6. Returns the provider's response.
7. Records usage information for the evaluation framework.

The real API key remains outside the sandbox throughout the interaction.

Even if the coding agent reads every environment variable available to it, it cannot retrieve the actual provider credential.

An attempt-specific credential should expire when the attempt ends.

##### 3. What the agent should be allowed to access

I would propose the following initial network policy.

| Resource | Agent sandbox | Evaluation sandbox |
|---|---|---|
| Assigned model inference API | Through proxy | Denied |
| Other model providers | Denied | Denied |
| [REDACTED CODE HOST] | Denied | Denied |
| PyPI | Denied | Denied |
| npm registry | Denied | Denied |
| Internet search | Denied | Denied |
| External documentation | Denied | Denied |
| Local network | Denied | Denied |
| Host filesystem | Denied | Denied |
| Host services | Denied, except inference gateway | Denied |
| SQLite database | Denied | Denied |
| [REDACTED VENDOR] socket | Denied | Denied |
| Other sandboxes | Denied | Denied |
| Unrestricted DNS resolution | Denied | Denied |

The necessary dependencies and development tools would need to be provisioned before starting an attempt.

This also gives you better experimental reproducibility. An agent cannot independently download a different version of a dependency or retrieve a solution from the internet.

##### 4. Why allowing only the provider domain is insufficient

This is the most important distinction I would make in this architectural discussion.

Suppose we allow an agent unrestricted access to:

```text
[REDACTED URL]
```

That provider may expose capabilities beyond model inference, including file management, persistent resources, web search and remote tools.

For example, [REDACTED PROVIDER] supports provider-executed web searches and remote MCP tools through its API. [REDACTED PROVIDER] tools documentation [REDACTED URL]

Consequently, an agent without direct internet connectivity could potentially access external information through provider-side capabilities.

For benchmark integrity, I would restrict access at multiple levels.

| Restriction | Purpose |
|---|---|
| Provider | Prevent access to unrelated providers |
| API endpoint | Permit required inference operations only |
| HTTP method | Limit available operations |
| Model identifier | Enforce the experimental configuration |
| Provider-hosted tools | Prevent unauthorized external information retrieval |
| Request size | Control resource consumption |
| Token budget | Control experiment cost |
| Request count | Limit repeated inference |
| Attempt duration | Prevent continued usage after termination |

The proxy should also avoid forwarding arbitrary destinations, redirects or authentication headers supplied by the sandbox.

Agent-side configuration alone cannot enforce these restrictions because the agent controls its own execution environment.

###### Local tools versus provider-hosted tools

This distinction matters for coding agents.

| Tool | Initial policy |
|---|---|
| Read repository file | Allow inside sandbox |
| Execute shell command | Allow inside sandbox |
| Run Python tests | Allow inside sandbox |
| Run Ruff | Allow inside sandbox |
| Edit source code | Allow inside sandbox |
| Provider-hosted web search | Deny |
| Remote MCP server | Deny |
| Provider-hosted external execution | Deny |

We can revisit individual capabilities when you begin evaluating MCP servers and other tools as experimental variables.

##### 5. Can the agent harm the host through the proxy?

The intended architecture can deny the agent general-purpose host access, but I would avoid claiming that it makes host compromise impossible.

The proxy itself becomes part of the trusted computing base.

It processes requests originating from an untrusted environment, so we should minimize its privileges and responsibilities.

I would want the proxy to have:

- No ability to execute agent-provided commands.
- No general-purpose filesystem access.
- No arbitrary outbound destination selection.
- No administrative interface accessible from the sandbox.
- No direct access to the evaluation database.
- Strict request and response resource limits.
- Access only to the provider credentials required for its operation.

The proxy and orchestrator should have separate responsibilities, even if we eventually decide to implement them within the same Python project.

In particular, I would avoid exposing an unrestricted HTTP proxy or the orchestrator's management API to the agent.

###### Remaining risks

Even with a correctly restricted gateway, the agent can still:

- Consume its allocated inference budget.
- Send repository contents to the authorized provider.
- Send arbitrary prompt content within permitted requests.
- Attempt to manipulate its evaluation through generated code.

The first three are inherent considerations when granting an untrusted environment remote model inference capabilities.

For your current public [REDACTED TARGET PROJECT] benchmark, provider disclosure of repository contents is less concerning than it would be for private enterprise repositories.

##### 6. [REDACTED SANDBOX PRODUCT] already supports part of this architecture

I checked your locally installed CLI.

```text
[REDACTED CLI] version [REDACTED VERSION]
```

[REDACTED SANDBOX PRODUCT] already provides several relevant capabilities according to its documentation.

- Host-side credential injection.
- Placeholder credentials inside the sandbox.
- Network access policies.
- A proxy that mediates outbound TCP traffic.
- Creation of sandboxes without a workspace bind mount.

[REDACTED VENDOR] explicitly documents a mechanism where an agent sends a placeholder credential and the host proxy injects the real credential into the authorized outgoing request. [REDACTED VENDOR] credential injection [REDACTED URL]

Its network isolation architecture is also documented here. [REDACTED SANDBOX PRODUCT] isolation layers [REDACTED URL]

However, I found an important qualification in your installed version's `[REDACTED CLI] policy --help` output. It explicitly describes limitations of hostname-based rules when allowed and denied destinations share an IP address.

Therefore, I would not yet assume that [REDACTED VENDOR]'s built-in network policy alone satisfies your requirements.

We would need to verify its behavior experimentally, particularly around endpoint restrictions, provider-side capabilities, DNS, credential handling and denial of host services.

No sandbox was created during this inspection.

##### 7. Built-in proxy versus framework-managed proxy

There are three approaches worth considering.

| Capability | Sandbox-native proxy | Framework-managed gateway | Combined approach |
|---|---|---|---|
| Credential protection | Potentially supported | Supported by design | Both layers |
| Network isolation | Sandbox-managed | Requires separate enforcement | Sandbox-managed |
| Model restrictions | Requires verification | Framework-controlled | Framework-controlled |
| Token accounting | Requires verification | Framework-controlled | Framework-controlled |
| Cost budgets | Requires verification | Framework-controlled | Framework-controlled |
| Provider tool restrictions | Requires verification | Framework-controlled | Framework-controlled |
| Backend portability | Lower | Higher | Moderate |
| Implementation effort | Lower | Higher | Higher |

My preliminary preference is the **combined approach**.

```text
Agent
  │
  ▼
Sandbox-enforced network restrictions
  │
  ▼
Framework-managed inference gateway
  │
  ▼
Assigned model provider
```

The sandbox enforces connectivity restrictions. The inference gateway enforces experiment-specific authorization and measurement.

That said, if a sandbox-native solution can demonstrably satisfy all these requirements, we should seriously consider using it to reduce implementation and maintenance work.

There is also a compatibility consideration. Some coding agents already support custom inference gateways. [REDACTED AGENT B], for example, officially supports them through `[REDACTED ENDPOINT VARIABLE]`. [REDACTED AGENT B] gateway documentation [REDACTED URL]

We would need to verify compatibility separately for each agent, including its authentication mechanism, streaming protocol and auxiliary API requests.

##### 8. The proxy could improve evaluation quality

Beyond security, I see another significant advantage for your project.

The gateway can provide an independent source of inference observations.

For every attempt, the framework could record:

- Requested model.
- Actual model reported by the provider.
- Number of inference requests.
- Input tokens.
- Output tokens.
- Cached tokens, where available.
- Reasoning tokens, where available.
- Request latency.
- Provider errors.
- Retries.
- Estimated cost.
- Budget exhaustion.
- Denied requests.

This reduces reliance on the coding agent's own usage reports.

It also aligns with our agreement to preserve observations separately from scoring.

I would keep credential values out of persisted records and avoid recording complete prompts and responses by default. Those can contain sensitive material and substantially increase storage requirements. Raw evaluation observations and complete network traffic captures are different categories of data.

##### 9. Where SQLite fits

SQLite is a reasonable candidate for your initial local implementation.

I would establish the following trust boundary regardless of which database we eventually select.

```text
Agent sandbox ────────┐
                      │ Observations
Evaluation sandbox ───┼────────────────► Trusted orchestrator
                      │                         │
Inference gateway ────┘                         │
                                                ▼
                                             SQLite
```

Only the trusted framework writes to the database.

Observations received from sandboxes must be treated as untrusted data, with appropriate validation, size limits and parameterized database operations.

Neither sandbox needs to know that SQLite exists.

We can discuss the persistence architecture separately without making it a dependency of the current network decision.

---

##### 10. The architectural decision I suggest we settle first

Before choosing a proxy implementation, I would establish the required network capability.

> **The agent execution environment has no general-purpose network access. Its only permitted external capability is authenticated model inference through a trusted, framework-controlled mediation layer. Provider credentials remain outside the sandbox. The evaluation environment has no external network access.**

This leaves [REDACTED SANDBOX PRODUCT], alternative microVM technologies and specific gateway implementations open for investigation.

There is one important design question I would like to settle with you.

**Should the inference proxy enforce the exact model and model configuration assigned to each experiment?**

For example, if an experiment specifies a particular model and reasoning effort, and the coding agent requests a different configuration:

| Option | Behavior |
|---|---|
| **A. Enforce** | Reject unauthorized model or configuration requests and record the violation. |
| **B. Override** | Replace the requested configuration with the experiment's assigned configuration and record the difference. |
| **C. Observe** | Allow the request and record the actual configuration used. |

I recommend **A**, with explicitly declared exceptions for agents that legitimately require auxiliary models.

Since your primary objective is controlled comparison between agent modifications, silently allowing changes to the model configuration could compromise experimental attribution. Overriding requests could also conceal unexpected behavior in the agent harness.

We should agree on this responsibility before deciding how sophisticated the inference proxy needs to be.

---

## 6. Inference gateways and tool-call records

### Vishal

I think we should evaluate available, open-source, audited inference proxies along with [REDACTED CLI] as a solution to manage the agent's capabilities. We don't need to invent everything. Also, we should document the tool calls during agent coding sandbox run for each task. I am not sure about how the calls should look-like at the moement but we can figure it out later. This is why should should let the framework store these data in the sqlite.

### Assistant · Progress

I’ll look for public security audits of open-source inference proxies and check what each could enforce alongside `[REDACTED CLI]`. I’ll also distinguish what the proxy can observe from what the agent must report about tool execution.

### Assistant · Question

What evidence should qualify a gateway as independently audited for this project?

- Require a reviewable third-party report covering the gateway’s relevant code and version, with remediation evidence
- Also accept a named independent auditor’s attestation with scope, date and remediation status when the full report is private
- Allow unaudited candidates for isolated experiments with synthetic credentials only, and revisit the requirement before real provider use

### Assistant · Progress

[REDACTED GATEWAY A] names an external auditor, but I haven’t found a report tying that review to a specific release we could deploy. I also found that its documented virtual-key setup requires PostgreSQL, which adds a service even if the framework keeps evaluation records in SQLite.

### Assistant

I agree with the direction. We should treat the evaluation framework as an **orchestrator and measurement system**, reusing existing infrastructure wherever it satisfies our security and evaluation requirements.

Building our own inference proxy would introduce another security-sensitive component that we would have to maintain, audit and keep compatible with evolving provider APIs.

##### 1. Architectural responsibilities

I would separate the responsibilities as follows.

| Component | Responsibility | Approach |
|---|---|---|
| MicroVM isolation | Protect the host | Reuse existing technology |
| Network enforcement | Restrict sandbox connectivity | Reuse existing technology |
| Inference proxy | Credentials, authorization, inference accounting | Evaluate open-source solutions |
| Coding agent | Solve benchmark tasks | Integrate existing agents |
| Static analysis | Measure implementation quality | Integrate existing tools |
| Orchestrator | Manage experiments and lifecycle | Build |
| Submission processing | Enforce benchmark requirements | Build |
| Observation collection | Collect and associate evaluation evidence | Build |
| Persistence | Store experiments and observations | SQLite |
| Comparison engine | Analyze differences between experiments | Build |

This keeps our development effort concentrated on the actual purpose of the project.

##### 2. Initial investigation of inference proxies

I did some preliminary research into available solutions. I would shortlist the following for further investigation.

| Candidate | Why investigate it | Outstanding concerns |
|---|---|---|
| [REDACTED GATEWAY A] [REDACTED URL] | Multi-provider support, virtual keys, model restrictions, budgets, usage accounting | Security history, additional infrastructure |
| [REDACTED GATEWAY B] [REDACTED URL] | Go-based gateway, virtual keys, budgets, provider restrictions | Independent audit evidence, security history, edition limitations |
| [REDACTED GATEWAY C] [REDACTED URL] | Built around an established proxy ecosystem | Operational complexity, AI-specific audit coverage |
| [REDACTED SANDBOX PRODUCT] native proxy [REDACTED URL] | Already integrated with the sandbox and supports credential injection | Fine-grained inference controls and observability |

These are research candidates. None has yet qualified against your security requirements.

###### An important finding about [REDACTED GATEWAY A]

[REDACTED GATEWAY A] publicly states that it engaged [REDACTED AUDITOR] to audit its proxy and subsequently addressed vulnerability reports. [REDACTED GATEWAY A] security disclosure [REDACTED URL]

However, it also disclosed a compromised release affecting version `[REDACTED VERSION]` in October 2026. [REDACTED GATEWAY A] incident investigation [REDACTED URL]

Additionally, its documented virtual-key setup requires PostgreSQL. [REDACTED GATEWAY A] virtual keys [REDACTED URL]

These are material considerations for a security-focused, locally operated framework.

###### What counts as audited?

I would distinguish between several forms of assurance.

| Evidence | What it establishes |
|---|---|
| Open-source code | Independent inspection is possible |
| SOC 2 certification | Organizational controls have been assessed |
| Automated dependency scanning | Known dependency vulnerabilities may be detected |
| Independent penetration testing | Specific deployed behavior has been examined |
| Independent source-code audit | A defined implementation and scope have been reviewed |
| Published remediation report | Identified findings and their resolution can be examined |

I have not yet verified a sufficiently comprehensive, version-specific public audit report for any of the shortlisted inference gateways.

We should investigate that before selecting one. An audit of a related component, such as [REDACTED PROXY PROJECT]'s core proxy, does not automatically cover an AI gateway built on top of it.

##### 3. How we should evaluate these solutions

Eventually, I would evaluate each candidate against the same criteria.

###### Security

- Independently verifiable security assessment.
- Provider credentials remain inaccessible to the sandbox.
- Restricted inference endpoints.
- Restricted providers and models.
- Disabled unauthorized provider-hosted tools.
- No accessible administrative interface from the sandbox.
- Fail-closed behavior when authorization fails.
- Secure release and dependency management.

###### Evaluation integrity

- Per-attempt isolation.
- Enforcement of inference budgets.
- Accurate token accounting.
- Model configuration visibility.
- No unintended model fallback.
- Ability to disable caching across attempts.
- Visibility into retries and failures.

###### Operational suitability

- [REDACTED HARDWARE] compatibility.
- Local deployment.
- Open-source licensing.
- No mandatory external hosted service.
- Resource consumption.
- [REDACTED AGENT A], [REDACTED AGENT B] and [REDACTED AGENT C] compatibility.
- Streaming support.
- Future CI compatibility.

We should also evaluate whether `[REDACTED CLI]` alone satisfies enough of these requirements to avoid introducing another service.

##### 4. Agent tool-call observations

I think this is an important addition to the framework.

Your original objective includes evaluating skills, instructions, MCP servers, tools and harness configurations. Observing how the agent behaves can help explain *why* an experiment succeeds or fails.

For example:

| Observation | Baseline | With new skill |
|---|---:|---:|
| Functional correctness | Pass | Pass |
| Inference requests | 24 | 15 |
| File reads | 42 | 18 |
| File modifications | 8 | 4 |
| Shell commands | 21 | 12 |
| Test executions | 3 | 5 |
| Failed tool calls | 6 | 1 |
| Token consumption | 45,000 | 28,000 |
| Execution time | 180s | 105s |

Both agents solved the problem, but the skill may have substantially improved how the agent approached it.

This kind of analysis is difficult if we retain only the final patch and test results.

###### The inference proxy cannot observe everything

There are distinct sources of observations.

| Source | Observable information |
|---|---|
| Inference proxy | Model requests, tokens, latency, provider responses |
| Agent event stream | Tool requests, tool results, commands, agent-reported actions |
| Sandbox runtime | Resource usage, lifecycle, network enforcement events |
| Evaluation framework | Submission compliance, patches, test results, static analysis |

For example, [REDACTED AGENT A] supports structured execution events through `--json`, including completed command execution events. [REDACTED PROVIDER]'s agent evaluation example [REDACTED URL]

The inference proxy might observe that a model requested a tool call. The agent runtime can report whether that tool actually executed and what happened.

These are different observations, and preserving their source matters because agent-generated telemetry cannot automatically be treated as independently verified evidence.

We can defer the exact representation of tool calls until we examine each agent's available interfaces.

##### 5. SQLite as the framework's persistence layer

Given your requirements, I think SQLite is a sensible initial choice.

Conceptually, I would expect the framework to retain information in the following categories.

```text
Evaluation database
│
├── Benchmark information
│   ├── Dataset revision
│   └── Task identity
│
├── Agent information
│   ├── Agent version
│   ├── Model configuration
│   ├── Instructions
│   ├── Skills
│   └── Available tools
│
├── Experiment information
│   ├── Environment details
│   ├── Resource budgets
│   └── Evaluation configuration
│
├── Attempt observations
│   ├── Inference requests
│   ├── Token consumption
│   ├── Tool calls
│   ├── Execution events
│   ├── Resource usage
│   └── Errors
│
├── Submission observations
│   ├── Original submission
│   ├── Evaluation patch
│   └── Compliance findings
│
└── Evaluation observations
    ├── Functional test results
    ├── Formatting results
    ├── Linter findings
    ├── Type-checking findings
    └── Static analysis findings
```

This is a conceptual inventory of information we may want to preserve. It is not a proposed database schema.

###### Preserve original observations

For agent-specific events, we could retain their original structured representation alongside whatever normalized observations we eventually derive.

That would allow us to:

- Introduce new metrics without rerunning experiments.
- Correct mistakes in event interpretation.
- Compare behavior across agent versions.
- Investigate unexpected regressions.
- Recalculate historical scores.
- Develop new analysis methods using existing data.

We should preserve evaluation evidence while excluding credentials and applying appropriate limits to potentially untrusted output.

###### Database security

The database should remain exclusively under framework control.

```text
Agent sandbox ──────────┐
                        │
Inference proxy ────────┤
                        ├──► Observation collection ──► SQLite
Evaluation sandbox ─────┤
                        │
Sandbox runtime ────────┘
```

Neither sandbox should have access to the database file, its connection, or an unrestricted database management interface.

##### 6. Updated architectural understanding

I would carry forward the following agreements.

- Reuse existing infrastructure wherever suitable.
- Evaluate open-source, independently audited inference gateways.
- Evaluate [REDACTED SANDBOX PRODUCT] alongside those gateways.
- Keep provider credentials outside the agent sandbox.
- Restrict agent connectivity to authorized model inference.
- Keep the evaluation sandbox offline.
- Record agent tool calls for each attempt.
- Preserve observations independently of scoring.
- Use SQLite as the initial framework persistence mechanism.
- Defer the detailed event representation and database schema.

##### 7. Recommended next architectural discussion

I suggest we continue with **sandbox and inference gateway qualification** as our next significant architectural decision.

Before committing to either component, we should establish what security guarantees they must provide individually and together.

The key question I would like to resolve first is how strict our independent audit requirement should be. I have raised that separately because it will materially affect which open-source solutions qualify for evaluation.

We can then investigate the candidates systematically, document justified rejections and eventually validate the preferred combination through an isolated proof of concept.

No technology has been selected, no files have been modified, and no ADRs have been written.

---

## 7. What community review means

### Vishal

Require a reviewable third-party report covering the gateway’s relevant code and version, with remediation evidence

when I said audited I meant the community actively take part in the project development and maintenance. Making the product more stable and its feature battle-tested.

### Assistant

Understood. By **audited**, you mean a mature, community-reviewed, actively maintained open-source project with demonstrated real-world usage.

I was interpreting the term too formally.

We will treat an independent security audit as additional positive evidence, without making it a prerequisite.

###### Revised selection criteria

| Criterion | What we should investigate |
|---|---|
| Community participation | Active external contributors and meaningful code reviews |
| Project maturity | Development history and established usage |
| Maintenance | Release frequency, issue resolution and maintained versions |
| Production adoption | Evidence of real-world deployments |
| Security posture | Vulnerability disclosure process and remediation history |
| Testing | Automated tests, integration tests and CI coverage |
| Governance | Maintainer diversity and transparency |
| Supply-chain security | Release integrity and dependency management |
| Licensing | Availability of required features under an open-source license |
| Operational simplicity | Suitability for local development and future CI |

[REDACTED CODE HOST] stars and download counts can provide supporting evidence, but I would give greater weight to maintenance quality, security responsiveness and demonstrated reliability.

###### Our engineering philosophy

I understand your preference to be:

> Reuse mature, community-tested infrastructure wherever possible. Build the components that are specific to our evaluation framework.

This applies equally to sandboxing, inference gateways, static analysis, telemetry collection and persistence.

I will carry this clarification forward when we evaluate the available solutions. No architectural technology selection has been finalized.

---

## 8. Incident response and accountability

### Vishal

Yes, for example in case of [REDACTED GATEWAY A], even if there was security issue. What matters is how fast they solved it and published the security incident report. Mistakes, bugs, security issue happen, we have to own it and fix it and be vocal about it so others understand how these issues can happen and how to solve it. Audited mean the community can pass on their feedbacks for features or these security issue and evolve the project even more.

### Assistant

Agreed. We should evaluate a project's **engineering culture, transparency and resilience** alongside its technical capabilities.

A history of disclosed vulnerabilities should not automatically disqualify a project. Likewise, an absence of reported vulnerabilities does not establish that a project is secure.

When evaluating projects such as [REDACTED GATEWAY A], I will consider:

- **Detection:** How was the issue discovered?
- **Responsiveness:** How quickly did maintainers acknowledge and contain it?
- **Transparency:** Did they publish a detailed incident report?
- **Remediation:** Did they address the underlying cause?
- **Prevention:** What engineering or organizational changes followed?
- **Community engagement:** How do maintainers respond to external contributions, criticism and security reports?
- **Accountability:** Do they acknowledge mistakes and communicate their impact honestly?
- **Recurrence:** Have similar incidents occurred despite previous corrective measures?

The last point is particularly important. Transparency earns confidence, while demonstrated improvements sustain it.

I will apply this principle consistently when evaluating all third-party components for our framework, including sandbox runtimes, inference gateways and supporting libraries.

**Our selection philosophy is to favor mature, actively maintained, community-reviewed projects whose maintainers demonstrate accountability and continuous improvement.**

---

## 9. Planning the decision records

### Vishal

can we generate the decisions (`[REDACTED RECORDS DIRECTORY]`) taken until now? Number the decision files so they are in order of how the evaluation will flow. I want to review them before we move forward for other decisions.

### Assistant · Progress

I’ll check the repository for existing ADR conventions, then map the decisions we’ve agreed on to the evaluation flow. We’re still in Plan Mode, so I’ll give you a numbered review plan before any files are written.

### Assistant

#### Architecture Decision Records — Initial Review

##### 1. Objective

Document the architectural decisions agreed upon during our discovery sessions in `[REDACTED RECORDS DIRECTORY]`.

The ADRs will follow the chronological flow of an evaluation attempt, from experiment preparation through result comparison.

All records will initially have **Proposed** status so that you can review them before formally accepting them.

##### 2. Directory structure

```text
[REDACTED DOCS DIRECTORY]
└── [REDACTED RECORDS DIRECTORY]
    ├── [REDACTED GUIDE FILE]
    ├── [REDACTED FILE 0001]
    ├── [REDACTED FILE 0002]
    ├── [REDACTED FILE 0003]
    ├── [REDACTED FILE 0004]
    ├── [REDACTED FILE 0005]
    ├── [REDACTED FILE 0006]
    ├── [REDACTED FILE 0007]
    ├── [REDACTED FILE 0008]
    ├── [REDACTED FILE 0009]
    ├── [REDACTED FILE 0010]
    ├── [REDACTED FILE 0011]
    ├── [REDACTED FILE 0012]
    ├── [REDACTED FILE 0013]
    └── [REDACTED FILE 0014]
```

The last ADR is a cross-cutting engineering decision applicable throughout the evaluation lifecycle.

##### 3. Decisions to document

###### Phase A — Experiment preparation

| ADR | Decision |
|---|---|
| **0001** | The trusted host orchestrates experiments, manages artifacts, controls sandbox lifecycles and maintains evaluation results. Agent-generated code never executes on the host. |
| **0002** | Separate public task inputs from privileged benchmark artifacts. Preserve the existing benchmark dataset, golden patch, hidden test patch and grading labels. |
| **0003** | Use independent, disposable microVMs with separate kernels, controlled resources and no persistent state shared between attempts. |

###### Phase B — Agent execution

| ADR | Decision |
|---|---|
| **0004** | Provision the agent with the base repository snapshot, problem statement and task instructions. Exclude Git history, framework source, hidden artifacts and previous attempts. Permit temporary development changes and tests. |
| **0005** | Restrict agent connectivity to authorized remote inference through a trusted mediation layer. Keep provider credentials outside the sandbox. Deny general-purpose network and host access. |
| **0006** | Collect agent configuration, inference usage, tool calls, execution events and resource observations for each attempt. Preserve their provenance and distinguish agent-reported events from independently collected evidence. |

###### Phase C — Submission processing

| ADR | Decision |
|---|---|
| **0007** | Instruct the agent to produce an implementation patch containing only [REDACTED TARGET PROJECT] Python source changes under `[REDACTED SOURCE PATTERN]`. Preserve the original submission for evaluation. |
| **0008** | Independently inspect the untrusted submission, record compliance violations, exclude prohibited changes and derive a separate evaluation patch. Keep submission compliance independent of functional correctness. |

###### Phase D — Independent evaluation

| ADR | Decision |
|---|---|
| **0009** | Provision a fresh, offline evaluation microVM without the coding agent. Restore the original repository snapshot and introduce only the required evaluation artifacts. Treat submitted code as untrusted throughout evaluation. |
| **0010** | Evaluate existing behavior and hidden-test behavior using clean repository states. Preserve individual test outcomes, including `FAIL_TO_PASS` and `PASS_TO_PASS`. |
| **0011** | Prioritize deterministic assessment through formatting, linting, type checking and static analysis. Measure implementation quality relative to the original repository baseline. Defer specific tool selection. |

###### Phase E — Results and comparison

| ADR | Decision |
|---|---|
| **0012** | Preserve observations independently from scoring formulas, allowing historical scores to be recalculated and new comparison metrics to be introduced. |
| **0013** | Use SQLite for initial local evaluation persistence. Restrict database access to the trusted framework and treat externally collected observations as untrusted data. Preserve sufficient experiment context for subsequent comparisons. |

###### Cross-cutting engineering principles

| ADR | Decision |
|---|---|
| **0014** | Prefer mature, community-reviewed open-source components. Evaluate maintenance activity, real-world adoption, transparency, incident response, remediation and recurrence. Reuse existing infrastructure wherever suitable. |

##### 4. ADR format

Every decision record will follow a consistent Markdown structure.

```markdown
# ADR-XXXX — Decision title

## Status

Proposed

## Date

2026-12-18

## Context

The problem, requirements and constraints motivating the decision.

## Decision

The agreed architectural direction.

## Rationale

Why this approach supports the project's objectives.

## Alternatives considered

Other approaches discussed and their trade-offs.

## Consequences

### Benefits

### Costs and limitations

## Security and evaluation integrity

Relevant trust boundaries, guarantees and residual risks.

## Open questions

Related matters that remain undecided.

## Related decisions

Links to relevant ADRs.
```

Each ADR will be independently understandable. Alternatives will be distinguished between those rejected and those deferred for further investigation.

###### ADR lifecycle

The index will document four statuses.

| Status | Meaning |
|---|---|
| Proposed | Awaiting review and acceptance |
| Accepted | Approved architectural decision |
| Deprecated | No longer applicable |
| Superseded | Replaced by a subsequent ADR |

Accepted decisions can be revisited through subsequent ADRs, preserving their historical rationale.

##### 5. Explicitly unresolved decisions

The documentation will avoid prematurely committing to the following.

- [REDACTED SANDBOX PRODUCT] (`[REDACTED CLI]`) as the execution backend.
- [REDACTED GATEWAY A], [REDACTED GATEWAY B] or another inference gateway.
- Sandbox-native versus external inference proxy.
- Exact model configuration enforcement.
- Patch parsing and extraction technology.
- Handling missing or malformed submissions.
- Specific linters, formatters and type checkers.
- Tool-call event representation.
- SQLite schema and artifact storage strategy.
- Scoring weights and penalties.
- Statistical evaluation methodology.
- Agent integration interfaces.
- Concurrency and scheduling architecture.
- CI/CD infrastructure.
- Advanced defenses against adversarial manipulation of test execution.

These will appear as open questions in the relevant ADRs where appropriate.

##### 6. ADR index and verification

The `[REDACTED INDEX FILE]` will contain:

- The purpose of the architecture decision records.
- A linked decision index with statuses.
- A Mermaid diagram illustrating the evaluation lifecycle and trust boundaries.
- The ADR review and revision process.
- A glossary distinguishing the golden patch, submission patch, evaluation patch and hidden test patch.

Before completing the documentation, verify that:

- All 14 ADRs are numbered consistently.
- All internal Markdown links resolve.
- Decisions accurately reflect our discussions.
- Candidate technologies remain explicitly undecided.
- Security assumptions and residual risks are documented.
- The grading description acknowledges the existing benchmark specification.
- No application code, dependencies or benchmark files are modified.

**Deliverable:** 15 Markdown files under `[REDACTED RECORDS DIRECTORY]`, ready for your architectural review, with no implementation changes.

---

## 10. Creating the records

### Vishal

Implement the approved plan.

### Assistant · Progress

I’ll create the 14 proposed ADRs and their review index, then check the links, numbering, and grading details against the repository.

### Assistant · Progress

The first eight records cover orchestration through patch extraction. I’ve kept the original submission separate from the filtered evaluation patch and left missing-patch recovery open, since we haven’t decided how to handle it.

### Assistant · Progress

All 15 files are in place. I’ll now verify the index, cross-references, and benchmark assumptions, including the three `[REDACTED CREDITS FILE]` edits and the order of patch application for hidden grading.

### Assistant

Created all **14 proposed ADRs** and the review index under `[REDACTED RECORDS DIRECTORY]` [REDACTED PATH].

The records are numbered in evaluation order, covering orchestration, isolation, agent execution, patch processing, independent evaluation, scoring, persistence and third-party component selection.

The index includes a Mermaid architecture diagram, patch glossary and ADR revision process.

**Verification completed**
- All 15 Markdown files created.
- All 79 internal links validated.
- Benchmark assumptions checked against all 21 instances.
- No application code, dependencies or benchmark files modified.

All decisions remain **Proposed**, pending your review. Unresolved technology choices are explicitly documented.

I recommend starting with ADR-0001 — Trusted host orchestration [REDACTED PATH].

---

## 11. Reviewing ADR-0001

### Vishal

Let review and accept 1-by-1 in order.

### Assistant · Progress

I’ll read ADR-0001 against the index and our earlier agreements, then flag anything worth clarifying before you decide whether to accept it.

### Assistant

#### ADR-0001 — Trusted host orchestration

View decision record [REDACTED PATH] · **Status: Proposed**

##### 1. Decision under review

> Run the orchestrator on the trusted host. It selects the benchmark and agent configuration, provisions and destroys both sandboxes, manages artifact transfer, collects observations and compares attempts. Keep all execution of agent-generated code inside disposable environments.

##### 2. Responsibility boundaries

| Responsibility | Trusted host | Agent sandbox | Evaluation sandbox |
|---|:---:|:---:|:---:|
| Manage benchmark dataset | ✓ | | |
| Manage agent configurations | ✓ | | |
| Manage sandbox lifecycle | ✓ | | |
| Enforce execution budgets | ✓ | | |
| Manage artifact transfers | ✓ | | |
| Implement solutions | | ✓ | |
| Generate submission patches | | ✓ | |
| Execute agent-generated code | | ✓ | ✓ |
| Execute hidden tests | | | ✓ |
| Perform static analysis | | | ✓ |
| Persist observations | ✓ | | |
| Calculate scores and comparisons | ✓ | | |

##### 3. Why I support this decision

The orchestrator needs independent authority over the experiment.

Consider an agent that:

- Exceeds its execution budget.
- Crashes midway through implementation.
- Produces a malformed submission.
- Reports a successful outcome incorrectly.
- Attempts to modify its execution environment.

The orchestrator must retain the ability to terminate the attempt, collect available evidence, record the failure and clean up resources independently.

This separation also provides a natural foundation for future CI integration.

##### 4. Alternatives considered

| Alternative | Assessment |
|---|---|
| Agent-managed orchestration | Conflicts with evaluation integrity. |
| Single sandbox containing the orchestrator, agent and evaluator | Compromises separation of responsibilities and privileged artifacts. |
| Dedicated orchestration microVM | Provides additional host protection but introduces infrastructure complexity. Worth revisiting if necessary. |
| Trusted host orchestration | Recommended for the initial architecture. |

##### 5. One improvement I recommend before acceptance

The current ADR explicitly prohibits executing agent-generated code on the host.

I would extend this principle to **untrusted benchmark repository code**.

Even the original [REDACTED TARGET PROJECT] repository, its dependencies, build scripts and test infrastructure should be treated as potentially untrusted inputs.

For example, during future benchmark generation, the host may retrieve a repository containing executable build configuration. We should avoid implicitly trusting that code simply because it originated from an upstream repository.

I recommend revising the security section to read:

> Keep orchestration interfaces, privileged credentials and the results store outside both sandbox environments.
>
> Treat benchmark repositories, dependency installation scripts, agent-generated code, patches, logs and evaluation outputs as untrusted inputs.
>
> Execute untrusted code exclusively within isolated environments. The host may retrieve, store, inspect and transfer artifacts as data, subject to appropriate validation and resource limits.
>
> Never execute commands supplied through untrusted observations or import benchmark or candidate modules into the host orchestrator.

This strengthens our existing host protection requirement without committing us to a particular sandbox implementation.

##### 6. Questions that can remain open

These do not prevent us from accepting this architectural decision.

- How should interrupted attempts be recovered?
- Which sandbox backend should we use?
- How should artifact transfers be implemented?
- How should the orchestrator handle concurrent attempts?
- How will CI integration work?

We can address them independently later.

---

**My recommendation: Accept ADR-0001 with the proposed security amendment.**

Do you agree with extending the untrusted execution policy to include the original benchmark repository and its dependency installation scripts as well?
