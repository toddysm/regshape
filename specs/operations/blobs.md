# Operations: Blobs

## Overview

This spec documents the domain operations layer for OCI blob interactions
in `src/regshape/libs/blobs/operations.py`.

The blobs operations layer sits between the CLI and the foundation layer.
It never calls `requests` directly — all HTTP traffic goes through a
`RegistryClient` instance provided by the caller.

### Endpoints

| Operation | Method | Endpoint |
|---|---|---|
| Head blob | `HEAD` | `/v2/{repo}/blobs/{digest}` |
| Get blob | `GET` | `/v2/{repo}/blobs/{digest}` |
| Delete blob | `DELETE` | `/v2/{repo}/blobs/{digest}` |
| Upload (monolithic) | `POST` + `PUT` | `/v2/{repo}/blobs/uploads/` → `<location>?digest=...` |
| Upload (chunked) | `POST` + N×`PATCH` + `PUT` | `/v2/{repo}/blobs/uploads/` → `<location>` → `<location>?digest=...` |
| Mount blob | `POST` | `/v2/{repo}/blobs/uploads/?from={from_repo}&mount={digest}` |

---

## Module Structure

```
src/regshape/libs/blobs/
├── __init__.py        # Package init; re-exports public symbols
├── operations.py      # Singular domain operations and legacy receipt
├── download.py        # Frozen policy, batch inputs/results and typed status
├── batch.py           # Shared singular/batch download facade
├── _download_worker.py # Internal verified full-stream worker
└── _ranges.py         # Internal negotiation and ordered bounded range assembly
```

### Module-level constants

| Constant | Value | Description |
|---|---|---|
| `_DEFAULT_CHUNK_SIZE` | `65536` | Default streaming/upload chunk size in bytes |
| `_DEFAULT_CONTENT_TYPE` | `"application/octet-stream"` | Default `Content-Type` for blob uploads |
| `_SUPPORTED_ALGORITHMS` | `{"sha256", "sha512"}` | Accepted digest algorithm prefixes |

---

## Public Operations

### `head_blob`

```python
@track_time
def head_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
) -> BlobInfo:
```

Checks existence and retrieves metadata for a blob without downloading its
content.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Repository name |
| `digest` | `str` | required | Blob digest (e.g. `"sha256:abc..."`) |

**Returns:** `BlobInfo` constructed from `Docker-Content-Digest`,
`Content-Type`, and `Content-Length` response headers.

**Behaviour:**

1. Build path `"/v2/{repo}/blobs/{digest}"`.
2. Call `client.head(path)`.
3. Pass response to `_raise_for_blob_error`.
4. Require `200 OK` to confirm existence, then return
   `_blob_info_from_response(response, digest)`. Only `BlobError.status_code == 404`
   identifies absence; unclassified or other-status errors must not be treated
   as permission to upload.
5. Close the owned response on every path without replacing an active error
   with a secondary cleanup failure.

**Decorator:** `@track_time`

---

### `get_blob`

```python
@track_time
def get_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
    output_path: Optional[str] = None,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
    max_bytes: int | None = None,
    output_dir_fd: int | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
) -> BlobInfo:
```

Downloads a blob and verifies its digest.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Repository name |
| `digest` | `str` | required | Expected digest (e.g. `"sha256:..."` or `"sha512:..."`) |
| `output_path` | `Optional[str]` | `None` | File path to write the blob to; when `None` body is consumed for digest verification only |
| `chunk_size` | `int` | `65536` | Positive streaming chunk size in bytes |
| `progress_callback` | `Optional[ProgressCallback]` | `None` | Keyword-only observer of immutable transfer events |
| `total_size` | `Optional[int]` | `None` | Keyword-only trusted size of the consumed payload |
| `max_bytes` | `Optional[int]` | `None` | Positive hard entity-byte cap; enables exclusive output and bounded decoding/error bodies |
| `output_dir_fd` | `Optional[int]` | `None` | Borrowed safe parent handle for one filename; requires `max_bytes` |
| `download_options` | `Optional[DownloadOptions]` | `None` | Pooled policy for supported clients, or explicit legacy rollback |
| `download_status_callback` | `Callable[[DownloadStatus], None]` or `None` | `None` | Caller-thread immutable status/metrics; requires pooled support |

