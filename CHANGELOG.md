# Changelog

## [Unreleased]

## [0.2.0] - 2027-01-01

- **Breaking:** a private file can no longer be reached through a symlink below
  your home or temporary directory (or `/`, for paths outside both), and `/tmp`
  and `/var/tmp` are no longer exceptions. Outside `~/.punt-labs`, a directory
  that other users can write to is refused instead of tightened.
- Breaking for subclasses only: `LogRedactor` is now an object, not a class, so
  it can no longer be subclassed or used as a type. Calls such as
  `LogRedactor.settle(text)` are unchanged. `Telemetry` takes its arguments in
  `__new__`, so a subclass that passes them to `super().__init__` now fails.
- **Breaking:** the `punt_observe.logging.log_form` module is gone. Call
  `LogRedactor.url_form(urlsplit(url))` for `LogForm.of(...)`.
- **Breaking:** `PrivateFileHandler` takes an `AtomicAppendLog`, not a path, and
  has no public `sink` attribute.
- Keep a whole export batch when an integer passes signed 64 bits: metric totals
  that wide are exported as floating point. Integer attributes, including integer
  durations, and schema versions past the range are refused, so a refused
  attribute value no longer reaches logs. Integer bounds that admit nothing in
  the range are rejected when the schema is declared.
- Report an integer too large for a float, given as a duration or a
  measurement, as out of range instead of as an internal telemetry failure.
- Refuse caller-defined attribute types: `SignalSchema` raises `ValueError` for
  any attribute spec that is not exactly one of the built-in types, subclasses
  included. The built-in classes are marked `@final`, except `IntAttr`, which
  `CountAttr`, `SizeAttr` and `LengthAttr` extend.
- Refuse subclasses of `SignalSchema`: `SchemaRegistry` raises `ValueError`, and
  `open_telemetry` given one leaves telemetry off with an
  `initialization_failed` warning.
- Match exact types by identity: a class whose metaclass compares equal to
  everything no longer passes as a built-in attribute type, enum container or
  number.
- Count each measurement once across `fork`: a child no longer exports the
  counter and histogram points its parent had not yet written.
- Fix forked processes: a grandchild's `fork` no longer deadlocks, a failed
  metric setup no longer shuts the exporter down, reader threads no longer pile up
  across nested forks, an SDK lock held at `fork` no longer blocks the child,
  and a child that records nothing still shuts its metric
  exporter down.
- Move internal telemetry names: the public classes and `open_telemetry` are
  imported from `punt_observe.telemetry` (implemented in `telemetry.facade`),
  and `telemetry.config.resolve` is now `TelemetryConfig.under`.
- Wait up to 8 seconds for other processes while setting up the local telemetry
  store, instead of turning telemetry off when processes start together.
- Adopt the Punt Labs CI standard: add PR-only concurrency cancellation,
  installed-wheel PR smoke, fail-closed `CI Gate` aggregate, `docs.yml`
  markdownlint workflow, daily `nightly.yml` with unchanged-main skip and
  coverage/Biff alerts, multi-OS candidate and post-release PyPI smoke in
  `release.yml`, and `TESTING.md` documenting budgets and SLSA Build L2 target.
- Record configured process roles in durable logs and enforce the full 64 KiB
  record limit on direct appends, including the newline.
- Reject unsafe backup files at startup without blocking; report rotation
  permission failures without recursively logging or exposing paths.
- Keep collector errors and optional OpenTelemetry self-metrics out of
  consumer diagnostics and telemetry; report dropped batches with rate-limited,
  metadata-only warnings.

## [0.1.1] - 2026-11-22

- Preserve surrounding and trailing prose punctuation when redacting URL query
  values, including values followed by question marks.
- Add end-to-end regression coverage for home prefixes before raw and escaped
  message controls in formatted diagnostics and atomic appends, preserving longer
  sibling path components.
- Replace environment, account and resolved home-directory prefixes with `~` in
  final diagnostics and raw atomic appends, including bootstrap crash logs.
- Mask bare bearer credentials in formatted diagnostics before writing logs.

## [0.1.0] - 2026-11-20

- Add a tag-triggered, smoke-gated TestPyPI and PyPI trusted publishing workflow.
- Defer shutdown's registry and pruning locks to its bounded worker and make
  diagnostic rate limiting reentrant, avoiding signal-handler shutdown deadlocks.
- Publish exit work before starting its worker and reject activation after exit
  begins, preventing missed flushes and stranded exit workers during registration.
- Force-flush metrics and queued spans/events at shutdown; flush pending providers
  on normal process exit through one failure-isolated, two-second-total atexit
  registry. Explicit shutdown cancels exit work; forked children opt in only after
  emitting. Default SIGTERM still requires a daemon-owned graceful lifecycle.
- Share one weak, live-instance fork registry for punt-observe and remove instances
  at shutdown; OpenTelemetry's own per-instance fork callbacks remain unchanged.
- Preserve SQLite shared-memory locks during concurrent telemetry export by
  securing sidecars only before connecting.
- Keep active logs and rotated backups within the byte cap under concurrent
  writers, preserving whole records and allowing only individual oversized records.
- Prune and incrementally vacuum idle local telemetry hourly on an interruptible
  daemon, with failure-isolated maintenance and bounded facade shutdown.
- Add private multi-process diagnostics with final-record URL and credential redaction.
- Add schema-validated private OpenTelemetry spans, events, counters and histograms.
- Add private SQLite retention, atomic per-install identifier salts and opt-in OTLP.
