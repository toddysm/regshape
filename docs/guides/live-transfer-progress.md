# Monitor live transfer progress

<!-- doc-type: how-to -->

RegShape displays live progress for config/layer downloads, complete-artifact pulls, Open Container Initiative (OCI) manifest
downloads, blob downloads and uploads, layout pushes, and Docker pushes. Progress is automatic
on an interactive standard-error terminal; it does not require telemetry flags.

These instructions describe the development implementation targeted to 0.2,
not a promise that the latest published package includes it. Check that
`regshape manifest get --help` lists `--no-progress` before trying the manifest
examples; blob-only progress support does not establish manifest support.

## Before you start

- Use a registry and repository you are authorized to access. Replace
  `registry.example.com/team/example` below with that destination.
- For private registries, authenticate with
  [`regshape auth login`](../../specs/cli/auth.md). Other commands resolve the
  stored credentials automatically. Registry transfers and existing-layout
  pushes do not require Docker Desktop or a daemon; see
  [Docker-free credentials, Keychain and Podman setup](credential-setup.md).
  Keep an isolated `DOCKER_CONFIG` exported for subsequent commands; an
  auth-command `--docker-config` file flag does not persist that choice.
- Use an empty working directory for the example files.
- Output files can contain sensitive artifact metadata. Standalone manifest/blob
  `--output` can overwrite files, and failed writes are not rolled back.
  Complete `artifact pull` instead requires a new destination; see its
  [distinct storage prerequisites and recovery](artifact-pull.md).
  Config/layer downloads also require a new file and native trusted storage;
  see [component output safety](artifact-components.md#before-you-start-output-and-trust).
- The shell examples use a Bash-compatible shell and `cmp` for local verification.
- Docker access is needed only for `docker push`; a completed local layout is
  needed only for `layout push`.
- The Docker example assumes a local `example:latest` image with a
  `linux/amd64` variant. Substitute an image and platform you actually have.

Uploads change the destination registry and can incur storage/network charges.
Use a test repository when trying the examples.

## Download a manifest or index

This task saves or inspects **one** manifest/index body while showing its
Hypertext Transfer Protocol (HTTP) response consumption. It does not recursively
fetch an index's child manifests, configuration or layer blobs. For the complete
graph, use the [artifact pull workflow](artifact-pull.md), including
[config-inclusive captured progress](artifact-pull.md#progress-captured-screens-not-an-overall-percentage).
No Docker daemon is required for these registry requests.

For just one referenced payload, use the [config/layer workflow](artifact-components.md).
It includes captured manifest/config/layer counters, suppression rules and
the distinction between private verification and public publication.
`manifest get --part config` or `--part layers` extracts descriptors, not payload bytes.

### Save and verify the result

Replace this example reference with an artifact you can access, then save parsed
JavaScript Object Notation (JSON). Run in the empty working directory prepared
above:

```bash
ARTIFACT='registry.example.com/team/example:v1'
regshape manifest get --artifact "$ARTIFACT" --output manifest.json &&
  python -m json.tool manifest.json >/dev/null
```

Exit status zero and a successful JSON check establish that the requested local
output completed and is valid JSON. The JSON check does not verify a registry
digest or the existence of referenced content. Inspect the file to confirm it is
the artifact you intended.

`--artifact` and `-a` are equivalent. Legacy `--image-ref` and `-i` remain accepted,
but their help/documentation marks them **deprecated in 0.2**; there is no runtime
deprecation warning or scheduled removal version.

For a digest target, replace **both** the example repository and example digest
below with your real values. The shown digest belongs to a synthetic validation
fixture, not an artifact hosted at the example registry:

```bash
regshape manifest get \
  --artifact registry.example.com/team/example@sha256:db6e5e286a62e721ac5374dbc3a051a3e5e027dade718d4fb7454c630f09c01b \
  --output pinned-manifest.json
```

Tag and digest inputs use the same progress path. No extra HEAD request is
issued solely to discover a size or digest for the display.

### Raw text, field extraction and automation

To bypass model parsing:

```bash
regshape manifest get -a "$ARTIFACT" --raw --output manifest.raw.txt
```

Raw means **decoded response text**, not byte-exact export. Requests' existing
charset/detection/fallback behavior is retained, and the output helper retains
its newline behavior. Neither the raw file nor normalized JSON is guaranteed to
hash to the registry's reported digest. This feature adds no digest verification.

To save one field, choose a field that exists on the selected object:

```bash
regshape manifest get -a "$ARTIFACT" --part annotations --output annotations.json
```

The choices are `config`, `layers`, `subject` and `annotations`. An index has no
config/layers, and optional fields can be absent; those selections fail with
exit code 2 rather than producing a successful empty result. `--raw` and
`--part` cannot be combined. `--accept` controls content negotiation, not a local
format conversion; see the [command reference](../../specs/cli/manifest.md#manifest-get).

For a pipeline, keep producer failures visible and optionally disable animation:

```bash
set -o pipefail
regshape manifest get -a "$ARTIFACT" --no-progress |
  python -m json.tool > manifest.pretty.json
```

Check the pipeline's exit status before using the output. Redirecting stdout
alone does not disable progress on interactive stderr, and ordinary manifest
JSON is not a structured-telemetry suppression signal. `--no-progress` suppresses
the display, not streaming, errors, warnings or explicitly enabled telemetry.

### Read the manifest row

One logical transfer keeps **one row**. A tag can start without a known digest;
row identity does not depend on a digest header. `Index` reflects a recognized
advertised index/list media type; a missing/unknown type displays as `Manifest`.
The label is not a claim that the body has been validated.

The following are separate wide-terminal snapshots of the **same overwritten
row** for a synthetic 256 KiB index. The illustrated rate assumes 64 KiB consumed
in two seconds. Sizes use binary units, including kibibytes (KiB).

Before the response advertises its kind:

```text
Manifest 1 Preparing 0 B (total unknown)
```

During consumption:

```text
Index 1 Downloading 64.0 KiB/256.0 KiB [###---------] 25% 32.0 KiB/s ~6s remaining
```

After consumption, decoding and response cleanup:

```text
Index 1 Received 256.0 KiB/256.0 KiB
```

While parsing or extracting the requested field:

```text
Index 1 Processing 256.0 KiB/256.0 KiB
```

While emitting the requested output:

```text
Index 1 Writing 256.0 KiB/256.0 KiB
```

Only after required output and in-context diagnostics succeed:

```text
Index 1 Downloaded 256.0 KiB/256.0 KiB
```

These are not five appended progress lines. Small/fast bodies may finish before
you notice intermediate states; there is no artificial delay. Raw mode skips
Processing, but still must finish Writing. A full byte counter or Received
label is not final command success or digest verification.

Before stdout output, the row is temporarily cleared/suspended through stderr.
It is then restored below the result, preserving the same logical identity
rather than a fixed physical line. Progress controls never enter stdout or
saved files. The renderer coordinates this command's writes, not unrelated
processes writing the same terminal.

Without a comparable total, only actual consumed payload bytes and a meaningful
rate are shown:

```text
Manifest 1 Downloading 64.0 KiB (total unknown) 32.0 KiB/s
```

Missing/invalid lengths and compressed or transfer-encoded bodies can make the
total unknown. A genuine known-empty body uses zero; an unknown size is not
replaced with zero. If successful consumption disagrees with a comparable size
hint, one warning is logged and the total becomes unknown before an impossible
percentage is displayed. Framing/read failures remain errors, not partial success.

### Failure, interruption and recovery

For an illustrative 2 KiB manifest without a subject, `--part subject` leaves
stdout empty, replaces the same row with Failed and exits 2:

```text
Manifest 1 Failed 2.0 KiB/2.0 KiB
Error [registry.example.com/team/example:v1]: manifest has no subject field
```

Choose a supported/present field, or omit `--part` to inspect the full result.
Invalid JSON/model data can fail after receipt too; use `--raw` only when you
intend to inspect decoded text without model validation.

Interrupting the synthetic index during receipt produces:

```text
Index 1 Cancelled 64.0 KiB/256.0 KiB

Aborted!
```

Retry explicitly after fixing the cause. The command does not resume a partial
manifest. If failure/interruption occurs while writing, some stdout bytes or
file contents can already exist; they are preserved, not erased or atomically
restored. Do not treat file existence as success. Terminal cleanup is best-effort
when the terminal itself is failing, and must not mask the primary error.
Later independent log-file cleanup or shell errors can still fail the process
after artifact output completed; always check the exit status.

| Symptom | Check and next action |
| --- | --- |
| No animation | Check interactive stderr, `--no-progress`, and `--telemetry-format json`. Use `regshape manifest get --help` to confirm this feature is installed. |
| Only the final row is noticeable | The body may fit in one fast read; this is normal and no delay is added. |
| Total unknown or a length warning | Check encoding/length headers if needed; trust consumed bytes, not a guessed percentage. A warning does not suppress later read/parse errors. |
| HTTP/token endpoint 401 | Reauthenticate with a fresh credential if it expired; also check credentials and repository pull permissions. A 401 alone does not prove expiry. Progress does not refresh tokens. |
| Missing part or parse failure | Inspect normal/raw content as appropriate, select a field the object actually has, and retry. Receipt alone was not success. |
| Output/file error | Check the destination and permissions, preserve or remove only your own partial file, then rerun the download. |
| `(empty)` preview or zero debug body size despite received bytes | Streamed diagnostics did not capture the body; these values are not payload-size measurements. |

For diagnostics without changing the result stream:

```bash
regshape --log-file manifest.log manifest get -a "$ARTIFACT" \
  --output manifest.json --debug-calls --time-methods --time-scenarios --metrics
```

The log receives diagnostics, not progress controls. Streamed request previews
remain absent (`body_preview: null`, `body_size: 0`; text uses `(empty)`).
Request timing ends at headers; operation/scenario timing includes consumption
and, for the scenario, local processing/output. Some request byte metrics are
header-based hints and can be zero when size information is unavailable; the
progress counter measures consumed payload bytes.

The command observes streams even with animation disabled. If optional transport
caching is enabled by a library caller, observed fetches bypass cache reads and
writes instead of reusing an exhausted response; buffered no-observer fetches
retain cache reuse. Retry-discarded streams close before backoff. These safety
rules do not add a new retry policy, progress-only probe, or partial-body resume.
See the [callback contract](../library/transfer-progress.md#manifest-receive-observations)
for response ownership and exception behavior.

## Upload and download a blob

Create a small, reproducible payload and its matching digest:

```bash
printf 'hello\n' > blob.bin
DIGEST=sha256:5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03
```

Upload it with the default streamed monolithic protocol:

```bash
regshape blob upload --repo registry.example.com/team/example \
  --file blob.bin --digest "$DIGEST"
```

The file is streamed through the existing POST-plus-PUT protocol rather than
buffered entirely for progress. To use the registry's chunked protocol:

```bash
regshape blob upload --repo registry.example.com/team/example \
  --file blob.bin --digest "$DIGEST" --chunked --chunk-size 65536
```

#### What the chunked protocol sends and how it recovers

Chunked uploads follow the OCI Distribution v1.1.1 rules:

- Each PATCH carries `Content-Range: <start>-<end>` with inclusive bounds and
  `Content-Type: application/octet-stream`. The initiating POST sends
  `Content-Length: 0` and must answer `202` with a `Location`.
- An `OCI-Chunk-Min-Length` from the registry raises the effective chunk size
  to at least that value. A minimum above 256 MiB fails the upload with
  `Registry minimum chunk length exceeds supported maximum`.
- If the registry delegates the session to another host through an absolute
  `Location`, the PATCH and PUT requests, and any recovery status GET, go to
  that host. See
  [delegated upload hosts](credential-setup.md#delegated-upload-hosts) for
  how credentials are handled there.

When a PATCH is answered with `416` or a `Range` that does not match the bytes
sent, RegShape asks the upload host (normally the registry) for the session's acknowledged offset and
either continues or resends only the unacknowledged bytes. The source is never
seeked or re-read. Up to three recoveries are allowed per upload session by
default; set the budget with `--max-offset-recoveries` (`0`–`100`), or use
`0` to fail on the first mismatch as earlier releases did:

```bash
regshape blob upload --repo registry.example.com/team/example \
  --file blob.bin --digest "$DIGEST" --chunked --max-offset-recoveries 0
```

An exhausted budget fails with the original message plus
` after <n> offset recoveries`, for example
`Offset mismatch during chunked upload after 3 offset recoveries`.

Some registries expect the last chunk on the closing PUT instead of a final
PATCH. Opt in with `--final-chunk-in-put`:

```bash
regshape blob upload --repo registry.example.com/team/example \
  --file blob.bin --digest "$DIGEST" --chunked --final-chunk-in-put
```

The closing PUT then carries the last chunk with `Content-Range` and
`Content-Type: application/octet-stream`, so `--media-type` is not sent on it.
A blob of one chunk or less uploads as a POST plus a single PUT, and an empty
blob still closes with an empty PUT. Both options are usage errors (exit `2`)
without `--chunked`.

Download and verify the same content:

```bash
regshape blob get --repo registry.example.com/team/example \
  --digest "$DIGEST" --output downloaded.bin
cmp blob.bin downloaded.bin
```

Without `--output`, `blob get` still downloads and verifies the content, then
discards it. Use `blob head` when you only need metadata or an existence check.
The tiny example can finish before intermediate frames are visible.

### Read aligned download rows

On wide terminals, `artifact pull` and `blob get` use padded columns separated by two spaces:
object (at least 18 characters), shortened digest (algorithm and 12 hexadecimal
characters plus `...`), a bracketed 20-cell bar, right-aligned received/total
bytes (at least 23 characters), then status. Widths grow together for all live
rows when a larger field arrives, not independently per object. Uploads and
standalone `manifest get` keep the layouts illustrated elsewhere in this guide.

For example, separate snapshots of a blob download include:

```text
Blob 1/1            sha256:aaaaaaaaaaaa...  [■■■■■■■■■■□□□□□□□□□□]      24.0 MiB / 48.0 MiB  Downloading
Blob 1/1            sha256:aaaaaaaaaaaa...  [■■■■■■■■■■■■■■■■■■■■]      48.0 MiB / 48.0 MiB  Verifying
Blob 1/1            sha256:aaaaaaaaaaaa...  [■■■■■■■■■■■■■■■■■■■■]      48.0 MiB / 48.0 MiB  Downloaded
```

Only the object keyword/type, role and digest are colored: bright magenta for indexes,
bright cyan for manifests, bright yellow for configuration blobs and bright blue
for layers/other blobs. Numbers, padding, bars, bytes and statuses remain neutral.
Setting `NO_COLOR` to a non-empty value disables colors, not progress;
an empty value leaves colors enabled.
If stderr's encoding cannot represent `■`/`□`, bars use `=`/`-`.
The same fallback applies when `VTE_CJK_WIDTH=2` advertises double-width
ambiguous characters, or conservatively in Japanese/Chinese/Korean locales.
`VTE_CJK_WIDTH=1` explicitly selects narrow squares when the encoding supports
them. If a custom terminal uses wide squares without a matching locale, set
`VTE_CJK_WIDTH=2`; an output-only stream cannot safely discover that setting.

Unknown totals show a moving indeterminate cell and `received / ?`, never a
percentage or remaining-time estimate. A known empty body retains a zero total;
failed or cancelled empty downloads show an empty bar.
Rates and estimates are optional suffixes. A full bar is **not** verification,
storage or whole-artifact publication success; read the lifecycle status.

Narrow terminals first omit the digest and spare byte padding, shortening retry
and local-storage statuses while keeping shared column widths. At 80 columns,
ordinary byte counts retain the full 20-cell bar and received/total bytes:

```text
Blob 1/3            [■■■■■■■■■■□□□□□□□□□□]  24.0 MiB / 48.0 MiB  Downloading
```

Smaller terminals omit the bar, then totals and long object labels.
Very narrow rows use `IN`/`MN`/`BN` (kind plus ordinal, such as `I1`,
`M1`, `B10`) and shortened statuses; an elided byte field
ends in `~`. Progress reserves the final terminal column to avoid wrapping.
Resizing clears the previous live block without erasing earlier diagnostics.

For `artifact pull` with local validation, selected rows appear in numeric order
within each object kind. Each object uses the **same row** through
`Downloading` -> `Downloaded` -> `Validating` -> `Completed`. The library validates
each ready stored object while other downloads continue. A small Blob 55 can
already be `Completed` while a large Blob 54 is still `Downloading`.
Blob 55 then waits for Blob 54 before entering terminal history, when viewport
space permits showing that held completion.

Only final rows scroll, once, in numeric order. After Blob 54 completes, rows 54
and 55 can enter history together; neither gets a separate validation listing.
A slow earlier object delays scrolling, not the remaining downloads/validations.
Four downloading rows can reflect four concurrent downloads, not four permanent
display slots. A short viewport prioritizes working rows and rotates them when
they do not all fit; held finished rows fill spare space.
Fast intermediate states need not remain on screen artificially.
An object's `Completed` is not whole-command success: final graph/storage checks,
packing, publication and cleanup must still succeed.
There is no aggregate header/footer during
per-object work and no summary repeated after each validated object.
Summary-only preparation/packing retains a changing activity line.
This mode uses `-` empty cells, omits rate/estimate suffixes and colors bars/statuses
by phase; `blob get` retains the neutral bars/statuses illustrated above.
Only scoped bars/statuses change color: bright cyan for receipt, yellow for
local work, green for acceptance, red for failure. Byte counts, numbers and
padding remain neutral; object/digest kind colors stay unchanged. Manifest cyan
can coincide with receipt cyan and config yellow with validation yellow.
Always read the status; color alone is not the state.

The [captured validation frames](../library/validation-progress.md#terminal-rows-and-controls)
show the exact aligned row in progress, completed, failed and monochrome,
including `Validate`/`Done`/`Copying` on very narrow terminals.
`NO_COLOR=1` preserves all words and bar geometry. Recursive `layout validate`
also renders standalone copying/acceptance but can keep separate copy history;
it has no result `--json` flag.
The [callback reference](../library/validation-progress.md) covers the underlying
library facts, pass counters and completion boundaries.

## Read a progress row

Each active blob has **one live row**, not a line for every byte update. Byte updates,
retry, verification, commit, success, failure, and cancellation replace that row.
For artifact pulls with local validation, receipt and acceptance update that
same live row; only its final outcome enters history.
Shorter states erase old suffixes. Optional fields are removed on narrow
terminals so the active row fits.

The following are separate wide-terminal snapshots of **the same row** for a
larger upload. Sizes use binary units: kibibytes (KiB), mebibytes (MiB), and
gibibytes (GiB).

During transfer:

```text
Blob 1/1 sha256:ab12... Uploading 40.0 MiB/100.0 MiB [####--------] 40% 8.0 MiB/s ~8s remaining
```

After all payload bytes, but before final verification succeeds:

```text
Blob 1/1 sha256:ab12... Verifying 100.0 MiB/100.0 MiB
```

Only after the completing request and digest checks succeed:

```text
Blob 1/1 sha256:ab12... Uploaded 100.0 MiB/100.0 MiB
```

These snapshots are not printed as three successive progress lines. Only the
last state remains when the command advances to another blob. Separate error
and telemetry messages are diagnostics, not additional progress rows.

The renderer also accepts interleaved objects: an object's number remains stable
while other objects advance or finish first. Completed rows are retained above
the remaining live block; retries reset only the affected object's byte count
and rate. On short terminals, excess active rows wait offscreen rather than
scrolling the live block out of reach. The library aggregates range progress
into its parent blob before delivery to the renderer; workers never write to
the terminal. See [download controls](../library/downloads.md) for scheduling
and range policies, or [tuning and SDK examples](parallel-downloads.md) for
per-invocation caps, scratch costs and retry/rollback choices. The functional
interleaving from [#145](https://github.com/toddysm/regshape/issues/145) is distinct
from the [#141](https://github.com/toddysm/regshape/issues/141) visual formatting
above; neither adds fields or controls to stdout/JSON.

Changed-ETag fallback observations are collected without interrupting an active
download. Once the operation has closed progress and cleanup, its successful
result is written/flushed before one fixed warning on stderr. Artifact pulls
coalesce unique affected blob counts. Warnings remain visible with
`--no-progress`, artifact `--json`, `NO_COLOR` and redirected stderr; failures say
that fallback was attempted, not that recovery succeeded. A failed output sink
is not reused to deliver a warning.
No verbose/telemetry flag is required. ETag rotation alone is not corruption;
only a clean full fallback matching the original digest/size succeeds. The
same row advances attempt and resets accepted bytes after old workers drain;
cumulative received-byte statistics can grow. See
[exact warning wording](parallel-downloads.md#an-etag-changed-check-the-final-outcome).

### What the numbers mean

| Transfer | Counted bytes |
| --- | --- |
| Blob download | Unique accepted payload bytes for the current attempt, including verification-only downloads; retries/duplicate ranges are not added again |
| Monolithic upload | Bytes consumed by the HTTP client from the source; not proof of registry acceptance |
| Chunked upload | Bytes the registry acknowledged; buffered request retries and offset-recovery resends count once. With `--final-chunk-in-put`, the last chunk counts after the closing PUT's `201` |
| Already present | Zero transferred bytes; a unique skipped blob |

Hypertext Transfer Protocol (HTTP) upload completion requires a final PUT with
`201 Created` and the applicable digest checks. A full byte counter alone is
not success. For blob downloads, `Downloaded` follows digest verification.
Manifest `Downloaded` has the different receipt/output semantics described above.

Rate and remaining-time values are estimates for the current logical attempt,
not measurements of physical network traffic. Routine redraws are limited to
ten per second; lifecycle transitions are not throttled away.

### Unknown and empty sizes

When no trustworthy total exists, RegShape shows consumed bytes and a rate
when meaningful, without inventing a percentage or remaining time:

```text
Blob 1/1 sha256:ab12... Uploading 12.0 MiB (total unknown) 6.0 MiB/s
```

Use `--chunked` for pipe-backed or virtual files. Their metadata can report zero
or an allocation size rather than a payload length. The library checks
regular-file size hints at their boundaries and otherwise uses an unknown
total. Genuinely empty regular files retain a known zero total.

Downloads use `Content-Length` only when it unambiguously describes the
consumed payload. Content/transfer encoding can make the total unknown.
Download JSON retains its existing metadata contract; do not substitute header
metadata for progress when it is incomplete. Upload JSON `size` reports the
logical payload bytes actually sent, not a later file stat or retry traffic.
Upload/mount `location` honors the final registry Location header, falling back
to the canonical blob path only when absent/empty. The existing JSON keys remain
unchanged; see the [SDK result APIs](../library/transfer-progress.md#upload-and-mount-results).

### Retries

A replayable monolithic upload rewinds its source, resets the logical count
and rate, and increments the attempt on the same row:

```text
Blob 1/1 sha256:ab12... Retrying attempt 2 0 B/100.0 MiB
```

Buffered chunk retries and chunked offset recoveries do not double-count
accepted bytes and need not produce a separate retry label. Progress does not enable a new retry policy, resume a
failed upload, or repair authentication or transport errors.
Pooled **downloads** separately default to three per-request retries, including
429, and expose `--download-retries N` (zero disables). They can retry full streams
only before hash/file commitment, or an uncommitted private range within policy.
`--sequential` keeps pooled retry behavior; only `--legacy-transport` rolls back
transport. See [throttling recovery](parallel-downloads.md#recover-from-429-without-disabling-verification).

### Failure and cancellation

A transfer error replaces the row with failure; the following diagnostic is
separate. The reference and reason depend on the command and error:

```text
Blob 1/1 sha256:ab12... Failed 40.0 MiB/100.0 MiB
Error [blob.bin]: transfer interrupted
```

An interactive interruption replaces it with cancellation:

```text
Blob 1/1 sha256:ab12... Cancelled 40.0 MiB/100.0 MiB
Aborted!
```

Check the command's exit status. Transfer/preparation/manifest failures prevent
normal success output; a later output or telemetry error can still fail a
command after result data was printed. Progress cleanup is best-effort if
terminal output itself is failing;
it must not replace the original transfer exception. A failed operation does
not undo data already accepted by the registry.
Download cancellation stops scheduling and wakes retry backoff but waits for
active workers before safe cleanup. Finite Requests timeouts limit socket
inactivity, not an entire read: a trickling peer can delay joining indefinitely.
Standalone blob partial-file/overwrite rules and complete-artifact publication
remain distinct; see [output and cancellation](parallel-downloads.md#output-cancellation-and-troubleshooting).

## Push a layout or Docker image

For a completed [local OCI layout](create-oci-layout.md):

```bash
regshape layout push --path ./my-image --dest registry.example.com/team/example:v1
```

For a local Docker image:

```bash
regshape docker push --image example:latest \
  --dest registry.example.com/team/example:v1 --platform linux/amd64
```

Docker export/conversion and layout preparation have an indeterminate
preparation row. Docker's advertised image size is not used as a fabricated
transfer total. The current Docker multi-manifest tag restriction is unchanged;
select a platform for those exports.

An example final screen for two unique blobs:

```text
Preparing Docker image ... done
Blob 1 [1 done/0 skipped] sha256:ab12... Uploaded 100.0 MiB/100.0 MiB
Blob 2 [1 done/1 skipped] sha256:cd34... Already present; skipped
```

`done` counts unique successfully uploaded blobs, and `skipped` counts unique
already-present blobs. Repeated shared layer/config references add neither
rows nor transferred bytes and do not downgrade `Uploaded` to `Skipped`.
There is no invented whole-image byte percentage.

Existing result schemas and summary counters remain compatible. In particular,
legacy skipped counts can include repeated manifest references; live counters
are unique. An uploaded blob is not proof that its manifest push succeeded:
a later manifest failure prevents overall push success.

## Control output and combine telemetry

`blob get`, `blob upload`, `manifest get`, `layout push`, `docker push`,
`artifact pull`, `config get`, `layer get` and recursive `layout validate` all
accept `--no-progress`. It disables the display, not streamed
consumption, applicable validation/protocol checks, or telemetry:

```bash
regshape blob upload --repo registry.example.com/team/example \
  --file blob.bin --digest "$DIGEST" --no-progress
```

| Output choice | Progress behavior |
| --- | --- |
| Interactive stderr | Automatic animation, unless explicitly disabled |
| Redirected/noninteractive stderr | No animation or per-state progress spam |
| `layout push --json` / `docker push --json` | No animated progress; existing JSON remains on stdout |
| `artifact pull --json` | No animated progress; complete-artifact result JSON remains on stdout |
| `layout validate --recursive` | Local progress on terminal stderr; no result `--json` option |
| `blob get` / `blob upload` | Results always use stdout JSON; interactive stderr can still show progress |
| `manifest get` | JSON/raw/part results remain on stdout or in `--output`; ordinary JSON does not suppress progress |
| `--telemetry-format json` on supported commands | No animation mixed into structured telemetry |
| Root `--log-file` with telemetry-enabled commands | Logs receive telemetry, not progress rows or terminal controls |

Redirecting stdout alone does not disable blob or manifest stderr progress.
For example:

```bash
regshape layout push --path ./my-image \
  --dest registry.example.com/team/example:v1 --json > result.json
```

Text telemetry clears/redraws the active row rather than duplicating it:

```bash
regshape --log-file transfer.log blob upload \
  --repo registry.example.com/team/example --file blob.bin --digest "$DIGEST" \
  --time-scenarios --metrics
```

Progress works without those flags. This feature does **not** make telemetry
complete for every push/pull:

- Docker push does not gain the common telemetry switches or whole-command
  timing. Its library operations can use an already-active telemetry context.
- Token exchanges and failures before a response still have instrumentation gaps.
- Some metrics rely on length headers, and request timing does not cover all
  subsequent streamed-body consumption.
- Nested scenario metric resets remain separate work.

Detailed request reports are separately opt-in via leaf `--request-report`
(off by default); logging, format and other telemetry flags do not enable
collection, and `-tv 0` overrides the opt-in. Omitting reports does not disable
progress, results, metrics, warnings or errors. See
[request-report controls](../cli/request-reports.md).

Progress observations deliberately contain no credentials, URLs, headers,
payload content, or raw exception messages. Telemetry has its own existing
output/redaction behavior.

### When local validation appears stuck

The displayed counter is the last observed completed work, not a timed
heartbeat. It cannot tell a blocked read from deadlock. Check free disk, storage
health and the current copy/hash/archive activity before interrupting. Allow
workers and safe cleanup to finish before inspecting retained paths. Retry an
`artifact pull` with a new absent destination; rerun standalone
`layout validate --recursive` against the repaired existing source.
A `Cancelled` frame requires control returning
outside an observer and a healthy enabled sink in a nonterminal scope; blocked
calls, observer/sink interruption, kill or power loss cannot guarantee it.
See [snapshot costs, corruption recovery and publication limits](../library/validation-progress.md#cost-troubleshooting-and-recovery).

## Cleanup and next steps

Remove only the example files you created when they are no longer needed.
A registry upload is not automatically deleted, rolled back, or resumed.
For blob downloads, digest mismatch removes invalid output; other failures can
leave a partial file. Manifest output has no new digest check or automatic
rollback; keep only results from a successful invocation. Remove only the
manifest/example files you created when they are no longer needed.

Automated coverage uses deterministic mocked network and Docker boundaries.
It does not establish compatibility with every live registry or daemon.

- [Library transfer observers](../library/transfer-progress.md)
- [Manifest command reference](../../specs/cli/manifest.md#manifest-get)
- [Artifact options and legacy-flag migration](artifact-options.md)
- [Blob command reference](../../specs/cli/blob.md)
- [Layout push reference](../../specs/cli/layout-push.md)
- [Docker integration guide](docker-desktop-integration.md)
