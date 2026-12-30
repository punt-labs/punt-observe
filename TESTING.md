# Testing and CI

`punt-observe` follows the Punt Labs
[CI standard](https://github.com/punt-labs/punt-kit/blob/main/standards/ci.md),
[testing standard](https://github.com/punt-labs/punt-kit/blob/main/standards/testing.md),
and [GitHub Actions CI rules](https://github.com/punt-labs/punt-kit/blob/main/lang-rules/yaml/github-actions-ci.md).
This file records how each tier, platform leg, test kind, and release gate
applies here, plus active deviations.

## Supported platforms and install channels

- **Platforms:** Linux (`ubuntu-latest`) and macOS (`macos-latest`), Python 3.13+
  (POSIX only; Windows is not supported per [DESIGN.md](DESIGN.md) ADR-005).
- **Install channels:** PyPI (`punt-observe` and `punt-observe[otlp]`). The
  package ships no executable and no standalone installer script (`install.sh`).

## Triggers and budgets

| Tier | Workflow / command | Runner | Budget | Blocking behavior |
| --- | --- | --- | --- | --- |
| Local quality gate | `make check`, `make build`, `make docs` (requires `markdownlint-cli2` or `npx`) | Local | <3 min | Run before every commit and PR |
| PR | `ci.yml` (`check` on Linux + macOS, `gitleaks`, fail-closed `CI Gate`) and `docs.yml` (`docs`) | `ubuntu-latest`, `macos-latest` | Target <5 min, max 10 min wall clock (`check` timeout 10 min; `gitleaks`, `docs`, `CI Gate` 5 min) | `CI Gate` and `docs` block merge |
| Merge to main | Same `ci.yml` and `docs.yml` workflows (never cancelled on `main`) | `ubuntu-latest`, `macos-latest` | Same as PR | Red `main` is repaired or reverted before unrelated merges (CI-11) |
| Nightly | `nightly.yml` (daily `17 8 * * *` UTC + `workflow_dispatch`); skips matrix when `main` matches the last successful Nightly SHA | `ubuntu-latest`, `macos-latest` | 30 min job timeout (<1 h wall clock) | Biff alert to `jmf-pobox` on failure; not a PR check |
| Release candidate | `release.yml`: `build` -> `check-tag` -> `smoke` (Linux + macOS) -> `testpypi` -> `install-verify` | `ubuntu-latest`, `macos-latest` | 10 min candidate smoke timeout; 15 min TestPyPI propagation/verify timeout | Blocks `pypi` publication |
| Post-release | `release.yml`: `published-smoke` (Linux + macOS) after `pypi` | `ubuntu-latest`, `macos-latest` | <2 min per run (5 min timeout including PyPI CDN propagation retries) | Fails release verification; cannot undo publication |

**Slowest required PR leg:** `check (macos-latest)` (~40–60 s wall clock for
`uv sync --frozen --no-build --extra otlp`, `make check`, `make build`, and `make smoke`, excluding
runner queue time). Both `ubuntu-latest` and `macos-latest` run in parallel with
`fail-fast: false`.

CI and Nightly run `uv sync --frozen --no-build --extra otlp`. Without the extra the tests that need
an OTLP exporter or collector skip, locally too.

## Ratchet gates

`make check` runs the `oo-ratchet` gates for object design, coupling, lint and
type suppressions, and layer imports, plus the gap counts in
`[tool.oo-ratchet.goal]`. On a PR, CI also compares each gate with the merge
base, so no score may get worse.

## Required status checks

The `main` branch protection ruleset requires two checks with no path filters:

- **`CI Gate`** (`ci.yml` `ci-gate` job): runs with `if: always()` after
  `check` (Linux + macOS) and `gitleaks`, and fails unless every required leg
  has result `success` (fail-closed per CI-7 and CI-8).
- **`docs`** (`docs.yml` `docs` job): runs `markdownlint-cli2` over `**/*.md`.

## Test kinds

| Kind | Selector | Applies |
| --- | --- | --- |
| Unit and component | `make test` (`uv run pytest`) | Yes. Redaction oracle, Hypothesis property tests, schema validation, SQLite store, OTLP privacy. |
| Subprocess | Part of `make test` (`test_exit_flush.py`, `test_fork_lifecycle.py`, `test_fork_metrics.py`, `test_shared_fork_hook.py`, `test_sqlite_concurrency.py`) and `make smoke` | Yes. Exercises real forked children and multi-process SQLite/flock contention in isolated temp directories. |
| End-to-end | `make smoke` (`smoke/run_package.py`) | Yes. Installs the exact built wheel (+ `otlp` extra) into a clean venv and drives logging, telemetry, fork, pruning, off switches, concurrency, and loopback OTLP protobuf export. |
| Domain | `tests/test_smoke_gates.py`, `tests/test_release_verification.py`, `tests/test_ci_workflows.py` | Yes. Verifies smoke gate failure modes, registry SHA-256 verification, and workflow contracts. |
| Live | — | Does not apply. `punt-observe` is a local library with no external provider APIs; OTLP export is verified against a local loopback HTTP collector. |
| Agent | — | Does not apply. `punt-observe` ships no Claude Code plugin or MCP server. |

## Coverage

`make coverage` and `make coverage-ci` measure line and branch coverage of
`punt_observe` (`[tool.coverage.run]` with `branch = true` and
`patch = ["subprocess"]`) over the credential-free `pytest` suite. `smoke/` and
subprocesses launched from isolated clean venvs without `coverage` installed
are not instrumented and are excluded from the report. `nightly.yml` uploads
`coverage-<os>-<sha>` (`coverage.xml`) for 30 days.

## Release provenance target

**Target:** [SLSA](https://slsa.dev/spec/v1.0/levels) Build L2 (within the org
L1–L2 range per CI-14).

- Build runs on hosted GitHub Actions (`release.yml` `build` job) with pinned
  action commit SHAs and minimal per-job permissions.
- The exact `dist/` artifact is carried forward via workflow artifacts to
  candidate smoke, TestPyPI, and production PyPI without rebuilding.
- Publication uses OIDC trusted publishing (`pypa/gh-action-pypi-publish`) with
  PEP 740 digital attestations on PyPI.

## Deviations

| Clause | Scope | Reason | Owner | Expiry |
| --- | --- | --- | --- | --- |
| TST-1 | Local pre-commit / pre-push hooks | No `.githooks/` wrapper is installed yet; local `make check` and `gitleaks` are run manually before push while CI enforces both on every PR. | `jmf-pobox` | 2026-12-31 |
| TST-2 | Subprocess selector | Subprocess tests run inside the default `pytest` suite; there is no separate pytest marker to select them alone. | `jmf-pobox` | 2026-12-31 |