Import `DownloadOptions` from `regshape.libs.blobs` or `regshape.libs.artifacts`.
Omitted options select one operation-owned pool with C=4/W=1 and three retries
(including HTTP 429), unless an enabled explicit client retry policy applies.
An explicit `max_retries` in 0..10 wins, including zero; an explicit client retry
configuration with retries disabled otherwise resolves to zero. A budget
override retains the caller's status/backoff/exception policy, so it does not add
429 to an explicit status set that excludes it.
`DownloadOptions.sequential()` selects C=W=1 on the same modern pool;
`DownloadOptions.legacy()` bypasses the pool, new authentication provider and
worker cloning entirely. Unsupported existing custom clients retain the original
serial path with one logged notice only when options are omitted. Explicit pooled
requests without a safe fork raise `ValueError` before acquisition.
See [download policy and transport](../../docs/library/downloads.md) for bounds,
ownership and shared range/batch scheduling.

Supported pooled calls use the shared coordinator and full-stream/ranged workers.
`ranges_per_blob=1` keeps ordinary full GET. Higher values enable real-range
negotiation for blobs at least four times `range_size`; trusted `total_size`
skips HEAD, and unknown size is discovered by the first real range, never an
extra one-byte probe. Ordered assembly uses at most C times `range_size` scratch
across a batch and hashes/discards for verify-only. Valid capability limitations
fall back once; malformed metadata/body and corruption fail. An established
ETag change drains the old attempt before an identity-checked sink/hash/progress
reset and one unconditional full GET. Original size and digest still must match.
Status IDs match progress IDs; all observers run on the invoking thread and
their exceptions propagate unchanged after draining. New status observations
reject legacy/custom unsupported transports before acquisition. Existing
omitted-option custom calls without status observers retain their logged legacy
path. Existing `BlobInfo` fields and CLI JSON are unchanged.

**Returns:** `BlobInfo` after successful digest verification. Pooled receipt
reports the verified requested digest and consumed entity size. Legacy receipt
retains its response-header metadata.

**Behaviour and output ownership:**

1. Validate policy, digest and receive inputs before acquisition. Pooled digests
   require full lowercase SHA-256/SHA-512 addresses, not abbreviated examples.
2. Select the pooled full/range strategy above or the original serial receiver
   for legacy; never bypass the caller's transport configuration silently.
3. Stream/hash/discard for `output_path=None`. Saved unbounded output overwrites
   a caller-trusted path; `max_bytes` enables exclusive bounded output. Pooled
   reads use at most 64 KiB, independent of HTTP range size.
4. Pooled calls verify size and the complete digest, close responses/worker
   outputs, drain observations and validate retained output identity before successful return.
   Range parts are hashed in order, never as independent concatenated digests.
5. On most transport/disk/callback failures or cancellation, unbounded partial
   files may remain. Pooled digest mismatch instead deletes the invalid output
   filename after identity checks, **even after overwrite**; original contents
   are not restored. For a trusted unbounded symlink only the link is removed,
   leaving unverified bytes in its target. Failed bounded outputs are removed
   by retained identity. Replacement/cleanup errors are reported, not ignored.

Legacy retains the original serial receiver, not the pooled cleanup guarantee.
On digest mismatch, legacy unbounded output is unlinked by pathname without
identity checks; deletion errors are only logged. Replacement files are not
protected, and neither transport restores overwritten contents.

