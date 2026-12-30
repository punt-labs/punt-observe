# punt-observe

Shared diagnostics and telemetry for Punt Labs Python applications. Python 3.13+,
POSIX only (Linux and macOS). Follow punt-kit standards.

## Quality gate

Run `make check` (lint, strict mypy + pyright, tests, oo-ratchet gates).

Keep the `domain` ring in `[tool.oo-ratchet.layers]` as large as possible and the
other rings small: when refactoring, move decisions that need no IO into it.

`make build` validates
wheel and sdist, `make smoke` verifies an installed wheel, `make coverage`
reports line and branch coverage, and `make docs` runs markdownlint. Use `uv`,
the committed lockfile and `src/` layout. See [TESTING.md](TESTING.md) for CI
tiers, budgets, required checks, and SLSA Build L2 release provenance.

## Architecture

`logging` owns entry-point dictConfig, final-record redaction, private regular
files and flock-serialized multi-process rotation. Libraries never configure logs.
`telemetry` validates versioned schemas before private OTel providers. Exporters
are configuration, never imported by tool instrumentation. Resources never use
environment/host detectors. Local SQLite is private and retention-bounded;
network export requires explicit config consent. Disabled means no store/thread.

See DESIGN.md for binding choices. Never log content or rejected telemetry values.
Public API docstrings follow PEP 257 and Google style; module docstrings everywhere.

## Tracking

Linear team **PL** is the tracker of record. Do not initialize a separate tracker.
@.punt-labs/oo-ratchet/CLAUDE.md
