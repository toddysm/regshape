# Library telemetry

<!-- doc-type: reference -->

Import telemetry from `regshape.libs.decorators`. It does not import Click or
the command-line interface (CLI); Python callers do not need a command context.
The package still installs Click for its CLI.

## Managed telemetry scopes

`telemetry_session(config)` returns a synchronous context manager that activates
the supplied `TelemetryConfig` and returns that same configuration on entry.
Decorated operations inside the scope use it automatically:

```python
from regshape.libs.decorators import TelemetryConfig, telemetry_session, track_time


@track_time
def operation() -> int:
    """Run one operation whose duration is recorded by the library."""
    return 42


config = TelemetryConfig(
    time_methods_enabled=True,
    output_format="json",
    log_file_path="telemetry.log",
)
with telemetry_session(config):
    result = operation()
print(result)
```

This prints `42` to stdout. Timing goes to stderr by default and is also
appended to `telemetry.log` as a JSON method event. Set `output` to a writable
text stream to redirect diagnostics; its lifetime remains yours.

On every exit, the session flushes any remaining timings and enabled metrics,
closes its owned log, and by default restores the previous active configuration. Nested
sessions therefore return to their parent's configuration. Timings already
consumed by `track_scenario` are not repeated. Final flushing uses the owning
session's configuration even when a nested scope retains another configuration.

- If `log_file_path` is set and `log_file` is `None`, the session opens the
  path in append mode. The parent directory must exist. On cleanup it closes
  this stream and retains its closed handle on `config.log_file` for outer
  cleanup inspection. Use a fresh configuration or reset `log_file` to `None`
  before opening another owned-file session with the same configuration.
- If you supply `log_file`, it is borrowed, not closed; `log_file_path` is not
  opened. The primary `output` stream is also never closed by the session.
- A closed `log_file`, whether borrowed or retained from a previous session,
  raises `ValueError` on entry, before the operation runs or configuration
  becomes active. Supply an open stream or reset `log_file` to `None` first.
- A log-open error propagates before the configuration becomes active.
- Operation errors, including cancellation/exit exceptions, propagate after
  cleanup. Secondary flush/close failures are logged without replacing the
  original error. If only cleanup fails, its first error propagates.

## Manual configuration and CLI integration

`configure_telemetry(config)` only activates a configuration; it does not open
files or flush/close anything. `get_telemetry_config()` returns the active
configuration. Use `flush_telemetry()` when managing a scope manually.

For an outer diagnostic scope that must continue using the same configuration
after cleanup, pass `restore_config=False` to `telemetry_session`. The supplied
configuration then remains active until explicitly replaced; log ownership and
final flushing are unchanged. Retention does **not** keep an owned log open.
Later telemetry output, including `flush_telemetry()` with queued data, raises
`ValueError` if it writes to that closed log. Primary output may already have
been written, and a failed flush has already consumed its queued data.

Before emitting more telemetry, set `config.log_file = None` for primary-output-only
diagnostics, or supply an open caller-owned log stream. Clearing the handle does
not reopen `log_file_path` during a manual flush; entering a new session opens it
in append mode. The primary stream must also remain open.

