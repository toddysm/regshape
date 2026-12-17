# Transfer progress callbacks

<!-- doc-type: reference -->

The Python library exposes optional, synchronous observations of blob
transfers and manifest receipt. Library functions do not render progress bars;
configured telemetry
remains separate. For the command-line
display, see [Monitor live transfer progress](../guides/live-transfer-progress.md).
This reference describes the current development implementation and releases
that include it, not necessarily the latest published package. The project
requires Python 3.10 or newer; confirm the installed function signatures expose
the keywords below.

For complete-artifact downloads, use the additive
[`ArtifactProgress` and `ArtifactPhase` callbacks](../../specs/operations/artifacts.md#observations-and-result).
They preserve one root identity across discovery, include config blobs, and
separate network object observations from local packaging/publication. They do
not change the standalone events below. The
[mock-safe round-trip example](../guides/artifact-pull.md#try-the-workflow-without-a-registry)
shows both callbacks.

Selected config/layer downloads reuse `ManifestProgress` and `TransferProgress`,
but defer blob `COMPLETED` and terminal pooled status until public hard-link
publication and owned cleanup. Receipt becomes `COMMITTING`, not operation
success. See the [component callback lifetime](components.md#callback-lifetime-and-publication)
before reusing a standalone blob observer.

## Imports and supported operations

```python
from regshape.libs.progress import (
    ProgressCallback,
    TransferDirection,
    TransferPhase,
    TransferProgress,
)
```

These names are also exported by `regshape.libs.blobs`.
`ProgressCallback` is `Callable[[TransferProgress], None]`.
The table lists progress-related keywords; complete operation signatures are
linked below. New observer/total parameters are keyword-only.

| Operation | Observer keyword | Trusted total |
| --- | --- | --- |
| `get_blob` | `progress_callback=None` | `total_size=None`; derives a usable response length when observing |
| `upload_blob_stream` | `progress_callback=None` | `total_size=None`; seekable source length is inferred |
| `upload_blob_chunked` | `progress_callback=None` | `total_size=None`; remains unknown without probing. Also takes `max_offset_recoveries=3` and `final_chunk_in_put=False` |
| `push_layout` | `transfer_callback=None` | Per-blob descriptor sizes |
| `push_image` | `transfer_callback=None` | Forwarded unchanged to layout push |

The existing bytes-based `upload_blob(...)` API is unchanged and does not gain
byte callbacks. Use `upload_blob_stream(...)` for a file-backed monolithic
upload; this preserves the POST-plus-PUT protocol instead of silently choosing
chunked uploads.

### Upload and mount results

Use the additive result APIs when the confirmed digest alone is insufficient:

```python
import hashlib

from regshape.libs.blobs import upload_blob_stream_result, mount_blob_result
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="registry.example.com"))
# Keep this local file stable and substitute repositories you can write to.
with open("blob.bin", "rb") as source:
    hasher = hashlib.sha256()
    for chunk in iter(lambda: source.read(65536), b""):
        hasher.update(chunk)
    digest = "sha256:" + hasher.hexdigest()
    source.seek(0)
    result = upload_blob_stream_result(client, "team/example", source, digest)
print(result.to_dict())  # digest, actual logical payload size, final location

mounted = mount_blob_result(client, "team/other", result.digest, "team/example")
print(mounted.to_dict())  # digest, status="mounted", location; no size field
```

`upload_blob_chunked_result` accepts the same arguments as `upload_blob_chunked`
and returns the same `BlobUploadResult` shape as the monolithic result API.
Both preserve progress/replay/error behavior and leave the borrowed source open.
Without an explicit `total_size`, `upload_blob_chunked_result` verifies regular-file boundary
hints without changing the source position. Empty files have known zero remaining
bytes; nonseekable/virtual/unverified sources retain unknown totals. Keep source
content stable. A trusted `total_size` bypasses this probe. Legacy
`upload_blob_chunked` never seeks or pre-reads to infer size and retains an
unknown total when omitted; both APIs enforce supplied totals.

The frozen result's `size` counts logical payload bytes once, excluding
retransmissions, probe reads and protocol overhead. It is not a later file stat.
Both upload and mount `location` values preserve the final registry `Location`
header verbatim; absent/empty headers use the canonical blob path instead.
Returned URLs are registry-supplied metadata, not an instruction to fetch them
or forward credentials. A mount sends no payload and does not issue an extra
HEAD to discover content size. An unsupported mount (HTTP 202) raises `BlobError`,
as before.

With method timing enabled, legacy `mount_blob` retains its `mount_blob` label.
The new `mount_blob_result` API and CLI mount command report `mount_blob_result`;
each call is timed once, including failures.

The older upload/mount APIs still return strings. The CLI uses these additive
APIs without changing its flags or upload/mount JSON keys; its deliberate output
change is honoring the registry's final Location rather than always synthesizing
a path. See the [complete result contracts](../../specs/operations/blobs.md#additive-upload-and-mount-result-apis).

See the complete [blob signatures](../../specs/operations/blobs.md),
[layout push signature](../../specs/cli/layout-push.md), and
[Docker push signature](../../specs/docker/docker-desktop-integration.md).
`get_blobs` additionally accepts the same blob progress observer, under one
batch-wide cap. Singular, batch and artifact downloads expose a separate
[`download_status_callback` with typed status/statistics](downloads.md#status-and-statistics);
it does not change `TransferProgress` or CLI JSON. Range parts are aggregated
into the parent blob's current accepted prefix, not independent progress rows.

## Event fields

`TransferProgress` is a frozen dataclass. Events are immutable snapshots,
not instructions to redraw or byte deltas.

| Field | Contract |
| --- | --- |
| `transfer_id: str` | Opaque client invocation identity, stable across that blob's replay attempts |
| `digest: str` | Valid SHA-256 or SHA-512 blob digest |
| `direction: TransferDirection` | `UPLOAD` or `DOWNLOAD` |
| `phase: TransferPhase` | Lifecycle state listed below |
| `bytes_completed: int` | Absolute logical processed/accepted bytes in the current attempt |
| `total_bytes: int \| None` | Trusted payload length; `None` means unknown, `0` means known empty |
| `attempt: int` | One-based logical attempt; monolithic source replay increments it |

Construction requires a nonempty identity, a valid digest, the declared enum
types, and nonnegative integer counts (not booleans). Attempts start at one;
counts cannot exceed a known total. Invalid values raise `ValueError`, or
`TypeError` for an invalid direction/phase type.

Phases are `PREPARING`, `TRANSFERRING`, `RETRYING`, `VERIFYING`, `COMMITTING`,
`COMPLETED`, `SKIPPED`, `FAILED`, and `CANCELLED`. Their string values are
lowercase, for example `TransferPhase.COMPLETED.value == "completed"`.
Not every operation emits every phase: an existing layout blob can emit only
`SKIPPED`, and a download does not commit an upload.

Do not sum successive `bytes_completed` values. Phase transitions can repeat
the same count, and a replay resets it. Downloads count consumed payload chunks;
chunked uploads count successfully accepted chunks; monolithic uploads count
bytes consumed by the Hypertext Transfer Protocol (HTTP) client, not proof of
registry acceptance.
The streamed protocols require a final PUT with `201 Created` and applicable
digest checks before completion.

Callbacks receive all library observations even when a command-line renderer
coalesces its screen updates. Keep callbacks lightweight and synchronous;
do not pass an `async def` callback.

### Shared CLI renderer contract

The shared [renderer](../../src/regshape/cli/progress.py) accepts serialized,
interleaved `TransferProgress`, `ManifestProgress` and `ArtifactProgress`
observations. Blob digests and opaque document/object identities retain their
ordinals across byte updates and attempts. Range producers must deliver the
parent object's absolute accepted count, not per-part deltas or extra rows.
An increased attempt resets that object's count/rate without resetting another
object; observations from an older attempt are ignored.
Unknown artifact kinds temporarily reserve their ordinal across kind groups,
so discovery preserves both the number and rate clock. Interleaving during
discovery can leave gaps in a kind's numbering rather than renumbering live rows.

Only verified `COMPLETED`/`stored`, `SKIPPED`, `FAILED` or `CANCELLED` events
finalize object rows. Standalone manifest `RECEIVED` still requires explicit
command-owned output completion. A full byte bar alone is never success.
Terminal rows move to scrollback before the live block, whose remaining rows
retain relative order. Excess live rows wait offscreen when the terminal is
short. Full snapshots and rate clocks are retained only for active objects;
completed identities/ordinals remain compact deduplication metadata. Routine
redraws and displayed success counts do not scan completed history.

Artifact pulls and blob downloads render two-space-separated object, digest,
20-cell bar, bytes and status columns. Object/digest/byte widths are shared and
grow monotonically within the invocation; earlier scrollback is not rewritten.
Padding, truncation and cursor footprints use plain visible text before
applying semantic color to type/role and digest only. A non-empty `NO_COLOR` disables those
styles; unsupported output encodings, wide-ambiguous terminal hints and
conservatively East Asian locales select ASCII bar cells. Unknown totals
remain indeterminate with `received / ?`. Compact layouts omit optional fields
uniformly, preserving cleanup across resizes. See the
[download row guide](../guides/live-transfer-progress.md#read-aligned-download-rows).
Uploads and standalone manifests retain their existing layouts and completion
rules. No worker/part event is promoted to a new terminal row.

#### Opt-in local validation rendering

`ProgressDisplay(validation=True)` adds `observe_validation(event)` for typed
[`ValidationProgress` observations](../../src/regshape/libs/validation.py).
`artifact pull` and recursive `layout validate` enable this mode.
Default-mode callers retain the behavior above.

`artifact pull` additionally enables `single_row=True`: each object has one
logical row through `Downloading` -> `Downloaded` -> `Validating` -> `Completed`.
Receipt completion updates that live row, not terminal history. Incremental
library acceptance starts as each stored blob is ready, while other network
receives may continue. Discovered documents/embedded objects also have real
own-object acceptance; no artificial delay is added to display fast states.
The same row enters history only once, after acceptance, in numeric order
within its kind. A later `Completed` row waits for earlier unfinished rows.
For example, Blob 1 can be `Downloading` while Blob 2 is already `Completed`;
when Blob 1 completes, rows 1 and 2 scroll in order. Only presentation waits,
not the remaining downloads or validations. No second validation listing is
printed. Failures/cancellation finalize unfinished rows truthfully.
Pass-level or whole-validation failure/cancellation follows the same numeric
retirement rule; already accepted later objects retain `Completed` and are not
lost behind a failed row.

The Python library owns this behavior even without observers. Hashing and all
observations remain serialized on the invoking thread; existing network workers
may receive concurrently, subject to bounded scheduler/queue backpressure.
No hashing pool or parallel-callback guarantee is added. The acceptance pass
starts with unknown totals and publishes exact totals after graph discovery.
Final graph checks still parse documents and validate every descriptor/limit.
Previously hashed private blob files are reopened to check retained identity,
size, modification and change metadata instead of rereading their payloads.
A changed/replaced file fails; transport receipt is never such a proof.
External layout validation continues to hash its private snapshot normally.
Graph checks, packaging/publication and required cleanup can still fail after
individual objects display `Completed`.

The following receipt-history policy remains the default for callers that use
`validation=True` without `single_row=True`, including recursive layout validation.
Artifact observations bind validation digests to their existing opaque row
identities and ordinals, including roots whose kind/digest was initially unknown.
Unknown-kind ordinal reservations are tracked incrementally, without scanning
retired object history for each new classified row.
Receipt retirement scrolls finished `Downloaded`/`Stored` rows into terminal
history in numeric order within each object kind, not completion order.
A later finished receipt remains held until earlier observed receipts of its
kind finish. Held rows fill spare viewport lines with their truthful receipt
status; they do not hold a network slot or delay subsequent downloads.
Only compact per-object facts are retained, not content or a rate clock. Later object
observations marked `is_acceptance_pass=True` reuse the identity and ordinal in
a new live row: `Validating`, then `Completed` after explicit SDK acceptance.
The byte column keeps received bytes while the same 20-cell bar resets/advances
from local work. Full bytes, receive-time `Verifying`, preliminary hashing and
copy completion never imply acceptance. Completed rows cannot reopen.
For network blobs, same-attempt `received` followed by `verifying` establishes
completed receipt awaiting the designated local pass: the row becomes
`Downloaded` and contributes to the waiting count. Genuine receive-time
`Verifying` before receipt completion and document verification retain their
existing meaning; full byte counts alone never establish receipt completion.
Correlated preliminary document hashing advances the existing `Verifying`
row's local-work bar, including alongside concurrent downloads, without
promoting it to `Validating` or `Completed` or hiding the other active rows.

Standalone object copying uses `Copying` even with a false acceptance marker.
Its later acceptance hash reuses the same scope/digest identity and ordinal;
the byte column then describes the current local activity. Other unmarked
work, including packing, remains summary-only. Summary counters describe
one pass: compressed input, expanded output, copying and hashing are not added
to a shared denominator. A passed pass is distinct from overall validation
success after cleanup. Replayed snapshots cannot move pass bytes, verified-object
counts or known expanded-output bytes backward, even when input bytes are
unchanged. Cleanup can still clear decompression-only context.

Scoped bars use square fill with `-` empty cells, retaining ASCII `=`/`-`
fallback. Download bar/status are bright cyan, local work yellow and accepted
completion green; failure is red and cancellation yellow. Nonempty `NO_COLOR`
removes styling. Object/digest styling and column positions stay unchanged;
byte counts, numbers and padding remain neutral. Manifest-cyan and config-yellow
kind styling can coincide with download/validation phase colors; the trailing
word and separate local bar work, not color alone, distinguish the activity.
Scoped object rows omit rate/estimate suffixes. At widths below 23 columns,
local statuses shorten to `Validate`, `Done` and `Copying`. Scoped compact rows
reserve eight status cells so byte counters yield space before `Validate` is
truncated; default-mode rows retain their existing seven-cell reservation.

Receipt and per-object local work use the full viewport, without a persistent
summary, header or reserved footer. In single-row mode only final outcomes enter
history; other validation-mode callers retain separate receipt retirement.
Rows already in history are not recycled into the live block. No aggregate
validation line is repeated after each accepted object. Summary-only discovery,
decompression and packing retain a changing activity line when no object work
is active; final validation/failure/cleanup outcomes remain visible.
Only oversubscribed working rows rotate; each selected frame keeps numeric
order within each kind, including held completions when space permits.
A slow earlier receipt can delay scrolling, never parallel network work.
A one-line viewport shows one working object (prioritized over held finished
rows) or the summary-only activity.
Exceptionally narrow output uses explicit `~` elision rather than wrapping.
Resizing and diagnostics clear/reflow only the live block, preserving history.
Compact summaries retain activity and advancing byte counts until available
width requires elision.
Existing noninteractive, structured-output, telemetry and diagnostic policies
also apply to this mode. The renderer never reads content or decides integrity.

See the [validation callback reference](validation-progress.md) for every typed
field, current incremental pass mapping, unknown/empty work, lifecycle/error
boundaries and executable observer example. Its
[captured row samples](validation-progress.md#terminal-rows-and-controls) include
success, full-work failure, monochrome and compact output; its
[recovery guidance](validation-progress.md#cost-troubleshooting-and-recovery)
explains snapshot disk/hash costs and why a static counter cannot identify a
deadlock. Request reports are independently opt-in via `--request-report`;
progress requires neither report collection nor telemetry.

The [download status callback](downloads.md#status-and-statistics)
is separate from byte progress. CLI consumers collect `etag_changed` without a
live warning, then emit one safe warning after command cleanup/result output,
flushing successful stdout first. Artifact invocations count unique affected
blob addresses rather than parts or reused references. Suppressing progress
does not suppress these diagnostics; failures never claim verified recovery
and a failed terminal sink is not reused for warning delivery. Invocation-scoped
stderr tracking remains active through post-display error reporting and telemetry
cleanup, including disabled, structured and noninteractive progress. Distinct
stdout/stderr streams referencing the same OS destination are treated as shared.
Where descriptor identity is unavailable, only object identity establishes sharing.
Cancellation and Click errors on a failed sink retain their exit codes without
letting Click print secondary diagnostics to that destination.

## Collect state without printing per-event lines

Given a stable local `blob.bin` and access to your registry:

```python
import hashlib
from pathlib import Path

from regshape.libs.blobs import TransferProgress, upload_blob_stream
from regshape.libs.transport import RegistryClient, TransportConfig

payload = Path("blob.bin")
hasher = hashlib.sha256()
with payload.open("rb") as source:
    while chunk := source.read(65536):
        hasher.update(chunk)
digest = "sha256:" + hasher.hexdigest()

latest: dict[str, TransferProgress] = {}

def remember(event: TransferProgress) -> None:
    """Keep the latest state for a digest instead of appending console lines."""
    latest[event.digest] = event

client = RegistryClient(TransportConfig(registry="registry.example.com"))
with payload.open("rb") as source:
    confirmed = upload_blob_stream(
        client, "team/example", source, digest,
        progress_callback=remember,
    )
```

Your application can redraw one row from `latest` or consume the events
without any display. When recording separate invocations of the same digest,
use `transfer_id` as well; digest alone does not identify independent operations.

The same observer works for downloads and chunked uploads:

```python
from regshape.libs.blobs import get_blob, upload_blob_chunked

info = get_blob(
    client, "team/example", digest, output_path="downloaded.bin",
    progress_callback=remember,
)

with payload.open("rb") as source:
    confirmed = upload_blob_chunked(
        client, "team/example", source, digest,
        total_size=payload.stat().st_size,
        progress_callback=remember,
    )
```

Only use that file-size total when the file is stable and its metadata describes
its content. Pipe-backed and virtual-file size hints are not reliable totals.

## Ownership, unknown totals, and replay

- Upload sources are **borrowed and never closed by the blob API**. Their
  position advances as they are consumed; callers own the handle.
- A seekable monolithic source is replayed from its original offset for
  authentication, redirects, or configured retries. A supplied total must match
  its remaining length.
- A nonseekable monolithic source requires an explicit total that frames one
  payload. The operation reads that frame without waiting for a following EOF
  and fails before replaying a consumed source that cannot be rewound.
- Chunked upload reads until EOF; its optional total is a validation bound,
  not a framing instruction. It does not seek the caller's source.
- Buffered chunk retries count only once after success and retain logical
  `attempt == 1`. After a `416` or mismatched `Range`, chunked uploads query
  the session's acknowledged offset and advance progress only by acknowledged
  bytes, resending the rest from their own buffer (`max_offset_recoveries`,
  default `3` per session, `0`–`100`; `0` keeps the fail-fast errors).
  Monolithic replays emit `RETRYING`, reset counts, and increment the attempt.
  Progress does not enable retry policy or resumability.
- With `final_chunk_in_put=True`, the chunked path reads one byte ahead to find
  the last chunk and sends it on the closing PUT. A trusted `total_size` is
  checked before that PUT is sent, so a short or long source is never committed.
  Progress emits `COMMITTING`, then advances the final bytes once after the
  `201`, before `VERIFYING` and `COMPLETED`. Invalid values raise
  `BlobError("Blob final_chunk_in_put must be a boolean")` before any request.
- Downloads infer a total only from a valid length without transfer encoding
  and with identity content encoding. Otherwise it remains unknown.
- Explicit total mismatches fail rather than clamp a counter or report success,
  including when no observer is supplied.
- Downloads own and close their responses/output handles. Digest mismatch
  removes invalid output; other failures can leave partial files.
- Layout push owns its file handles; Docker push also owns its temporary layout.

## Failures and cancellation

Once a transfer starts, an operational observer receives a terminal `FAILED` or
`CANCELLED` observation when it fails. Input/preflight errors can occur before
any blob event. `KeyboardInterrupt`, `SystemExit`, and `GeneratorExit`
are cancellation; other exceptions are failures.

An observer exception propagates unchanged and disables further notifications
to that observer. It is not called again to report its own failure. If a
failure notification itself raises, the original transfer exception remains
primary and only the secondary exception type is logged.

Always use the function's return or exception to determine caller success.
An observer can fail while processing `COMPLETED`; that exception does not
undo a blob already committed remotely. A completed blob also does not imply
that a later manifest push succeeded.

Events contain no credentials, URLs, request/response headers, payload content,
or raw exception text. Progress callbacks are independent of telemetry flags
and do not resolve the [separate telemetry gaps](../guides/live-transfer-progress.md#control-output-and-combine-telemetry).

## Manifest receive observations

This optional observation surface targets the 0.2 development interface; an older
installed library may not accept `progress_callback`.

The manifest fetch adds a keyword-only callback while preserving its existing
four positional arguments and three-string result:

```python
from regshape.libs.manifests import (
    ManifestProgress,
    get_manifest,
)
from regshape.libs.transport import RegistryClient, TransportConfig

manifest_latest: dict[str, ManifestProgress] = {}

def remember_manifest(event: ManifestProgress) -> None:
    """Keep the latest receipt state for an invocation, not a fabricated digest."""
    manifest_latest[event.transfer_id] = event

manifest_client = RegistryClient(
    TransportConfig(registry="registry.example.com"),
)
body, content_type, reported_digest = get_manifest(
    manifest_client, "team/example", "v1",
    accept="application/vnd.oci.image.manifest.v1+json",
    progress_callback=remember_manifest,
)
```

Replace the example registry/repository/tag with an accessible target and
authenticate separately if needed. This example does not depend on `blob.bin`
or a previously created client. It retains state without printing per-event
lines; parsing/storage/output remain the caller's responsibility.

`ManifestProgress`, `ManifestKind`, `ManifestPhase` and
`ManifestProgressCallback` are exported by `regshape.libs.manifests` and
`regshape.libs.progress`.
`ManifestProgressCallback` is `Callable[[ManifestProgress], None]`.
Omitting the callback keeps buffered requests and emits no observations.
An invalid non-callable callback raises `TypeError` before the GET request.

| Frozen event field | Contract |
| --- | --- |
| `transfer_id: str` | Nonempty opaque identity, unique per invocation and stable through client-internal authentication/retries |
| `kind: ManifestKind` | Advertised `UNKNOWN`, `MANIFEST` or `INDEX`; not payload validation |
| `phase: ManifestPhase` | `PREPARING`, `TRANSFERRING`, `RECEIVED`, `FAILED` or `CANCELLED` |
| `bytes_completed: int` | Absolute consumed payload bytes before text decoding, not characters or compressed wire size |
| `total_bytes: int \| None` | Comparable advisory size; `None` means unknown and zero means known empty |

Enum string values are lowercase. Invalid identity, enum types, booleans,
negative/noninteger counts or a count above a present total raise `ValueError`.
Manifest events have no digest, direction or attempt field; the existing blob
event's required digest and verification semantics are unchanged.

The sequence starts with zero-byte `PREPARING` (unknown kind and total), then
`TRANSFERRING` at headers and after each nonempty chunk requested in 64 KiB reads.
A small body may finish in one read; there is no artificial delay. Missing digest
headers are valid, and tag/digest targets use the same event path without a
progress-only HEAD request.

Only a valid ASCII decimal Content-Length with no transfer encoding and
identity/absent content encoding supplies a comparable total. Missing, invalid
or compressed lengths remain unknown. If a successful stream disagrees with a
comparable size hint, the total is discarded before an impossible count is
published and one warning is logged. Actual bytes are never clamped; Requests
framing/transport errors still propagate rather than returning partial success.

`RECEIVED` follows consumption, Requests-compatible text decoding and response
cleanup. It does **not** mean model-valid, digest-verified, stored or printed.
The return remains complete decoded text, not byte-exact export or a
bounded-memory API. Callers must still handle parsing/storage/output failures.

Observers run synchronously. An observer exception propagates unchanged and
disables further notifications, including when it fails on `RECEIVED`.
Preparation-observer failure aborts before the GET; a `RECEIVED` observer can
fail after the response has already closed. Do not expect a further failure
notification after the observer itself raises.
Transport/HTTP failures close the owned response and emit `FAILED`;
interruptions emit `CANCELLED`. Secondary cleanup or failure-observer errors are
logged without replacing the primary error. If logging itself fails, those
secondary failures are retained as exception context.

Observed requests bypass both reads and writes of the optional response cache;
repeated buffered fetches retain cache reuse. Two observed fetches can therefore
make two network requests where buffered fetches hit cache. This is safe stream
ownership, not an extra probe. Retry-discarded streams close before backoff; the
final response remains owned by the fetch. Diagnostics that fail after acquiring
a stream but before handoff close it at that boundary, including in legacy
transport mode.
The command always supplies an observer, including with `--no-progress`; animation
choice does not switch it back to buffered/cache-hit semantics. No new retry
policy or partial-body resumption is enabled.

Streamed request diagnostics do not capture the body: `body_preview: null`,
`body_size: 0`, and the existing text `(empty)` placeholder describe no captured
preview, not a zero-byte manifest. Request timing ends at headers, while operation
timing includes consumption. No body pre-read is added for diagnostics.

The [manifest get command](../../specs/cli/manifest.md#manifest-get) uses these
observations with the shared renderer and supports `--no-progress`. It delays
final visual success until parsing/extraction/output and in-context diagnostics
succeed; the library itself remains terminal-free.
See the [complete manifest signature](../../specs/operations/manifests.md#get_manifest).
For runnable command variants, row snapshots and recovery, see
[Download a manifest or index](../guides/live-transfer-progress.md#download-a-manifest-or-index).

The additive [raw manifest file receiver](../../specs/operations/manifests.md#download_manifest)
reuses these events but always streams, even without an observer. Its RECEIVED
follows its required digest/size verification and output-file/response close;
it still does not mean model-valid or graph-complete. This stronger file-receive
contract does not change `get_manifest` or the standalone command. A RECEIVED
observer failure removes the owned raw output and propagates unchanged.

## Layout compatibility

`push_layout(..., progress_callback=...)` retains the legacy string events:
`blob_start`, `blob_skip`, `blob_done`, and `manifest_done`, with their existing
keyword shapes. Use the independent keyword-only `transfer_callback` for typed
byte observations; both callbacks can be supplied together.

| Legacy event | Keyword fields |
| --- | --- |
| `blob_start` | `digest`, `size`, `media_type` |
| `blob_skip` | `digest`, `size` |
| `blob_done` | `digest`, `size` |
| `manifest_done` | `digest`, `reference` |

Typed skip events occur once per unique existing digest. Shared references do
not create another typed transfer or downgrade an uploaded digest. Legacy
callbacks and result skip counters still include repeated references, preserving
their established schemas. Skipped blobs and retransmissions do not inflate
logical uploaded-byte totals.
