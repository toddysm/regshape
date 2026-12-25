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
regshape layout push -p ./app-layout -a registry.example/team/copy:latest --chunked --request-report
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
successful blob pull**, not a replacement console/JSON format. The known digest
is `sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`.
Every row shown is a physical dispatch; the grouped console shows Authentication
first even though the asset challenge happened earlier. Built-in registry,
authentication and worker paths now supply operation-owned public URL context.
Both storage hops use the **same host but different supported object paths**.
The second Location is relative to the first storage request:
`/registry-v2/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=example-second`.
The observer resolves it against that actual prepared request URL.

| Sequence | Group | Method | Sanitized endpoint | Status | Attempt / hop |
| --- | --- | --- | --- | --- | --- |
| 1 | Blob | GET | `https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | 401 | asset attempt 1 / 0 |
| 2 | Authentication | GET | `https://auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull` | 401 | token GET attempt 1 / 0 |
| 3 | Authentication | POST | `https://auth.example/token` | 200 | token fallback attempt 2 / 0 |
| 4 | Blob | GET | `https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | 302 | asset attempt 2 / 0 |
| 5 | Blob | GET | `https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?X-Amz-Expires=300&sig=<redacted:signature>` | 307 | asset attempt 2 / 1 |
| 6 | Blob | GET | `https://storage.example/registry-v2/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?sig=<redacted:signature>` | 200 | asset attempt 2 / 2 |

Here `request_attempt_count=6`, `logical_call_count=2`,
`authentication_request_count=2`, `redirect_hop_count=2` and
`unique_endpoint_count=4`. GET and POST to the token path count as one endpoint;
the asset retry reuses its endpoint. Authentication cause links refer to the
specific asset attempt. Token GET and refresh-POST fallback share one
Authentication call ID; both attempts link to asset attempt 1, not to each other.
Repeated token exchanges stay separate rows rather than being deduplicated.

Safe mode keeps the known object path, digest and validated expiry; it replaces
only `sig=example-first` / `sig=example-second` with signature markers.
Explicit unsafe mode displays those exact observed query pairs instead; method,
status, ordering, counts and actual request destinations are unchanged.
Unsafe does not reconstruct components already absent from a prepared URL.

The asset's original endpoint is the registry; its terminal endpoint is the
second storage path.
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

A synthetic chunked upload of the three bytes `abc` can have these schema-2
projections:

| Method | Sanitized path | Status | Call annotation / meaning |
| --- | --- | --- | --- |
| HEAD | `/v2/team/app/blobs/sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad` | 404 | `missing_blob`; normal prerequisite, not a failed push |
| POST | `/v2/team/app/blobs/uploads/` | 202 | Upload initiation |
| PATCH | `/v2/team/app/blobs/uploads/<redacted:upload-session>` | 202 | `chunk_index=0`, inclusive range 0-2 |
| PUT | `/v2/team/app/blobs/uploads/<redacted:upload-session>?digest=sha256:ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad` | 201 | Acknowledged commit of the three-byte entity |

Four physical requests use three unique paths if PATCH and PUT use the same
actual upload-session path. The digest is the full SHA-256 of `abc`.
POST targets `/v2/team/app/blobs/uploads/`. Location rotation to
a new path would increase the unique count even when displays look identical.
Safe mode retains the proven repository/digest, not a session secret.
For raw suffix `example-session`, unsafe PATCH/PUT paths instead contain
`/v2/team/app/blobs/uploads/example-session`; `_state=example-state`, if present,
is retained only in unsafe mode and otherwise becomes `_state=<redacted:session>`.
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

Chunked offset recovery adds rows of its own. The upload-status GET to the
session path is a separate call. The resent remainder of a chunk is a new call
with reason `range_restart`, the same `chunk_index`, its own range, and
`related_call_id`/`related_call_attempt` pointing at the rejected PATCH or
bodied closing PUT. With `--final-chunk-in-put`, the closing PUT is the
publication call and carries the final chunk's `chunk_index` and range. If
recovery shows a rejected closing PUT's whole chunk was already accepted, the
session is closed by an empty publication PUT with no `chunk_index` or range.

## Recognize retained and redacted URL components

These are exact synthetic projections with matching public operation context,
not requests to send. **Unsafe output equals the complete observed input** in
each row (with representation escaping for controls); all credential-like values
below are deliberately nonfunctional examples.

| Case / public evidence | Observed input (also unsafe display) | Safe display |
| --- | --- | --- |
| Authentication: known service and repository | `https://demo:example-password@auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull&account=demo&access_token=example-token#example-fragment` | `https://auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull&account=<redacted:identity>&access_token=<redacted:credential>` |
| Manifest: repository and selected tag | `https://registry.example/v2/team/app/manifests/latest` | `https://registry.example/v2/team/app/manifests/latest` |
| Manifest: repository and selected digest | `https://registry.example/v2/team/app/manifests/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | `https://registry.example/v2/team/app/manifests/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |
| Tags: explicit public `last=v1.9.0` | `https://registry.example/v2/team/app/tags/list?n=100&last=v1.9.0&feature=example-value` | `https://registry.example/v2/team/app/tags/list?n=100&last=v1.9.0&<redacted:parameter-name>=<redacted:unclassified>` |
| Layer: operation-owned blob digest | `https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | `https://registry.example/v2/team/app/blobs/sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |
| Signed storage: known object digest | `https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?X-Amz-Expires=300&X-Amz-Credential=example-key-scope&X-Amz-Signature=example-signature&X-Amz-Security-Token=example-session` | `https://storage.example/docker/registry/v2/blobs/sha256/01/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef/data?X-Amz-Expires=300&X-Amz-Credential=<redacted:credential>&X-Amz-Signature=<redacted:signature>&X-Amz-Security-Token=<redacted:credential>` |
| Upload: known repository and commit digest | `https://registry.example/v2/team/app/blobs/uploads/example-session?digest=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef&_state=example-state` | `https://registry.example/v2/team/app/blobs/uploads/<redacted:upload-session>?digest=sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef&_state=<redacted:session>` |
| Capability route: known storage digest | `https://cdn.example/download/example-capability/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | `https://cdn.example/download/<redacted:path-credential>/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |
| Unknown route: only digest proven | `https://cdn.example/private/example-ticket/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` | `https://cdn.example/<redacted:unclassified-segment>/<redacted:unclassified-segment>/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef` |

