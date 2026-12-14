# Validation progress

<!-- doc-type: reference -->

RegShape's software development kit (SDK) reports local integrity work separately
from network receipt. The command-line interface (CLI) renders those facts; it
does not decide whether an object is valid. These APIs describe development
builds targeting 0.2, not release availability.

## Entry points

Import the five public observation types from `regshape.libs.validation`:
`ValidationProgress`, `ValidationProgressCallback`, `ValidationScope`,
`ValidationState` and `ValidationPhase`. The module has only standard-library
dependencies and does not import transport or CLI code.

```text
ValidationProgressCallback = Callable[[ValidationProgress], None]

pull_artifact(
    client: RegistryClient, repo: str, reference: str, output_path: str | Path, *,
    output_format: ArtifactFormat = ArtifactFormat.OCI,
    limits: ArtifactLimits | None = None,
    progress_callback: ArtifactProgressCallback | None = None,
    phase_callback: ArtifactPhaseCallback | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
    validation_callback: ValidationProgressCallback | None = None,
) -> ArtifactPullResult

snapshot_layout(
    path: str | Path, *, limits: ArtifactLimits | None = None,
    validation_callback: ValidationProgressCallback | None = None,
) -> DirectorySnapshot | ArchiveSnapshot

DirectorySnapshot(path: str | Path, *, limits: ArtifactLimits | None = None,
                  validation_callback: ValidationProgressCallback | None = None)
ArchiveSnapshot(path: str | Path, *, limits: ArtifactLimits | None = None,
                validation_callback: ValidationProgressCallback | None = None)

validate_layout(
    layout_path: str | Path, *, recursive: bool = False,
    limits: ArtifactLimits | None = None,
    validation_callback: ValidationProgressCallback | None = None,
) -> None
```

Artifact functions/classes come from `regshape.libs.artifacts`;
`validate_layout` comes from `regshape.libs.layout`. See the
[complete-artifact reference](../../specs/operations/artifacts.md) for client,
result, limits and storage ownership. A supplied observer requires
`recursive=True` on `validate_layout`; shallow mode rejects it with `ValueError`
before filesystem effects. Non-callable observers raise `TypeError`.
Receipt, download-status and packaging/publication callbacks remain distinct
channels with their existing record types.

## Observation fields

`ValidationProgress` is a frozen dataclass. Its first six constructor fields
are required, in the order shown; later fields have the listed defaults.
Observations contain metadata, not content, credentials, URLs, headers or raw
exception messages. They are in-process objects with **no wire format or schema
version**.

| Field | Type / default | Meaning |
| --- | --- | --- |
| `validation_id` | `str`, required | Nonempty opaque identity for one validation lifetime |
| `pass_id` | `str`, required | Nonempty opaque identity for one comparable activity within that lifetime |
| `is_acceptance_pass` | `bool`, required | SDK-owned pass purpose, never the outcome |
| `scope` | `ValidationScope`, required | Lifetime whose state is reported |
| `state` | `ValidationState`, required | Explicit owner-established lifecycle state |
| `phase` | `ValidationPhase`, required | Activity defining the byte unit |
| `digest` | `str \| None = None` | Full lowercase SHA-256 or SHA-512 digest; required for object scope |
| `kind` | `"unknown"`, `"index"`, `"manifest"` or `"blob"`; default `"unknown"` | Classification, possibly not yet known |
| `role` | `"config"`, `"layer"` or `None`; default `None` | First encountered blob role, not another identity |
| `bytes_completed` | `int = 0` | Absolute actual work for this pass, not a delta or network bytes |
| `total_bytes` | `int \| None = None` | Trusted comparable pass total; `None` means unknown |
| `object_bytes_completed` | `int \| None = None` | Absolute current-object work; required for object scope |
| `object_total_bytes` | `int \| None = None` | Trusted current-object total, or unknown |
| `objects_verified` | `int = 0` | Distinct objects checked in this verification pass, including packing |
| `total_objects` | `int \| None = None` | Trusted distinct verification total, or unknown |
| `expanded_bytes_completed` | `int \| None = None` | Expanded bytes successfully written during decompression only |