The C*R range scratch bound is per invocation, excludes output/staging and
incurs extra spool write/read I/O even for verify-only. A memory-backed scratch
root consumes memory. Full streams cannot retry after any hash/file commitment;
private uncommitted parts can retry within policy. Cancellation drains/joins
before cleanup; a trickling peer can prevent a bounded join deadline despite
finite socket-inactivity timeouts.
See [tuning, SDK examples and recovery](../../docs/guides/parallel-downloads.md)
and [transfer progress](#transfer-progress) for lifecycle and size checks.

**Decorator:** `@track_time`

---

### `get_blobs`

```python
def get_blobs(
    client: RegistryClient,
    repo: str,
    downloads: Iterable[BlobDownload],
    *,
    download_options: DownloadOptions | None = None,
    progress_callback: ProgressCallback | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
) -> BlobBatchResult:
    ...
```

Import `BlobDownload`, `get_blobs`, `BlobBatchResult`, `DownloadStats` and
`DownloadStatus` from `regshape.libs.blobs`. One pooled coordinator enforces
the batch-wide concurrency cap. At most 100,000 requests are materialized and
validated before effects; duplicate digests, output aliases and existing
file-identity collisions fail preflight. Filesystem errors inspecting sinks raise
`BlobError("Cannot write to blob output path")` from the original `OSError`, before
acquisition or output creation; a nonexistent target alone is allowed.
Results retain input order.
The first observed failure cancels/drains peers and raises the original error,
not a partial result. Earlier verified standalone files may remain.
Legacy transport is unsupported; metrics are never fabricated for it.
Standalone invocations launched separately do not share this cap; pass all
entries in one batch when a single ceiling is required. `BlobDownload` fields
mirror singular output/size/buffer controls; `None` output means verify-only.
See the [batch/status reference](../../docs/library/downloads.md#public-batch-downloads)
for exact request fields, ownership, conservative portable filename collision
rules, final statistics, shared range scheduling and observer examples.

---

### `delete_blob`

```python
@track_time
def delete_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
) -> None:
```

Deletes a blob from the registry.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Repository name |
| `digest` | `str` | required | Blob digest to delete |

**Returns:** `None`. Expects `202 Accepted`.

**Behaviour:**

1. Build path `"/v2/{repo}/blobs/{digest}"`.
2. Call `client.delete(path)`.
3. Pass response to `_raise_for_blob_error`.

**Decorator:** `@track_time`

---

### `upload_blob`

```python
@track_scenario("blob upload")
def upload_blob(
    client: RegistryClient,
    repo: str,
    data: bytes,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
) -> str:
```

Uploads a blob using the monolithic POST + PUT protocol.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Repository name |
| `data` | `bytes` | required | Raw blob bytes |
| `digest` | `str` | required | Expected content digest; sent as `digest` query parameter on the completing PUT |
| `content_type` | `str` | `"application/octet-stream"` | `Content-Type` header on the PUT |

**Returns:** `str` — confirmed digest from `Docker-Content-Digest` header
(falls back to the supplied `digest` if the header is absent).

**Behaviour (two HTTP calls):**

1. **POST** `"/v2/{repo}/blobs/uploads/"` to initiate the upload session.
   Pass response to `_raise_for_upload_error(response, registry, session_id=None)`.
2. Extract `Location` header → `BlobUploadSession.resolve(...)` via
   `_resolve_upload_session` (see *Delegated upload origins* below).
3. Split `session.upload_path` via `_split_upload_path`; append
   `("digest", digest)` to the query params list.
4. **PUT** `<bare_path>` with `params=<params_list>`,
   `Content-Type: {content_type}`, `Content-Length: {len(data)}`.
   Pass response to `_raise_for_upload_error`.
5. Compare `Docker-Content-Digest` header against `digest`; raise `BlobError`
   on mismatch.
6. Return confirmed digest (or `digest` if header absent).

**Decorator:** `@track_scenario("blob upload")`

---

### `upload_blob_chunked`

```python
@track_scenario("blob upload chunked")
def upload_blob_chunked(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
    max_offset_recoveries: int = 3,
    final_chunk_in_put: bool = False,
) -> str:
```

Uploads a blob using the chunked POST + N×PATCH + PUT protocol.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Repository name |
| `source` | `BinaryIO` | required | Open binary file-like object to read from |
| `digest` | `str` | required | Expected content digest |
| `content_type` | `str` | `"application/octet-stream"` | `Content-Type` on the completing PUT |
| `chunk_size` | `int` | `65536` | Positive chunk size in bytes |
| `progress_callback` | `Optional[ProgressCallback]` | `None` | Keyword-only observer of accepted-byte/lifecycle events |
| `total_size` | `Optional[int]` | `None` | Keyword-only trusted bytes remaining from the current source offset |
| `max_offset_recoveries` | `int` | `3` | Keyword-only offset reconciliations allowed per upload session, `0`–`100`; `0` keeps the fail-fast errors |
| `final_chunk_in_put` | `bool` | `False` | Keyword-only; send the last non-empty chunk on the closing PUT instead of a PATCH |

**Returns:** `str` — confirmed digest (same logic as `upload_blob`).

`max_offset_recoveries` must be an `int` (not `bool`) from `0` to
`_MAX_OFFSET_RECOVERIES` (`100`); anything else raises
`BlobError("Blob max_offset_recoveries must be an integer from 0 to 100")`
before any request. `final_chunk_in_put` must be a `bool`; anything else
raises `BlobError("Blob final_chunk_in_put must be a boolean")` before any
request.

**Behaviour (POST + N×PATCH + PUT):**

1. **POST** `"/v2/{repo}/blobs/uploads/"` with `Content-Length: 0` to
   initiate the session. Pass to
   `_raise_for_upload_error(response, registry, session_id=None)`, then require
   status `202` with a non-empty `Location`; otherwise raise
   `BlobError("Upload initiation requires HTTP 202 with a Location")` carrying
   the response status. This rule applies to the chunked path only.
2. Extract `Location` → `BlobUploadSession.resolve(...)` via
   `_resolve_upload_session` and read
   `OCI-Chunk-Min-Length`. A positive decimal integer of at most
   `_MAX_CHUNK_MIN_LENGTH` (256 MiB) is honored; an absent, empty or invalid
   value is ignored and logged at `DEBUG`; a larger value raises
   `BlobError("Registry minimum chunk length exceeds supported maximum")`
   (status `202`) before any chunk is buffered. The effective chunk size is
   `E = max(chunk_size, minimum)` and is logged at `DEBUG`.
3. **PATCH loop** — top up one pending buffer to `E` bytes with forward-only
   `source.read(n)` calls, so every chunk except the final one is exactly `E`
   bytes even when the source returns short reads. The source is never
   seeked, closed or re-read. For each non-empty chunk:
   - Send `PATCH session.upload_path` with `Content-Range: {start}-{end}`
     (inclusive bounds, no `/*`), `Content-Length` and
     `Content-Type: application/octet-stream`.
   - A `416` is an offset rejection (see *Offset reconciliation* below).
     Otherwise pass to `_raise_for_upload_error`, then require `202`; any
     other 2xx raises `BlobError("Chunk upload requires HTTP 202")` with that
     status.
   - If `Range` is present, parse it with `_parse_upload_range`, which accepts
     only `^0-[0-9]+$` within a signed 64-bit offset. A malformed value raises
     `BlobError("Registry returned an invalid upload Range")` with status
     `202`; a value other than `0-{end}` is an offset rejection carrying
     `BlobError("Registry reported an unexpected upload offset")` (status
     `202`). An absent `Range` is accepted.
   - Advance `session.offset` and progress by the accepted bytes only.
   - If `Location` is nonempty in the PATCH response, update the upload path,
     session ID and origin using `BlobUploadSession.resolve` with
     `current_origin=session.origin`. Invalid or untrusted locations
     fail explicitly rather than silently reusing a stale session URL. An
     absent `Location` keeps the current URL.
   - **Offset reconciliation.** With budget left, an offset rejection sends
     a streamed status `GET` to the current upload URL (bypassing
     `CachingMiddleware`), which must return `204` with a valid `Range`;
     a `Location` on it rotates the session. A `Location` on the `416`
     itself is adopted (with the same origin checks) before that query, and
     ignored when the rejection is raised without recovery. With `A` = reported end + 1,
     `C` = confirmed offset and `L` = in-flight length, the first matching
     rule wins: **R5** (`0-0` with `C == 0`) guesses `A = 0`, then `A = 1`
     after a second rejection, and a third rejection raises
     `BlobError("Registry upload offset is ambiguous")`; **R1** (`A == C + L`)
     advances; **R2** (`C <= A < C + L`) resends `pending[A-C:]` topped up to
     `E`; **R3** (`A < C`) raises `BlobError("Registry regressed acknowledged
     upload offset")`; **R4** (`A > C + L`) raises `BlobError("Registry
     reported an upload offset beyond sent data")`. R3/R4 carry status `204`.
     Each recovery consumes one unit of budget for the session. At budget
     `0` the rejection is raised unchanged; when exhausted, the rejection's
     message gains ` after <n> offset recoveries` and keeps its detail and
     status. A failed status query raises `BlobError("Upload status query
     failed during offset recovery")` with that response's status and the
     rejection as `__cause__`. Transport exceptions, `KeyboardInterrupt`,
     source and observer errors are never reconciled. Outcomes are logged at
     `DEBUG` as `advanced`, `resent` or `fatal`, without URLs or session IDs.
4. **PUT** (completing) — split `session.upload_path`, append `("digest", digest)`,
   send PUT with empty body, `Content-Length: 0` and `Content-Type:
   {content_type}`. Pass to `_raise_for_upload_error`.

   With `final_chunk_in_put=True`, whenever the pending buffer is full the
   loop reads one byte ahead; when the source is exhausted the buffered
   chunk becomes the final chunk and is not PATCHed. Before dispatch the
   final bytes are checked against `total_size` (a long source raises
   `Transfer byte count exceeds the trusted total_size`; a short one raises
   `Transfer byte count does not match the trusted total_size`) so a size
   mismatch never commits the blob. The completing PUT then carries the
   chunk with `Content-Range: {start}-{end}`, `Content-Length` and
   `Content-Type: application/octet-stream`. A blob of one chunk or less
   sends POST plus a bodied PUT with no PATCH; a zero-byte blob still sends
   the empty PUT with `content_type`. A `416` on the bodied PUT is reconciled
   exactly like a chunk rejection: R1 closes with the empty digest PUT (no
   `Content-Range`), R2 resends the remainder on a new bodied PUT, and budget
   `0` raises `BlobError("Offset mismatch during chunked upload")`. Progress
   reports `COMMITTING`, then advances the final bytes once after the `201`,
   before `VERIFYING` and `COMPLETED`. The request report records the bodied
   PUT as a publication call carrying the final chunk index and range.
5. Compare and return confirmed digest (same as `upload_blob`).

Every POST/PATCH/PUT response is owned and closed before reporting that stage
as complete. Streamed monolithic uploads use the same response ownership rule;
cleanup errors never replace active transfer or observer failures.

**Decorator:** `@track_scenario("blob upload chunked")`

---

### `upload_blob_stream`

```python
upload_blob_stream(
    client, repo, source, digest, content_type="application/octet-stream",
    *, progress_callback=None, total_size=None,
)
```

This is the file/stream-capable monolithic alternative to the existing
bytes-based `upload_blob`. It preserves POST-plus-PUT rather than switching
registry protocols. The source remains caller-owned and is never closed.

For seekable binary sources, remaining length is discovered by seeking to the
end and restoring the original position, without reading the payload into memory.
An explicit `total_size` must match that remaining length. Nonseekable sources
require an explicit size that frames one payload, without an EOF lookahead:
pipe writers need not close before receiving the upload result, and bytes after
the frame remain unread. Replay after consumption fails before a second request.
Short/nonbinary data and size changes in seekable files fail explicitly rather
than padding or completing an empty retry. The caller must provide the correct
nonseekable frame size; the library cannot infer additional data beyond it.

The HTTP client reads the counted body incrementally with Content-Length.
Progress measures bytes read for the client, not server acknowledgements.
The full-byte state is `COMMITTING` while the final response is pending, then
`VERIFYING`; success follows the registry response and applicable digest check.
Source and callback failures propagate without being mistaken for retriable
network failures, even if Requests wraps the original exception.

Authentication retries in both client modes, configured transient retries, and
Requests redirect rewinds reset to the original source offset. The same
transfer ID is retained; `attempt` increases and a `RETRYING` event replaces
unconfirmed bytes with zero instead of accumulating retransmissions. Existing
retry eligibility and redirect policies are not broadened. The wrapper is
closed after use, but the borrowed source is not. Known request length remains
available to existing telemetry without reading the stream for measurement.
If a redirect changes the completing PUT into another method, its response
cannot confirm the upload and raises `BlobError` instead of reporting success.
For a nonempty payload, the final prepared request must also retain the counted
body; a redirect that keeps PUT but discards its body is not confirmation.
The completing response must be `201 Created`; other successful-looking codes,
including nonterminal `202 Accepted`, are not treated as completed uploads.

### Transfer progress

`ProgressCallback`, `TransferProgress`, `TransferDirection`, and `TransferPhase`
are available from `regshape.libs.progress` and re-exported by
`regshape.libs.blobs`. No command-line renderer or telemetry flags are required.
The callback is synchronous and optional; callers should keep it lightweight.

Each frozen `TransferProgress` contains:

| Field | Meaning |
| --- | --- |
| `transfer_id` | Opaque ID unique to the invocation, stable across its events |
| `digest` | Valid SHA-256/SHA-512 blob digest; arbitrary URLs/strings are rejected when observing |
| `direction` | `TransferDirection.DOWNLOAD` or `UPLOAD` |
| `phase` | A `TransferPhase` lifecycle state |
| `bytes_completed` | Absolute processed/accepted payload bytes, never a delta |
| `total_bytes` | Trusted size, or `None` for unknown; zero means known empty |
| `attempt` | Logical payload attempt; increases on monolithic body replay, not buffered-chunk HTTP retries |

Downloads emit `PREPARING`, `TRANSFERRING` at zero and after each nonempty
consumed chunk, `VERIFYING`, then `COMPLETED`. Both saved and verification-only
downloads are observed. Chunked uploads emit preparation/transfer updates after
successful chunk responses, then `COMMITTING`, `VERIFYING`, and `COMPLETED`.
The final upload response and applicable digest checks precede completion.
Empty transfers still have lifecycle events.

When observing a download without an explicit total, a valid decimal
`Content-Length` is used only without transfer encoding and with identity
content encoding. Otherwise the total stays unknown; compressed wire sizes are
not confused with decoded payload bytes. Negative or unusable metadata becomes
zero in the legacy `BlobInfo.size` result, but never a known-zero progress total.
With no `total_size`, `upload_blob_chunked_result` probes regular-file boundary hints and
restores the original position. A verified hint describes remaining bytes,
including known zero; nonseekable sources, missing descriptors and unverified
virtual-file hints retain an unknown total. Supply `total_size` to bypass the
probe when a trusted remaining size is already available. Genuine probe/read
errors propagate; keep file content stable throughout the operation. Legacy
`upload_blob_chunked` preserves its no-seek/no-pre-read behavior: an omitted
total remains unknown, even for regular files. Both APIs enforce an explicitly
supplied total.
Monolithic streamed upload
infers a seekable source's remaining length and rewinds for replay as described
above. Neither API closes the caller-owned source.

A trusted total mismatch raises `BlobError`, not a clamped percentage or
successful result. Overruns retain the last valid counter and fail before an
oversized upload chunk is sent; underruns fail before upload commit. Explicit
totals are checked even without a callback. Absent both new arguments, inferred
download-header size checks are not imposed on existing callers. Nonpositive,
boolean, and noninteger chunk sizes are rejected before I/O, preventing empty
commits or unbounded reads.

Buffered chunks retried by authentication or transport middleware contribute
bytes only once after success. This item does not expose individual internal
retry events; `attempt` stays one for that protocol. Monolithic streamed bodies
emit `RETRYING` on rewind. `SKIPPED` is reserved for orchestration; this library
contract does not itself implement terminal rendering.

An operational observer receives one terminal `FAILED` or `CANCELLED` event
when the transfer fails, or `COMPLETED` on success. A callback exception
propagates unchanged and disables further notifications to that callback;
terminal notification is not attempted recursively. If failure notification
itself raises, only the secondary exception type is logged and the original
transfer error remains primary. Events never include credentials, URLs, headers,
payload content, or raw exception messages.
`KeyboardInterrupt`, `SystemExit`, and `GeneratorExit` are classified as
cancelled; other transfer exceptions are classified as failed.

Streamed responses and output-file handles are closed on success/failure.
Existing output-file semantics remain: digest mismatches remove the invalid
output filename. For unbounded symlink outputs, cleanup removes the link but
leaves its target containing unverified bytes. Other failures may leave partial
output, so callers must not use either as a successful download.
Cleanup errors are surfaced without masking a primary
transfer failure. No automatic remote-session cancellation or resumable-upload
protocol is introduced.

Example library use, given an existing authenticated `client` and a valid
`digest`:

```python
from regshape.libs.blobs import TransferProgress, get_blob

events: list[TransferProgress] = []
info = get_blob(client, "team/image", digest, progress_callback=events.append)
```

The callback data supports later rendering decisions; it does not print, throttle,
or allocate terminal rows. Existing layout callback event shapes are unchanged.

---

### `mount_blob`

```python
@track_time
def mount_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
    from_repo: str,
) -> str:
```

Attempts a cross-repository blob mount without a data transfer.

| Parameter | Type | Default | Description |
|---|---|---|---|
| `client` | `RegistryClient` | required | Authenticated transport client |
| `repo` | `str` | required | Destination repository name |
| `digest` | `str` | required | Blob digest to mount |
| `from_repo` | `str` | required | Source repository name (without registry prefix) |

**Returns:** `str` — confirmed digest from `Docker-Content-Digest` header.

**Behaviour:**

1. POST `"/v2/{repo}/blobs/uploads/?from={from_repo}&mount={digest}"`.
2. If the response is `202 Accepted`, raise `BlobError` directing the caller
   to fall back to `upload_blob` or `upload_blob_chunked`.
3. Otherwise pass to `_raise_for_blob_error`.
4. Return `Docker-Content-Digest` header (falls back to supplied `digest`).

**Decorator:** `@track_time`

---

### Additive upload and mount result APIs

The existing `upload_blob`, `upload_blob_stream`, `upload_blob_chunked` and
`mount_blob` functions still return digest strings. No versioned return-type
change is required. The stream/chunked/mount facades share their protocol
implementation with these additive APIs exported by `regshape.libs.blobs`:

```python
upload_blob_stream_result(
    client, repo, source, digest, content_type="application/octet-stream",
    *, progress_callback=None, total_size=None,
) -> BlobUploadResult

upload_blob_chunked_result(
    client, repo, source, digest, content_type="application/octet-stream",
    chunk_size=65536, *, progress_callback=None, total_size=None,
    max_offset_recoveries=3, final_chunk_in_put=False,
) -> BlobUploadResult

mount_blob_result(client, repo, digest, from_repo) -> BlobMountResult
```

`BlobUploadResult` and `BlobMountResult` are frozen dataclasses exported by
`regshape.libs.blobs` and `regshape.libs.models`.

| Result | Fields and `to_dict()` keys |
| --- | --- |
| `BlobUploadResult` | `digest: str`, `size: int`, `location: str` |
| `BlobMountResult` | `digest: str`, `status: str` (always `"mounted"`), `location: str` |

Both use the confirmed digest, falling back to the requested digest when the
registry omits it or returns an empty value. Uploads retain their digest-mismatch rejection. `location`
uses the **final** response's `Location` header verbatim, including an absolute
URL or query string. Only an absent/empty final header falls back to
`/v2/{repo}/blobs/{confirmed_digest}`; the upload-session URL is never used as
a fallback. Treat a returned URL as registry-supplied metadata, not permission
to forward credentials or fetch another origin.

Upload `size` is the actual logical payload consumed by the successful
monolithic attempt or accepted across chunked PATCHes, not a file stat,
response Content-Length, probe byte count or cumulative retransmission count.
Empty uploads return zero. Borrowed sources remain open and are consumed from
their original offset. Probing and progress follow the contracts above.
The result is returned only after final commit checks and response cleanup;
no result is returned on source, transport, digest, cleanup or observer failure.

Mount results intentionally have no `size`: a no-payload mount response does
not establish the existing blob's content size. No additional HEAD or automatic
upload fallback is performed. HTTP 202 remains `BlobError` directing the caller
to upload, with the existing error wording. Mount responses are closed on
success and failure.

Legacy `mount_blob` retains the method-timing label `mount_blob`. The additive
`mount_blob_result` API, including its CLI callers, reports `mount_blob_result`
when method timing is enabled. Each facade records one timing (also on failure),
not nested legacy/result timings.

The CLI delegates to these result APIs and renders `result.to_dict()`.
Its existing upload/mount key sets and flags are unchanged; registry Location
reporting deliberately replaces the former always-canonical CLI value.
See the [SDK usage example](../../docs/library/transfer-progress.md#upload-and-mount-results).

---

## Private Helpers

### `_split_upload_path`

```python
def _split_upload_path(upload_path: str) -> tuple[str, list[tuple[str, str]]]:
```

Splits an upload path (which may contain session tokens in its query string)
into a bare path and an ordered list of `(key, value)` query pairs. Callers
append `("digest", digest)` to the list and pass both to `client.put(...,
params=params)`, letting `requests` handle percent-encoding.

---

### `_blob_info_from_response`

```python
def _blob_info_from_response(response, fallback_digest: str) -> BlobInfo:
```

Constructs a `BlobInfo` from `Docker-Content-Digest`, `Content-Type`, and
`Content-Length` headers. Falls back to `fallback_digest` / `"application/octet-stream"` /
`0` when headers are absent, unparseable, or negative.

---

### `_stream_to_file`

```python
def _stream_to_file(response, output_path, chunk_size, update_hash, progress) -> None:
```

Streams a response body to a file path in `chunk_size`-byte increments,
calling `update_hash(chunk)` and reporting progress after writing each chunk.
File cleanup preserves an existing transfer/observer error.

---

### `_raise_for_blob_error`

Used by `head_blob`, `get_blob`, `delete_blob`, `mount_blob`.

| HTTP status | Exception | Message |
|---|---|---|
| `401` | `AuthError` | `"Authentication failed for {registry}"` |
| `404` | `BlobError` | `"Blob not found: {registry}/{repo}@{digest}"` |
| `405` | `BlobError` | `"Operation not supported by this registry"` |
| other non-2xx | `BlobError` | `"Registry error for {registry}/{repo}: HTTP {status}"` |

---

### `_raise_for_upload_error`

Used by `upload_blob` and `upload_blob_chunked` for POST, PATCH, and PUT
stages.

| HTTP status | Exception | Message |
|---|---|---|
| `401` | `AuthError` | `"Authentication failed for {registry}"` |
| `400` | `BlobError` | `"Invalid upload: {detail}"` |
| `404` | `BlobError` | `"Upload session not found: {session_id}"` |
| `416` | `BlobError` | `"Offset mismatch during chunked upload"` |
| other non-2xx | `BlobError` | `"Registry error during blob upload: HTTP {status}"` |

The chunked path adds the 2xx checks above (`202` on `POST` and `PATCH`,
`Range` validation and the minimum-chunk-length ceiling) after this mapping;
the monolithic and streamed facades keep accepting any 2xx initiation.

---

## Telemetry

| Decorator | Applied to | Controls |
|---|---|---|
| `@track_time` | `head_blob`, `get_blob`, `delete_blob`, `mount_blob` | Per-call timing (`--time-methods`) |
| `@track_scenario("blob upload")` | `upload_blob` | Multi-step scenario timing (`--time-scenarios`) |
| `@track_scenario("blob upload chunked")` | `upload_blob_chunked` | Multi-step scenario timing (`--time-scenarios`) |

---

## Delegated upload origins

All three upload facades (`upload_blob`, `upload_blob_stream_result` and the
chunked path) resolve every upload `Location` with
`BlobUploadSession.resolve` (see `specs/models/blob.md`). The initiating POST
always goes to the registry. When the registry delegates the session to
another hostname, `session.origin` is set and the PATCH and PUT requests
(and any later upload-status GET) are dispatched to `origin + upload_path`
through the private `_upload_origin` request keyword, which sets
`RegistryRequest.origin`. A rotated `Location` from the delegated host may
stay on that host but may not move to a third origin.

A `401` from the delegated host is negotiated with the registry's
credentials. `AuthMiddleware` validates the challenge against the upload
origin and keeps the origin (and body) on the authenticated retry. A Bearer
realm must be credential-free HTTPS (HTTP only for an insecure registry) on
the registry or upload origin, or on the realm origin from the registry's own
`GET /v2/` challenge; otherwise `AuthError("Upload origin requested an
untrusted token realm")` is raised before any credential is sent and without
naming the realm. The resulting password and ACR refresh-token exchanges
do not follow redirects (`registryauth.authenticate(...,
restrict_redirects=True)`), so a redirecting realm fails authentication
instead of forwarding credentials. A `401` without `WWW-Authenticate` probes
the registry once, not the upload host, and that challenge is reused for the
realm check.

Delegation requires the middleware transport: a cross-origin session on a
client with `enable_middleware=False` or a custom client fails before
dispatch. Origin errors append ` (origin scheme://host[:port])` only for a
screened URL and never include paths, queries, session IDs or userinfo.

## Error Handling Summary

| Condition | Exception | Raised by |
|---|---|---|
| `401` on any call | `AuthError` | `_raise_for_blob_error` / `_raise_for_upload_error` |
| `404` on content ops | `BlobError` "Blob not found" | `_raise_for_blob_error` |
| `405` on content ops | `BlobError` "Operation not supported" | `_raise_for_blob_error` |
| `400` during upload | `BlobError` "Invalid upload" | `_raise_for_upload_error` |
| `404` during upload | `BlobError` "Upload session not found" | `_raise_for_upload_error` |
| `416` during chunked upload (budget `0` or exhausted) | `BlobError` "Offset mismatch" (exhaustion appends " after <n> offset recoveries") | `_chunk_rejection` / `_exhausted` |
| Offset reconciliation fatal outcomes | `BlobError` "Registry upload offset is ambiguous" / "Registry regressed acknowledged upload offset" / "Registry reported an upload offset beyond sent data" / "Upload status query failed during offset recovery" | `_upload_blob_chunks` / `_apply_reconciled_offset` / `_query_upload_offset` |
| Chunked initiation not `202` with `Location` | `BlobError` "Upload initiation requires HTTP 202 with a Location" | `upload_blob_chunked` inline |
| Chunked PATCH 2xx other than `202` | `BlobError` "Chunk upload requires HTTP 202" | `upload_blob_chunked` inline |
| Malformed or mismatched PATCH `Range` | `BlobError` "Registry returned an invalid upload Range" / "Registry reported an unexpected upload offset" (status `202`; mismatches are reconciled first) | `_parse_upload_range` / `_chunk_rejection` |
| Upload `Location` (or the response carrying it) on an untrusted origin | `BlobError` "Upload Location changed to an untrusted origin" | `BlobUploadSession.resolve` |
| Plain-HTTP cross-origin `Location` on a secure client | `BlobError` "Insecure cross-origin upload Location" | `BlobUploadSession.resolve` |
| Cross-origin session without the middleware transport | `BlobError` "Cross-origin upload Location requires the middleware transport" | `_resolve_upload_session` |
| Delegated host's Bearer realm not vouched for | `AuthError` "Upload origin requested an untrusted token realm" | `AuthMiddleware` |
| `OCI-Chunk-Min-Length` above 256 MiB | `BlobError` "Registry minimum chunk length exceeds supported maximum" (status `202`) | `_chunk_min_length` |
| `202` on mount | `BlobError` "Blob mount not accepted" | `mount_blob` inline |
| Unsupported digest algorithm | `BlobError` | `get_blob` inline (before any I/O) |
| Digest mismatch after download | `BlobError` "Digest mismatch" | `get_blob` inline (output file deleted) |
| Digest mismatch confirmed by registry | `BlobError` "Digest mismatch" | `upload_blob` / `upload_blob_chunked` inline |
| `OSError` writing output file | `BlobError` "Cannot write to output path" | `get_blob` inline |
| Transport / connection failure | `requests.exceptions.RequestException` | propagated as-is |

---

## Dependencies

**Internal:**
- `regshape.libs.errors` — `AuthError`, `BlobError`
- `regshape.libs.models.blob` — `BlobInfo`, `BlobUploadSession`
- `regshape.libs.models.error` — `OciErrorResponse`
- `regshape.libs.transport` — `RegistryClient`
- `regshape.libs.decorators.timing` — `track_time`
- `regshape.libs.decorators.scenario` — `track_scenario`

**External (stdlib):**
- `hashlib` — digest computation in `get_blob`
- `urllib.parse` — `urlparse`, `parse_qsl` in `_split_upload_path`

**External (third-party):**
- `requests` — `requests.Response` type annotation only
