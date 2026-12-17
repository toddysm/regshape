# OCI-conformant chunked blob uploads: requirements and engineering design

- **Status:** Draft revision 3, which addresses the PRD, engineering and automated
  review feedback on revisions 1 and 2. No runtime implementation.
- **Feature epic:** [#133](https://github.com/toddysm/regshape/issues/133).
- **Target:** milestone 0.3, not a release commitment.
- **Baseline:** `b1ddf54c955859c8e16e49c20b4a60fcd2ed73b4`, inspected 2026-12-16.
- **Normative source:** [OCI Distribution Specification v1.1.1, "Pushing a blob in chunks"](https://github.com/opencontainers/distribution-spec/blob/v1.1.1/spec.md#pushing-a-blob-in-chunks).
- **Approval boundary:** approving this document, its work breakdown and each
  item's acceptance criteria is separate from authorizing implementation.
  Merging this design does not start implementation.

Open Container Initiative (OCI), command-line interface (CLI), application
programming interface (API), product requirements document (PRD), engineering
design document (EDD), continuous integration (CI), Transport Layer Security
(TLS) and Azure Container Registry (ACR) are abbreviated below.
New APIs, defaults, flags and estimates are **proposals for review**.

### Owner decisions incorporated (2026-12-16)

| ID | Decision |
| --- | --- |
| D1 | Full PRD + EDD design reviewed before breakdown approval. |
| D2 | A cross-origin upload `Location` is **followed with the same credentials**. |
| D3 | `416 Requested Range Not Satisfiable` offset recovery is **in scope now**. |
| D4 | Uploading the **final chunk in the closing `PUT`** is **in scope**. |
| D5 | Delivery happens later in an owner-granted autonomous time window, after design, breakdown and per-item acceptance criteria are approved. |

Revisions 2 and 3 narrow D2's credential exposure (§12) and restate the residual
risk. The owner is asked to reconfirm D2 against that restated risk at the
breakdown gate, before any item is delivered.

## Part I: product requirements

### 1. Executive overview

RegShape already implements chunked uploads (`upload_blob_chunked`,
`upload_blob_chunked_result`, `blob upload --chunked`, chunked `layout push`
and `docker push --chunked`).
This feature makes that existing path conform to OCI Distribution v1.1.1,
adds bounded in-invocation recovery from offset mismatches, and optionally sends
the final chunk in the closing `PUT`.

Following registry-delegated upload locations on another host (D2) changes the
**shared upload session model**. It therefore applies to every upload that
receives a `Location`: monolithic, streamed and chunked `blob upload`,
`layout push` and `docker push`, and their library APIs.

The feature does **not** add parallel chunk upload, cross-invocation resume or a
second upload implementation.

### 2. Problem and evidence

Source inspection of
[operations.py](../../src/regshape/libs/blobs/operations.py) (`_upload_blob_chunks`)
and [blob.py](../../src/regshape/libs/models/blob.py) (`BlobUploadSession`)
against the published v1.1.1 text found the gaps below.

**Evidence basis.** The P0 ranking rests on the specification text and source
inspection alone. No field failure reports or registry-specific incident data
have been collected. The owner chose to make these changes default-on on that
basis (D2–D4); §13 and §F record the resulting regression risk.

**Class** distinguishes a client obligation, a registry obligation the
client now enforces (a design choice, not a client MUST), and optional behavior.

| # | v1.1.1 rule (keyword) | Current behavior | Class |
| --- | --- | --- | --- |
| G1 | PATCH `Content-Range: <range>`, inclusive, MUST match `^[0-9]+-[0-9]+$` | Sends `start-end/*` | **Client conformance gap** |
| G2 | Chunked `POST` MUST include `Content-Length: 0` | Implicit from the HTTP stack, not asserted | Client conformance hardening |
| G3 | Registry: "the response MUST have a code of `202 Accepted`" with a `Location` | Any 2xx accepted | **Registry rule, enforced by choice** |
| G4 | Registry: each chunk response MUST be `202 Accepted` with `Location` and `Range: 0-<end>` | Any 2xx; `Range` ignored | **Registry rule, enforced by choice** (`Range` is needed for G7) |
| G5 | Chunks except the final one SHOULD be at least `OCI-Chunk-Min-Length` | Header ignored | **Client gap** (SHOULD) |
| G6 | `<location>` MAY be absolute, "does not necessarily need to be provided by the registry itself", and need not start with `/v2/` | Host dropped; non-`/v2/` paths rejected; a 401 from another origin is refused | **Client conformance gap** |
| G7 | Out-of-order chunk → `416`; `GET <location>` returns `204` + `Range` + `Location` to recover | `416` is terminal | **Optional recovery, in scope (D3)** |
| G8 | Final chunk MAY be sent in the closing `PUT` with `Content-Range`/`Content-Length`/`Content-Type: application/octet-stream` | Always an empty `PUT` | **Optional enhancement, in scope (D4)** |
| C1 | Use each response `Location` for the next request | Implemented | Conformant |
| C2 | Chunks in order; first range starts at `0` | Implemented, sequential | Conformant; must stay sequential |
| C3 | Closing `PUT <location>?digest=<digest>` returns `201` + `Location` | Implemented with digest confirmation | Conformant |
| C4 | Preserve `<location>` critical query parameters | Implemented | Conformant |
| C5 | RegShape behavior: a zero-byte blob sends no PATCH; the session is closed with a `PUT` ("MUST be closed with a `PUT`") | Implemented | Conformant |

### 3. Customer scenarios

Role-based stories illustrate the owner's request; they are not claimed customers.

1. **Registry tester** pushes a layer with `blob upload --chunked` to a registry
   that strictly validates `Content-Range`.
   - **Success:** the push succeeds with no new flags.
   - **Failure:** a registry that answers a PATCH with `204` instead of `202`
     now fails with "Chunk upload requires HTTP 202" (exit `1`).
2. **Platform engineer** pushes to a registry whose upload `Location` names a
   separate upload front end on another host. That front end answers with a
   `401` challenge for the registry's own service.
   - **Success:** the push completes using the credentials already stored by
     `auth login`, without a second login.
   - **Failure:** a `Location` that uses `http`, embeds userinfo or moves to a
     third host fails before any request is sent to it. A challenge that names a
     token realm outside §12's allowed set fails with "Upload origin requested an
     untrusted token realm", and no credential is sent.
   - A presigned `Location` that carries its own authorization needs no
     credential and simply works.
3. **Python caller** enables retries (`TransportConfig(enable_retries=True)`)
   and uploads a large blob over an unreliable link. A retried PATCH that the
   registry had already accepted returns `416`.
   - **Success:** the upload reconciles through the status `GET` and finishes.
   - **Failure:** after `max_offset_recoveries` attempts it fails with the
     exhaustion error in §PM-5.
   - The CLI does not enable retries. A CLI transport failure still propagates
     unchanged, as today (§D3).
4. **Operator** of a registry with a minimum chunk size expects RegShape to
   honor `OCI-Chunk-Min-Length` without having to know the value.
   - **Success:** chunks are raised to the minimum.
   - **Failure:** a minimum above 256 MiB fails fast with "Registry minimum
     chunk length exceeds supported maximum".
5. **Registry tester** needs to verify that a registry accepts the final chunk
   on the closing `PUT` (a v1.1.1 MAY that clients rarely use).
   - **Success:** `blob upload --chunked --final-chunk-in-put` completes with
     one fewer request, and the request report shows the bodied `PUT`.
   - **Failure:** a registry that rejects it fails with its existing mapped
     error. The default path is unaffected.
6. **Default pusher** (`blob upload` without `--chunked`, `layout push`,
   `docker push`) to a registry that returns an absolute `Location` on another
   host.
   - **Success:** the upload is followed to that host under §12.
   - A `Location` on the registry's own hostname, even with a different scheme
     or port (for example behind a TLS-terminating proxy), keeps today's
     behavior and goes to the configured registry (§D2).
   - **Failure:** an `http` delegated origin (without `--insecure`) fails with
     "Insecure cross-origin upload Location"; a rotation to a third origin
     fails with "Upload Location changed to an untrusted origin"; a disallowed
     token realm fails as in story 2. The three `BlobError` origin errors name
     the rejected origin when it passes §11's screening (the realm error names
     none), and no credential is sent to the rejected origin.
   - A **library caller** using `enable_middleware=False` or a custom client
     gets "Cross-origin upload Location requires the middleware transport"
     instead of today's silent reduction to a registry path (§F).
7. **`layout push --chunked` and `docker push --chunked` users** get all default
   conformance and reconciliation behavior. The two new options are not exposed
   there (§D5).
8. **Cautious caller** wants today's fail-fast `416` behavior and sets
   `max_offset_recoveries=0` (or `--max-offset-recoveries 0`).

### 4. Outcomes, priorities and scope

| Priority | Outcome |
| --- | --- |
| P0 | G1, G3, G4, G5 conformant by default for every chunked caller. |
| P0 | G6 cross-origin upload locations followed with the same credentials (D2), under the security constraints in §12, for every upload facade. |
| P0 | G7 bounded `416`/offset reconciliation, enabled by default (D3). Triggers are a `416` and a mismatched `Range` only. Transport exceptions are not reconciled. |
| P1 | G8 opt-in final chunk in the closing `PUT` (D4). |
| P1 | G2 explicit `Content-Length: 0` on the initiating `POST`. |

**Recovery classification** (epic #133):

- **Required (in scope):** in-invocation offset recovery after a `416` or a
  mismatched `Range` (G7).
- **Unchanged, not reconciled:** transport exceptions, authentication
  failures, cancellation, and progress-observer or source errors. They behave
  as today.
- **Session loss (out of scope):** a `404` mid-upload stays fatal with the
  existing `BlobError` mapping. No new session is started.
- **Out of scope:** resume across invocations or processes, and persisting
  session URLs.

**Also out of scope:**

- concurrent chunks in one session (forbidden by the spec's ordering rule);
- concurrency across blobs (needs separate approval);
- the download range scheduler;
- break-mode rules (no break-mode engine exists yet in `libs/`, so injecting
  non-conformant requests is a separate feature);
- changes to `get_blob` or monolithic semantics beyond the shared session
  model (§D2);
- changing how `--chunk-size` behaves without `--chunked`.

### 5. Existing implementation and reuse

Reuse `_upload_blob_chunks`, `BlobUploadSession`, `_split_upload_path`,
`_raise_for_upload_error`, `_require_upload_commit`, `_TransferProgress`,
`PushReport` and the transport middleware (auth, retry, redaction). No new
dependency. `libs/layout/operations.py` calls `upload_blob_chunked` and inherits
all default behavior changes without code changes.

### 6. External alternatives

Other clients (ORAS, containerd, Docker distribution) were **not assessed**
against their source for this design. No claim is made about their chunk
ordering, `Location` handling or cross-origin credential behavior, and none is
used to justify D2. None of them is adopted as a dependency; the design stays
within the existing RegShape transport.

### 7. Desired experience

- `regshape blob upload --chunked` succeeds with no new flags against registries
  that behave like the strict fixture in §PM-7 (the evidence bar in §8).
- New, chunked-only CLI options on `blob upload`:
  - `--max-offset-recoveries INTEGER` (default `3`, range `0`–`100`; `0`
    disables reconciliation).
  - `--final-chunk-in-put / --no-final-chunk-in-put` (default off).
- Using either new option without `--chunked` is a usage error (exit `2`),
  including when the default value is passed explicitly (for example
  `--no-final-chunk-in-put` or `--max-offset-recoveries 3`); only omission is
  allowed. This deliberately differs from `--chunk-size`, which is silently ignored without
  `--chunked` today. That existing behavior is unchanged and out of scope.
- Existing error messages and exit codes are unchanged, except for the new and
  extended messages listed in §PM-5. Errors never print remote prose,
  credentials or session IDs.

### 7B. Proposed Python experience

```python
def upload_blob_chunked_result(
    client, repo, source, digest,
    content_type="application/octet-stream",
    chunk_size=65536,
    *,
    progress_callback=None,
    total_size=None,
    max_offset_recoveries=3,       # new; 0 restores fail-fast 416
    final_chunk_in_put=False,      # new
) -> BlobUploadResult: ...
```

`upload_blob_chunked` gains the same two keyword-only parameters with the same
defaults.

**Validation:**

- `max_offset_recoveries` must be an `int` (not `bool`) from `0` to `100`.
- `final_chunk_in_put` must be a `bool`.
- Otherwise the call raises `BlobError("Blob max_offset_recoveries must be an
  integer from 0 to 100")` or `BlobError("Blob final_chunk_in_put must be a
  boolean")` before any network access, matching `_validate_chunk_size`.

**`content_type` with `final_chunk_in_put=True`:** a bodied closing `PUT` sends
`Content-Type: application/octet-stream`, as v1.1.1 requires for a request
carrying chunk bytes, so the caller's `content_type` (and `blob upload
--media-type`) is not sent on it. An empty closing `PUT` (zero-byte blob, empty
remainder, or after R1) still sends the caller's `content_type`, as today. A
blob has no stored media type, so registries are not expected to use it.

Positional signatures, return types and the caller-owned stream contract are
unchanged. The exception contract changes only as listed in §F.

### 8. Success metrics

- **Evidence bar:** deterministic tests against a strict fake registry that
  rejects non-conformant requests (§PM-7). This is the accepted bar for merge.
  Claims about real registries are limited to that fixture's behavior.
- Every G1–G8 row has at least one such test. G6 uses the cross-origin network
  fixture in §PM-7.
- No regression in the existing upload, progress, request-report and push test
  suites (§M).
- An optional manual run against a local `distribution` registry, recorded in
  W5, is supporting evidence, not a merge gate.
- **Request count (proposed, not measured):** on the happy path the request
  sequence is identical to today's (`POST`, one PATCH per chunk, `PUT`). The
  final chunk on the `PUT` removes one PATCH. Each reconciliation adds one
  status `GET` plus at most one resend. On a cross-origin session, each
  upload-origin challenge whose realm is not the registry or upload origin
  adds one unauthenticated `GET /v2/` to the registry (§12); same-origin
  uploads are unaffected.

### 9. Pricing

Not applicable. This is open-source client behavior with no hosted cost.

### 10. Performance and scale

- Chunks stay sequential per session.
- The pending buffer holds at most `E = max(chunk_size, OCI-Chunk-Min-Length)`
  bytes. With the final chunk sent on the `PUT`, the client also holds up to
  one read-ahead buffer of `E`. Worst-case buffered upload memory is therefore
  `2 × E`. The registry's contribution is capped at 256 MiB, but
  `_validate_chunk_size` has no upper bound, so `E`, and therefore memory, also
  follows the caller's `chunk_size` (512 MiB when both are 256 MiB).
- A registry minimum above `_MAX_CHUNK_MIN_LENGTH` (proposed 256 MiB) fails
  fast rather than buffering an unbounded amount. The ceiling is a judgment
  that bounds memory. No data on real registry minimums was collected.
- With the final chunk sent on the `PUT`, the happy-path request count drops
  by one.

### 11. Observability and troubleshooting

**Request reports** (`schema_version` 1, unchanged; no new enum values):

- A reconciliation resend is a **new logical call** for the same blob group.
  It keeps the same `upload_id` and `chunk_index`, has `reason:
  "range_restart"`, uses `related_call_id` for the rejected chunk call, and
  records its actual `range`. This matches the existing rule that an explicit
  range restart starts a new logical call.
- The status `GET` is a separate logical call in the same group, with `reason:
  "initial"`, `chunk_index: null` and the session's `upload_id`.
- A **bodied closing `PUT`** stays a publication call (bound with the internal
  `report.blob(..., publication=True)` argument, as for today's closing `PUT`;
  this is not a report field) and additionally carries the final chunk's
  `chunk_index` and inclusive `range`, which `AssetBinding` already supports.
  An R2 resend on a new bodied `PUT` is a new `range_restart` publication call
  with the same `chunk_index` and its actual `range`. The empty `PUT` that
  closes the session after R1 is an ordinary publication call with no chunk
  index or range, exactly like today's closing `PUT`.
- Each call's endpoint uses the existing redaction. A delegated upload origin
  therefore appears in reports in its redacted form.

**Progress and acknowledgement:**

- Acknowledged bytes are counted only once, after the closing `201`, as today.
- Transfer progress never moves backwards. Bytes count only once the registry
  has accepted them.

**Diagnostics use existing channels only.** The global `--verbose` flag is
stored but not wired to library logging today, and this feature does not change
that (out of scope). Instead:

- **Reconciliation** is visible in request reports: the status `GET` and any
  resend appear as calls with the fields above, so `advanced`, `resent` and
  `fatal` outcomes are distinguishable from the call sequence and the final
  error.
- **Rejected origins** are named in the error itself. The three `BlobError`
  origin errors marked † in §PM-5 end with ` (origin <scheme>://<host>[:<port>])`.
  - The suffix names the origin that was actually rejected. For "Upload
    Location changed to an untrusted origin", that is the final response URL
    when the response was redirected to a third origin, and the resolved
    `Location` URL when a rotation names a third origin. For the other two †
    errors it is the resolved `Location` URL.
  - The suffix is emitted only when that URL first passes the same
    character screening that `require_authentication_origin` and
    `resolve_registry_url` apply (no whitespace, control characters, DEL or
    backslash) and then `_url_origin`. Otherwise it is omitted, so the
    remaining text is always printable ASCII and terminal-safe.
  - It is rendered from `_url_origin`'s `(scheme, host, port)` tuple: the
    lowercase hostname, IPv6 hosts in brackets, and `:<port>` only when the
    port differs from the scheme default (`443` or `80`).
  - Paths, queries, userinfo and session IDs are never included.
  - The disallowed-realm `AuthError` stays a fixed string with no origin, which
    keeps `_validate_token_realm`'s rule that unsafe realms never appear in
    errors.
- **Library callers** who configure Python logging also receive `DEBUG`
  records from `regshape.libs.blobs.operations` for ignored
  `OCI-Chunk-Min-Length` values, the effective chunk size and each
  reconciliation outcome (`advanced`, `resent` or `fatal`), using the existing
  redaction. W2 and W3 assert these records.

### 12. Security

**Trust chain:**

- Only a `Location` returned by a trusted response can establish an *upload
  origin*. A response is trusted when its **final** response URL (after any
  redirects) is on the registry origin or the current upload origin.
- The upload origin is trusted for that single upload session only. It is never
  added to the client or reused by later operations.

**Same credentials, constrained realms:**

- A `401` from the upload origin is negotiated with the registry's configured
  credentials.
- For challenges from an upload origin only, the token realm must be
  credential-free `https` (unless the client is `--insecure`). Its origin must
  also be one of:
  - the registry origin;
  - the upload origin;
  - the realm origin of the registry's own current challenge. When the realm
    is neither of the first two, the middleware sends one unauthenticated
    `GET /v2/` probe to the **registry** (the existing `_probe_v2_challenge`
    request, validated against the registry origin) and accepts the realm only
    if the registry's `Bearer` challenge names the same realm origin. Nothing
    is cached: the check is per challenge, so no client or middleware state is
    added and `supports_download_fork()` is unaffected.
- A `401` from the upload origin **without** `WWW-Authenticate` uses the same
  registry probe. The probe goes to the registry base URL and is validated
  against the registry origin, never the upload origin. Its challenge is then
  answered for the upload-origin request, and its realm passes the constraint
  by construction.
- This check runs before any token request for password, identity-token and ACR
  refresh-token credentials alike. Otherwise the client raises `AuthError("Upload
  origin requested an untrusted token realm")` and sends no credential.
- Registry-origin challenges keep today's behavior unchanged. That includes
  today's realm handling for the password flow, which `_validate_token_realm`
  does not check (existing behavior, out of scope).

**Residual risk restated (for D2 reconfirmation):**

- **Basic credentials:** a `Basic` challenge from the upload origin receives the
  registry username and password.
- **Token flows:** a `Bearer` challenge from the upload origin sends the
  password, identity token or ACR refresh token only to an allowed realm.
- **Self-named realm:** because the upload origin is itself an allowed realm, a
  compromised delegated host can name itself as the realm and receive the
  password, identity token or ACR refresh token directly.
- **Chosen scope:** the upload-origin challenge supplies `service` and `scope`,
  so a compromised delegated host can name the registry's realm with any scope
  the credentials permit and receive the resulting token on the retried
  request. The scope is not constrained to the upload's repository.
- **Who can cause this:** a compromised or malicious registry (by naming a
  hostile upload origin), or a compromised delegated upload host. Either one
  can capture the credentials or tokens it receives in the cases above.
  Neither can send credentials to a token realm outside the allowed set.

**Other mitigations:**

- Cross-origin locations must use `https` unless the client is `--insecure`.
- URLs with userinfo, Unicode authorities or invalid ports are rejected, using
  the existing `_url_origin` rules.
- Within a session, a rotated `Location` may only stay on the current upload
  origin or return to the registry origin. A third origin is rejected.
- Automatic HTTP redirects keep today's redirect-credential stripping.
- Session URLs, query tokens and IDs stay redacted in errors, logs and reports,
  using the existing URL redaction behavior.

### 13. Risks

Likelihood (L) and impact (I) are judgments, rated Low (L), Medium (M) or High (H).

| Risk | L | I | Mitigation |
| --- | --- | --- | --- |
| Credential exposure to a delegated host or its realm | L | H | §12 realm and origin constraints; owner decision D2, to be reconfirmed at the breakdown gate. |
| A registry that works today returns another 2xx for a chunked `POST` or PATCH and now fails | L | M | It is a registry MUST. The release notes call it out. Recourse is in §14. |
| An absolute `Location` on another hostname that worked only because RegShape reduced it to a path | L | M | Same-hostname locations keep today's behavior (§D2). Recourse is in §14. |
| Lenient registries omit `Range` or `Location` on `202` | M | L | Accept an absent header (documented deviation). A present but mismatched `Range` triggers reconciliation. |
| A registry does not support the status `GET` | M | L | Reconciliation fails with the status-query error. The original cause is preserved, and budget `0` restores today's behavior. |
| A registry mishandles a bodied closing `PUT` | M | L | Final chunk in the `PUT` is opt-in (default off). |
| `Range: 0-0` is ambiguous (empty vs one byte) | M | L | R5's bounded two-step disambiguation (§D3). |
| A registry minimum above the ceiling | L | L | Fails fast with a clear message (§D1). |

### 14. Rollout and milestones

- There is no feature flag. Conformance fixes apply by default, and the
  reconciliation budget can be set to `0`.
- **User recourse:** if the strict `202` rule or cross-origin following breaks a
  registry that worked before, there is no in-product switch. The recourse is to
  pin the previous release and report the registry. This is accepted as a
  trade-off for spec conformance.
- **Communication:** the 0.3 GitHub release notes list every §F behavior change
  and the D2 credential note, with a link to the credential documentation (W5).
- The work ships in milestone 0.3 as the five items in §PM-6. Rollback reverts
  merge commits in the order in §N.

## Part II: engineering design

### A. Abstract

Make the existing sequential chunked uploader conform to v1.1.1. Add a pending
buffer that honors a minimum chunk length and lets the final chunk ride on the
`PUT`. Add a bounded offset reconciler built on the upload-status `GET`. Make the
upload session origin-aware, with session-scoped delegated-origin authentication.

### B. Prerequisites and authority

Design and breakdown approval by the owner (gate 2), including reconfirmation
of D2 against §12. Implementation needs the separate time-window authorization
(D5). There are no external prerequisites.

### C. Introduction

The affected components are:

- `libs/blobs/operations.py`: chunked loop, error mapping, new helpers.
- `libs/models/blob.py`: `BlobUploadSession`.
- `libs/transport/` (`middleware.py`, `models.py`, `urls.py`, `client.py`): a
  per-request upload origin for dispatch and authentication.
- `libs/auth/registryauth.py`: realm constraint for upload-origin challenges.
- `cli/blob.py`: two chunked-only options.

The specs to update are `specs/operations/blobs.md`, `specs/models/blob.md`,
`specs/cli/blob.md` and `specs/request-reporting.md` (the call mapping in §11,
with no schema change).

### D. Design

#### D1. Conformant request and response handling (G1–G5)

1. **POST.** Send an explicit `Content-Length: 0`. Require status `202` and a
   non-empty `Location`. Otherwise raise `BlobError("Upload initiation requires
   HTTP 202 with a Location")`. The existing 401/400/404/416 mappings are kept.
   Read `OCI-Chunk-Min-Length`:
   - a positive decimal integer of at most `_MAX_CHUNK_MIN_LENGTH` is honored;
   - an absent, empty or non-integer value is ignored (it is a SHOULD) and logged
     at debug;
   - a value above the ceiling raises `BlobError("Registry minimum chunk length
     exceeds supported maximum")`. This is intended even for small blobs,
     because `total_size` may be unknown and the check must happen before any
     buffering.
2. **Effective chunk size.** `E = max(chunk_size, min_length)`.
   `_validate_chunk_size` still validates the caller's value first.
3. **PATCH.** Send `Content-Range: <start>-<end>` (no `/*`), `Content-Length`
   and `Content-Type: application/octet-stream`. Require `202`. Any other 2xx
   raises `BlobError("Chunk upload requires HTTP 202")`. On `202`:
   - **`Location`:** if present, rotate it via D2. If absent, keep the current
     URL (lenient).
   - **`Range`:** if present, parse it with `_parse_upload_range`, which
     accepts only `^0-[0-9]+$` and rejects overflow. A malformed value raises
     `BlobError("Registry returned an invalid upload Range")`.
     - If it equals `0-(start+len-1)`, accept the chunk.
     - Any other value is a **mismatched `Range`**, handled by D3. Before D3
       ships (W2 alone), or with a budget of `0`, a mismatch raises
       `BlobError("Registry reported an unexpected upload offset")`.
     - If `Range` is absent, accept the chunk.
4. **Pending buffer.** Keep one `pending: bytearray`, topped up from `source`
   until it holds `E` bytes or `source` reaches EOF. Rule: every chunk except
   the final one is exactly `E` bytes, including a resend after
   reconciliation, which is topped up from `source` before it is sent. Source
   reads stay within `source.read(n)`. The source is never seeked, closed or
   re-read.

#### D2. Origin-aware upload session (G6, D2)

**Model.**

- `BlobUploadSession` gains `origin: str | None` (default `None`, meaning the
  registry origin).
- When `origin` is set, it is a normalized `scheme://host[:port]` origin with
  no path, query or userinfo. Otherwise `__post_init__` raises `ValueError`.
- `upload_path` keeps its existing contract: a non-empty path (plus query)
  starting with `/`. The request URL is `origin + upload_path` when `origin` is
  set.
- The existing public invariant is unchanged, and `origin` is an additive field.

**Resolution.**

- A new `BlobUploadSession.resolve(location, *, response_url, registry_base_url,
  insecure, current_origin=None)` replaces internal uses of `from_location`.
- `from_location` keeps its current behavior, including the `/v2/` check, for
  compatibility.
- `response_url` is the **final** URL of the response that carried the
  `Location` (`requests.Response.url`, after redirects).
- `resolve` works as follows:
  - **Trust check:** the origin of `response_url` must be the registry origin
    or `current_origin`. Otherwise raise `BlobError("Upload Location changed to
    an untrusted origin")`. This also applies when a `POST` or PATCH was
    redirected to a third origin.
  - **Resolution:** resolve `location` against `response_url` (RFC 3986 §5).
  - **Registry hostname:** if the resolved URL's ASCII hostname equals the
    registry's hostname (case-insensitive), store its path plus query with
    `origin=None`, even if the scheme or port differs. This preserves today's
    behavior (for example behind a TLS-terminating proxy).
    - Any non-empty path is accepted, not only `/v2/` paths. v1.1.1 allows
      any path.
  - **Other hostname:** store path plus query and record `origin`.
    - Require `https` unless the client is insecure; otherwise raise
      `BlobError("Insecure cross-origin upload Location")`.
    - Reject a third origin when `current_origin` is set and differs (§12).
  - In every case the session-ID segment must be non-empty.
- `_split_upload_path` and the closing `PUT` keep critical query parameters and
  append `digest`.

**Transport plumbing.**

- `RegistryRequest` gains an internal `origin: str | None`. The terminal handler
  dispatches to `origin + url` instead of `base_url + url` when it is set.
- `AuthMiddleware` passes it to `require_authentication_origin` in place of
  `base_url`, for that request only, and applies the §12 realm constraint.
  The authenticated retry it rebuilds after a `401` copies `origin` along with
  the other preserved fields, so the retried PATCH, `PUT` or status `GET`
  (with its body and new `Authorization` header) goes to the upload origin.
  The `RegistryRequest` docstring's list of retry-preserved fields is updated.
  Any `GET /v2/` probe it builds from such a request (§12) has `origin=None`,
  so it goes to the registry base URL and is validated against the registry
  origin. No attribute is added to `AuthMiddleware` or `RegistryClient`, so
  `supports_download_fork()` keeps its exact attribute sets.
- The value reaches the request through a private keyword, `_upload_origin`,
  that `RegistryClient.request` accepts and removes before dispatch. Blob code
  passes it only for a cross-origin session.
- No public signature changes. A request without it behaves exactly as today.
- A cross-origin session requires a `RegistryClient` with the middleware
  pipeline. With `enable_middleware=False` (legacy path) or a custom client,
  the upload raises `BlobError("Cross-origin upload Location requires the
  middleware transport")` before dispatching to the delegated host.

This applies to every upload facade (monolithic, streamed, chunked), because
they share the same `Location` semantics (§1).

#### D3. Offset reconciliation (G7, D3)

**Triggers.** Reconciliation runs within the budget `max_offset_recoveries`
(counted per upload session) when:

- a PATCH returns `416`;
- a PATCH returns `202` with a mismatched `Range` (D1.3);
- the closing `PUT` returns `416` while it carries the final chunk (D4).

Transport exceptions (`requests.exceptions.RequestException`) are **not**
triggers. They propagate unchanged, as documented in
[blobs.md](blobs.md#_raise_for_upload_error) today.

**Status query.** `GET <current upload URL>`, with the same origin trust as D2.

- It is sent as a streamed request, which bypasses `CachingMiddleware` reads
  and writes, and it is closed after the headers are read. A cached `Range` is
  therefore never reused, even with `TransportConfig(enable_caching=True)`.
- The response must be `204` with a parsable `Range`. Any other status, or a
  missing or invalid `Range`, raises the status-query error (§PM-5). The
  original error is preserved as the cause.
- A `401` goes through the existing challenge flow.
- A transport exception from the status `GET` propagates unchanged, with the
  original error as its context.

**Applying the result.** If the response carries a `Location`, rotate to it.
Let `A` = the end of the reported range + 1 (the bytes accepted), `C` = the
confirmed offset before the in-flight chunk, and `L` = the in-flight length.
Rules are evaluated in order, and the first match wins:

| Rule | Condition | Action |
| --- | --- | --- |
| R5 | `Range: 0-0` and `C == 0` | Ambiguous: `A` is either `0` or `1`. Apply the two-step disambiguation below. |
| R1 | `A == C + L` | The chunk was accepted: advance, with no resend. |
| R2 | `C <= A < C + L` | Resend `pending[A-C:]`, topped up per D1.4. |
| R3 | `A < C` | Fatal: the registry regressed previously acknowledged bytes. No seek is needed or attempted, so non-seekable sources work. |
| R4 | `A > C + L` | Fatal: the registry claims bytes that were never sent. |

**R5 disambiguation (bounded).** `distribution` reports `0-0` for both an
empty session and a one-byte session
([blobupload.go](https://github.com/distribution/distribution/blob/82423513050a9a72fdfc8d0c76649ccfb9e672dd/registry/handlers/blobupload.go#L380-L389)).

1. **First guess:** `A = 0`, so resend all of `pending`.
2. **Second guess:** if that resend is rejected again (another `416` or
   mismatched `Range`) and the next status `GET` again reports `0-0`, use
   `A = 1`, applying R1 if `L == 1` and R2 otherwise.
3. **Stop:** if that is also rejected, raise `BlobError("Registry upload offset
   is ambiguous")` without further guesses, regardless of the remaining budget.

Each guess consumes budget, so resolving the lost one-byte case needs a budget
of at least `2` (the default is `3`). This covers a fully accepted one-byte
PATCH whose response was lost: the first guess gets a `416`, and the second
advances under R1. If the budget runs out when the first guess is rejected,
the normal exhaustion error for that rejection's trigger applies (§PM-5), not
the ambiguity error. The ambiguity error is raised only when the second guess
is rejected.

**Budget.** The exact errors for each trigger, at a budget of `0` and on
exhaustion, are in §PM-5. With `max_offset_recoveries=0`, a `416` raises
exactly today's error.

**Cancellation.** `KeyboardInterrupt`, observer and source exceptions are never
reconciled. They propagate unchanged, as today, with no `DELETE` and no
rollback.

**Progress.** Progress advances only by newly accepted bytes, at the single
point where acceptance is confirmed, so R1 and R2 never double-count.

#### D4. Final chunk in the closing PUT (G8, D4)

- With `final_chunk_in_put=True`, read ahead: once `pending` is full, try one
  more `read`.
  - **EOF:** `pending` is the final chunk.
  - **Data:** PATCH `pending` and carry the read-ahead bytes forward.
- **Size check before dispatch:** when `total_size` is known, `C +
  len(pending)` must equal it before the bodied `PUT` is sent. Otherwise raise
  the existing `check_complete()` error ("Transfer byte count does not match
  the trusted total_size") with **no** `PUT`. This preserves today's rule that
  a short source is never committed.
- Send the final chunk on the closing `PUT` with `Content-Range:
  <start>-<end>`, `Content-Length` and `Content-Type:
  application/octet-stream`.
- A zero-byte or empty-remainder blob sends the empty `PUT` exactly as today,
  keeping the caller's `content_type` header.
- A one-chunk blob becomes `POST` + bodied `PUT`, with zero PATCHes.
- **Progress:** emit `COMMITTING` before the `PUT`. After the `201` and commit
  checks, `advance` by the final bytes not yet counted, then run
  `check_complete()`, `VERIFYING` and `COMPLETED`. Report acknowledgement
  covers the full blob after the `201`.
- **`416` on the bodied `PUT`:** reconcile via D3.
  - **R1:** the final chunk was accepted, but the session is still open.
    Close it with an empty `PUT <location>?digest=<digest>` (no
    `Content-Range`), as on the default path.
  - **R2:** resend the remainder on a new bodied `PUT`.
  - Either way, progress advances once, after the closing `201`.
- Default `False` keeps today's empty `PUT`.

#### D5. CLI wiring

`blob upload` passes `max_offset_recoveries` and `final_chunk_in_put` straight
to `upload_blob_chunked_result`; the CLI owns no protocol logic. Validation:

- `--max-offset-recoveries` uses `click.IntRange(0, 100)`, matching the
  library range.
- Either option without `--chunked` is a usage error whenever Click reports
  its parameter source as the command line (`ctx.get_parameter_source`), so an
  explicit default value is also rejected. `--chunk-size` keeps its existing
  behavior (§7).

`layout push --chunked` and `docker push --chunked` use the library defaults.
Exposing these options there is not proposed; it can be a later item if wanted.

### PM-1. Requirements traceability

| Requirement | Design | Item |
| --- | --- | --- |
| G1, G2, G3, G4, G5 | D1 | W2 |
| G6 / D2 | D2, §12 | W1 |
| G7 / D3 | D3 | W3 |
| G8 / D4 | D4 | W4 |
| CLI exposure | D5 | W3, W4 |
| Docs and release notes | §14, §PM-6 | W5 |

### PM-2. API and CLI contracts

- **Library, public:**
  - two keyword-only parameters on `upload_blob_chunked` and
    `upload_blob_chunked_result`, with the validation in §7B;
  - `BlobUploadSession` gains an additive `origin` field and `resolve()`. The
    `upload_path` invariant is unchanged.
- **Library, internal:**
  - `_parse_upload_range`, `_reconcile_upload_offset` and
    `_MAX_CHUNK_MIN_LENGTH`;
  - `RegistryRequest.origin`;
  - the private `_upload_origin` keyword on `RegistryClient.request`;
  - the per-challenge registry realm check in `AuthMiddleware` (§12), which
    reuses `_probe_v2_challenge` and stores no state.
- **CLI:** two options on `blob upload` (§7).
- **No removals, renames or public signature breaks.**

### PM-3. Metrics, usage and cost

- **Local signals only:** there is no telemetry backend. Request reports and
  `--time-scenarios` record the status `GET` and resend calls (§11) under the
  existing `blob upload chunked` scenario.
- **No post-release usage signal:** RegShape is a local client with no hosted
  collection, by design. Real-world use of reconciliation and cross-origin
  following is therefore not measured, and issue reports are the feedback
  channel.
- **Request count:** see §8, including the extra registry `/v2/` request for
  each third-party-realm challenge on a cross-origin session. Otherwise
  unchanged on the happy path, or one lower with the final
  chunk sent on the `PUT`.

### PM-4. Authentication, authorization and networking

The §12 rules apply. For upload-origin challenges, the challenge-issuer check
uses the session's upload origin, and the token realm must pass §12's realm
constraint for every credential type. Registry-origin challenges, proxy and
environment authentication rules are unchanged.

### PM-5. Errors, resilience and boundaries

All new errors are `BlobError`, or `AuthError` for authentication. None
includes remote prose or session IDs, and the CLI keeps exit code `1`. Messages
marked † end with the screened ` (origin <scheme>://<host>[:<port>])` suffix
from §11, or omit it when screening fails.

| Case | Exception and message | `status_code` |
| --- | --- | --- |
| Initiation not `202` + `Location` | `BlobError("Upload initiation requires HTTP 202 with a Location")` | response status |
| PATCH 2xx other than `202` | `BlobError("Chunk upload requires HTTP 202")` | response status |
| Malformed `Range` | `BlobError("Registry returned an invalid upload Range")` | `202` |
| Minimum above ceiling | `BlobError("Registry minimum chunk length exceeds supported maximum")` | `202` |
| `416`, budget `0` | `BlobError("Offset mismatch during chunked upload")` (today's error, unchanged) | `416` |
| `416`, budget exhausted | `BlobError("Offset mismatch during chunked upload after <n> offset recoveries")` | `416` |
| Mismatched `Range`, budget `0` or before W3 | `BlobError("Registry reported an unexpected upload offset")` | `202` |
| Mismatched `Range`, budget exhausted | `BlobError("Registry reported an unexpected upload offset after <n> offset recoveries")` | `202` |
| Status query not `204` or invalid `Range` | `BlobError("Upload status query failed during offset recovery")` | status-query response status |
| Status query transport failure | original `requests.exceptions.RequestException`, unchanged | n/a |
| R3 | `BlobError("Registry regressed acknowledged upload offset")` | `204` (the status response) |
| R4 | `BlobError("Registry reported an upload offset beyond sent data")` | `204` |
| R5 still ambiguous | `BlobError("Registry upload offset is ambiguous")` | the status of the rejected second guess: `416`, or `202` for a mismatched `Range` |
| Untrusted or third origin | `BlobError("Upload Location changed to an untrusted origin")` † | response status |
| `http` cross-origin | `BlobError("Insecure cross-origin upload Location")` † | response status |
| Cross-origin without middleware | `BlobError("Cross-origin upload Location requires the middleware transport")` † | response status |
| Disallowed realm | `AuthError("Upload origin requested an untrusted token realm")` (fixed string, no origin) | n/a |
| Invalid option values | the two `BlobError` messages in §7B | `None` |

Primary-error precedence and response cleanup follow `ClosingResponse`, as today.

### E. Risk identification and assessment

§13 rates every identified risk by likelihood and impact. The highest-impact
risk is the credential exposure accepted in D2, constrained by §12. The
Medium-likelihood risks are lenient-registry header omissions, missing
status-`GET` support, registries that mishandle a bodied `PUT`, and the `0-0`
ambiguity. They are handled by explicit leniency, a preserved original cause,
an opt-in default and R5's bounded disambiguation respectively.

### F. Breaking changes

These behavior changes are default-on:

- On the **chunked** path only, a `POST` or PATCH answered with a 2xx other
  than `202` now fails. The monolithic and streamed facades keep today's
  `POST` handling.
- A present but malformed PATCH `Range` now fails. A mismatched `Range` is
  reconciled, or fails if recovery is impossible.
- An `OCI-Chunk-Min-Length` above 256 MiB now fails, even from a conformant
  registry.
- An absolute `Location` on another hostname is now followed under §12 (for
  every upload facade), instead of being reduced to a path on the registry.
  `BlobUploadSession` gains an `origin` field. Cases that succeeded today by
  that reduction and now **fail** instead:
  - with `enable_middleware=False` or a custom client;
  - with an `http` delegated location on a client that is not `--insecure`;
  - when a rotated `Location` moves to a third origin;
  - when the `Location` has userinfo, a Unicode authority or an invalid port;
  - when the `Location` came from a response redirected to a third origin;
  - when the followed delegated host's challenge names a token realm outside
    §12's allowed set (`AuthError`).

  This list is exhaustive for the origin changes in this design.
- With `final_chunk_in_put=True` (opt-in), the caller's `content_type` is not
  sent on a bodied closing `PUT` (§7B).
- `416` is recovered by default. `max_offset_recoveries=0` restores today's
  `416` behavior exactly.

**Unchanged:** transport exceptions still propagate as
`requests.exceptions.RequestException`. There are no API signature breaks.

### G. Security risk management

§12. Tests prove that:

- a third-origin rotation is rejected;
- an `http` cross-origin location is rejected unless insecure;
- a `401` from an untrusted origin is still refused;
- credentials are not sent to a rejected origin;
- an upload-origin challenge naming a disallowed realm sends no password,
  identity token or ACR refresh token;
- an upload-origin challenge naming an allowed realm succeeds;
- registry-origin challenge behavior is unchanged.

### H. Privacy and data sovereignty

Blob bytes may now go to a registry-delegated host, which is the protocol's
intent. No new data is collected or persisted.

### I. Observability risk management

Existing redaction covers delegated-origin session URLs. Tests assert that no
session query token appears in errors, logs or reports, and that the origin
suffix on §PM-5 errors contains only the validated scheme, host and port.

### J. Dependencies

None added.

### K. Deployment and buildout

Library and CLI release only, with release notes (§14).

### L. Multi-tenancy and contention

Session-scoped trust prevents origin leakage across concurrent operations that
share a client. The §12 realm check stores nothing on the client or
middleware, so concurrent operations share no new state.

### M. Regression assessment

The following existing suites must stay green, and the full `pytest` run covers
the rest:

- `test_blob_operations.py`, `test_blob_cli.py` and `test_blob_model.py`
- `test_stream_upload.py` and `test_transfer_progress.py`
- `test_push_request_report.py` and `test_request_report_cli.py`
- `test_layout_push.py`, `test_docker_operations.py`, `test_docker_cli.py` and
  `test_artifact_push.py`
- `test_image_progress.py` and `test_progress_display.py`
- `test_request_observation.py`
- the auth and transport middleware tests, including
  `test_auth_challenge_origin.py`

Fixtures that assert `/*` or a non-`202` PATCH must be updated deliberately,
not loosened.

### N. Rollback

Each item is an independent merge commit. Revert in reverse dependency order:
W4, then W3, then W1 and W2 in either order. W1 and W2 do not depend on each
other.

### PM-6. Engineering phasing, estimates and work breakdown

Estimates are initial engineer-day judgments (implement / test).

| Item | Deliverable | Depends on | Days |
| --- | --- | --- | --- |
| W1 | Origin-aware upload session, session-scoped delegated authentication and realm constraint (D2, §12) | Approved design | 2.5 / 2 |
| W2 | Conformant POST/PATCH handling, `Range` verification, minimum chunk length, pending buffer, strict fake registry fixture (D1) | Approved design | 2 / 1.5 |
| W3 | Offset reconciliation and `max_offset_recoveries` in library and CLI (D3, D5) | W1, W2 | 2 / 2 |
| W4 | Final chunk in the closing `PUT` and `final_chunk_in_put` in library and CLI (D4, D5) | W2, W3 | 1.5 / 1.5 |
| W5 | Final user documentation, release notes and capability close-out | W1–W4 | 1 / 0.5 |

Each code item updates its own `specs/` reference sections and source
docstrings. W5 is the single mandatory final documentation item.

#### Acceptance criteria per item

**W1 — Origin-aware upload session**
- [ ] `BlobUploadSession.resolve` resolves relative and absolute `Location`
      against the final response URL. Registry-hostname results keep
      `origin=None` and accept any non-empty path. Other-hostname results
      record `origin`, and `upload_path` always starts with `/`.
- [ ] A `Location` from a response whose final URL is not on a trusted origin
      is rejected, including after a redirect.
- [ ] Cross-origin PATCH, `PUT` and status `GET` requests go to the delegated
      host (the initiating `POST` always goes to the registry). A `401` there
      is negotiated with the registry's credentials (D2), and the
      authenticated retry, with its body, also goes to the delegated host.
- [ ] An upload-origin challenge whose realm is outside §12's allowed set
      raises `AuthError` and sends no password, identity token or ACR refresh
      token. An allowed realm succeeds, including a third realm origin
      confirmed by the registry's own `/v2/` challenge. Registry-origin
      challenges are unchanged (regression test).
- [ ] A `401` from the upload origin without `WWW-Authenticate` probes the
      registry base URL (validated against the registry origin), not the
      upload origin.
- [ ] `supports_download_fork()` still returns `True` for a default client
      after a cross-origin upload (regression test).
- [ ] An `http` cross-origin location is rejected unless the client is
      insecure. A rotation to a third origin, userinfo or a Unicode authority
      is rejected before dispatch.
- [ ] A cross-origin session with `enable_middleware=False` or a custom client
      fails with the PM-5 message before dispatch.
- [ ] Requests without an upload origin keep the existing 401-origin refusal
      (regression test).
- [ ] No session token or ID appears in errors, logs or request reports. The
      origin errors in PM-5 carry only the screened origin suffix (§11), and
      a `Location` host containing a control character or `ESC` yields no
      suffix. The realm error never names a realm.
- [ ] `from_location` keeps its current public behavior. The monolithic and
      streamed facades follow cross-origin sessions.
- [ ] The new cross-origin and redirect tests also run in the `urllib3-legacy`
      CI job.
- [ ] `specs/models/blob.md` and transport docstrings are updated.

**W2 — Conformant request and response handling**
- [ ] A strict fake-registry test fixture rejects `Content-Range` that does not
      match `^[0-9]+-[0-9]+$`, out-of-order ranges and non-octet-stream chunks.
- [ ] PATCH sends `Content-Range: <start>-<end>` with inclusive bounds; the
      `POST` sends `Content-Length: 0`.
- [ ] A non-`202` 2xx on the `POST` or a PATCH fails with the PM-5 messages,
      and existing 401/400/404/416 mappings are unchanged.
- [ ] A matching `Range` is accepted, an absent `Range` or `Location` is
      tolerated, a malformed `Range` fails, and a mismatched `Range` fails with
      "Registry reported an unexpected upload offset" (until W3).
- [ ] `OCI-Chunk-Min-Length` raises the effective chunk size. Invalid values
      are ignored, values above the ceiling fail, and every chunk except the
      final one is exactly the effective size. The effective chunk size and
      ignored minimums are logged at `DEBUG` (§11).
- [ ] Progress, request-report chunk identity and acknowledged-byte tests pass
      unchanged in meaning. `layout push --chunked` works against the strict
      fixture.
- [ ] `specs/operations/blobs.md` chunked sections are updated.

**W3 — Offset reconciliation**
- [ ] A PATCH `416` or a mismatched `Range` triggers the status `GET`, applying
      R5 first, then R1–R4. A resend uses the buffered remainder and never
      seeks the source.
- [ ] R5 tests cover a genuinely empty session, an accepted first byte with
      `L > 1`, and an accepted one-byte PATCH whose response was lost. A second
      ambiguous rejection fails with "Registry upload offset is ambiguous".
- [ ] R3 and R4 fail with the PM-5 messages and status codes. A status `GET`
      that is not `204` or has no valid `Range` is fatal and preserves the
      original cause. A transport exception from it propagates unchanged.
- [ ] With `enable_caching=True`, two recoveries on the same upload URL each
      read a fresh status response.
- [ ] Transport exceptions on a PATCH propagate unchanged (no reconciliation).
- [ ] The budget is enforced per session. `max_offset_recoveries=0` reproduces
      today's `416` error exactly. Exhaustion uses the PM-5 messages.
- [ ] Invalid `max_offset_recoveries` values fail before network access.
- [ ] Progress never double-counts. Request reports record each resend as a new
      `range_restart` call with the same chunk index, and the status `GET` as a
      separate call (§11). `specs/request-reporting.md` documents this mapping.
- [ ] `KeyboardInterrupt`, observer and source errors are never reconciled.
- [ ] Each reconciliation outcome (`advanced`, `resent`, `fatal`) is logged at
      `DEBUG` without session URLs or IDs (§11).
- [ ] `blob upload --max-offset-recoveries` is wired straight through with
      `IntRange(0, 100)`, and using it without `--chunked`, even with an
      explicit default value, is a usage error.
- [ ] The specs are updated.

**W4 — Final chunk in the closing PUT**
- [ ] With `final_chunk_in_put=True`, the last chunk travels on the closing
      `PUT` with `Content-Range`, `Content-Length` and
      `Content-Type: application/octet-stream`. A one-chunk blob sends no
      PATCH, and a zero-byte blob is unchanged.
- [ ] With a known `total_size`, a short or long source fails with the
      existing size-mismatch error and sends **no** `PUT` (test with six bytes
      and `total_size=7`).
- [ ] The `PUT` still requires `201` and digest confirmation. Progress
      ordering follows D4, and progress advances exactly once for the final
      bytes.
- [ ] A `416` on a bodied `PUT` reconciles via W3. R1 closes the session with
      an empty digest `PUT`, and R2 resends the remainder.
- [ ] The bodied `PUT` sends `application/octet-stream`, and the empty `PUT`
      keeps the caller's `content_type` (§7B). Request reports record the
      bodied `PUT` as a publication call with the final chunk's index and
      range (§11).
- [ ] The default `False` keeps byte-for-byte identical request sequences for
      existing tests.
- [ ] `blob upload --final-chunk-in-put` is wired straight through, and using
      it (or `--no-final-chunk-in-put`) without `--chunked` is a usage error.
- [ ] The specs are updated.

**W5 — Final documentation (mandatory)**
- [ ] User documentation describes conformant behavior, reconciliation,
      cross-origin locations with their security note, and the final chunk in
      the `PUT`, including CLI examples. The pages to update are:
  - `docs/guides/live-transfer-progress.md` (CLI examples and recovery
    behavior);
  - `docs/library/transfer-progress.md` (library parameters and progress);
  - `docs/guides/request-reports.md`, `docs/library/request-reports.md` and
    `docs/cli/request-reports.md` (resend and status-`GET` calls);
  - `docs/library/auth.md` and `docs/guides/credential-setup.md` (the D2
    credential note and realm constraint);
  - `docs/project-state.md`.
- [ ] Every statement is grounded in the merged W1–W4 behavior, and links
      resolve.
- [ ] Draft 0.3 release-note text lists every §F behavior change and the D2
      credential note.
- [ ] Any optional manual `distribution` check is recorded with its version and
      result.
- [ ] The [#133](https://github.com/toddysm/regshape/issues/133) capability row
      in `docs/project-state.md` moves to Implemented.

### PM-7. Test plan and CI

| Coverage | Evidence |
| --- | --- |
| G1–G5 | Strict fake-registry unit tests in `test_blob_operations.py` |
| G6 / §12 | Model tests in `test_blob_model.py`; transport auth-origin and realm tests; cross-origin network-fixture tests for `401` negotiation, realm rejection, redirects and third-origin rejection |
| G7 | Rule tests R1–R5 (including both R5 cases), budget, retry-induced `416`, caching-enabled recovery, transport-error and cancellation precedence |
| G8 | Request-sequence, pre-`PUT` size check, progress-ordering and `416`-on-`PUT` tests |
| CLI | `test_blob_cli.py` option wiring and usage errors |
| Regression | Full `pytest` run locally and in CI |

**CI jobs:**

- The `pytest` matrix (Python 3.10–3.12) runs every test file, including all
  new tests.
- W1 adds `test_blob_model.py` and the new cross-origin/redirect test module to
  the `urllib3-legacy` job's explicit list, because redirect-credential
  stripping depends on library versions.
- No other CI change.

No live-registry test is required for merge. An optional manual check against
a local `distribution` registry may be recorded (W5). The R5 assumption is
grounded in the cited `distribution` source; it ships verified only against
the fixture unless that manual check is recorded.

### O. Next actions and launch checklist

1. Owner reviews this design and the PM-6 breakdown and acceptance criteria,
   and reconfirms D2 against the restated §12 residual risk.
2. Create W1–W5 as native sub-issues of #133 with these dependencies.
3. Owner grants the delivery time window (D5). Deliver one ready item at a time.

### P. References

- OCI Distribution Specification v1.1.1, §"Pushing a blob in chunks" and
  §"Pushing blobs" (`Location` rules).
- RFC 3986 §5 (reference resolution) and RFC 9110 §15.5.17 (`416`).
- [distribution `blobupload.go` at `8242351`](https://github.com/distribution/distribution/blob/82423513050a9a72fdfc8d0c76649ccfb9e672dd/registry/handlers/blobupload.go#L380-L389)
  (`Range` reporting).
- [blobs.md](blobs.md), [../models/blob.md](../models/blob.md),
  [../cli/blob.md](../cli/blob.md), [../url-redaction.md](../url-redaction.md),
  [../request-reporting.md](../request-reporting.md).
