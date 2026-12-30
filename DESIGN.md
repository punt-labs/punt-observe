# Design decisions

Binding input: `punt-observe-design.md`, implementing punt-kit LOG-1–16,
TEL-1–10 and PY-LOG-1–9. Python 3.13+, MIT, Linux and macOS.

## ADR-001: Private providers, never globals

Use private SDK TracerProvider and MeterProvider instances with explicit
Resource attributes. Never set application-global providers, call Resource.create,
or run host/environment detectors. This keeps host identities and arbitrary
OTEL_RESOURCE_ATTRIBUTES outside payloads and avoids changing embedding applications.

## ADR-002: Validate before OTel

Versioned allowlists, closed enums, numeric ranges and typed derived hashes gate
all calls before OTel. No free text, exception recording, status descriptions or
unvalidated resource attributes. Span outcomes are schema-declared ok/error enums.
Rejected events are dropped and reported with fixed, rate-limited reason codes.
The set of attribute types is closed: SignalSchema accepts only the built-in
classes, matched by exact type, and refuses subclasses at declaration. A
caller-defined type could override validation and let free text reach OTel.
SchemaRegistry likewise accepts only SignalSchema itself, because a subclass
could skip the checks made at declaration.
Integer attributes past signed 64 bits are refused, although SQLite could store
them, because OTLP cannot carry them. Metric totals past that range export as
floating point, so one large total does not lose its batch.

## ADR-003: Atomically link the install salt

Write 32 random bytes into a private same-directory temporary file, fsync it,
then link to telemetry.salt without replacement. A racing loser reads the winner.
Use HMAC-SHA256 truncated to 128 bits; never store raw IDs or salt in telemetry.

## ADR-004: SQLite incremental vacuum

Precreate private files before connecting. Writes use busy_timeout=2000, the
exporters' flush budget. Store setup retries SQLITE_BUSY for up to 8 seconds:
SQLite refuses the switch to WAL without waiting, and giving up turns telemetry
off for the process. The cost is that a store locked for good delays startup by
8 seconds. Use WAL, auto_vacuum=INCREMENTAL, user_version=1, startup/hourly export-triggered pruning,
and independent hourly maintenance so idle daemons also enforce retention. The
provider bundle owns an interruptible daemon only when it owns a local store;
the worker interval is injectable for tests. Each maintenance pass uses the same
prune and incremental-vacuum operation, reclaiming storage rather than just rows.
Failures emit only the existing rate-limited metadata diagnostic and do not end
the schedule. Disabled capture and network-only export create no pruning worker.
Retain 90 days by default; supported range is 1–3650 days, never unlimited.

## ADR-005: POSIX-only append protocol

Port vox's O_APPEND plus stable flock rotation lock and reopen every append.
Windows is not supported: no unsafe lock-free fallback. Port quarry's authority mask,
log form and final-record redaction semantics, with a byte cap applied after escaping.
The formatter indents traceback continuations; durable sink escapes those to one
physical line. Creation uses 0600, directory 0700, O_NOFOLLOW and fd tightening.

## ADR-006: Bounded shutdown and optional network export

BatchSpanProcessor bounds pending spans at 2048. Private metric readers bound
export time; facade shutdown bounds its wait even for a misbehaving exporter.
A timed-out exporter may finish on its daemon worker; it never stalls the tool.
Shutdown explicitly force-flushes the metric reader and span processor before
closing storage, sharing the caller's remaining time budget across flushes.
After the first valid signal, a single process-wide atexit registry retains
pending providers even if a main-local facade is collected. Each pending provider
prestarts a daemon for exit cleanup: Python 3.13 cannot start threads at atexit.
All exit daemons are requested together and share a total wait of at most two
seconds, so a failing or stuck exporter cannot block other providers or exit.
Explicit shutdown removes its exit work. The shared fork hook discards parent
exit work and synchronization; child providers opt in only after a child signal.
No signal handlers are installed. Default-disposition SIGTERM (including a server
restoring and re-raising it), SIGKILL and os._exit bypass atexit. Daemons must
translate SIGTERM into normal Python unwinding or explicitly shut down before
re-raising the signal; atexit alone cannot make abrupt termination durable.
Shutdown defers lock-taking cleanup to its daemon worker so a signal handler
cannot synchronously re-enter a lock held by the interrupted thread. Diagnostic
rate limiting uses a reentrant lock for the thread-start failure fallback.
The shutdown worker cancels scheduled pruning before flushing. In-flight maintenance is joined
by the bounded facade's shutdown worker before closing the shared store; a stuck
maintenance pass may finish later on its daemon, without extending caller waits.
OTLP is lazily imported and requires config consent; missing extra falls back local.
Exporter injection is an optional config factory for deterministic no-network tests.

## ADR-007: Layer rings follow intent, with a large domain

Each module's ring in `[tool.oo-ratchet.layers]` states what the module is meant
to be, not what it imports today. Domain holds decisions that need no IO,
including the redaction rules and the telemetry off-switch and consent rules.
`telemetry.api` is application. Imports that break a ring are recorded in the
layers baseline, which may only shrink.

Rejected: assigning each module the ring its current imports allow. It reports no
violations and freezes redaction and consent logic in adapters.

## ADR-008: Instrumentation reaches the process through a Host interface

**Status:** Accepted.

`telemetry.api.Observer` decides what is captured and asks a `Host` for the
environment, the private providers, fork registration, diagnostics and hashing.
`telemetry.facade.Telemetry` binds the `Host` for this process and is the public
class. The capture decisions therefore run in tests against a fake host, and no
import crosses a layer ring.

**Rejected:** treating `api` as an adapter, which hides the imports from the
layers check and leaves the off switches testable only through the process
environment.

## ADR-009: Pending metrics belong to the process that recorded them

**Status:** Accepted.

A forked child inherits the parent's unexported counter and histogram totals.
The metric exporter wrapper and the reader's timer remember the process that
built them and do nothing in any other. The child builds its own meter provider
and reader on first use, under a lock replaced at fork, and never once shutdown
has begun. Cached instruments are dropped with the old pipeline. The exporter
belongs to the provider bundle: a failed build leaves it open, and a child that
built no pipeline still shuts it down. Providers stay registered for fork until
their metric provider has shut down.

Import `concurrent.futures.thread` with the providers: the SDK otherwise imports
it inside a fork hook, and a grandchild deadlocks in `os.fork`.

A fork can copy an SDK lock while another thread holds it. The fork hook replaces
two in the child:

- `MeterProvider._all_metric_readers_lock`, shared by every `MeterProvider`. SDK
  1.39 never replaces it, and newer SDKs do only from the hook of a provider still
  alive.
- `opentelemetry.sdk.resources._service_instance_id_lock`, which exists from SDK
  1.43. From 1.44 the fork hook of every provider takes it. The SDK never
  replaces it.

A test fails if the SDK renames either. A lock missing from a version that should
have it is named in one warning when the process first opens telemetry, after the
application has had the chance to configure logging.

Not covered: a provider the host application builds before it imports
`punt_observe.telemetry`. Its fork hook runs before ours, so it can still hang in `os.fork`
on a held service instance id lock. Import `punt_observe.telemetry` first.

The timer override relies on the SDK's private `_ticker`; the nested-fork test
fails if the SDK renames it.

**Rejected:** flushing before fork, which does store or network IO inside every
fork. Draining the inherited provider in the child, which takes SDK locks that
another parent thread may have held at the fork. Building the new provider in
the fork hook, which starts a thread and SDK objects in every fork.