Safe mode removes userinfo/fragments entirely. Recognized credential, signature,
identity and session query values use their named reason; unknown names **and**
values are hidden. Public page size/cursor values require endpoint grammar and
context; a tag-shaped token from an unverified Link is not public evidence.
Supported storage templates preserve the operation's full known digest and
finite validated signing metadata, not signatures or access credentials.
Foreign `/v2/` lookalikes receive no registry trust. Context-free raw HTTP remains
conservative; see the [context contract](../library/request-reports.md#url-context-for-explicit-observers).
No display marker is a request target, and no diagnostic probe is made to
classify an unknown route.

### A blocked redirect is not another request

Suppose one GET to the blob endpoint above receives 307 and relative Location
`/download/example-capability/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`,
then an existing transport policy or response hook rejects it. Safe projections:

```text
request_attempt_count: 1
redirect_hop_count: 0
redirect_target: https://registry.example/download/<redacted:path-credential>/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef
redirect_to_sequence: null
final_endpoint: null
chain_state: blocked
```

In unsafe mode only the displayed target changes, to
`https://registry.example/download/example-capability/0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef`.
There is no target status or dispatched row. `last_endpoint` remains the real
registry blob request. Malformed targets may be omitted with a fixed safe
warning rather than echoed; a safe sanitizer call on
`https://[malformed/example-private` raises `ValueError("Invalid request-report endpoint")`.
Unsafe display is not URL validation and does not authorize dispatch.

URL disclosure does not relax error-message safety. In **both** modes, a
rejected upload can say
`Upload session not found : HTTP 404; BLOB_UPLOAD_UNKNOWN`, not the private
session or a remote signed-URL echo. A token connection failure says
`Authentication token request failed: connection error.`, not its raw realm or
Requests message. Transport/operation classifications and primary-error
precedence remain; diagnostics do not read extra bodies or replay requests.
Control/bidirectional characters remain representation-escaped even in unsafe
URLs: an actual escape character is printed as `\u001b`, not executed by the
terminal.

### Diagnose an unknown provider route privately

1. First inspect the safe report. If the route is still unclassified, use an
   access-controlled terminal and a **read-only** request, not another upload:

   ```bash
   regshape manifest get -a registry.example/team/app:latest \
     -o ./private-manifest.json --request-report --unsafe-urls
   ```

   Use an accessible resource, stored credentials and a private destination.
   The leaf flag neither enables debug nor logging; `--request-report` is the
   independent report opt-in. For debug-only diagnosis, a read-only
   `tag list --debug-calls --unsafe-urls` has no report spool.
2. Read the credential warning and record the exact owned spool directory/PID
   if reporting is active. Keep raw terminal output, exports and enabled logs
   private. Follow [ownership/liveness-checked cleanup](../library/request-reports.md#identify-and-clean-an-unsafe-orphan)
   after a crash; normal collector close removes owned storage.
3. If support is needed, [file an issue](https://github.com/toddysm/regshape/issues/new)
   linked to [#290](https://github.com/toddysm/regshape/issues/290), using a
   synthetic provider shape such as `/custom/example-ticket/object`, a fake
   origin and fake query values. State build version, method/status, redirect
   order and expected public semantics. Never paste a working signed URL,
   authorization header, session identifier or raw unsafe log.
4. Do not repeat a mutation or weaken redirect/authentication policy for
   diagnostics. Cleanup does not revoke credentials; revoke exposed access
   independently when necessary.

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
regshape layout push -p ./app-layout -a registry.example/team/app:latest --dry-run --request-report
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
credentials and opaque paths are sanitized before retention **in safe mode**;
unsafe capture intentionally retains URL secrets. Registry/repository
metadata may remain sensitive. Custom transports outside the shared HTTP path
are not certified; unsupported borrowed adapters fail explicitly. These reports
do not relax existing redirect/authentication/publication protections.

[Integrated validation](../library/request-report-validation.md) records
compatibility tests and actual synthetic macOS measurements. The 100,000-event
case exhausted the budget; real-network overhead is not certified.
Performance-budget acceptance and security/release readiness still need owner
decisions. Merged implementation and final documentation are not a release.
The subsequent [URL-disclosure acceptance](../library/request-report-validation.md#url-disclosure-safe-and-unsafe-acceptance)
passed its separately defined synthetic gates; it does not certify real-network
overhead or replace the older report-on/report-off measurements.

Legacy debug output now omits raw body previews, server reasons and unclassified
header parameters; operation errors retain safe classifications, not echoed
remote prose or upload sessions. Increasing verbosity or selecting unsafe URLs
does not undo those non-URL protections. For package recovery, follow the
[security-preserving rollback and caller changes](../library/request-reports.md#security-preserving-rollback-and-caller-recovery),
not an unchanged older release with known diagnostic bypasses.