Counts are nonnegative integers (not booleans); known totals bound completed
counts. Invalid types raise `TypeError`; invalid labels, digests, identities or
bounds raise `ValueError`. Enum fields require enum instances, not raw strings.
Object scope requires both a digest and an object byte count.
Preparing, decompression, archive checking and copying have zero verified
objects and an unknown object total. They cannot be acceptance passes; neither
can packing.

### Closed enums

These are closed sets within a compatible release line. Expanding or
reinterpreting members is a breaking API change for exhaustive consumers.

| Enum | Members and string values |
| --- | --- |
| `ValidationScope` | `VALIDATION="validation"`, `PASS="pass"`, `OBJECT="object"` |
| `ValidationState` | `STARTED="started"`, `ADVANCED="advanced"`, `PASSED="passed"`, `FAILED="failed"`, `CANCELLED="cancelled"` |
| `ValidationPhase` | `PREPARING="preparing"`, `DECOMPRESSING="decompressing"`, `CHECKING_ARCHIVE="checking_archive"`, `COPYING="copying"`, `HASHING="hashing"`, `CHECKING_GRAPH="checking_graph"`, `PACKING="packing"`, `CLEANING_UP="cleaning_up"` |

## Identities, purpose and counters

Key pass state by `(validation_id, pass_id)` and object state by that pair plus
`digest`. Do not parse IDs, compare them lexically, or treat a digest as a unique
invocation. A resumed unfinished pass retains its absolute counts and
deduplication; switching passes does not reset that retained state. New passes
start at zero. Terminal passes/objects do not reopen.

`is_acceptance_pass=True` means **this is the designated object-acceptance
activity**, not "this object passed." Only an explicit object `PASSED` in that
pass permits `Completed`. Phase, full bytes, opaque IDs, event order and download
concurrency cannot substitute for the marker.

| Work | Current purpose and lifetime |
| --- | --- |
| Parallel pull discovery and ready-object acceptance | One acceptance hash pass (`True`); documents/embedded objects are accepted during discovery and stored blobs as they become ready |
| Parallel final graph checks | Same acceptance lifetime, then `CHECKING_GRAPH`; documents are rehashed/reparsed and every edge/limit checked, without starting a second object-acceptance pass |
| Serial, sequential or legacy pull | One interleaved acceptance pass (`True`), without an added final content scan |
| Directory snapshot | Resumable copy (`False`) and acceptance hash (`True`) passes under one validation ID |
| Archive snapshot | Decompression, archive checking and copying (`False`), then acceptance graph hashing (`True`) |
| Archive output packing | Fresh validation ID and packing pass (`False`), even when using the same callable |

The earlier design's separate discovery/final-acceptance model was superseded
by incremental acceptance. Unmarked preliminary hashing never becomes
`Validating`/`Completed`: when correlated with a receipt, it can advance its
existing `Verifying` bar; otherwise it is summary-only. Packing is always
summary-only in the renderer. The standalone exception is unmarked object
copying with no receipt: it may show `Copying`, then reuse that identity/ordinal
for acceptance hashing. Copy success is not acceptance.

Pass counters are absolute, monotonic within that pass, and never summed across
activities. Repeated digests count once per pass, but **every descriptor edge**
still receives its size, metadata and embedded-data compatibility checks.
The first role is retained. Parent-scope snapshots can include the current or
last object's metadata; that is context, not another object outcome.

| Activity | Counted work |
| --- | --- |
| Hashing | Content bytes after successful hash updates |
| Copying | Bytes after successful complete writes into private storage |
| Decompressing | `bytes_completed`: actual compressed reads; `expanded_bytes_completed`: expanded tar writes, whose total stays unknown |
| Checking archive | Headers, extensions and padding actually read; payload ranges skipped by seeking do not count as reads |
| Packing | Object content rehashed/written, not tar framing, wrapper bytes or compressed output |

