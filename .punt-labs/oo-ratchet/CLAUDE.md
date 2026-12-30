# oo-ratchet

`oo-ratchet` runs quality gates over a Python package in this repository. A gate
is a ratchet: it compares your change with a recorded baseline or a base commit
and fails if quality got worse.

## State files

`.punt-labs/oo-ratchet/` holds the baselines and audit logs. Never edit them by
hand. The gates' `update`, `rebaseline` and `relax` commands write them.

## Before a commit

If the Makefile has `check-*` targets, run those (`make check` when it runs
them). Otherwise run these, where `SRC` is the package directory:

```bash
oo-ratchet oo check SRC
oo-ratchet coupling check SRC
oo-ratchet suppressions check SRC
oo-ratchet layers check SRC
oo-ratchet design check SRC --base-ref origin/main
oo-ratchet goal show SRC
```

Run the gates the repository has adopted: `oo-ratchet status SRC` shows which have a
baseline.

## When a gate fails

A regression names the file, the metric, the baseline value and the current
value. Fix the code. Do not run `relax` or `rebaseline` unless the repository
owner tells you to.

## After scores move

```bash
oo-ratchet oo update SRC
oo-ratchet coupling update SRC
```

Commit the rewritten baseline and audit files with the source change.

## Reference

- `oo-ratchet -h`, `oo-ratchet <noun> -h`, `oo-ratchet <noun> <verb> -h`
- <https://github.com/punt-labs/python-oo-ratchet/blob/main/docs/REFERENCE.md>
- <https://github.com/punt-labs/python-oo-ratchet/blob/main/docs/CONFIGURING.md>

## Claude Code slash commands

With the plugin installed: `/oo-ratchet:setup`, `/oo-ratchet:check`,
`/oo-ratchet:update`, `/oo-ratchet:status`, `/oo-ratchet:goal`,
`/oo-ratchet:advise`, `/oo-ratchet:improve`, `/oo-ratchet:summary`, `/oo-ratchet:enable`, `/oo-ratchet:disable`.
