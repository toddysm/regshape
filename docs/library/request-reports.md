# Library request reports

<!-- doc-type: reference -->

Request reports are opt-in, framework-independent diagnostic metadata for
supported registry transfers. Import the collector and configuration from
`regshape.libs.decorators`; no Click or command-line interface (CLI) context
is needed. These APIs target **unreleased 0.2 development builds**, not the
published 0.1.1 package. They never alter an operation's return schema, issue
diagnostic-only network probes, or print safe reports automatically. Explicit
unsafe capture/export emits a credential-bearing-data warning before use.

See the [command coverage matrix](../cli/request-reports.md#operation-coverage),
[workflow guide](../guides/request-reports.md), and
[implementation](../../src/regshape/libs/decorators/request_report.py).
The [telemetry reference](telemetry.md) covers the separate timing/debug/metrics
configuration and log ownership.

## Collection and output policy

`TelemetryConfig(request_report_collector=None, request_report_factory=None)` is
the default: without an explicit enclosing report scope, supported operations
acquire no report storage and collect no report metadata.
Timing, scenario, debug, metrics, output-format and log configuration do
not enable a collector. Existing explicit collector/factory configuration is the
library-owned opt-in; no additional Boolean or command-line dependency is needed.
The CLI's `--request-report` exposes this policy by installing a lazy factory only
when requested at nonzero verbosity.

Supply `request_report_collector=reports` for a caller-owned collector, or
`request_report_factory=acquire` to acquire one only at the first operation scope.
Both preserve the existing return schema. `request_report_scope` at verbosity
zero neither acquires the factory nor starts a configured report. Direct explicit
`collector.operation(...)` remains a separate caller-controlled API; unsafe
capture/export still requires nonzero verbosity for mandatory notices.

Collection never implies export or logging: iterate reports and call
`report.write_json(stream)` explicitly before closing the collector. A telemetry
session's `log_file`/`log_file_path` mirrors enabled telemetry, not report bodies;
Python callers choose their report-export stream separately. The CLI mirrors
opted-in reports to its enabled log after other diagnostics, as described in the
[command reference](../cli/request-reports.md#options-and-destinations).
With no collector/factory, there is no report spool or report export/cleanup cost;
an explicitly requested telemetry log retains its independent open/close policy.

## Collect and export from Python

```python
import sys

from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, telemetry_session,
)
from regshape.libs.manifests import get_manifest
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="registry.example"))
with RequestReportCollector() as reports:
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        body, media_type, digest = get_manifest(client, "team/app", "latest")
    for report in reports.iter_reports():
        report.write_json(sys.stdout, indent=2)
        sys.stdout.write("\n")
```

Replace the illustrative registry/repository with an accessible source.
Credentials are resolved by the client as described in
[client setup](README.md#client-setup). `get_manifest` reports advertised
media type/digest, **not hash verification**; absent headers remain unknown in
the report even though the legacy tuple uses empty strings. The caller owns
the client and output stream. Report export is explicit and separate from the
returned manifest. For large reports, export to a file/stream rather than
materializing request/reference arrays or a report-sized string.

### Inspect failures without losing their original exception

```python
import logging
import sys

from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, telemetry_session,
)
from regshape.libs.layout import push_layout
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="registry.example"))
with RequestReportCollector() as reports:
    try:
        with telemetry_session(TelemetryConfig(request_report_collector=reports)):
            result = push_layout("./app-layout", client, "team/app", tag_override="latest")
    except BaseException:
        try:
            for report in reports.iter_reports():
                report.write_json(sys.stderr)
                sys.stderr.write("\n")
        except BaseException as export_error:
            logging.error(
                "Secondary report export failure (%s); original operation error retained",
                type(export_error).__name__,
            )
        raise
    else:
        for report in reports.iter_reports():
            report.write_json(sys.stdout)
            sys.stdout.write("\n")
```

Use an existing complete layout and the
[native storage prerequisites](../guides/artifact-pull.md#before-you-start-supported-storage-and-trust).
Catch **inside** the collector lifetime; catching outside it is too late to
inspect reports. Cancellation is included here deliberately. A failed final PUT
may have published remotely: inspect `publication_uncertain` and verify the
destination before retrying. Collection/export does not perform that verification
or roll back a mutation.

### No-network scope

```python
import sys

from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, request_report_scope, telemetry_session,
)

with RequestReportCollector() as reports:
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with request_report_scope("local preparation", "pull"):
            pass
    for report in reports.iter_reports():
        report.write_json(sys.stdout, indent=2)
        sys.stdout.write("\n")
```

This creates one completed report with an empty Authentication group,
empty calls/requests, zero remote elapsed/counts and unknown asset totals.
It constructs no registry client and sends no request.

## Explicit unsafe URL diagnosis

Uniform Resource Locator (URL) disclosure defaults to `"safe"`.
Unsafe mode preserves every observed URL component, including userinfo, unknown
query values and fragments. It does not expose bodies, opaque header credentials,
local filesystem labels or raw exception messages, and never changes transport
security. Use matching modes before collection:

```python
import io
import json

from regshape.libs.decorators import (
    RequestReportCollector, TelemetryConfig, request_report_scope, telemetry_session,
)

with RequestReportCollector(url_redaction="unsafe") as collector:
    config = TelemetryConfig(
        request_report_collector=collector,
        url_redaction="unsafe",
    )
    with telemetry_session(config):
        with request_report_scope("local diagnosis", "pull"):
            pass
    print(collector.spool_directory)
    report = next(collector.iter_reports())
    assert collector.url_redaction == report.url_redaction == "unsafe"
    # Export after the unsafe session ends: stored provenance still governs.
    output = io.StringIO()
    report.write_json(output)
    assert json.loads(output.getvalue())["url_redaction"] == "unsafe"
```

This example sends no requests. For a real transfer, replace the empty scope
with a supported library operation, using the same matching collector/config.
Do not pass an unsafe collector to a default-safe `TelemetryConfig`.
Mismatches raise exactly
`ValueError("URL redaction mode mismatch: collector and telemetry configuration must match.")`
before dispatch/capture; unknown modes also raise `ValueError`. Mode is immutable
for the collector. Later exports retain its stored mode and warn even after
the telemetry context changes. Formatting cannot recover discarded safe URLs
or make unsafe exports safe.

The exact text warning is:

```text
WARNING: --unsafe-urls is enabled. Diagnostic URLs are not redacted and may contain live credentials. Reports, exports, enabled logs and private report spool files must be treated as secrets. Abrupt termination may leave credential-bearing spool files; use the reported private directory for targeted cleanup after verifying the owning process has stopped.
```

JSON telemetry encodes this notice as a diagnostic event, not a result object.
Reusing a telemetry
configuration for a new session renews the warning, including in a reopened log;
nested sessions and worker copies share the invocation's warning. Separately
configured transport loggers also receive it before raw URLs, repeated at higher
severity when needed for error-only handlers. Explicit unsafe collection/export
with telemetry verbosity zero raises `ValueError` before allocation/output rather
than hiding mandatory notices; automatic CLI diagnostics remain disabled.
Full unsafe operation source/destination URLs live in the budgeted store, not
retained Python labels. Budget exhaustion remains an explicit incomplete
collection; URLs are not shortened to make storage appear successful.
Before raw records,
the library publishes the exact owned directory/PID and creates private
`report-owner.json` containing `url_redaction`, `pid`, `process_start_identity`
(`linux-proc-stat`: boot identity and kernel start-time ticks on Linux;
`ps-lstart`: OS-provided `ps` start time in the C locale on macOS), and
`created_at`; it contains no URLs or credentials. Linux requires readable procfs,
not an installed `ps` executable.
Directory/file permissions remain 0700/0600. Marker/allocation failures abort
before raw capture. Normal close removes the marker and database.
Custom exporters call `report.ensure_unsafe_warning()` before writing any
report URL values. JSON export does this automatically; the public method emits
nothing for safe reports and rejects unsafe exports at verbosity zero.

### Identify and clean an unsafe orphan

Before raw storage, the notice `Unsafe request-report spool: <absolute directory>
(PID <process ID>).` identifies the one owned namespace. These angle-bracketed
fields describe variable notice fields, not literal output. Record that notice
or `collector.spool_directory` **while the collector is open**; the accessor
cannot discover old collectors after close. The `report-owner.json` marker is
ownership evidence, not an export or a recovery API.

Abrupt exit can leave both files. Before targeted manual cleanup, cross-check
the reported exact directory, effective-user ownership, no symlinks, marker
PID/start identity and stopped-process status. A live or reused PID, missing
marker, foreign ownership or ambiguity means **stop**, not guess from age.
Never sweep the temporary parent. Only after these checks, unlink verified
regular `report.sqlite` and `report-owner.json` in that directory, then remove
the now-empty directory. Unexpected entries require investigation, not recursive
deletion. No crash recovery/export or secure-erasure guarantee is offered;
revoke exposed credentials independently if needed.

1. Use only the exact directory from that invocation's notice/accessor. Inspect
   it without following links; do not identify an orphan by age or by globbing
   every `.regshape-private-*` directory.
2. Verify effective-user ownership, private permissions and regular files.
   Read the non-secret marker's mode, PID, creation time and process-start identity.
3. Check native process liveness and start identity against the marker. On macOS,
   inspect the PID with `LC_ALL=C ps -p <PID> -o user=,pid=,lstart=,command=`;
   on Linux compare the recorded boot/start-time identity with procfs as well.
   `<PID>` must be replaced with the recorded integer. A live process, reused PID,
   inaccessible process state, missing marker, symlink, foreign owner or ambiguous
   identity means stop and investigate; do not use elevated privileges to bypass it.
4. Only for a verified stopped, owned invocation, unlink the named regular files
   `report.sqlite` and `report-owner.json`, then remove that exact **empty**
   directory. Unexpected files or a nonempty directory are a refusal condition,
   not permission for recursive deletion.
5. Apply separate retention/deletion to exports and enabled logs. File removal
   does not guarantee secure erasure on snapshots/backups or revoke signed URLs;
   revoke/rotate potentially exposed credentials with their issuer.

## Collector, scopes and lifetime

Signatures (type notation):

```text
RequestReportCollector(
    *, max_spool_bytes: int = 268435456,
    spool_dir: os.PathLike[str] | None = None,
    url_redaction: Literal["safe", "unsafe"] = "safe",
)
collector.operation(
    name: str, direction: Literal["pull", "push"],
    *, source: str | None = None, destination: str | None = None,
    independent: bool = False,
)
request_report_scope(
    name: str, direction: Literal["pull", "push"],
    *, source: str | None = None, destination: str | None = None,
)
```

The constructor validates a positive integer budget and acquires private storage
immediately. `spool_dir=None` uses the system temporary parent; a supplied parent
must already exist and be trusted. It owns neither clients nor output streams.

`collector.operation(...)` returns a synchronous context manager yielding a
`ReportScope`. Supported [library entry points](../cli/request-reports.md#operation-coverage)
already establish scopes: do not wrap each nested helper independently.
An explicit outer operation combines several calls into one report, for example
a caller-managed mount/fallback sequence. Nested scopes contribute exactly once
to their parent. `independent=True` creates a separate top-level report without
resetting the parent.

`request_report_scope(...)` uses the active `TelemetryConfig` or active parent
collector and yields `None` when neither is enabled. It acquires nothing when
disabled. It chooses a boundary; it does not instrument arbitrary custom clients.
`TelemetryConfig.verbosity=0` disables this configured scope helper, including
lazy acquisition. Explicit construction and `collector.operation(...)` remain
caller-owned APIs; do not construct a collector when no storage is wanted.

`TelemetryConfig.request_report_factory` optionally acquires a caller-owned
collector at the first explicit scope, after preflight. An explicit collector
takes precedence. Acquisition is serialized per configuration, including copied
worker contexts; the callback must not recursively establish reporting scopes.
The caller must close a factory-created collector too.

For custom workers, enter `scope.bind()` explicitly in each worker; context
variables do not implicitly propagate into new threads. The built-in download
coordinator does this already. Unsafe workers must also propagate their selected
telemetry configuration (for example with `copy_context().run`); a scope binding
never silently changes a worker's safe configuration. Drain/join workers and close streamed responses
**before** their owning scope exits. Observing or binding an exited child fails,
even if its parent is still active.

| API | Result and ownership |
| --- | --- |
| `collector.iter_reports()` | Completed top-level reports in invocation order; active operations are omitted. |
| `report.operation`, `report.summary`, `report.collection` | Immutable typed records; operation success and collection completeness are separate. |
| `collector.url_redaction`, `report.url_redaction` | Read-only persisted `"safe"` or `"unsafe"` disclosure mode; available only during collector lifetime. |
| `collector.spool_directory` | Read-only absolute owned private directory while open, for targeted orphan identification. |
| `report.iter_scopes()` | Parent-first immutable scope intervals. |
| `report.iter_groups()` | Authentication first, discovery if present, then assets in deterministic selection order. |
| `report.iter_references(group_id)` | Every descriptor occurrence for that group, including shared roles and zero-based ordinals. Python `Group` has no references array. |
| `report.iter_calls()`, `report.iter_requests()` | Grouped call/attempt/hop order, not globally chronological order. `sequence` retains actual dispatch order. |
| `report.write_json(output, *, indent=None)` | One JavaScript Object Notation (JSON) document streamed to a borrowed writable text sink. Indent is `None` or an integer 0-8. No newline, flush or close is added. |
| `collector.close()` | Idempotent deletion of owned storage and destruction of endpoint equality keys; cleanup errors propagate and may be retried. |

Export can be repeated **before close**. After close, reports and already-started
iterators are invalid and access raises `RuntimeError`. `telemetry_session` flushes
ordinary telemetry, but does not finalize reports or close the collector.

A sole collection failure raises `RequestReportError` on collector context exit,
after in-lifetime inspection. `close()` itself does not raise a stored collection
failure. A primary operation/export/cancellation exception takes precedence;
secondary collection/cleanup failures use type-only diagnostics. Output exceptions
propagate unchanged; short writes raise `RequestReportError("report_export")`.
Do not retry a broken sink. A partially written JSON document is not valid evidence.

## URL context for explicit observers

The library exports the immutable `ReportURLContext` from
`regshape.libs.decorators` and from
[the sanitizer module](../../src/regshape/libs/decorators/sanitization.py).
Its constructor is:

```text
ReportURLContext(
    kind: Literal["registry", "authentication", "storage"],
    origin: str,
    repository: str | None = None,
    reference: str | None = None,
    digest: str | None = None,
    service: str | None = None,
    mount_from: str | None = None,
    artifact_type: str | None = None,
    public_last: str | None = None,
)
sanitize_report_url(
    value: str, *, registry_path: bool = False,
    url_context: ReportURLContext | None = None,
    url_redaction: Literal["safe", "unsafe"] = "safe",
)
```

`origin` must contain only an HTTP/HTTPS origin, without userinfo, trailing
slash, query or fragment. Registry references require a validated repository.
Storage context requires a complete supported SHA-256/SHA-512 digest and accepts
no registry/authentication fields. Authentication context accepts repository and
service, not registry selectors. Registry context does not accept `service`;
mount source requires repository and digest, and selected artifact type requires
repository. Invalid fields/combinations raise
`ValueError("Invalid request-report URL context")` without echoing input.
Supply only independently known **public** operation metadata, never a token,
session identifier, raw signed URL or a value inferred from its readable shape.

`ReportScope.start_call`, `start_request`, `finish_request`, `record_redirect`
and `finish_call` accept the same optional **keyword-only** `url_context`.
Pass it at every applicable boundary; it is not automatically inherited or
persisted. For example, an explicit observer recording an actual manifest call
can use:

```python
from regshape.libs.decorators import ReportURLContext
from regshape.libs.decorators.sanitization import sanitize_report_url

context = ReportURLContext(
    "registry", "https://registry.example",
    repository="team/app", reference="latest",
)
endpoint = sanitize_report_url(
    "https://registry.example/v2/team/app/manifests/latest",
    url_context=context,
)
assert endpoint == "https://registry.example/v2/team/app/manifests/latest"
```

Context authorizes only a matching scheme/host/effective port and endpoint.
A foreign origin does not inherit registry trust. Storage context can preserve
the two supported Docker object templates or `/download/<capability>/<digest>`
only for the known digest; the capability is always replaced. Unknown paths
retain separators and proven digest segments, with
`<redacted:unclassified-segment>` for everything unproven.
The [approved policy](../../specs/url-redaction.md#d1-components-retained)
defines the complete finite path/query rules.

Query pair order, duplicates and approved percent encoding remain unchanged.
Authentication service/repository scope, pagination size, selected referrer
type and mount/commit metadata require matching context. Signing metadata is
eligible only on a recognized storage object template. `last` additionally
requires `public_last` equality **and** tag/catalog endpoint grammar.
`public_last` must come from an explicit public selector or an actual relevant
current-page item, never from a followed Link's continuation value. Carry only
that scalar and issue no diagnostic-only requests to prove it.
Unknown parameter names become `<redacted:parameter-name>`; invalid or unknown
values become `<redacted:unclassified>`. Credential, signature, identity and
session values use the corresponding reason markers. Userinfo and fragments
are removed. Sanitization with the same context is idempotent.

Existing positional calls remain valid. **Security hardening:** the legacy
`registry_path=True` keyword alone no longer authorizes unvalidated paths.
Conflicting legacy/context hints raise
`ValueError("Conflicting request-report URL context")`. Bare calls without
context stay conservative. Disabled reporting does not evaluate manifest digest
disclosure evidence or add its validation warnings to permissive calls.
Built-in manifest, blob, upload/mount, tag, catalog
and referrer operations supply their known selectors independently of optional
asset grouping. Download workers retain only their own request's evidence.
Single-page tag/catalog calls treat an explicit `last` as a public selector;
all-pages traversal discloses a Link cursor only when it equals an item in
the current page. Empty pages and merely tag-shaped tokens do not prove a cursor.

Low-level `RegistryClient.request` and its HTTP convenience methods accept
`url_context=ReportURLContext(...)` for caller-owned semantic evidence.
The client consumes it before middleware and callbacks and lends it only to
terminal dispatches. Unrelated raw HTTP calls, including middleware calls
before or after its continuation or reentry from a diagnostic output stream,
do not inherit that evidence or call identity.
For example:

```python
context = ReportURLContext(
    "registry", client.base_url, repository="team/app", reference="latest",
)
with client.get("/v2/team/app/manifests/latest", url_context=context) as response:
    response.raise_for_status()
```

Observers resolve each Location against its actual prepared request URL and
classify the target again. Foreign `/v2/` paths receive no registry trust;
supported storage templates require the operation's known digest, including
on the registry host. A manifest push can use its already-computed submitted
payload identity even without strict acknowledgement checks.
Original, physical, redirect, final and last URL fields
retain matching evidence through collection. A proposed blocked target is
not a dispatched row or a successful final endpoint. This metadata introduces
no network actions and changes neither redirect authorization nor endpoint
equality, transfer accounting or body ownership.

`redact_header_value` and `redact_headers` also accept keyword-only `url_context`
and `base_url`. For relative Location/Content-Location/Link targets, `base_url`
must be the **actual prepared request URL**, not a guessed origin.
Resolution preserves significant empty path segments and explicitly empty
queries, including those inherited from the base by fragment-only targets;
it must not turn a different resource into an authorized public path.
Malformed URL/structured headers are replaced wholly. Link retains only
`rel` lists containing `next`, `prev`, `first`, `last`; all other attribute
names and values are omitted. WWW-Authenticate retains a recognized scheme,
sanitized realm and context-validated service/scope. Unsafe mode preserves
HTTP/HTTPS URL-valued realms but keeps opaque realm labels redacted. Existing credential
header suppression remains, including API-key/token-specific headers.
Debug text/JSON and enabled logs now use the same URL policy, finite validated
header metadata and metadata-only response diagnostics. Operation errors omit
upload sessions and free-form remote messages/details while retaining safe
status/codes and failure precedence. See
[safe debug metadata and operation errors](telemetry.md#safe-debug-metadata-and-operation-errors)
for the intentional reduction in legacy detail. These helpers are not an
arbitrary payload scrubber; functional payload output is unchanged.

## Schema version 2

Every listed field is emitted, including explicit nullable fields. Counts are
nonnegative integers; `attempt` and `sequence` start at 1, while `hop`, descriptor
ordinals and chunk indices start at 0. Seconds and offsets are finite,
nonnegative numbers rounded to microseconds; no NaN or Infinity is emitted.
`started_at` is an informational Coordinated Universal Time (UTC) ISO-8601
timestamp, not the clock used for durations. IDs are invocation-local opaque
strings, not credentials or stable cross-run identities.

Version 2 requires top-level `url_redaction` provenance. Writers collect and
export `"safe"` by default, or explicitly selected `"unsafe"` URLs.
The complete schema-2 mode vocabulary is `"safe"` / `"unsafe"`;
missing/unknown modes are invalid, not implicitly safe. Version-1-only readers
must reject version 2 until upgraded. Legacy version 1 has unspecified
provenance and must not be certified safe by adding a default.
Readers must treat unsafe or unspecified-provenance input as potentially
credential-bearing. Removing its mode/warning does not sanitize it.
Other additive fields may be ignored; changed meanings/types require version
review. The private SQLite layout has no public reader, migration or recovery
contract; no old-spool import or backfill is provided.

| Object | Required fields |
| --- | --- |
| Top level | `type` = `request_report`, `schema_version` = `2`, required `url_redaction` (`"safe"` or `"unsafe"`), `operation`, `scopes`, `groups`, `calls`, `requests`, `summary`, `collection`. |
| Operation | `id`, `name`, `direction` (`pull`/`push`), nullable `source`, nullable `destination`, `outcome` (`succeeded`/`failed`/`cancelled`), nullable `failure`, `started_at`. |
| Scope | `id`, nullable `parent_id`, `name`, `started_offset_s`, nullable `finished_offset_s`. |
| Group | `id`, `category` (`authentication`/`discovery`/`asset`), `name`, nullable `kind` (`unknown`/`index`/`manifest`/`config`/`layer`/`content`/`blob`), nullable `digest`, nullable `digest_source` (`requested`/`descriptor`/`response_header`/`verified`), `verified` (boolean), `references` (array). |
| Reference | Nullable `parent_group_id`, nullable `ordinal`, `role` (`root`/`manifest`/`subject`/`config`/`layer`/`content`/`blob`), nullable `platform`. |
| Call | `id`, `scope_id`, `group_id`, `attempt`, `reason` (`initial`/`authentication`/`retry`/`range_restart`), nullable `related_call_id`, nullable `related_call_attempt`, nullable `range`, `original_endpoint`, nullable `final_endpoint`, nullable `last_endpoint`, `chain_state` (`complete`/`blocked`/`failed`/`cancelled`/`incomplete`), nullable `redirect_response_s`, nullable `chain_headers_s`, nullable `chain_elapsed_s`, nullable `upload_id`, nullable `chunk_index`, nullable `annotation`. |
| Range | `start`, nullable `end`; inclusive offsets, null end means open-ended. |
| Request | `sequence`, `call_id`, `attempt`, `hop`, `method`, `endpoint`, nullable `status` (100-599), nullable `failure`, `started_offset_s`, nullable `headers_s`, nullable `full_response_s`, nullable `elapsed_s`, `body_state` (`complete`/`incomplete`/`not_received`/`unknown`), nullable `sent_body_bytes`, nullable `received_body_bytes`, nullable `redirect_to_sequence`, nullable `redirect_target`. |
| Summary | `operation_elapsed_s`, `remote_elapsed_s`, `logical_call_count`, `request_attempt_count`, `authentication_request_count`, `redirect_hop_count`; nullable `unique_endpoint_count`, `assets_uploaded`, `assets_already_present`, `verified_download_bytes`, `acknowledged_upload_bytes`, `sent_body_bytes`, `received_body_bytes`. |
| Collection | `complete` (boolean), `missing_request_count`, nullable `failure`. |
| Failure | `code`, `stage` (`dispatch`/`headers`/`body`/`operation`/`collection`/`export`/`cleanup`), `publication_uncertain` (boolean); never an exception message. |

Authentication/transport resends within a logical call retain its ID and
increment its attempt. Each range job and explicit entity/range restart starts
a new logical call, even when it belongs to the same asset. A physical row
resolves through `(call_id, attempt, hop)`. Cause links use both
`related_call_id` and `related_call_attempt`, either both null or both referring
to a retained call attempt. Do not infer causality from URLs or nearby timestamps.
`upload_id` identifies an invocation-local upload scope, **not a registry session
token**; `chunk_index` is a chunk ordinal on a PATCH, or on a closing PUT that
carries the final chunk (`final_chunk_in_put=True`). A chunk resent after offset
recovery is a `range_restart` call with the same `chunk_index`, linked to the
rejected call; the upload-status GET used for recovery is its own call. Actual response evidence supplies
`annotation`: `missing_blob`, `already_present`, `mounted`, `mount_not_accepted`,
or null. An existence HEAD 404 is not necessarily a failed push.

### Complete JSON example

Synthetic successful buffered manifest receive, with illustrative times and
an advertised, unverified digest. Its explicit observer supplies the matching
manifest `ReportURLContext` at original, physical and terminal URL boundaries:

```json
{
  "type": "request_report",
  "schema_version": 2,
  "url_redaction": "safe",
  "operation": {
    "id": "op-1", "name": "manifest get", "direction": "pull",
    "source": "registry.example/team/app:latest", "destination": null,
    "outcome": "succeeded", "failure": null,
    "started_at": "2026-12-06T16:00:00Z"
  },
  "scopes": [
    {"id": "scope-1", "parent_id": null, "name": "manifest get",
     "started_offset_s": 0, "finished_offset_s": 0.05}
  ],
  "groups": [
    {"id": "authentication", "category": "authentication", "name": "Authentication",
     "kind": null, "digest": null, "digest_source": null,
     "verified": false, "references": []},
    {"id": "group-2", "category": "asset", "name": "Root manifest (latest)",
     "kind": "manifest",
     "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
     "digest_source": "response_header", "verified": false,
     "references": [{"parent_group_id": null, "ordinal": null,
                     "role": "root", "platform": null}]}
  ],
  "calls": [
    {"id": "call-3", "scope_id": "scope-1", "group_id": "group-2",
     "attempt": 1, "reason": "initial", "related_call_id": null,
     "related_call_attempt": null, "range": null,
     "original_endpoint": "https://registry.example/v2/team/app/manifests/latest",
     "final_endpoint": "https://registry.example/v2/team/app/manifests/latest",
     "last_endpoint": "https://registry.example/v2/team/app/manifests/latest",
     "chain_state": "complete", "redirect_response_s": 0,
     "chain_headers_s": 0.03, "chain_elapsed_s": 0.04,
     "upload_id": null, "chunk_index": null, "annotation": null}
  ],
  "requests": [
    {"sequence": 1, "call_id": "call-3", "attempt": 1, "hop": 0,
     "method": "GET",
     "endpoint": "https://registry.example/v2/team/app/manifests/latest",
     "status": 200, "failure": null, "started_offset_s": 0.005,
     "headers_s": 0.03, "full_response_s": 0.04, "elapsed_s": 0.04,
     "body_state": "complete", "sent_body_bytes": 0,
     "received_body_bytes": 512, "redirect_to_sequence": null,
     "redirect_target": null}
  ],
  "summary": {
    "operation_elapsed_s": 0.05, "remote_elapsed_s": 0.04,
    "logical_call_count": 1, "request_attempt_count": 1,
    "authentication_request_count": 0, "redirect_hop_count": 0,
    "unique_endpoint_count": 1, "assets_uploaded": null,
    "assets_already_present": null, "verified_download_bytes": 0,
    "acknowledged_upload_bytes": null, "sent_body_bytes": 0,
    "received_body_bytes": 512
  },
  "collection": {"complete": true, "missing_request_count": 0, "failure": null}
}
```

Zero verified bytes is known here: `get_manifest` initializes pull verification
accounting, but verifies no entity hashes. Zero does not certify verification.
This is a standalone report, not a command-result object. CLI JSON telemetry
emits the same schema compactly on one line; logs may contain other events too.

## Timing and accounting

| Field | Meaning |
| --- | --- |
| `headers_s` | Actual adapter dispatch to header arrival, before response hooks; excludes the initial pooled-slot wait. |
| `full_response_s` | Same dispatch to body end-of-file (EOF), including upload and caller backpressure. Null for an unfinished body. HEAD/204/304 and validated empty bodies complete at headers. |
| `elapsed_s` | Dispatch to EOF, explicit close or failure; retained for interrupted reads. |
| `redirect_response_s` | Sum of completed followed redirect-response durations, not the whole chain. Unknown if a required response duration is missing. |
| `chain_headers_s` | First dispatch to terminal nonredirect headers, including intermediate hops and gaps. Null if those headers were not reached. |
| `chain_elapsed_s` | First dispatch to last hop completion/failure/close, including gaps. |
| `remote_elapsed_s` | First physical dispatch to last terminal observation after drainage. Zero for no network; includes auth/retry waits and local pauses inside that interval. |
| `operation_elapsed_s` | Report scope entry to scope exit and operation-owned cleanup; includes preparation, verification, publication and Docker export/conversion. Report rendering is excluded; command output is excluded only when emitted after scope exit. |

Scope-local output includes progress callbacks and the `layout push --dry-run`
preview. Whole-operation elapsed is therefore not a pure library-compute or
network measurement, even when the report has no remote requests.

Durations overlap: do not sum concurrent requests to estimate elapsed time.
`full_response_s` already includes `headers_s`; neither is an additional interval.
Fast headers do not imply a fast complete download. Lost terminal metadata stays
null, not a time reconstructed from the last retained row.

`request_attempt_count` counts every physical dispatch, including auth, retries,
ranges and redirect hops. `logical_call_count` counts distinct call IDs, including
independent authentication calls, each range job and each explicit entity/range
restart. For three range jobs followed by one full-body entity restart,
`logical_call_count=4` for one blob; resends within a job and redirect hops do not
allocate another call ID. `redirect_hop_count` counts **followed dispatches**, not all 3xx
responses. Unique endpoints compare lowercased scheme/host, effective port and
actual prepared path, excluding method/query/fragment. Path case and percent
encoding are not collapsed. POST/PATCH/PUT to one upload path count once;
different upload session paths count separately even when their redacted
displays look identical.

| Byte/asset field | Evidence, not inference |
| --- | --- |
| `received_body_bytes` | Encoded response-body bytes actually consumed, including retries/discards; not Content-Length estimates or network framing. Chunked-reader totals can remain null. |
| `sent_body_bytes` | Consumed source bytes handed to the HTTP client, including replay; not proof of server receipt. Text streams/unmeasurable sources remain null. |
| `verified_download_bytes` | Successfully hash-verified entity bytes once per digest, including embedded data. Not a network or published-file count. |
| `acknowledged_upload_bytes`, `assets_uploaded` | Unique content addresses with valid existing acknowledgement/digest evidence; unacknowledged PUTs do not count. |
| `assets_already_present` | Unique positively checked/mounted addresses; a later upload promotes the address rather than counting it twice. |

Shared digests have one canonical asset group and all incoming references.
The earliest truthful selection label/kind wins; image layers and non-image
content retain zero-based ordinals. Raw blob operations say Blob, not an inferred
Config/Layer. `digest_source=response_header` does not prove verification.
A verified entity can survive in accounting even when later publication fails.
Verification bookkeeping failures make verified bytes null. **Upload accounting
has a known limitation:** if collection freezes or an accounting write fails,
`assets_uploaded`, `assets_already_present` and `acknowledged_upload_bytes` can
remain zero or at the previously recorded subtotal rather than becoming null.
Require `collection.complete` before treating them as whole-operation totals;
they cannot establish that no upload occurred when collection is incomplete.

## Incomplete reports and safe failure values

Operation `outcome` is separate from `collection.complete`: a transfer can
succeed while reporting fails. Storage failure freezes detail while invocation
clocks and attempted/missing counts continue. `missing_request_count` counts
missing dispatch rows, not every missing terminal update; zero does not imply
complete collection. Unavailable unique counts and summary request-byte totals
are null. Retained header status/timing remains valid; lost terminal state uses
`body_state=unknown`, null full/elapsed times and an incomplete chain.
An observed early close is instead `incomplete`; pre-header failure is
`not_received` with null status/headers. A blocked redirect target is not an
accessed endpoint or a successful final endpoint.

Fixed safe failure codes are `OperationError`, `KeyboardInterrupt`,
`CancelledError`, `TimeoutError`, `ConnectionError`, `OSError`, `RegShapeError`,
`ValueError`, `spool_allocation`, `spool_limit`, `spool_write`, `spool_read`,
`spool_cleanup`, `report_export`, and `report_coverage`. They classify failures,
never include exception messages. For worked examples, see
[failure and incomplete collection](../guides/request-reports.md#failure-cancellation-and-incomplete-collection).

## Privacy, limits and compatibility

In **safe mode**, sanitization happens **before retention**: no payloads, header
values, cookies, URL credentials/userinfo/fragments, or raw exception messages
are stored. Only the finite approved public URL components described above may
be retained. Explicit unsafe mode instead stores every observed URL component;
it does not disable non-URL header/body/error protections. Neither mode scrubs
functional command output or artifact payloads.
Upload-route suffixes become `<redacted:upload-session>`; unknown path segments
and query fields receive reason-bearing markers. A known asset grouping alone
does not authorize resource disclosure. Local/unrecognized source paths are redacted wholly; validated
registry references can retain repository/tag/digest metadata. Endpoint equality
uses a per-invocation keyed fingerprint; the key is destroyed on close.
Before accepting any report records, private store metadata persists the
immutable selected `"safe"` / `"unsafe"` mode. Every report view/export reads that stored provenance,
not the current telemetry configuration; missing/unsupported stored provenance
raises `RequestReportError("spool_read")`. A report's failed provenance read marks
its collection incomplete even if the caller catches the exception; collector
context exit still raises the collection failure. Text reports display
`URL disclosure: safe` or `URL disclosure: unsafe (credentials may be present)`
immediately below the title. The schema-2 change is
intentional and requires consumer upgrades; previously discarded secrets cannot
be reconstructed.
Safe metadata can still identify a registry, repository or artifact: protect
exported files and apply your own retention policy. Debug events are a separate
stream, not this metadata-only contract.

Terminal controls and bidirectional characters are escaped. Individual labels
are limited to 4,096 input characters; oversized retained metadata fails
explicitly rather than being silently truncated. Discarded query/fragment data
does not consume the retained-label limit. Sanitized URL fields use the spool
budget instead of the generic record string limit: expanding many URL components
into redaction markers must not prevent a transport-accepted request from being
dispatched. Unsupported observed metadata can
freeze collection as `report_coverage` without aborting a completed transfer;
the collector still raises its collection failure on exit.
If a sanitized operation name, source or destination expands beyond the
32,768-character record limit, it becomes `<redacted:oversized-metadata>` and
collection freezes as `report_coverage`, without preventing the operation body
or changing its primary exception. No oversized operation label is retained.
An oversized sanitized descriptor platform is omitted with the same explicit
coverage failure, not allowed to abort the underlying transfer.
Expanded group names use the same bounded-marker/coverage policy for creation,
description updates and reordered shared-digest declarations.

Native secure storage currently requires **Linux/macOS**, a compatible filesystem,
trusted effective-user/administrator ownership, no symlink path components or
permissive access-control lists, and no unprotected writable ancestors.
Permissions are 0700/0600. The caller must trust and exclusively control the
effective-user identity and privileged actors during storage lifetime:
permissions do not isolate hostile same-identity processes.
Unsupported platforms/primitives fail explicitly;
there is no insecure or unbounded-memory fallback.

The default 256 mebibyte (MiB) ceiling covers the SQLite database plus conservative
in-memory rollback-journal reservation; it can exhaust the usable budget before
the database reaches 256 MiB. SQLite's 2 MiB page cache and detail pages of at most
256 safe or 32 unsafe records do **not** cap total application memory. Unsafe
pages are smaller to limit buffering of repeated long URLs; exhausted pages are
released before their replacements are fetched. Per-top-level-operation
accounting remains until collector close. The ephemeral database uses
`journal_mode=MEMORY` and `synchronous=OFF`, not crash durability.
Normal/error exits delete owned storage; abrupt termination may leave a private
`.regshape-private-*` directory. Remove only the exact identified orphan after
verifying its owning process has stopped; do not sweep unrelated namespaces.

Fresh owned Requests sessions/adapters cover ordinary, legacy and pooled paths.
An unsupported borrowed adapter fails with `report_coverage` before dispatch;
instrumentation never mutates it to manufacture coverage. Custom transports
bypassing the shared HTTP path are not certified by these reports. Explicit
observer hooks require actual lifecycle facts; they are not network tracing.
Reporting preserves existing redirect, credential, retry, upload-replay,
streaming and publication policies. In particular, raw artifact/component
manifest receivers still reject redirects; their content blobs may redirect.

[Integrated validation and measurements](request-report-validation.md) cover
Python 3.10-3.12, Requests 2.31.0/urllib3 1.26.20 compatibility, minimum Click
8.1.0 command paths and native guards. Recorded macOS measurements are synthetic
metadata-only costs, not real-network overhead certification. The 100,000-event
workload exhausted its budget and produced incomplete reports. Owner acceptance
of elapsed/CPU/memory budgets and security/release readiness remains separate;
passing tests and merged runtime delivery are not release approval.

## Security-preserving rollback and caller recovery

A rollback is a **reviewed build retaining the header/body/session/error
hardening**, not an unchanged older release. If an affected emitter cannot
retain those protections, disable it and use fixed safe failure output with
the original nonzero exit semantics. An unchanged older release has known
diagnostic bypasses and is not "safe-only", even with debug disabled.

For a reviewed rollback that removes the new interfaces:

- The CLI rejects `--unsafe-urls` with `No such option: --unsafe-urls` and
  usage exit **2**, before the operation. Remove the flag to accept that
  reviewed build's conservative diagnostics, or pin/reinstall a reviewed
  compatible version. Do not repeat a successful mutation for visibility.
- Python constructors without the new argument raise `TypeError` for unexpected
  keyword `url_redaction`, for either `"safe"` or `"unsafe"`. Remove the keyword
  from **both** `RequestReportCollector` and `TelemetryConfig`, or pin a reviewed
  compatible version. Remove reads of `collector.url_redaction`,
  `report.url_redaction` and `collector.spool_directory`, and calls to
  `report.ensure_unsafe_warning()` when unavailable. Never catch `TypeError` and
  automatically resend an operation using another mode.
- A restored old writer may emit schema 1; already-exported schema-2 documents
  remain schema 2 with required provenance. Readers must retain version-2
  support or reject it explicitly, never downgrade `schema_version` or delete
  `url_redaction`. Version 1 has unspecified provenance, not a safe default.

Before releasing a rollback, run the same default-mode URL, header, body,
upload-session and operation-error secret canaries. Raw debug URLs, Location
headers, server-prose echoes and exception chains must not return. There is no
private-spool migration or retroactive sanitization of existing exports/logs.
Delete retained copies under your policy and revoke credentials independently.
See the [approved rollback design](../../specs/url-redaction.md#n-rollback).