Packing starts its own `objects_verified=0`; do not add graph verification
counts to packing counts. Its totals come from the verified graph. Archive copy
totals instead include all regular preflighted members, including marker/wrapper.
Parallel pull totals become known from the complete acquisition plan; serial
traversal and directory work can retain `None` totals.
Unknown is not zero or "almost finished." A trusted zero is genuinely empty,
still requires applicable checks, and must not cause division by zero or
automatic success. A full nonempty bar can still fail.

## Callback execution and completion

Callbacks run synchronously on the invoking thread, not a hashing worker pool.
Snapshot observations bind to the context-entry thread through context exit;
construction may occur on a different thread. Hashing and validation
observations remain serialized even while existing network workers overlap
receipt. A slow observer delays useful work; keep it lightweight.
Routine observations are coalesced at a 100 ms interval after the first partial
update; lifecycle boundaries are forced. There is no timer-driven heartbeat.
Omitting the observer avoids progress-only IDs, clocks, object records and
content scans; enabling it does not add payload reads or content-sized buffers.

An observer exception propagates unchanged after required cleanup and disables
that callable before unwinding. It is never reentered for failure/cancellation,
including when shared with another observation channel. Distinct healthy
receipt callbacks retain their failure notification behavior. A secondary
notification/cleanup-observer error is reported without replacing an existing
operation error; an observer error without a primary error still propagates.

Success has three distinct boundaries:

1. **Object `PASSED`:** the checks for that pass succeeded. In a non-acceptance
   copying pass, this establishes size and source stability, not digest or
   document validity: same-size corrupt content can pass copying before failing
   hashing. Only object `PASSED` with `is_acceptance_pass=True` establishes
   acceptance after size/digest/stable-identity and applicable document checks.
   Later references, graph checks or other objects can still fail.
2. **Pass / validation `PASSED`:** a pass outcome is not validation scope
   success. Snapshot scope success follows consumer completion and required
   context-exit cleanup, not just successful entry. Pull graph validation
   finishes before packaging/publication; packing validation finishes after
   stream close/integrity checks but before publication.
3. **Operation success:** the pull result returns only after complete
   publication and required cleanup. The CLI must also complete output and
   diagnostics; a later output error can cause nonzero exit after publication.

### Observe recursive validation from Python