The Click-only `telemetry_options` decorator lives in `regshape.cli.telemetry`,
not in the library. It maps the existing six
[telemetry options](../../specs/telemetry-enhancements.md#8-updated-cli-flags)
and root `--log-file` value into a library session. Option names, defaults,
output formats are unchanged; explicitly requested reporting and sole-report-failure
exit behavior extend the supported commands as described below. The adapter uses
`restore_config=False` for marked reporting commands so outer result/warning
scopes retain access to the command configuration after the owned log closes.
The outer report adapter restores the invoking library configuration after
deferred results, errors and reports, including early Click exits. Unmarked
commands use the library session's normal context restoration.

The additional leaf flag `--unsafe-urls` selects
`TelemetryConfig(url_redaction="unsafe")` and a matching collector mode.
It has no alias or environment/persistent default and enables neither debug,
logging nor new report coverage. Verbosity zero suppresses it. Direct debug
formatters accept the same keyword-only `url_redaction="safe"` setting.
Unsafe mode preserves all observed URL components in diagnostics and enabled
logs, but leaves body, opaque header/attribute/parameter, filesystem-label and
exception protections active. Warnings precede unsafe capture/output. An explicit
short warning write raises `OSError` and stops delivery; borrowed streams returning
`None` instead of a character count promise complete acceptance.
Workers wait for the caller's warning and private-directory notice writes and
flushes to succeed before acquiring or writing credential-bearing report storage.
Caller callbacks that re-enter the same pending warning state raise `RuntimeError`
instead of blocking the worker's acknowledgment.
Ordinary configuration copies have independent warning lifetimes; only the
coordinator explicitly shares a warning with workers in the same invocation.
Safe transport middleware logs retain their logger-controlled behavior even at
telemetry verbosity zero; only unsafe logging is suppressed at that verbosity.
Worker text and structured logs cross the existing bounded queue in pieces,
without shortening URLs; complete structured entries are reconstructed only on
the invoking thread. Explicit unsafe library capture/export at verbosity zero
raises `ValueError` rather than suppressing mandatory credential warnings.
Retained report scopes recheck this before each URL observation; a new telemetry
invocation receives its own warning before those scopes can persist new URLs.
See [unsafe Python usage and targeted orphan cleanup](request-reports.md#explicit-unsafe-url-diagnosis).

### Safe debug metadata and operation errors

`--debug-calls` text/JSON output, its log-file copy, direct library formatters
and middleware logs share the library URL/header policy. This intentionally
reduces legacy debug detail, even without request reporting:

- Relative `Location`, `Content-Location` and `Link` targets become
  `<redacted:unclassified>` when no actual prepared request URL is supplied.
  Debug formatters supply the actual request URL as the base, and accept optional
  keyword-only `url_context: ReportURLContext | None = None`. The debug decorator
  borrows existing report provenance for its authorized dispatch; without public
  provenance, paths remain conservative. Middleware does not guess an origin for
  relative request targets. After redirects, the debug decorator takes URL,
  method, headers and request length from the same final prepared request.
- Absolute targets retain their origin but unproven path/query components
  receive reason-bearing markers. Upload session paths are not public evidence.
- `Link` keeps only the finite public `rel` values `next`, `prev`, `first` and
  `last`; unknown extension names and values are omitted.
- `WWW-Authenticate` retains a recognized scheme and sanitized realm.
  Unsafe mode discloses HTTP/HTTPS URL-valued realms, not opaque realm labels.
  `service`/`scope` values without matching public authentication context are
  redacted, and other attributes, including `error`, are omitted.
- Other header values retain only validated Host, media types, Content-Length,
  Range/Content-Range, Docker-Content-Digest, Docker-Distribution-API-Version,
  Date and Retry-After metadata. Unknown values are `<redacted:unclassified>`.
  Content-Type keeps only `charset=utf-8` or `charset=us-ascii`; Accept keeps
  only a valid `q` from 0 to 1 with at most three fractional digits. All other
  parameter names and values are omitted, including syntactically valid
  extensions. Malformed structured values are redacted wholly. Requests-supported
  byte-valued headers undergo the same validation after Latin-1 decoding,
  without modifying the headers sent on the wire.
- Raw response previews and unstructured reason phrases are suppressed at every
  verbosity. JSON retains `body_preview: null` and an empty `reason`; already
  available byte sizes, status and elapsed time remain. The decorator never
  reads response content for diagnostics. Authentication keeps its stronger
  whole-header/body suppression, including a zero debug body size and omission
  of synthesized request Content-Length/JSON request-length diagnostics.

Increasing telemetry verbosity does not restore discarded header values.
The direct text/JSON formatters retain `reason` and `verbosity` arguments for
call compatibility but ignore them.
This is safe metadata selection, **not arbitrary payload scrubbing**. Functional
command output and artifact bytes are unchanged and can still contain secrets.
See the
[request-report privacy contract](request-reports.md#privacy-limits-and-compatibility).

Registry operation errors retain their exception class, HTTP status and
recognized Open Container Initiative (OCI) error code, but omit server prose,
response-text fallbacks, unvalidated resource context and upload session IDs.
For example, an upload rejection can say
`Upload session not found : HTTP 404; BLOB_UPLOAD_UNKNOWN`, not the private
session or an echoed signed URL. Existing error-body read failures still take
precedence over HTTP rejection; transport failures retain their Requests class
without raw request/response fields or raw exception chains, including bounded,
pooled full-blob and ranged-blob error-body reads. Existing read limits and retry
budgets remain unchanged. Unknown/vendor
error codes are not disclosed.

Token-request transport failures use exactly
`Authentication token request failed: connection error.`,
`Authentication token request failed: timeout.`, or
`Authentication token request failed: request error.` Authentication errors and
logs do not retain raw realms or Requests details; pooled-download connection/
timeout failures keep their retryable Requests classes and the existing fixed
`Download token transport failed` message. A failed Azure Container Registry
refresh fallback still retains the original GET rejection, including malformed
redirects. Token request-parser failures use the fixed request-error message;
rejected realms and token issuance metadata do not retain raw parser chains.
CLI handlers classify
raw Requests errors rather than printing their original message; their error
exits also discard active exception context rather than exposing it through
`SystemExit`.

### Automatic command-line request reports

The heading is retained for existing links; reports now require explicit opt-in.

With `--request-report`, supported leaves print a plain-text **Pull request report** or
**Push request report** on stderr: `artifact pull`, `config get`, `layer get`,
`blob get`, `manifest get`, `manifest put`, `layout push`, `docker push`,
`blob upload`, and `blob mount`. Without that flag they acquire no collector and
neither collect, export nor log reports, including noninteractive invocations.
This replaces automatic reports in earlier 0.2 development builds; add the flag
to scripts that need them. Independent timing/debug/metrics remain opt-in.

- `--telemetry-verbosity 0` (or `-tv 0`) suppresses collection and output without
  acquiring report storage.
- `--telemetry-format json` emits one consolidated, schema-versioned
  `request_report` event per opted-in library invocation instead of text. It does not
  change command-result JSON or raw payloads on stdout.
- `--no-progress`, result `--json`, and nonterminal stderr suppress animation,
  **not** an opted-in report. Local-only `layout push --dry-run --request-report` reports zero actual
  requests without constructing a registry client. Layout push reports include
  the library-sanitized supplied source path, matching the library entry point.
- Root `--log-file PATH` appends an explicitly requested report in the selected format;
  neither the path nor the format enables reporting. Existing
  telemetry closes its log before result/warning delivery; the report adapter
  then opens the same path in append mode for report delivery and closes only
  that owned handle. A failed telemetry log is not reopened.
  Manifest and blob transfers reject logs that alias download outputs or upload
  source files (including hard links and symlinks) before opening either file.
  Layout pushes (including dry runs) require logs outside the source directory;
  existing outside log files must have exactly one hard link. Ambiguous
  multiply-linked logs fail closed rather than scanning the entire source graph.
  Archive sources use the same file-alias guard as other uploads.
- `--time-methods`, `--time-scenarios`, `--debug-calls`, and `--metrics` remain
  independently opt-in. All six common telemetry controls are also available
  on `docker push`.

Storage is acquired lazily at the first explicit library operation scope, so
preflight-only failures retain their command errors without allocating a
collector. The SDK's `request_report_factory` supports the same caller-owned
lazy acquisition; an explicit `request_report_collector` takes precedence.
First acquisition is serialized per configuration, including copied worker
contexts; factory callbacks must not recursively establish reporting scopes.
Secure report storage currently requires native Linux/macOS filesystem
primitives. Other platforms fail explicitly instead of producing an unverified
report; omit `--request-report` for commands otherwise supported there. This does not bypass
separate native-filesystem requirements of artifact and layout operations.

The SDK records session flush/owned-log close failures in
`TelemetryConfig.cleanup_failed`, including secondary failures suppressed by a
primary operation error. A successful session entry resets that status. The
command adapter uses it to avoid reopening failed logs. Collection errors first
discovered during export also make an otherwise successful command exit nonzero;
spool-read failures do not mark healthy diagnostic sinks as failed.
Nested warning/report coordinators share failed-destination state, including
distinct standard-output/error descriptors that alias the same pipe. The report
coordinator also tracks result writes/flushes for commands without a warning
coordinator. Aliased proxies share failure state immediately, so even scenario
telemetry emitted before the outer command exits cannot retry a failed destination.
Progress cleanup likewise cannot repaint a final failed row on a known failed
terminal; its original exception and resource cleanup are preserved without
further destination writes or flushes.

Reports follow settled library operations, progress and telemetry finalization,
then command results/errors and deferred download warnings. Authentication,
ordered assets, descriptor occurrences, repeated attempts and redirect hops come
from the library model. Full method names and known digests are retained; terminal
controls are escaped. Durations use seconds with microsecond precision;
unavailable facts say `Unknown`, not zero. Remote activity and whole-operation
elapsed time have different boundaries; cumulative chain times are not sums
of overlapping intervals.

A sole collection, export or report-cleanup failure exits nonzero, even after a
successful operation. Published downloads and acknowledged pushes are **not
rolled back**: check the operation result and verify uncertain publication before
retrying. A primary operation error or cancellation retains precedence.
An otherwise successful command whose final stdout flush fails also exits
nonzero, with a result-output diagnostic rather than a report-export diagnostic;
available reports still reach healthy stderr and enabled logs.
Failed stdout buffers are guarded against a second flush during process shutdown.
Result tracking preserves Click's encoding adaptation and binary output, including
Unicode results on ASCII process streams; adapted buffer failures share the same
no-retry state. Borrowed text streams and binary buffers are never closed.
Broken report destinations are not retried. Reports contain sanitized diagnostic
metadata, not payloads, headers or raw exception messages; log retention remains
the caller's responsibility.

Integrated accounting/compatibility validation is delivered through
[#262](https://github.com/toddysm/regshape/issues/262). See the
[recorded validation and metadata-only resource measurements](request-report-validation.md);
owner performance/security acceptance and release readiness remain separate.
Passing tests or merged command integration do not imply release availability.

The dedicated [command reference](../cli/request-reports.md),
[workflow and recovery guide](../guides/request-reports.md), and
[collector/export/schema reference](request-reports.md) describe the final
user-facing contracts.

## Library request reports

`TelemetryConfig.request_report_collector` defaults to `None`. The opt-in
`RequestReportCollector` owns mode-selected metadata storage, not clients or output
streams. Inside an explicit report scope, the shared HTTP path observes actual
ordinary, legacy and pooled adapter dispatches, including token GET/POST calls,
authentication probes, retries and every automatic redirect hop. With the collector
configured, `pull_artifact`, `download_config`, `download_layer`, `get_blob`,
`get_blobs`, `get_manifest` and `download_manifest` establish operation scopes
automatically. Push entry points also establish scopes: `push_manifest`,
`push_layout`, `execute_layout_push`, `push_image`, blob upload facades and blob
mount facades. Direct Python reporting remains opt-in and never prints by itself.
See [the approved design](../../specs/request-reporting.md).

```python
import sys

from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, request_report_scope, telemetry_session,
)

with RequestReportCollector() as reports:
    config = TelemetryConfig(request_report_collector=reports)
    with telemetry_session(config):
        with request_report_scope("local preparation", "pull"):
            pass
    for report in reports.iter_reports():
        report.write_json(sys.stdout, indent=2)
```

This example intentionally produces a no-network report. Operations/observers
explicitly establish scopes and record facts; `telemetry_session` does not
finalize reports or close the collector. Nested operations aggregate once into
their parent; `collector.operation(..., independent=True)` starts an independent
report. Worker threads explicitly enter `scope.bind()` rather than relying on
implicit context inheritance. Drain workers before their owning scope exits;
an exited child rejects further observation/binding even while its parent is active.

The pooled coordinator explicitly carries the invocation's scope into its fresh
worker contexts; the existing pooled dispatch counters are not counted twice.

Within a scope, `RegistryClient` requests retain physical method, status/failure,
inclusive byte range, retry/authentication reason and redirect relationships.
Token requests and authentication probes use **Authentication**; an asset 401
remains an asset. Unknown asset names/kinds stay unknown until operation metadata
is supplied; the observer does not guess Layer or Config from a URL.
Requests' adapter-level authentication resends, including Digest, start a new
authentication attempt rather than a redirect hop.
Custom HTTP method tokens are retained verbatim without a reporting-only length
cap. Invalid byte-range annotations are omitted with a credential-safe warning;
the original header and server response remain unchanged. Both text and
Requests-supported byte-valued Range headers are parsed without rewriting them.
Transport-accepted status codes outside the report's 100-599 range remain
unchanged on the response; their report status is null with a credential-safe
warning, while header and body timing are still recorded. Raw URL length does
not add a reporting-only rejection: long queries and unproven paths are redacted
normally, and exact endpoint equality still uses the real query-independent path.

Timing starts at actual adapter dispatch, after the pooled slot wait.
`headers_s` ends before response hooks run; `full_response_s` ends at body EOF,
including caller backpressure. HEAD, 204, 304 and explicitly empty framed bodies
complete at headers. Early close/read errors retain elapsed time and an incomplete
body with null full-response duration. Redirect responses retain their own
timings; blocked targets never become dispatched rows or successful final
endpoints. Readers preserve Requests/urllib3 decoding and framing, count encoded
response bytes via the underlying reader, and never eagerly read or copy payloads.
Encoded-byte totals for chunked bodies remain conservatively unknown rather than
trusting urllib3 versions whose chunked readers do not update `tell()`. Native raw
cached-data access and connection draining retain their caching/error policies.
Version-optional raw JSON parsing also observes its reads; a parsing error after
EOF does not retroactively fail the completed transfer.
Empty framing uses urllib3's validated length, including equivalent zero-length
header spellings, without reading the stream.
An empty decoded prefix that still consumes encoded bytes is not treated as EOF.
Native reader progress is tracked independently of nullable totals, so legacy
chunked gzip header-only reads retain later consumption timing even when encoded
counts stay unknown; early close remains incomplete. Genuine empty chunked EOF
still completes normally.
Captured dispatch, header and terminal timestamps precede report-store locking
and persistence. Unproven paths, including same-origin `/v2/` authentication and
redirect paths, remain redacted; an origin or path prefix is not operation metadata.
Upload counters count consumed source bytes where measurable, not acknowledged
remote storage; unknown counts remain null. Buffer-protocol upload bodies retain
their original zero-copy transport interface. Source replay and callback failures
remain owned by the existing upload path. Text streams keep native transport
encoding and an unknown byte count. Failed bodyless requests retain a known zero.
Closing an unfinished response while its owning consumer propagates an error or
cancellation retains that failure without modifying it. A later verification
error after response EOF does not turn a completed response into a failed read.
Authentication diagnostics omit response reason phrases as untrusted prose, in
addition to suppressing token payloads and challenge/redirect headers.
Unrepresentable redirect targets are omitted with a credential-safe warning;
the existing transport and response hooks still own redirect validation.

Instrumentation is installed only on fresh owned sessions/adapters. An explicit
reporting call with an unsupported borrowed adapter fails with
`RequestReportError("report_coverage")` before dispatch rather than mutating it
or claiming complete coverage. With reporting disabled, ordinary request behavior
is unchanged, except that ordinary authentication now also uses the shared debug/
metrics HTTP wrapper. Drain and close all streamed responses before scope exit.

Concurrent graph observers should consistently supply group `order` ordinals.
Shared digests use the earliest ordinal/label/kind, including for previously retained
calls and requests. Updating a previously unknown digest to an existing identity
merges references and detail indexes in batches of at most 256 records; provisional
observer handles remain usable for completion, retries and later references.
Declarations and updates merge stronger verification; later header metadata cannot
downgrade established verification or its provenance.
Ordinal-only changes need no detail rewrite, and iteration never materializes a sort.

The collector constructor accepts `max_spool_bytes=268435456` (256 MiB) and
`spool_dir=None` (the system temporary directory). A supplied parent must already
exist and satisfy the existing native private-namespace policy: Linux/macOS,
trusted effective user/administrators, no symlink path components or permissive
access-control lists, and no unprotected writable ancestors. Unsupported native
safety primitives fail with `RequestReportError` before collection. No insecure
or unbounded-memory fallback is used. Directory/file permissions are 0700/0600.
The on-disk database and reserved in-memory rollback-journal payload share the
ceiling; conservative pre-transaction reservation can exhaust the usable budget
before the nominal byte ceiling. The rollback reservation still covers every
existing database page rather than moving unbounded storage into memory.
SQLite uses `journal_mode=MEMORY` and `synchronous=OFF`: the private, ephemeral
spool supports transaction rollback but is not durable or recoverable after a
process crash. No per-observation journal file or durability synchronization is
needed. SQLite's 2 MiB page cache excludes the separately reserved journal and
allocator overhead; these limits do not cap total application memory.
Detail iteration uses pages of at most 256 safe or 32 unsafe records. Integrated elapsed/CPU and
peak-memory measurements are recorded in [validation evidence](request-report-validation.md);
acceptance of workload-specific budgets remains an owner decision.
Constant-size identity/accounting state is retained per top-level operation
until collector close, independently of detail-storage availability.

Completed reports expose immutable `operation`, `summary` and `collection`
records plus `iter_scopes()`, `iter_groups()`, `iter_calls()`, `iter_requests()`
and `iter_references(group_id)`. References are not materialized on group records.
Schema-2 JSON requires stored `url_redaction` (`"safe"` / `"unsafe"`) and
nullable fields; unknown values are `null`,
durations are finite nonnegative seconds at microsecond resolution, and actual
physical sequence is distinct from deterministic grouped display order. Export
streams references and requests, can be repeated before close, and never flushes
or closes the borrowed output. A sink exception propagates unchanged; short
writes raise `RequestReportError`.

Storage failure freezes detail but preserves invocation counters/clocks and marks
the report incomplete. Explicit operation-owned asset and verification totals
also survive; unavailable endpoint counts and request-byte totals remain `null`.
Requests timeout and connection exceptions retain the safe `TimeoutError` and
`ConnectionError` classifications rather than collapsing into `OSError`;
exception messages are never retained.
Iterator read failures also freeze collection, even when
their iteration/export exception is caught. Allocation cancellation releases
already-acquired resources and propagates unchanged.
Interrupted SQLite batches are rolled back before reuse; if rollback itself fails,
further detail reads/writes fail explicitly rather than exposing uncommitted rows.
Observer-write cancellation also marks collection incomplete and retains exact
missing-dispatch accounting before propagating the original cancellation.
Interrupted observer lookups likewise mark incomplete terminal metadata explicitly.
Cancellation while persisting scope completion still finalizes invocation accounting;
an existing operation exception takes precedence over that secondary cancellation.
Catch an operation exception **inside the collector's
lifetime** to inspect/export its report and then re-raise the same exception.
A sole collection error is raised on collector context exit, after in-lifetime
inspection is possible; it does not roll back remote mutations. Primary operation,
export or cancellation exceptions win over secondary collection/cleanup failures.
`close()` deletes only owned storage and destroys endpoint equality keys.
Reports and even already-started iterators become invalid after close.

Safe-mode metadata is sanitized before storage: no bodies, header values, raw
exception messages, URL credentials or fragments. Built-in semantic operations
and workers now carry independently known registry/authentication/storage
context, preserving proven resource paths and finite public query values.
Upload session suffixes, signing credentials and unclassified components receive
reason-bearing markers. A known asset grouping or a foreign `/v2/` path alone
does not authorize disclosure. Explicit unsafe mode instead retains every
observed URL component without disabling non-URL protections.
See the [current context contract](request-reports.md#url-context-for-explicit-observers),
[schema-2 consumer gate](request-reports.md#schema-version-2), and
[safe/unsafe examples](../guides/request-reports.md#recognize-retained-and-redacted-url-components).
Local/unrecognized source and destination locations are wholly redacted;
only validated registry references retain repository/tag/digest metadata.
Endpoint equality uses invocation-keyed fingerprints, not sanitized display
strings. Labels escape terminal control/bidirectional characters; oversized
retained metadata is rejected, never silently truncated. Discarded location
queries/fragments do not count toward the retained-label limit.
Unrepresentable observed platform labels do not abort a pull or publication.
They freeze detail collection with an explicit `report_coverage` failure; inspect
the incomplete report before collector exit, which raises `RequestReportError`.

Normal/error exit removes owned files. Abrupt process termination may leave a
private `.regshape-private-*` directory under the selected parent. After verifying
that its owning process has stopped and matching user ownership and marker
process-start identity, remove only the exact owned `report.sqlite`,
`report-owner.json` and now-empty directory. Live, ambiguous, symlinked or
foreign namespaces must not be deleted. See
[orphan identification and cleanup](request-reports.md#identify-and-clean-an-unsafe-orphan);
exports/log retention and credential revocation remain the caller's responsibility.

### Pull-side asset correlation

Pull reports retain one asset group per content address and every actual request,
including repeated reads, retries, redirects, discarded ranges and full-entity
restarts. Graph metadata supplies root/descendant index and manifest identities,
subjects, configuration references, zero-based layer/content ordinals and available
platform labels. Shared objects keep all incoming references. Image configuration
metadata distinguishes **Layer** from non-image **Content**; raw blob APIs use
**Blob** when no descriptor role is known. Component operations attribute only
the selected descriptor, not unrequested siblings or subjects.
Only internal manifest receivers inherit a declared asset. Callback-initiated
fetches have independent identities until actual digests reconcile, even when
they reuse a mutable tag. Received media types refine the canonical shared
identity; absent media types do not erase a known classification.
Reconciliation also preserves a known kind/name over an older unknown
placeholder, including when a reentrant receive resolves the address first.

`get_manifest` reports advertised media type and digest without claiming hash
verification. Missing headers remain unknown; it does not calculate an extra
digest or issue a report-only probe. `download_manifest` verifies entity bytes and
therefore can resolve a computed identity even without a digest header.
Embedded graph objects are verified and referenced without inventing requests.
Their successful hash proof, including repeated descriptor data, is retained
before later storage, progress callbacks, document parsing or descriptor
consistency checks can fail.

`summary.verified_download_bytes` counts actual verified entity bytes once per
address, including verified embedded content. It is not a network-byte or
published-output counter: repeated attempts contribute to received-body bytes,
and verification can succeed before a later publication/observer failure.
Verified asset counts can be obtained from the groups whose `verified` flag is
true. All verification bookkeeping is disk-backed and shares the collector's
existing budget and incomplete-collection policy.
If that bookkeeping fails, verified bytes are unknown (`null`), not a seemingly
complete subtotal; the collection failure remains explicit.

Operation elapsed time includes local preparation, verification, publication
and cleanup. Remote elapsed time spans the first actual dispatch through the last
response completion, close or failure; overlapping request durations are not
summed. A failed or cancelled pull retains its report without changing its
exception, output cleanup rules or existing result schema.

### Push-side upload and publication correlation

Opt-in reports cover `push_layout`, `execute_layout_push`, `push_image`,
`push_manifest`, all buffered/streamed/chunked blob upload facades and both mount
facades. They use the existing physical observer: authentication challenges,
configured retries and redirect hops remain actual individual requests with
their dispatched methods. Reporting never introduces an existence probe,
fallback upload, retry, write or rollback action.

Verified layout graphs supply nested index/manifest, subject, configuration,
image-layer and non-image content identities. Every incoming descriptor/root
occurrence is retained. Shared content has one asset group; root aliases remain
separate publication calls and endpoints, not duplicate unique assets. Standalone
blob uploads know a digest but not its config/layer role, so use **Blob**.
Standalone manifest reports identify the submitted bytes by the strictly verified
expected digest or, for legacy callers, their computed SHA-256 digest; this does
not add strict acceptance checks to the legacy operation.

Calls include three additive schema-version-1 fields:

| Field | Contract |
| --- | --- |
| `upload_id` | Invocation-local upload scope ID, or `null` outside uploads. It is not a registry session token and stays stable across Location rotation, authentication, retries and redirects. |
| `chunk_index` | Zero-based PATCH chunk ordinal, or `null` for initiation, commit and nonchunk calls. `range` retains that chunk's inclusive payload offsets. |
| `annotation` | `missing_blob`, `already_present`, `mounted`, `mount_not_accepted`, or `null`, derived only from actual existence/mount responses. |

An existence HEAD returning 404 remains a 404 with `missing_blob`; it is not a
failed whole push. A successful existence check skips the upload unless force
was requested. Mount 201 records existing content with no invented payload size;
mount 202 retains its existing `BlobError`. Only a fallback actually performed
by the caller appears. To aggregate a caller-managed mount/fallback sequence,
keep both operations inside one explicit `reports.operation(..., "push")` scope
and catch the existing mount rejection there.

`summary.assets_uploaded` and `summary.acknowledged_upload_bytes` count unique
content addresses with valid acknowledgement/digest evidence, only for a
201 PUT retaining the upload method/payload. Transport retries remain in physical
sent bytes, not unique logical asset bytes. `assets_already_present` counts
unique checked/mounted addresses; an address subsequently uploaded is promoted
from present to uploaded. An acknowledgement survives a later verification or
completion callback/cleanup failure, without converting that operation failure
to success or changing callback/error precedence. Failed collection
can leave these upload totals at zero or a previous subtotal. Check
`collection.complete` before interpreting them as complete operation accounting;
an incomplete report cannot prove that no asset was uploaded.
Existing `PushResult`, blob result and manifest return schemas are unchanged.
Reported manifest digests must match submitted bytes, including when a different
supported algorithm is used. Invalid, empty or contradictory headers do not add
uploaded assets/bytes. A contradictory mount confirmation does not prove the
requested content already present. Legacy return values and exceptions remain
unchanged.

A lost or cancelled final publication response retains the failed dispatch and
`publication_uncertain: true` on the request/failed operation. The unacknowledged
asset does not count as uploaded, even if the registry committed it. Existing
root-publication exceptions and retry policy remain unchanged; verify the
destination before deciding to repeat the operation.
Each lost PUT is marked when it fails, even if a configured retry later returns
an ordinary HTTP error. Earlier lost attempts remain visible when a retry
succeeds; the acknowledged content still counts once and the operation remains
successful unless later operation work fails.

Whole-operation time includes layout verification, Docker export/conversion and
owned cleanup. Docker's local daemon sessions are not instrumented as remote
registry requests; only registry client dispatches affect remote request and
endpoint counts. This library integration is opt-in; the delivered
[command-line integration](../cli/request-reports.md) enables it automatically.
