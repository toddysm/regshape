# OCI-conformant chunked blob uploads: requirements and engineering design

- **Status:** Draft revision 1; awaiting owner approval. No runtime implementation.
- **Feature epic:** [#133](https://github.com/toddysm/regshape/issues/133).
- **Target:** milestone 0.3, not a release commitment.
- **Baseline:** `b1ddf54c955859c8e16e49c20b4a60fcd2ed73b4`, inspected 2026-12-16.
- **Normative source:** [OCI Distribution Specification v1.1.1, "Pushing a blob in chunks"](https://github.com/opencontainers/distribution-spec/blob/v1.1.1/spec.md#pushing-a-blob-in-chunks).
- **Approval boundary:** approving this document, its work breakdown and each
  item's acceptance criteria is separate from authorizing implementation. Do not
  merge this design or start implementation implicitly.

Open Container Initiative (OCI), command-line interface (CLI), application
programming interface (API), product requirements document (PRD), engineering
design document (EDD) and continuous integration (CI) are abbreviated below.
New APIs, defaults, flags and estimates are **proposals for review**.

### Owner decisions incorporated (2026-12-16)

| ID | Decision |
| --- | --- |
| D1 | Full PRD + EDD design reviewed before breakdown approval. |
| D2 | A cross-origin upload `Location` is **followed with the same credentials**. |
| D3 | `416 Requested Range Not Satisfiable` offset recovery is **in scope now**. |
| D4 | Uploading the **final chunk in the closing `PUT`** is **in scope**. |
| D5 | Delivery happens later in an owner-granted autonomous time window, after design, breakdown and per-item acceptance criteria are approved. |

## Part I: product requirements

### 1. Executive overview

RegShape already implements chunked uploads (`upload_blob_chunked`,
`upload_blob_chunked_result`, `blob upload --chunked`, and chunked `layout push`).
This feature makes that existing path conform to OCI Distribution v1.1.1,
adds bounded in-invocation recovery from offset mismatches, follows
registry-delegated upload locations on other origins, and optionally sends the
final chunk in the closing `PUT`. It does **not** add parallel chunk upload,
cross-invocation resume or a second upload implementation.

### 2. Problem and evidence

Source inspection of
[operations.py](../../src/regshape/libs/blobs/operations.py) (`_upload_blob_chunks`)
and [blob.py](../../src/regshape/libs/models/blob.py) (`BlobUploadSession`)
against the published v1.1.1 text found the gaps below. Evidence is source
inspection and the specification text; no field failure reports or
registry-specific incident data have been collected.

| # | v1.1.1 requirement (keyword) | Current behavior | Class |
| --- | --- | --- | --- |
| G1 | PATCH `Content-Range: <range>`, inclusive, MUST match `^[0-9]+-[0-9]+$` | Sends `start-end/*` | **Conformance gap** |
| G2 | Chunked `POST` MUST include `Content-Length: 0` | Implicit from the HTTP stack, not asserted | Conformance hardening |
| G3 | `POST` returns `202` + `Location` (monolithic section) | Any 2xx accepted | **Conformance gap** |
| G4 | Each PATCH MUST return `202` and MUST include `Location` and `Range: 0-<end>` | Any 2xx; `Range` ignored | **Conformance gap** |
| G5 | Chunks except the final one SHOULD be at least `OCI-Chunk-Min-Length` | Header ignored | **Conformance gap** (SHOULD) |
| G6 | `<location>` MAY be absolute, "does not necessarily need to be provided by the registry itself" | Host dropped; non-`/v2/` paths rejected; a 401 from another origin is refused | **Conformance gap** |
| G7 | Out-of-order chunk → `416`; `GET <location>` returns `204` + `Range` + `Location` to recover | `416` is terminal | **Optional recovery, in scope (D3)** |
| G8 | Final chunk MAY be sent in the closing `PUT` with `Content-Range`/`Content-Length`/`Content-Type: application/octet-stream` | Always an empty `PUT` | **Optional enhancement, in scope (D4)** |
| C1 | Use each response `Location` for the next request | Implemented | Conformant |
| C2 | Chunks in order; first range starts at `0` | Implemented, sequential | Conformant; must stay sequential |
| C3 | Closing `PUT <location>?digest=<digest>` returns `201` + `Location` | Implemented with digest confirmation | Conformant |
| C4 | Preserve `<location>` critical query parameters | Implemented | Conformant |
| C5 | Zero-byte blob: no PATCH, closing `PUT` | Implemented | Conformant |

### 3. Customer scenarios

Role-based stories illustrate the owner's request; they are not claimed customers.

1. **Registry tester** pushes a layer with `blob upload --chunked` to a registry
   that strictly validates `Content-Range` and expects the request to succeed.
2. **Platform engineer** pushes to a registry that hands out a presigned or
   storage-tier upload `Location` on another host, and expects the push to work
   with the credentials already stored by `auth login`.
3. **Python caller** uploads a large blob over an unreliable link. A retried
   PATCH that the registry had already accepted causes a `416`, and the upload
   should reconcile and finish instead of failing.
4. **Operator** of a registry with a minimum chunk size expects RegShape to
   honor `OCI-Chunk-Min-Length` without having to know the value.
5. **Registry tester** wants to exercise the final-chunk-in-`PUT` path.

### 4. Outcomes, priorities and scope

| Priority | Outcome |
| --- | --- |
| P0 | G1, G3, G4, G5 conformant by default for every chunked caller. |
| P0 | G6 cross-origin upload locations followed with the same credentials (D2) under the security constraints in §12. |
| P0 | G7 bounded `416`/offset reconciliation, enabled by default (D3). |
| P1 | G8 opt-in final chunk in the closing `PUT` (D4). |
| P1 | G2 explicit `Content-Length: 0` on the initiating `POST`. |

**Out of scope:** concurrent chunks in one session (forbidden by the spec's
ordering rule); concurrency across blobs (needs separate approval); resume
across invocations or processes; persisting session URLs; the download range
scheduler; break-mode rules (no break-mode engine exists yet in `libs/`, so
non-conformant request injection is a separate feature); changes to
`get_blob` or monolithic semantics beyond the shared session model (§D2).

### 5. Existing implementation and reuse

Reuse `_upload_blob_chunks`, `BlobUploadSession`, `_split_upload_path`,
`_raise_for_upload_error`, `_require_upload_commit`, `_TransferProgress`,
`PushReport` and the transport middleware (auth, retry, redaction). No new
dependency. `libs/layout/operations.py` calls `upload_blob_chunked` and inherits
all default behavior changes without code changes.

### 6. External alternatives

The ORAS, containerd and Docker distribution clients upload chunks sequentially
and treat `Location` as authoritative. None of them is adopted as a dependency;
the design stays within the existing RegShape transport.

### 7. Desired experience

- `regshape blob upload --chunked` succeeds against strict v1.1.1 registries with
  no new flags.
- New, chunked-only CLI options on `blob upload`:
  - `--max-offset-recoveries INTEGER` (default `3`, `0` disables reconciliation).
  - `--final-chunk-in-put / --no-final-chunk-in-put` (default off).
- Using either option without `--chunked` is a usage error (exit `2`), matching
  how `--chunk-size` is documented as chunked-only.
- Errors keep the current messages and exit codes; new failures use the new
  messages in §PM-5 and never print remote prose, credentials or session IDs.

### 7B. Proposed Python experience

```python
result = upload_blob_chunked_result(
    client, repo, source, digest,
    content_type="application/octet-stream",
    chunk_size=65536,
    *,
    progress_callback=None,
    total_size=None,
    max_offset_recoveries=3,       # new, keyword-only; 0 restores fail-fast 416
    final_chunk_in_put=False,      # new, keyword-only
)
```

`upload_blob_chunked` gains the same two keyword-only parameters with the same
defaults. Positional signatures, return types and the caller-owned stream
contract are unchanged.

### 8. Success metrics

- Every G1–G8 row has a deterministic test against a strict fake registry that
  rejects non-conformant requests (§PM-7).
- No regression in the existing chunked, progress, request-report and layout-push
  test suites.
- Proposed (not measured): no extra requests on the happy path. Reconciliation
  adds at most one status `GET` per recovery.

### 9. Pricing

Not applicable. This is open-source client behavior with no hosted cost.

### 10. Performance and scale

- Chunks stay sequential per session.
- Memory stays bounded to one pending buffer of at most
  `max(chunk_size, OCI-Chunk-Min-Length)`. A registry minimum above
  `_MAX_CHUNK_MIN_LENGTH` (proposed 256 MiB) fails fast rather than buffering
  an unbounded amount.
- With the final chunk sent on the `PUT`, the client reads one chunk ahead. It
  still holds at most two buffers, and the happy-path request count drops by one.

### 11. Observability and troubleshooting

- Request reports keep the zero-based chunk identity. A resent remainder after
  reconciliation is recorded as another attempt of the same chunk index, with
  its actual range. The status `GET` is a new, separately attributed call.
- Acknowledged bytes are counted only once, after the closing `201`, as today.
- Transfer progress never moves backwards. Bytes count only once the registry
  has accepted them.
- `--verbose` logs (with the existing URL redaction) show the reconciliation
  outcome (`advanced`, `resent`, `fatal`) and the effective chunk size.

### 12. Security

- **D2 trust chain:** only a `Location` returned by a response whose origin is
  already trusted can establish an *upload origin*. A trusted response means
  either the registry itself or the current upload origin.
- The upload origin is trusted for that single upload session only. It is never
  added to the client or reused by later operations.
- **Same credentials:** a `401` from the upload origin is negotiated using the
  registry's configured credentials, exactly as for the registry. Token realms
  keep their existing validation. This deliberately sends registry credentials
  to a host the registry named.
- **Residual risk:** with HTTP Basic credentials, a compromised or malicious
  registry could point the client at a host that captures the password. The
  owner accepted this risk in D2.
- **Mitigations:**
  - Cross-origin locations must use `https` unless the client is `--insecure`.
  - URLs with userinfo, Unicode authorities or invalid ports are rejected, using
    the existing `_url_origin` rules.
  - Within a session, a rotated `Location` may only stay on the current upload
    origin or return to the registry origin. A third origin is rejected.
  - Automatic HTTP redirects from the upload origin keep today's
    redirect-credential stripping.
- Session URLs, query tokens and IDs stay redacted in errors, logs and reports,
  using the existing URL redaction behavior.

### 13. Risks

| Risk | Mitigation |
| --- | --- |
| Lenient registries omit `Range` or `Location` on `202` | Accept an absent header (documented deviation). A present but mismatched `Range` triggers reconciliation. |
| Some registries mis-handle a bodied closing `PUT` | Final chunk in the `PUT` is opt-in (default off). |
| Distribution-style `Range: 0-0` is ambiguous for an empty session | Rule R5 in §D3. |
| Retry middleware replaying an accepted PATCH | Reconciliation turns the `416` into an advance. |
| Credential exposure to a delegated origin | §12 constraints; owner decision D2. |

### 14. Rollout and milestones

There is no feature flag: conformance fixes apply by default, and the
reconciliation budget can be set to `0`. The work ships in milestone 0.3 as the
five items in §PM-6. Rollback reverts the item's merge commit (§N).

## Part II: engineering design

### A. Abstract

Make the existing sequential chunked uploader conform to v1.1.1. Add a pending
buffer that honors a minimum chunk length and lets the final chunk ride on the
`PUT`. Add a bounded offset reconciler built on the upload-status `GET`. Make the
upload session origin-aware, with session-scoped delegated-origin authentication.

### B. Prerequisites and authority

Design and breakdown approval by the owner (gate 2). Implementation needs the
separate time-window authorization (D5). There are no external prerequisites.

### C. Introduction

The affected components are:

- `libs/blobs/operations.py`: chunked loop, error mapping, new helpers.
- `libs/models/blob.py`: `BlobUploadSession`.
- `libs/transport/` (`middleware.py`, `models.py`, `urls.py`, `client.py`): a
  per-request trusted upload origin for authentication.
- `cli/blob.py`: two chunked-only options.

The specs to update are `specs/operations/blobs.md`, `specs/models/blob.md` and
`specs/cli/blob.md`.

### D. Design

#### D1. Conformant request and response handling (G1–G5)

1. **POST.** Send an explicit `Content-Length: 0`. Require status `202` and a
   non-empty `Location`; otherwise raise `BlobError("Upload initiation requires
   HTTP 202 with a Location")`. Existing 401/400/404/416 mapping is kept.
   Read `OCI-Chunk-Min-Length`:
   - a positive decimal integer of at most `_MAX_CHUNK_MIN_LENGTH` is honored;
   - an absent, empty or non-integer value is ignored (it is a SHOULD) and logged
     at debug;
   - a value above the ceiling raises a `BlobError`.
2. **Effective chunk size.** Use `max(chunk_size, min_length)`.
   `_validate_chunk_size` still validates the caller's value first.
3. **PATCH.** Send `Content-Range: <start>-<end>` (no `/*`), `Content-Length`
   and `Content-Type: application/octet-stream`. Require `202`; any other 2xx
   raises `BlobError("Chunk upload requires HTTP 202")`. On `202`:
   - **`Location`:** if present, rotate it via D2; if absent, keep the current
     URL (lenient).
   - **`Range`:** if present, parse it with `_parse_upload_range` (accepts only
     `^0-[0-9]+$`, rejects overflow). If it equals `0-(start+len-1)`, accept the
     chunk. Any other value invokes D3 with the reported offset as a hint, and
     the status `GET` stays authoritative. If absent, accept the chunk.
4. **Pending buffer.** Keep one `pending: bytearray`, topped up from `source`
   until it reaches the effective chunk size or EOF. A non-final chunk is never
   sent below the minimum length unless reconciliation leaves only a remainder.
   In that case the remainder is topped up before sending, so the minimum is
   still honored. Source reads stay within
   `source.read(n)`; the source is never seeked, closed or re-read.

#### D2. Origin-aware upload session (G6, D2)

- `BlobUploadSession` gains `origin: str | None` (default `None`, meaning the
  registry origin). `upload_path` may now be an absolute URL when the origin
  differs from the registry.
- A new `BlobUploadSession.resolve(location, *, current_url, registry_base_url,
  insecure)` replaces internal uses of `from_location`. `from_location` keeps
  its current behavior for compatibility.
- `resolve` works as follows:
  - **Resolution:** resolve `location` against `current_url` (RFC 3986), not
    the registry base, because a relative `Location` from the upload origin
    belongs to that origin.
  - **Same origin:** if the result is on the registry origin, store a
    `/v2/`-prefixed path plus query, as today.
  - **Other origin:** store the absolute URL and record `origin`. Any path is
    allowed, as long as the session-ID segment is non-empty. Require `https`
    unless the client is insecure, and reject a third origin (§12).
- `_split_upload_path` and the closing `PUT` handle absolute URLs and keep
  critical query parameters, appending `digest`.
- Transport: `RegistryRequest` gains an internal
  `trusted_auth_origin: str | None`. `AuthMiddleware` passes it to
  `require_authentication_origin` in place of `base_url`, but only for that
  request. `_legacy_authenticate_and_retry` honors the same field. Requests
  without it behave exactly as today. Upload calls to a cross-origin session set
  it to the session origin; no other caller sets it.
- This change applies to every upload facade that uses the session model
  (monolithic, streamed, chunked), because they share the same `Location`
  semantics.

#### D3. Offset reconciliation (G7, D3)

**Triggers.** Reconciliation runs, within the budget `max_offset_recoveries`
(counted per upload session), when any of these happens:

- a PATCH returns `416`;
- a PATCH returns `202` with a mismatched `Range`;
- the closing `PUT` returns `416` while it carries the final chunk;
- a PATCH fails with a transport exception after the retry middleware has
  exhausted its retries. The registry may or may not have accepted the chunk.

**Status query.** `GET <current upload URL>` (with the same origin trust as D2).
The response must be `204` with a parsable `Range`. Any other status, or a
missing or invalid `Range`, is fatal. The original `416` or transport error is
preserved as the cause, with the status-query failure noted.

**Applying the result.** If the response carries a `Location`, rotate to it.
Let `A` = the end of the reported range + 1 (the bytes accepted), `C` = the
confirmed offset before the in-flight chunk, and `L` = the in-flight length:

| Rule | Condition | Action |
| --- | --- | --- |
| R1 | `A == C + L` | The chunk was accepted: advance, with no resend. |
| R2 | `C <= A < C + L` | Resend `pending[A-C:]`, topped up per D1.4. |
| R3 | `A < C` | Fatal: the registry regressed previously acknowledged bytes. No seek is needed or attempted, so non-seekable sources work. |
| R4 | `A > C + L` | Fatal: the registry claims bytes that were never sent. |
| R5 | `Range: 0-0` and `C == 0` | Treat as `A = 0` (distribution's empty-session form). A wrong guess yields another `416` and consumes budget. |

**Budget exhaustion.** Preserve today's error, `BlobError("Offset mismatch
during chunked upload", status_code=416)`, augmented with the recovery count.
With `max_offset_recoveries=0`, behavior is identical to today.

**Authentication.** A `401` during the status `GET` or a resend goes through the
existing challenge flow.

**Cancellation.** `KeyboardInterrupt`, observer and source exceptions are never
reconciled. They propagate unchanged, as today, with no `DELETE` and no
rollback.

**Progress.** Progress advances only by newly accepted bytes, so R2 never
double-counts.

#### D4. Final chunk in the closing PUT (G8, D4)

- With `final_chunk_in_put=True`, read ahead: once `pending` is full, try one
  more `read`.
  - **EOF:** `pending` is the final chunk. Send it on the closing `PUT` with
    `Content-Range: <start>-<end>`, `Content-Length` and
    `Content-Type: application/octet-stream`.
  - **Data:** PATCH `pending` and carry the read-ahead bytes forward.
- A zero-byte or empty-remainder blob sends the empty `PUT` exactly as today,
  keeping the caller's `content_type` header.
- A one-chunk blob becomes `POST` + bodied `PUT`, with zero PATCHes.
- Progress: emit `COMMITTING` before the `PUT`. After the `201` and commit
  checks, `advance(final_len)`, then `check_complete()`, `VERIFYING`,
  `COMPLETED`. Report acknowledgement covers the full blob after the `201`.
- A `416` on the bodied `PUT` uses D3 and re-sends the `PUT` with the reconciled
  remainder. Rules R1 and R2 apply to the final chunk.
- Default `False` keeps today's empty `PUT`.

#### D5. CLI wiring

`blob upload` passes `max_offset_recoveries` and `final_chunk_in_put` straight
to `upload_blob_chunked_result`; the CLI owns no protocol logic. Validation:

- `--max-offset-recoveries` uses `click.IntRange(0, 100)`.
- Either option without `--chunked` is a usage error.

`layout push --chunked` uses the library defaults. Exposing these options there
is not proposed; it can be a later item if wanted.

### PM-1. Requirements traceability

| Requirement | Design | Item |
| --- | --- | --- |
| G1, G2, G3, G4, G5 | D1 | W2 |
| G6 / D2 | D2, §12 | W1 |
| G7 / D3 | D3 | W3 |
| G8 / D4 | D4 | W4 |
| CLI exposure | D5 | W3, W4 |
| Docs | §PM-6 | W5 |

### PM-2. API and CLI contracts

- **Library:** two keyword-only parameters on `upload_blob_chunked` and
  `upload_blob_chunked_result` (§7B). `BlobUploadSession` gains `origin` and
  `resolve()`. Internal: `_parse_upload_range`, `_reconcile_upload_offset`,
  `_MAX_CHUNK_MIN_LENGTH`, and `RegistryRequest.trusted_auth_origin`.
- **CLI:** two options on `blob upload` (§7).
- **No removals or renames.**

### PM-3. Metrics, usage and cost

There is no telemetry backend. Request reports and `--time-scenarios` record
the status `GET` and resend attempts under the existing
`blob upload chunked` scenario. Happy-path request count is unchanged, or one
lower with the final chunk sent on the `PUT`.

### PM-4. Authentication, authorization and networking

The §12 rules apply. A token realm keeps its existing cross-origin validation.
The trusted upload origin applies only to the challenge issuer check for that
session's requests. Proxy and environment authentication rules are unchanged.

### PM-5. Errors, resilience and boundaries

New messages:

- **Initiation:** "Upload initiation requires HTTP 202 with a Location"
- **Chunks:** "Chunk upload requires HTTP 202"
- **Minimum chunk length:** "Registry minimum chunk length exceeds supported maximum"
- **Status query:** "Upload status query failed during offset recovery"
- **Rule R3:** "Registry regressed acknowledged upload offset"
- **Rule R4:** "Registry reported an upload offset beyond sent data"
- **`Location`:** "Upload Location changed to an untrusted origin" and
  "Insecure cross-origin upload Location"

Boundaries:

- All new errors are `BlobError` (or `AuthError` on `401`), keep the existing
  `status_code` semantics and never include remote prose or session IDs.
- The CLI keeps exit code `1` for these errors.
- Primary-error precedence and response cleanup follow `ClosingResponse` as today.

### E. Risk identification and assessment

See §13. Highest-impact risk: the credential exposure accepted in D2. Highest
likelihood: lenient-registry header omissions, handled by explicit leniency.

### F. Breaking changes

These are behavior changes for non-conformant registries only:

- A `POST` or PATCH answered with a 2xx other than `202` now fails.
- A cross-origin `Location` is now followed instead of being reduced to a path.

`416` is now recovered by default; `max_offset_recoveries=0` restores the old
behavior. There are no API signature breaks.

### G. Security risk management

§12. Tests prove that:

- a third-origin rotation is rejected;
- an `http` cross-origin location is rejected unless insecure;
- a `401` from an untrusted origin is still refused;
- credentials are not sent to a rejected origin.

### H. Privacy and data sovereignty

Blob bytes may now go to a registry-delegated host, which is the protocol's
intent. No new data is collected or persisted.

### I. Observability risk management

Existing redaction covers absolute session URLs. Tests assert that no session
query token appears in errors, logs or reports.

### J. Dependencies

None added.

### K. Deployment and buildout

Library and CLI release only.

### L. Multi-tenancy and contention

Session-scoped trust prevents origin leakage across concurrent operations that
share a client.

### M. Regression assessment

The following existing suites must stay green:

- `test_blob_operations.py`
- `test_blob_cli.py`
- `test_blob_model.py`
- `test_transfer_progress.py`
- `test_push_request_report.py`
- `test_layout_push.py`
- `test_image_progress.py`
- `test_request_observation.py`
- the auth and transport middleware tests

Fixtures that assert `/*` or a non-`202` PATCH must be updated deliberately,
not loosened.

### N. Rollback

Each item is an independent merge commit that can be reverted. `W1` reverts
cleanly before `W3` and `W4` if no later item depends on `origin`. Otherwise,
revert later items first.

### PM-6. Engineering phasing, estimates and work breakdown

Estimates are initial engineer-day judgments (implement / test).

| Item | Deliverable | Depends on | Days |
| --- | --- | --- | --- |
| W1 | Origin-aware upload session and session-scoped delegated authentication (D2, §12) | Approved design | 2 / 1.5 |
| W2 | Conformant POST/PATCH handling, `Range` verification, minimum chunk length, pending buffer, strict fake registry fixture (D1) | Approved design | 2 / 1.5 |
| W3 | Offset reconciliation and `max_offset_recoveries` in library and CLI (D3, D5) | W1, W2 | 2 / 2 |
| W4 | Final chunk in the closing `PUT` and `final_chunk_in_put` in library and CLI (D4, D5) | W2, W3 | 1.5 / 1.5 |
| W5 | Final user documentation and capability close-out | W1–W4 | 1 / 0.5 |

Each code item updates its own `specs/` reference sections and source
docstrings. W5 is the single mandatory final documentation item.

#### Acceptance criteria per item

**W1 — Origin-aware upload session**
- [ ] `BlobUploadSession.resolve` resolves relative and absolute `Location`
      against the current request URL. Same-origin results keep today's
      `/v2/` path form; cross-origin results keep the absolute URL and `origin`.
- [ ] Cross-origin upload `POST`/`PATCH`/`PUT`/`GET` requests go to the
      delegated host, and a `401` there is negotiated with the registry's
      credentials (D2).
- [ ] An `http` cross-origin location is rejected unless the client is
      insecure. A rotation to a third origin, userinfo or a Unicode authority
      is rejected before dispatch.
- [ ] Requests without a trusted upload origin keep the existing 401-origin
      refusal (regression test).
- [ ] No session token or ID appears in errors, logs or request reports.
- [ ] `from_location` keeps its current public behavior, and the monolithic and
      streamed facades follow cross-origin sessions.
- [ ] `specs/models/blob.md` and transport docstrings are updated.

**W2 — Conformant request and response handling**
- [ ] A strict fake-registry test fixture rejects `Content-Range` that does not
      match `^[0-9]+-[0-9]+$`, out-of-order ranges and non-octet-stream chunks.
- [ ] PATCH sends `Content-Range: <start>-<end>` with inclusive bounds; the
      `POST` sends `Content-Length: 0`.
- [ ] A non-`202` 2xx on the `POST` or a PATCH fails with the PM-5 messages,
      and existing 401/400/404/416 mappings are unchanged.
- [ ] A matching `Range` is accepted, an absent `Range` or `Location` is
      tolerated, and a malformed `Range` fails.
- [ ] `OCI-Chunk-Min-Length` raises the effective chunk size. Invalid values
      are ignored, values above the ceiling fail, and only the final chunk may
      be shorter.
- [ ] Progress, request-report chunk identity and acknowledged-byte tests pass
      unchanged in meaning. `layout push --chunked` works against the strict
      fixture.
- [ ] `specs/operations/blobs.md` chunked sections are updated.

**W3 — Offset reconciliation**
- [ ] A `416`, a mismatched `Range` or a post-retry transport failure on a PATCH
      triggers the status `GET`, applying rules R1–R5. A resend uses the
      buffered remainder and never seeks the source.
- [ ] R3 and R4 fail with the PM-5 messages. A status `GET` that is not `204`
      or has no valid `Range` is fatal and preserves the original cause.
- [ ] The budget is enforced per session. `max_offset_recoveries=0` reproduces
      today's `416` error exactly.
- [ ] Progress never double-counts. Request reports record resends as further
      attempts of the same chunk index, and the status `GET` as a separate call.
- [ ] `KeyboardInterrupt`, observer and source errors are never reconciled.
- [ ] `blob upload --max-offset-recoveries` is wired straight through, and
      using it without `--chunked` is a usage error.
- [ ] The specs are updated.

**W4 — Final chunk in the closing PUT**
- [ ] With `final_chunk_in_put=True`, the last chunk travels on the closing
      `PUT` with `Content-Range`, `Content-Length` and
      `Content-Type: application/octet-stream`. A one-chunk blob sends no
      PATCH, and a zero-byte blob is unchanged.
- [ ] The `PUT` still requires `201` and digest confirmation. Progress
      ordering follows D4.
- [ ] A `416` on a bodied `PUT` reconciles via W3 and resends correctly.
- [ ] The default `False` keeps byte-for-byte identical request sequences for
      existing tests.
- [ ] `blob upload --final-chunk-in-put` is wired straight through, and using
      it without `--chunked` is a usage error.
- [ ] The specs are updated.

**W5 — Final documentation (mandatory)**
- [ ] `docs/` guides and library pages describe conformant behavior,
      reconciliation, cross-origin locations with their security note, and the
      final chunk in the `PUT`, including CLI examples. The pages to update are
      `live-transfer-progress.md`, `transfer-progress.md`, `request-reports.md`
      and `project-state.md`.
- [ ] Every statement is grounded in the merged W1–W4 behavior, and links
      resolve.
- [ ] The [#133](https://github.com/toddysm/regshape/issues/133) capability row
      in `docs/project-state.md` moves from Deferred to Implemented.

### PM-7. Test plan and CI

| Coverage | Evidence |
| --- | --- |
| G1–G5 | Strict fake-registry unit tests in `test_blob_operations.py` |
| G6 / §12 | Model tests in `test_blob_model.py`; transport auth-origin tests; network-fixture tests for cross-origin `401` negotiation and third-origin rejection |
| G7 | Rule tests R1–R5, budget, retry-induced `416`, transport-error and cancellation precedence |
| G8 | Request-sequence, progress-ordering and `416`-on-`PUT` tests |
| CLI | `test_blob_cli.py` option wiring and usage errors |
| Regression | Full `pytest` run locally; existing CI unchanged |

No live-registry test is required for merge. An optional manual check against
a local `distribution` registry may be recorded.

### O. Next actions and launch checklist

1. Owner reviews this design and the PM-6 breakdown and acceptance criteria.
2. On approval, create W1–W5 as native sub-issues of #133 with these
   dependencies, and publish this design for review and merge.
3. Owner grants the delivery time window (D5). Deliver one ready item at a time.

### P. References

- OCI Distribution Specification v1.1.1, §"Pushing a blob in chunks" and
  §"Pushing blobs" (`Location` rules).
- RFC 3986 §5 (reference resolution) and RFC 9110 §15.5.17 (`416`).
- [blobs.md](blobs.md), [../models/blob.md](../models/blob.md),
  [../cli/blob.md](../cli/blob.md), [../url-redaction.md](../url-redaction.md).