Use an existing complete layout or supported archive meeting the
[native storage/trust prerequisites](../guides/artifact-pull.md#before-you-start-supported-storage-and-trust).
This example stores only each pass's latest snapshot, not an unbounded event log:

```python
from regshape.libs.layout import validate_layout
from regshape.libs.validation import ValidationProgress, ValidationScope, ValidationState

latest: dict[tuple[str, str], ValidationProgress] = {}
accepted: set[tuple[str, str]] = set()

def observe(event: ValidationProgress) -> None:
    """Remember pass state and explicit acceptance without inferring completion."""
    latest[event.validation_id, event.pass_id] = event
    if (event.scope is ValidationScope.OBJECT
            and event.is_acceptance_pass
            and event.state is ValidationState.PASSED):
        assert event.digest is not None
        accepted.add((event.validation_id, event.digest))

validate_layout("./downloaded-layout", recursive=True, validation_callback=observe)
# Successful return, not len(accepted), establishes recursive validation success.
```

For pull, pass the same observer as `validation_callback=observe`, alongside
the independent receipt observer if needed. For `snapshot_layout`, keep all
consumers inside its `with` block and use `snapshot.store`, never reopen the
original mutable source. Do not retain store handles past context exit.

## Terminal rows and controls

`artifact pull` uses `ProgressDisplay(validation=True, single_row=True)`: one
logical row through receipt and acceptance, retired once after final acceptance.
The following are **captured renderer-fixture frames**, not a live-registry
benchmark. At 160 columns with narrow Unicode squares, successive states of
the same row are:

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■-]      10.7 KiB / 10.7 KiB  Downloading
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■■]      10.7 KiB / 10.7 KiB  Downloaded
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■---]      10.7 KiB / 10.7 KiB  Validating
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■■]      10.7 KiB / 10.7 KiB  Completed
```

These replace one another; they are not four retained rows. Binary-unit rounding
can make received and total text equal before exact bytes are complete.
During `Validating`, received bytes stay fixed while the same 20-cell bar resets
and fills from separate local work counters. `Completed` is forward-only and
does not imply whole-command success. Receipt can also show `Preparing`,
`Received`, receive-time `Verifying`, or `Stored (embedded)`/`Stored (local)`.
Same-attempt blob `received` then `verifying` becomes downloaded/waiting for
acceptance; genuine earlier verification remains `Verifying`. Full bytes alone
do not establish either receipt completion or acceptance.

Other validation-mode callers, including recursive `layout validate`, retain
separate copy/receipt history and later acceptance rows with the same identity
and ordinal; do not assume every caller enables single-row history.
Rows are ordered numerically within kind. A later completed object may wait for
an earlier unfinished one before entering history, without blocking network
work or validation. Oversubscribed working rows rotate; held finished rows fill
spare viewport space. No persistent aggregate header/footer or per-object
summary crowds out working rows. Summary-only preparation/archive/packing work
uses an activity line when object work is not active.

### Colors, monochrome and compact rows

| Bar and trailing status | Color |
| --- | --- |
| Downloading / Downloaded | Bright cyan |
| Copying / Verifying local work / Validating | Bright yellow |
| Completed | Bright green |
| Failed | Bright red |
| Cancelled | Bright yellow |

Only scoped artifact/local **bars and statuses** gain phase colors. Numbers,
byte counts and padding stay neutral. Object keywords/roles/digests retain
their existing kind colors: index magenta, manifest cyan, config yellow,
layer/other blob blue (all bright). Thus manifest cyan can coincide with
download cyan, and config yellow with validation yellow; **read the trailing
word and bar behavior**, not color alone.

Nonempty `NO_COLOR` removes styling, not rows or Unicode support. Captured with
`NO_COLOR=1`, the validation frame is unchanged in visible text:

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■---]      10.7 KiB / 10.7 KiB  Validating
```

Scoped Unicode bars replace empty `□` cells with `-` and omit download
rate/remaining-time suffixes. ASCII encoding or wide-square terminal settings
select `=`/`-` instead:

```text
Index 1             sha256:91fb53497fc7...  [=================---]      10.7 KiB / 10.7 KiB  Validating
```

Standalone blob/manifest and other non-validation-mode commands keep their
existing glyphs, neutral bar/status styling and applicable rates.
Narrow layouts drop digest, padding, bar, totals and long object names in that
order. Below 23 available columns they reserve eight status cells for `Validate`.
Captured at 22 terminal columns (one column reserved against wrapping):

```text
I1  10.7 K~  Validate
I1  10.7 K~  Done
B1  25 B  Copying
```

These are separate compact examples; `~` explicitly marks byte-text elision.
Even narrower output elides further instead of wrapping.

| Choice | Scoped CLI behavior |
| --- | --- |
| Terminal stderr | Automatic progress; stdout remains result output |
| `--no-progress` | Suppresses rows, not validation, diagnostics or telemetry |
| `artifact pull --json` | Suppresses rows; result JSON stays on stdout |
| `--telemetry-format json` | Suppresses rows to avoid mixing structured telemetry and animation |
| Nonterminal stderr | No animation or per-state progress spam |
| Redirect stdout only | Does not suppress terminal stderr progress |
| `layout validate --recursive` | Local progress; **no result `--json` or `--request-report` option** |

