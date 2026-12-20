# ADR-0011 — Compare code quality against the base snapshot

## Status

Proposed

## Date

2026-12-18 (decisions on tools, scope, matching and scoring: 2026-12-20)

## Context

An agent modification can change engineering quality while leaving all functional tests green. The original repository may already contain findings under the selected rules.

## Decision

Run repeatable formatter checks, linting and other static analysis in isolation. Compare the base snapshot with the base plus the evaluation patch using the same tool versions, configuration and scope. Exclude the hidden test patch from this comparison. Preserve diagnostics and their evaluation context.

As implemented (`src/agent_evaluation/quality.py`), during `grade`:

- **Where.** In the offline evaluation microVM (ADR-0009). There is no separate microVM. The microVM is created from a quality image: the environment image plus the tools in their own virtual environment (`/opt/quality`), so Django's test environment is unchanged. Tag: `localhost/django-bench-eval:<env-key>-<tools-key>`. The tools are installed when the image is built; the analysis itself runs offline.
- **When.** Once after `test_patch` is applied and before the evaluation patch, and once right after the evaluation patch is applied, before the hidden tests run.
- **Scope.** The Python files the evaluation patch touches. The sanitizer already keeps those apart from the `test_patch` files. For duplicate code, the touched files are compared with the other modules in their directories.
- **Repository conventions.** The repository's own linters: black `--check`, isort `--check-only` and flake8. They run with the repository's own configuration (`.flake8` and `pyproject.toml` in the checkout), at the versions pinned in `.pre-commit-config.yaml` at the task's base commit (cached under `var/precommit/`). A pin that cannot be read falls back to a framework default, and the record says which.
- **Dependencies.** The tools' own dependencies are resolved as Django's test dependencies are (`benchmarks/Dockerfile`): pip installs only what was on PyPI at a fixed cutoff, `QUALITY_CUTOFF` in `quality.py`. The cutoff comes after every pinned version, and it is part of the image tag (ADR-0016).
- **Code quality.** Checks the repository does not configure, at versions pinned in `quality.py`:
  - ruff `--isolated` with likely-bug and needless-complexity rules (B, C4, SIM, PERF, PLE, PLW); style is flake8's, so nothing is counted twice;
  - radon, for functions above cyclomatic complexity 10;
  - pylint duplicate-code (R0801), with 6 or more similar lines.
- **Suppressions.** A comment the patch adds that silences a check is a finding, so a patch cannot hide what the tools would report:
  - `# noqa` (with or without codes) and `# flake8: noqa` count against conventions;
  - `# fmt: off` / `# fmt: skip` and `# isort: skip` / `off` / `skip_file` count against conventions;
  - `# ruff: noqa` and `# pylint: disable=` count against code quality.

  Only comment tokens are read (a directive inside a string does not count), with the directive right after a `#`, as the tools read it. The tools still honour the comments, so a suppressed problem counts once, as the suppression. Suppressions already in the base file cancel out like any other finding.
- **Matching.** Findings are matched by tool, file, code and message, without line numbers, because the patch moves lines. A finding is new if it appears more often after the patch than before. A finding that carries a measure (complexity, number of duplicated lines) is also new if the measure grew, so making an already-complex function more complex counts, and making it simpler does not.
- **Syntax errors.** A file the tools cannot parse is a finding (flake8 E999, black "cannot parse", ruff invalid-syntax), not a tool failure, so a broken patch cannot dodge the analysis.
- **Record.** `attempts.jsonl` → `quality`:
  - status (`completed`, `error` or `not_run`) and reason;
  - tool versions and where the convention pins came from;
  - the files analysed;
  - new-finding counts per component, plus before and after counts per category;
  - up to 50 new findings with path, line, tool, code, message and measure.

  `run.json` → `quality` says whether quality was measured and with which tools. `grade --no-quality` turns it off.
- **Scoring** (ADR-0012). `code_quality` and `repository_conventions` each score 1 / (1 + new findings) per task. A patch that never reached the analysis scores 0, as on correctness: no submission, not graded, or the patch does not apply. A failed analysis is not measured, so that task is left out of the component for both runs. A baseline graded without quality leaves both components unmeasured.

Type checks are not run: Django has no type-checking configuration to follow, and checking the whole repository would report effects outside the edited files.

## Rationale

Two new errors can replace two old errors with no change in the total, so individual findings are compared, not totals. Using the repository's own configuration and pinned versions measures the conventions the project actually enforces; the framework-chosen quality rules are kept apart, so the two components can be weighed separately. Running in the evaluation microVM reuses the checkout and the isolation already built for the hidden tests.

## Alternatives considered

- Treating every repository finding as a candidate regression, or comparing totals alone: rejected.
- Subjective model-based judging: deferred while the focus is deterministic measurement.
- Installing the tools into the environment's Python: rejected, because it could change the packages the hidden tests run with.
- A separate analysis microVM: rejected. It would rebuild the same checkout for no isolation gain.
- Latest tool versions: rejected. Formatter output changes between versions, so a patch could be penalised for the tool's version rather than for its own code.

## Consequences

### Benefits

Reviewers can attribute changes to the submitted implementation and inspect individual regressions even when the repository has existing violations.

### Costs and limitations

- Matching diagnostics across moved lines is imperfect: a patch that edits a line with an existing finding and changes its message can count it as new.
- A new quality image is built for each combination of environment and pins.
- Duplicate detection only compares a touched file with the modules in its own directory.
- pylint's docstring stripping is turned off, because it misreads some files (a line starting with `"""` that closes another string), so duplicated docstrings count.

## Security and evaluation integrity

- The analyzers run inside the evaluation boundary, as the unprivileged user, with no network.
- Every tool runs in check-only mode, so nothing alters the candidate before the tests.
- None of the tools imports or runs the code it reads.
- The analysis output comes from a microVM that holds candidate code. The host caps its size and the number of findings, and keeps only validated fields.
- Version pins read from `.pre-commit-config.yaml` must look like version numbers before they reach `pip`, and pip installs nothing uploaded after the cutoff.
- An analyzer failure is recorded as `error` or `not_run` with its reason, never as a clean result.

Docs conventions (blacken-docs) are not checked. Only `django/**/*.py` changes are graded (ADR-0007, ADR-0008), so a patch to `docs/` never reaches the analysis.

## Open questions

None at present.

## Related decisions

- [ADR-0008 — Validate submissions and extract permitted changes](0008-submission-validation-and-extraction.md)
- [ADR-0009 — Rebuild the candidate in an independent environment](0009-independent-evaluation-environment.md)
- [ADR-0010 — Evaluate functional behavior before and after hidden tests](0010-deterministic-functional-evaluation.md)
- [ADR-0012 — Separate observations from scoring](0012-observation-and-scoring-separation.md)
