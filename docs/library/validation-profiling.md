# Validation profiling baseline

<!-- doc-type: reference -->

Work item [#307](https://github.com/toddysm/regshape/issues/307) establishes the
bounded baseline for the [approved validation-progress design](../../specs/validation-progress.md).
That historical baseline does not certify callback overhead. Work item
[#313](https://github.com/toddysm/regshape/issues/313) extends the same driver
with current-head paired timing and separate observed/rendered measurements.
The [driver](../../src/regshape/tests/benchmark_validation_progress.py) exercises
production library paths without modifying their integrity or publication rules.
No existing benchmark inputs, fixtures, thresholds or resource approvals change.

## Reproduce the bounded run

From a checkout with the existing development dependencies:

```sh
PYTHONPATH=src python -m regshape.tests.benchmark_validation_progress \
  --samples 3 --output /tmp/validation-baseline.json
python -m pytest -q src/regshape/tests/test_artifact_download.py -k validation_profiling
```

The output must not already exist. Native Linux/macOS storage is required;
Windows is rejected before fixture creation. Each sample runs in a fresh child
process with a 120-second parent timeout. A parent-owned temporary root,
passed through `TMPDIR`, contains all worker
fixtures, snapshots and spools. The parent reaps a failed/timed-out worker
before removing that root; termination/interrupt unwinding also retains this
ownership boundary. Network requests use an ephemeral
loopback registry serving only synthetic bytes, with anonymous credentials
injected instead of consulting the host credential store. Every Requests
session created inside the fixture, including pooled workers, has `trust_env`
disabled: host proxies and `.netrc` authentication are not consulted. Tests
install hostile proxy settings and reject attempted proxy/netrc lookup in
both transport modes. No live registry,
original Python image, ranged downloads or retries are measured.

There are two fixed fixtures, not configurable arbitrary inputs:

| Shape | Payload bytes | Purpose |
| --- | ---: | --- |
| `chunk-boundary` | 65,537 | Cross the existing 64 kibibyte storage chunk boundary. |
| `shared` | 1,048,593 | Exercise a larger bounded stream without a large/live artifact. |

Both have five unique objects, seven descriptor occurrences and two reused
references: a root index references the same manifest twice; the manifest has
an inline two-byte config, an empty layer and one payload layer referenced
twice. The payload comes from a fixed pseudorandom seed; raw documents,
wrapper metadata and timestamp-zero gzip/tar files are deterministic.
Fixture setup is outside the measured operation. Each sample creates at most
about 1.01 mebibytes of unique content, plus bounded wrappers, copies, tar spool
and compressed output; only one sample process runs at a time.
The default is three samples for each of the twelve shape/path combinations
(36 raw samples), with a hard maximum of seven samples per combination.
Larger shapes, live traffic or expanded resource scope require separate approval.

Fixtures are freshly written, so these are **warm operating-system cache**
measurements, not cold-disk results. No cache eviction is attempted. The report
records filesystem type, operating system, architecture, Python version, timer
resolution, exact candidate commit, tracked dirty state and source fingerprints.
Only relative source names and hashes are retained, not source contents,
credentials, mount paths or registry URLs.

## What is actually measured

`observed` counters wrap successful production binary-stream calls:

- `content_*_bytes`: digest-named stored-object file reads/writes.
- `receive_write_bytes` and `network_receive_bytes`: actual exclusive receiver
  sink bytes and urllib3 raw entity-reader bytes, not inferred object sizes or
  bytes merely sent by the server.
- `metadata_*_bytes`, `compressed_*_bytes`, `spool_*_bytes`: wrapper/temporary
  metadata, gzip and expanded tar traffic, kept separate from object content.
- `hash_bytes`: bytes passed to `hashlib.new`/`update`, including embedded-data
  checks; gzip cyclic redundancy checks are not cryptographic object hashing.
- `seek_forward_bytes`/`seek_backward_bytes`: cursor movement, **never reads**.
- Per-phase read/write/hash/network read durations in nanoseconds.
- Object/reference/reuse counts returned by actual graph traversals.
- Existing internal progress dispatch attempts, separately from external
  callbacks and terminal frames.

These are **observed stream bytes**, not source-derived estimates, operating
system syscall counts or physical device traffic. Buffered I/O, cache hits,
filesystem metadata, compression implementation reads and device amplification
prevent equating them with disk reads/writes.

`kernel_storage_io_bytes` separately measures the kernel-accounted process I/O
delta around the operation: macOS `proc_pid_rusage` with the stable
`RUSAGE_INFO_V2` disk I/O fields, or Linux `/proc/self/io`
`read_bytes`/`write_bytes`. These are actual kernel counters, not inferred from
stream lengths. Cache hits can yield zero reads despite nonzero content reads;
delayed writeback and dirty-page accounting affect writes. They include the
whole process (including the local server), not per-phase/per-object attribution
or hardware-bus traffic. Counter acquisition failures abort the sample rather
than fabricate zero. Setup is outside the measurement boundary, but delayed
writeback from setup may still be charged during the operation.

Each timing span contains labeled monotonic start/end, wall duration and
process CPU duration. Counters belong to the innermost active phase; timings
are inclusive. Graph spans can contain acquisition or snapshot-copy spans;
worker-thread acquisition counters belong to `acquisition`, while the enclosing
`blob-acquisition` span includes scheduling/waiting. **Do not sum nested wall
spans or process-wide CPU spans**. Process CPU also includes the local server.
The traced Python peak covers the operation and probes; fresh-process resident
memory high-water includes imports and fixture setup. Both include profiling
overhead and are not uninstrumented performance claims.

## Source-pass expectations versus observations

Let U be unique stored object bytes, D unique document bytes, E the two inline
config bytes, W wrapper/marker bytes, C compressed input and T expanded tar.
The following expectations are source-derived for these exact fixtures, not
generic promises for every artifact. Raw counters remain authoritative.

| Path | Expected content/transport work | Important distinction |
| --- | --- | --- |
| Parallel pull | Receive/write/hash U-E over loopback. Discovery reads D+E and hashes D+2E. Incremental stored-blob acceptance reads/hashes U-D-E. Final graph reads D and hashes D+E. | Accepted private blobs undergo identity/mutation checks without another payload read. Inline verification adds hash input without a content read. The initial root parsing read is separately counted as temporary metadata. |
| Legacy sequential pull | Receive/write/hash U-E. Interleaved graph reads U and hashes U+E. | No extra final U-byte verification pass is added. |
| Directory publication | Wrapper/marker writes and native no-replace installation, no content read/hash. | Receives an already prepared store; this is publication, not graph verification. |
| Archive packing | Read/hash U while streaming the checked archive and publish compressed output. | Uses a verified snapshot prepared outside the measured packing span; gzip CRC is separate from object hashes. |
| Directory snapshot | Copy U source bytes into private content, then read U and hash U+E. | Copying and verification are different phases; reused references do not recopy content. |
| Archive snapshot | Read C, write T to a spool; preflight reads T-(U+W) and skips U+W by seeks; copy U+W bodies; read U and hash U+E. | Tar headers/padding/end markers are reads, skipped member bodies are not. Exact closure and source identity checks remain enabled. |

The driver records the source byte/object counts separately in
`source_expectations`. The focused ordinary tests independently compare
the above content, transport, hash and tar seek/read expectations for **both**
fixtures across all six paths. They also verify deterministic fixture bytes,
probe restoration on a storage failure, and cleanup. The existing normal,
legacy-transport and minimum-Click continuous integration selectors already
include this test file; the benchmark itself is not added as an automatic
large performance job.

## Callback comparison protocol (W7 gate, not a W1 result)

In the retained W1 baseline, validation callbacks were not implemented. Their count is
`null` with an explicit `not-implemented` status, not a fabricated measured
zero. No external receipt callback or renderer is installed; those counts
are zero. Existing internal progress-dispatch attempts are still counted.
Do not compare receipt callbacks as a proxy for validation callbacks.

Once instrumentation exists, preserve these byte-identical fixtures and all
six paths, or obtain approval for a different bounded fixture set:

1. Use the same candidate, filesystem, warm/cache conditions and setup boundary
   for both observer modes. Record timer resolution and raw distributions.
2. Collect **at least seven paired** no-callback/no-op samples per agreed
   fixture/path. Alternate pair order: none/no-op, no-op/none, and repeat,
   retaining pair identity, order and the actual commands.
3. Calculate
   `100 * (median(no_op_seconds) / median(no_callback_seconds) - 1)`.
   The fixed gate is **at most 5% median validation wall-time overhead**.
   The timings used for this gate must not include W1 tracing/monkeypatch
   overhead; run pass/I/O correctness probes separately from timing.
4. Require **zero progress-only content reads/scans**, with no content-sized
   observation buffering. Compare actual content counters and graph passes,
   not only equal final results. Preserve every integrity check.
5. Measure rendered callbacks/frames separately. There is no rendered 5%
   guarantee. Do not mix renderer time into the no-op ratio.
6. If durations are too short/noisy, increase bounded repetitions within
   approved resources or report **inconclusive**. Exceeded or inconclusive
   overhead blocks W7/close-out until corrected or explicitly amended by the
   owner. Do not relax the threshold or select only fast fixtures.

The historical report's `future_callback_protocol` records this contract as unmeasured.
W1 does not claim Linux certification from a local macOS run, validation
callback performance, operator acceptance or overall feature completion.

## Current-head integration and paired measurements (W7)

Run the integration cases and the seven-pair protocol separately:

```sh
python -m pytest -q src/regshape/tests/test_validation_progress_integration.py
python -m regshape.tests.benchmark_validation_progress \
  --paired --samples 7 --repetitions 5 --output /tmp/validation-paired.json
```

The original six paths and byte-identical fixtures remain, with pooled serial
pull added alongside parallel and legacy pulls. For each shape/path, seven
fresh-process pairs alternate disabled/no-op order. Each worker performs five
bounded operations by default (one through twenty may be selected), averaging
their operation wall times into **one** paired sample. Protocol order metadata
uses the actual observer labels `none,no-op` and `no-op,none`; each timing group
stores the integer count in `repetitions` and the full raw list in
`repetition_samples`. Setup, filesystem
identification, source preparation, probe installation and final fixture
removal are outside each timed interval. Operation-owned cleanup remains inside
the operation, as does observer teardown (including the final display draw).
Wall/process CPU times exclude stream monkeypatches and Python
allocation tracing; the no-op callback does not count or retain events.
These are whole-path timings, not isolated hash-loop costs or cold-cache results.
The host may be shared; no exclusive CPU or storage reservation is claimed.

The exact median-ratio gate remains **at most 5%**. To avoid accepting noisy
small-fixture results, the driver also resamples the seven complete pairs
2,000 times using a fixed seed and retains a 95% bootstrap interval. A point
estimate above budget is `over-budget`; a within-budget estimate whose upper
bound exceeds 5% is `inconclusive`. Only an upper bound within budget passes.
Floating-point boundary comparisons allow only 1e-12 percentage points of
representational tolerance, not an expanded budget. Every pair and repetition
is retained; no fast-sample selection or silent retry is used.

Three additional fresh-process resource samples per observer mode measure
disabled, no-op and rendered callbacks separately, including actual callback
and frame counts, stream/hash/graph work, traced Python peaks, resident
high-water, kernel I/O, wall and process CPU distributions. These resource
timings **include** probes and are not the no-op acceptance numerator or
denominator. Observer finalization completes before wall/CPU/heap and kernel I/O
readings, so final-frame counts and resource costs cover the same lifetime.
Rendering uses the production display at 120 columns/eight rows
with a counting terminal that retains no transcript/event history. A frame
is a draw that actually writes output, not a coalesced draw attempt.
Rendered receipt callbacks are included for pull paths only. No rendered
5% guarantee is asserted.

The separate 12 MiB streaming regression retains its 3 MiB traced-heap limit.
Tracing covers observer construction, the operation, teardown and final draw
before the peak is read, so rendered shutdown cannot escape that limit.

Observed byte/read/write/seek/graph counts must match across all three modes;
a mismatch reports `extra-work`. Validation callback counts need not match:
the production 100 ms coalescer can emit different counts as rendering and
scheduling change, but each applicable observer must receive callbacks.
Isolated directory publication has no
validation callback API, so its applicability flag is false and observed
callback counts are zero, not missing instrumentation. It is still measured
and gated; callbacks are not invented at that boundary.
Normal baseline runs now report measured disabled counts of zero, while
uninstrumented timing samples use `null`/`not-counted-timing` rather than
inventing callback counts.

The report is exclusively created and retained even when a gate is not met;
the driver exits 1 for any over-budget, inconclusive, extra-work or
`source-changed` result.
Operation/setup failures propagate explicitly. Existing 120-second worker
timeouts and parent-owned cleanup still apply. The report binds the exact
candidate and driver/library/renderer source hashes **before** workers run,
plus platform, filesystem, timer, raw samples and cache conditions. Git
discovery is anchored to the driver checkout, so invocation from another
directory is supported. Both paired and baseline reports retain the ending
identity as `final_candidate` and compare it with the starting identity via
`source_consistent`. A mismatch invalidates all paired gates as `source-changed`
and exits 1 without discarding the report; a baseline mismatch also exits 1.
These snapshots detect endpoint changes, not edits reverted between snapshots;
keep the measured checkout unchanged throughout the run.

Integration tests compare actual observer-mode I/O on all seven paths and both
fixtures. A real paused hash additionally checks an unchanged five-row terminal,
119 waiting receipts, partial bytes, absent output and no scope success;
resumption and operation-side cancellation are checked in color and monochrome.
This frozen-read test is **not** the uncoached owner exercise: all three owner
answers, a deliberately long runnable hash, revision and capture remain
required in both modes. Missing owner participation stays pending. Local macOS
evidence does not certify Linux/Windows or replace required hosted checks.

## Retained macOS baseline

The [raw 36-sample evidence](validation-profiling-macos.json) was collected on
2026-12-09 (UTC) from clean candidate
`97dc021aa4730f5a74fb1303de654dc31ddf6902`. Its driver and implementation source
fingerprints bind the measured code independently of later evidence/document
commits. Environment: macOS/Darwin 27.2.0, arm64, APFS, Python 3.15.2,
Requests 2.34.2 and urllib3 2.8.0. This local interpreter differs from the
hosted Python 3.10-3.12 matrix; neither run substitutes for the other.

Each cell below is the median **instrumented whole-path wall time** of three
samples, in milliseconds. These are descriptive baselines, not performance
acceptance thresholds, phase-cost rankings, or callback comparisons.
Preparation is excluded from isolated publication/packing but included in
snapshot paths, so the columns/paths must not be treated as equivalent work.

| Path | `chunk-boundary` | `shared` |
| --- | ---: | ---: |
| Parallel pull | 59.680 | 88.373 |
| Legacy sequential pull | 76.052 | 72.198 |
| Directory publication | 4.155 | 4.430 |
| Archive packing | 5.492 | 27.533 |
| Directory snapshot | 40.197 | 50.293 |
| Archive snapshot | 47.721 | 58.232 |

Unique content is 67,056 / 1,050,116 bytes respectively; documents are
1,517 / 1,521 bytes, and inline config is two bytes in each fixture.
All samples preserve the expected stream/hash/seek passes, and all owned
fixtures, private snapshots, spools and server threads pass cleanup checks.
Maximum process resident high-water across the 36 samples is 52,445,184 bytes;
this includes imports/setup and is not an operation-only memory delta.
The raw per-phase spans, read/write/hash durations and Python traced peaks
remain available without discarding slower samples.
Kernel-accounted reads range from zero to 8,192 bytes in the warm-cache samples,
despite much larger stream reads. Kernel-accounted writes range from 12,288 bytes for
isolated directory publication to 2,138,112 bytes for the larger archive
snapshot. These cache/filesystem effects are why stream and kernel counters
are recorded separately; zero kernel reads is not zero validation work.