Progress needs no telemetry/report flags. Detailed request reports are separately
opt-in with leaf `--request-report` (default off); format, logging and other
telemetry switches do not enable collection, and `-tv 0` overrides the opt-in.
No report collector/spool is acquired by an ordinary invocation.
The library reuses `TelemetryConfig.request_report_collector` /
`request_report_factory` with explicit collection/export policy, not a CLI
Boolean. See [SDK report policy](request-reports.md#collection-and-output-policy)
and [CLI controls](../cli/request-reports.md).

## Cost, troubleshooting and recovery

Validation progress is not a cheap metadata-only inspection:

- Directory snapshots copy reachable content into private temporary storage
  (roughly content size U plus metadata) and hash that copy.
- Archive input can peak at expanded tar T plus copied content U and bounded
  metadata. Decompression reads compressed input; preflight reads archive
  metadata; copying and graph hashing are separate work. The tar spool is removed
  before context entry returns.
- Parallel pull's final graph check reparses/rehashes documents and rechecks every
  edge. Previously accepted private blobs are reopened and checked against retained
  file identity, size and modification/change metadata, not fully rehashed again.
  External layouts still require private snapshot hashing.
- Archive output rereads and rehashes content while packing, with additional
  compressed-output storage; do not add all activities into a fake percentage.
  Progress itself adds no content scans. See
  [storage costs](../../specs/operations/artifacts.md#safe-storage-and-snapshot-consumers).

Digest/size integrity is not signer identity, publisher trust, provenance or a
safe-to-run guarantee. Exclude hostile same-user/privileged access to the private
namespace for its entire lifetime; Linux/macOS native safe operations and
compatible filesystems remain required. Do not weaken checks to make a bar move.

A full read can still fail; this captured fixture has no accepted outcome:

```text
Index 1             sha256:91fb53497fc7...  [■■■■■■■■■■■■■■■■■■■■]      10.7 KiB / 10.7 KiB  Failed
```

Check the separate diagnostic and exit code, not just the bar.

| Symptom | Safe response |
| --- | --- |
| Counter stops changing | It is the last observed completed work, not a heartbeat. It cannot distinguish slow/blocked I/O from deadlock. Check available disk, storage health, permissions and the reported activity; investigate externally without mutating owned staging. |
| Unknown total / zero-byte work | Wait for explicit outcomes; do not invent a denominator or treat zero as skipped checks. |
| Corrupt/missing object or archive | Repair/refetch the authoritative source. Rerun standalone `layout validate --recursive` against that repaired existing source; retry an `artifact pull` with a new absent destination. Validation does not fetch missing layout content or repair corruption. |
| Interrupt | Request ordinary interruption and allow workers/handles to unwind before inspecting retained storage. A blocked read can delay control and cleanup; socket inactivity timeouts are not elapsed-time limits. |
| Retained private path / cleanup error | Inspect the precise reported path and ownership. Never blindly delete `.regshape-*` paths or another process's scratch; automatic takeover/resume is unsupported. |
| Nonzero exit after publication | Complete output may already exist and is retained. Inspect/verify it before retrying; publication is irreversible and not crash-durable `fsync` storage. |

`Cancelled` is attempted only when invoking-thread control returns **outside**
an observer, with an enabled healthy sink and a nonterminal validation scope.
It is not guaranteed after interruption/failure inside an observer, sink failure,
an already terminal scope, a blocked call that has not returned, process kill,
or power loss. Failed/interrupted sinks are never redrawn. Safe cleanup and the
primary exception take precedence over a final frame. A completed object is not
reopened to display a later command failure.

## Validation evidence and limits

The [renderer regressions](../../src/regshape/tests/test_progress_display.py)
exercise exact columns, colors, glyphs, narrow statuses, unknown/empty counts,
failure and suppression. The
[integration tooling](../../src/regshape/tests/test_validation_progress_integration.py)
and [profiling reference](validation-profiling.md) are evidence tools, not
universal speed guarantees.

[#313](https://github.com/toddysm/regshape/issues/313) was completed by explicit
owner acceptance of deviations, not because every original performance/usability
gate passed. The corrected matrix had 2 passed, 5 over-budget and 7 inconclusive
rows; the no-op overhead target of at most 5% was not demonstrated, and the full
prescribed uncoached 120-object color/monochrome exercise was not fully evidenced.
[#330](https://github.com/toddysm/regshape/issues/330) tracks the separate,
non-blocking performance follow-up. These reference examples claim neither
performance certification nor completion of that follow-up.
