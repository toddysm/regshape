# Read and capture request reports

<!-- doc-type: how-to -->

Use a request report to distinguish authentication, registry header latency,
redirected storage and body consumption after a transfer. It is diagnostic
evidence, not proof that a particular server is at fault or that a failed
publication was rolled back.

## Before you start

Use a development build containing the unreleased 0.2 reporting APIs; inspect
the installed version and leaf-command `--help`. Have an accessible registry and
[stored credentials](../../specs/cli/auth.md), and a new destination for pulls.
Secure report storage requires Linux/macOS. On platforms without those storage
primitives, such as Windows, explicitly requesting a report, including on
`blob get` and `manifest get`, fails with `Request report initialization failed (...)`
before any registry request. Omit leaf `--request-report` to run otherwise-supported
commands without report acquisition; this is the default.
This bypass does not remove the operation's own native storage requirements.
See [initialization recovery](../cli/request-reports.md#exit-behavior-and-recovery).
Full-artifact operations also require
the [trusted native storage prerequisites](artifact-pull.md#before-you-start-supported-storage-and-trust).
Do not assume the published 0.1.1 package supports these examples.

## Pull, inspect and push

```bash
regshape artifact pull -a registry.example/team/app:latest -o ./app-layout --request-report
regshape layout push -p ./app-layout -d registry.example/team/copy:latest --chunked --request-report
```

First read the result/error and exit status, then the final **Pull request report**
or **Push request report** on standard error (stderr). Progress has already
finished; opted-in noninteractive runs receive reports too. Without
`--request-report`, results/progress/warnings/errors remain but the detailed
report is neither collected nor printed. See the
[command reference](../cli/request-reports.md) for every supported transfer.
This workflow sends only requests needed by the operation, never diagnostic probes.

### Successful pull: authentication and multiple redirects

The following table projects selected schema-2 fields from a **synthetic
successful blob pull**, not a replacement console/JSON format. `D` denotes
one full known blob digest. In an actual report it is printed in full.
Every row shown is a physical dispatch; the grouped console shows Authentication
first even though the asset challenge happened earlier. These examples use the
current built-in observers, which do not yet supply operation-owned URL context.
The authentication GET supplies `service` and `scope`; both storage URLs use
a one-segment path and a `sig` query parameter.

| Sequence | Group | Method | Sanitized endpoint | Status | Attempt / hop |
| --- | --- | --- | --- | --- | --- |
| 1 | Blob - D | GET | `https://registry.example/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>` | 401 | asset attempt 1 / 0 |
| 2 | Authentication | GET | `https://auth.example/token?service=<redacted:unclassified>&scope=<redacted:unclassified>` | 401 | token GET attempt 1 / 0 |
| 3 | Authentication | POST | `https://auth.example/token` | 200 | token fallback attempt 2 / 0 |
| 4 | Blob - D | GET | `https://registry.example/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>` | 302 | asset attempt 2 / 0 |
| 5 | Blob - D | GET | `https://storage.example/<redacted:unclassified-segment>?sig=<redacted:signature>` | 307 | asset attempt 2 / 1 |
| 6 | Blob - D | GET | `https://cdn.example/<redacted:unclassified-segment>?sig=<redacted:signature>` | 200 | asset attempt 2 / 2 |

Here `request_attempt_count=6`, `logical_call_count=2`,
`authentication_request_count=2`, `redirect_hop_count=2` and
`unique_endpoint_count=4`. GET and POST to the token path count as one endpoint;
the asset retry reuses its endpoint. Authentication cause links refer to the
specific asset attempt. Token GET and refresh-POST fallback share one
Authentication call ID; both attempts link to asset attempt 1, not to each other.
Repeated token exchanges stay separate rows rather than being deduplicated.

The asset's original endpoint is the registry; its terminal endpoint is the CDN.
Intermediate 302/307 responses have their own `headers_s` and `full_response_s`.
For example, redirect responses lasting 0.020 s and 0.030 s total 0.050 s.
If the final headers arrive 0.070 s after the first dispatch and the final body
finishes at 0.270 s, `chain_headers_s=0.070` and `chain_elapsed_s=0.270`.
These are cumulative intervals, not values to add together.
The full body can take much longer than header arrival.

Only actual token/probe calls are Authentication. An asset 401 stays with the
asset. Raw blob APIs cannot infer Layer or Config from the URL. Complete artifact
pulls additionally retain root/child indexes/manifests, config, image Layer N or
non-image Content N, subjects, platforms and **all references** to shared digests.
Embedded objects may be verified without any network row.

### Successful push: all dispatched methods, not just GET

A synthetic chunked blob upload can have these schema-2 projections:

| Method | Sanitized path | Status | Call annotation / meaning |
| --- | --- | --- | --- |
| HEAD | `/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>` | 404 | `missing_blob`; normal prerequisite, not a failed push |
| POST | `/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/` | 202 | Upload initiation |
| PATCH | `/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>` | 202 | `chunk_index=0`, inclusive range 0-2 |
| PUT | `/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>/<redacted:unclassified-segment>?digest=<redacted:unclassified>` | 201 | Acknowledged commit of the three-byte entity |

Four physical requests use three unique paths if PATCH and PUT use the same
actual upload-session path. POST actually targets `/v2/team/app/blobs/uploads/`;
built-in observers conservatively redact all these paths. Location rotation to
a new path would increase the unique count even when displays look identical.
The display preserves each slash and query-pair position, not the unproven
resource names. Callers explicitly supplying
[matching URL context](../library/request-reports.md#url-context-for-explicit-observers)
can retain the approved public components; these context-free examples do not
promise that automatic propagation is already available.
The upload ID is an
invocation-local scope ID, not that session secret.
An acknowledged unique asset counts once in `assets_uploaded` and contributes
three bytes to `acknowledged_upload_bytes`; retries increase sent-body bytes,
not unique acknowledged bytes. An already-present HEAD or successful mount
instead contributes to `assets_already_present`, with no invented upload body.
Nested layout indexes and root aliases preserve publication calls without
duplicating shared assets. Docker export is local preparation, not a registry
request. DELETE, OPTIONS and custom methods are retained too when actually
dispatched inside a supported scope; standalone delete commands are not
automatically report-enabled.

## Capture machine-readable diagnostics or stay quiet

```bash
regshape --log-file requests.jsonl artifact pull \
  -a registry.example/team/app:latest -o ./json-layout \
  --json --request-report --telemetry-format json --no-progress

regshape artifact pull -a registry.example/team/app:latest -o ./quiet-layout
```

The first command keeps the existing result JSON on standard output (stdout)
and appends one consolidated JavaScript Object Notation (JSON) `request_report`
event to stderr/the diagnostic log. It does not add report fields to the result.
The log appends across invocations and can contain other diagnostics; it is not
one standalone JSON document. Keep it outside source layouts and separate from
output/upload files. Protect it and choose your own retention period.

The second command allocates no report collector and emits no optional telemetry;
normal results/progress/diagnostics remain available. To enable scenario timing
independently without collecting a request report, use a separate invocation:

```bash
regshape artifact pull -a registry.example/team/app:latest -o ./timed-layout \
  --time-scenarios
```

`--no-progress`, result `--json` and nonterminal stderr **do not suppress opted-in reports**.
`--debug-calls`, `--metrics`, `--time-methods` and `--time-scenarios` remain separate
opt-in diagnostics with different coverage. For a standalone JSON document
without a CLI dependency, use the
[direct Python collector/export example](../library/request-reports.md#collect-and-export-from-python).

For scripts written against earlier automatic-report development builds, add
`--request-report` wherever you still consume a report. `--telemetry-format json`
and `--log-file` alone no longer collect one. You no longer need `-tv 0` merely
to omit reports; keep it only when you want all telemetry disabled, overriding
even `--request-report`. Direct Python collector/factory configuration is unchanged.

## Failure, cancellation and incomplete collection

These are **console excerpts**; actual reports retain all available groups,
calls, requests and summary fields. A body timeout after headers can appear as:

```text
Pull request report - FAILED
```

```text
      Status: 200
      Time to headers: 0.010000 s
      Full response: Incomplete after 0.250000 s
      Body state: incomplete
      Elapsed: 0.250000 s
      Failure: TimeoutError (body)
```

The 200 status still describes received headers. It does not certify body
completion, verification or publication. Before headers, status/headers/full
duration are null and body state is `not_received`. A verification error after
EOF leaves that request's body complete but fails the operation.

Cancellation follows worker drainage; already completed rows remain available:

```text
Pull request report - CANCELLED
```

An interrupted body has null `full_response_s`, available `elapsed_s` and
`incomplete` body state. The original cancellation/nonzero behavior is preserved;
reporting does not resume, retry or change download cleanup.

A lost final push acknowledgement is different:

```text
Push request report - FAILED
Publication is uncertain. Verify the destination before retrying. No rollback was performed.
```

Inspect `failure.publication_uncertain` on the operation/request and the last
attempted endpoint. An unacknowledged asset does not count as uploaded.
An earlier lost PUT remains visible even if a configured retry later succeeds.
Verify the destination under your normal registry policy before repeating a
mutation; the report deliberately sends no verification probe.

### Successful operation, failed collection

```text
Pull request report - COLLECTION INCOMPLETE
```

```text
  Outcome: Succeeded
```

```text
  Unique endpoints: Unknown
```

```text
  Report collection: Incomplete
  Missing request records: 2
  Collection failure: spool_limit
```

Free suitable storage or omit `--request-report` before the next operation.
Do not blindly retry a successful published pull/push merely because reporting
failed. A sole collection/export/cleanup failure returns nonzero without rollback;
an existing operation failure retains precedence. Broken destinations can leave
partial/no output and are not retried.

The collector preserves attempted/missing counts and operation/remote clocks
when storage freezes. Unknown unique counts and request-byte totals become null,
not seemingly exact subtotals. `missing_request_count` covers missing dispatch
rows: even zero can accompany lost terminal metadata. Retained headers remain
valid; a lost terminal update instead gives `body_state=unknown` and null
full/elapsed/chain completion times. A blocked or malformed redirect target is
never invented as an accessed endpoint.

### No-network execution

```bash
regshape layout push -p ./app-layout -d registry.example/team/app:latest --dry-run --request-report
```

With a valid complete layout, dry-run plans locally without constructing a
registry client. Its report includes:

```text
Push request report
  No remote requests were made.

Group: Authentication
  No authentication endpoints accessed.
```

Remote elapsed, attempts and unique endpoints are zero, not unknown.
Whole-operation elapsed still includes local planning and dry-run preview output,
which is emitted inside the report scope. Asset totals are null
unless operation metadata proves them. Python callers can produce the same
[no-network scope](../library/request-reports.md#no-network-scope).
Preflight errors before scope acquisition do not create an empty success report.

## Interpret the summary and known limits

Compare **Remote activity elapsed** with **Whole-operation elapsed**. The latter
includes local preparation/verification/publication/cleanup and output inside the
scope, such as progress callbacks or dry-run previews; remote elapsed is
the first-dispatch to last-terminal interval, including auth/retry waits and
intermediate local pauses. Neither is a sum of concurrent request times or a
pure wire-transfer measurement.

Received/sent body bytes retain retries and discarded bodies; they are not
network framing or server-acknowledged storage. Verified download bytes count
unique hash-proven entities, including embedded data, not published files.
Unknown byte totals remain null, but incomplete collection can leave upload
counts/acknowledged bytes at zero or a previously recorded subtotal. Check
`collection.complete` before interpreting them as whole-operation totals. The
[schema and accounting reference](../library/request-reports.md#timing-and-accounting)
defines every field and unit.

Collection has a default 256 mebibyte (MiB) database-plus-rollback reservation
budget, not an application memory cap or a promised request count. Queries,
credentials and opaque paths are sanitized before retention; registry/repository
metadata may remain sensitive. Custom transports outside the shared HTTP path
are not certified; unsupported borrowed adapters fail explicitly. These reports
do not relax existing redirect/authentication/publication protections.

[Integrated validation](../library/request-report-validation.md) records
compatibility tests and actual synthetic macOS measurements. The 100,000-event
case exhausted the budget; real-network overhead is not certified.
Performance-budget acceptance and security/release readiness still need owner
decisions. Merged implementation and final documentation are not a release.
