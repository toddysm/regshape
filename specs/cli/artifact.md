# CLI: `artifact`

<!-- doc-type: reference -->

<a id="cli-artifact-pull"></a>

The command-line interface (CLI) inspects artifact metadata and downloads a
complete Open Container Initiative (OCI) graph. This reference describes
unreleased 0.2 development builds; do not assume published 0.1.1 contains these
commands. For the procedure, storage prerequisites, captured progress, and
recovery, use the [complete-artifact guide](../../docs/guides/artifact-pull.md).

**Native publication supports Linux/macOS on compatible filesystems only.
Windows is unsupported and fails closed.** Private storage requires the
[caller trust boundary](../../docs/guides/artifact-pull.md#before-you-start-supported-storage-and-trust);
it is not a sandbox against hostile same-user or root processes.

## `artifact inspect`

```bash
regshape artifact inspect -a registry.example/team/app:stable --json
regshape artifact inspect -a registry.example/team/app:stable \
  --filter 'config.os == "linux"' --metadata configs
```

This metadata-only command accepts preferred `--artifact`/`-a`, not legacy
`--image-ref`/`-i`. Registry must be embedded. Without a tag or digest, it uses
`latest` and prints a warning on stderr. It downloads no layer payloads.

| Option | Default / contract |
|---|---|
| `--artifact`, `-a` | Required registry-qualified artifact source |
| `--filter` | Repeatable AND on one occurrence; none enumerates supported leaves |
| `--metadata` | Inferred; cumulative `descriptors`, `manifests`, `configs` ceiling |
| `--max-manifest-bytes` | `16777216` per structural/leaf document |
| `--max-config-bytes` | `16777216` per needed config |
| `--max-total-bytes` | `67108864` distinct metadata bytes, not pull's 1 TiB |
| `--max-objects`, `--max-depth` | `100000`, `64` |
| `--json` | Array of unique full leaf digest references |
| `--no-progress` | Suppress interactive metadata receipt rows |
| `--help` | Show installed command help and exit |

All numeric limits require positive integers.

Shared telemetry and opt-in request-report controls remain available. Config
conditions under an insufficient explicit ceiling fail before effects. The
[source/annotation/condition reference](../../docs/library/artifact-inspection.md)
covers location, array, null/missing and exact 64-condition/65,536-byte semantics.

Complete no-match exits 0 with `No matching artifacts found.` or `[]`. Incomplete
required metadata exits 1 with no success list. Invalid input exits 2 with safe
one-based filter-option/UTF-8 offsets. Nonfatal unsupported-entry diagnostics go
to stderr without contaminating successful stdout. No config, key or literal is
printed merely to diagnose a condition. Generic output exposes matching leaves
only, not a resolved source root; use
[`manifest platforms`](manifest.md#manifest-platforms) or the SDK for root pinning.

## Diagnostic options

Both `artifact inspect` and `artifact pull` accept:

| Option | Description |
|---|---|
| `--unsafe-urls` | Disable all URL redaction in diagnostic output, including logs. **Can print live credentials and signed access tokens.** |
| `--telemetry-verbosity`, `-tv` | Set verbosity: `0` off, `1` normal, `2` verbose. |
| `--telemetry-format` | Select `text` or `json` telemetry output. |
| `--metrics` | Display aggregate performance metrics. |
| `--debug-calls` | Print request/response headers for each HTTP call. |
| `--time-scenarios` | Print execution time for multi-step workflows. |
| `--time-methods` | Print execution time for individual method calls. |

Both commands also accept `--request-report`, which separately opts into detailed
request collection/output on stderr (off by default). Format/log settings do not
enable it, and verbosity zero overrides it.
See [report controls and migration](../../docs/cli/request-reports.md).

## Usage and options

```text
regshape artifact pull --artifact REGISTRY/REPOSITORY:TAG --output NEW_PATH [OPTIONS]
regshape artifact pull --artifact REGISTRY/REPOSITORY@DIGEST --output NEW_PATH [OPTIONS]
```

Capitalized values are placeholders. Both simple manifests and indexes are
accepted. All platforms, nested indexes, configs, layers, and explicit subjects
are required by default; explicit selectors narrow one verified image closure.
No reverse referrers discovery, direct descriptor-URL fetching,
payload extraction, or resume is performed.

| Option | Default / required | Contract |
| --- | --- | --- |
| `--artifact`, `-a` | Required | Registry/repository with tag or digest; an omitted tag and digest uses `latest` and warns on stderr |
| `--image-ref`, `-i` | Legacy alias | Deprecated in 0.2 help/docs; retained without a runtime warning |
| `--output`, `-o` | Required | New directory/file under an existing safe parent; never overwrites |
| `--format` | `oci` | `oci` directory or `oci-tar-gzip`; suffix does not select format |
| `--max-manifest-bytes` | `16777216` | Per manifest/index, including generated wrapper |
| `--max-objects` | `100000` | Distinct content addresses |
| `--max-depth` | `64` | Root depth zero |
| `--max-total-bytes` | `1099511627776` | Unique content bytes, excluding generated metadata |
| `--platform` | None | One `OS/ARCH[/VARIANT]`; no host inference or aliases |
| `--os-version` | None | Exact case-sensitive version; requires platform |
| `--filter` | None | Repeatable per-occurrence AND conditions |
| `--metadata` | Inferred | Cumulative descriptors/manifests/configs filter ceiling |
| `--max-config-bytes` | `16777216` | Selected config metadata cap; ignored for unfiltered pull |
| `--max-metadata-bytes` | `67108864`, narrowed by whole pull when omitted | Selected examined metadata, separate from whole-pull content |
| `--max-archive-bytes` | `2199023255552` | Expanded tar bytes |
| `--max-archive-input-bytes` | `2199023255552` | Compressed gzip bytes |
| `--json` | Off | One completed result on stdout; no animated progress |
| `--no-progress` | Off | Suppress object and local-phase rows, not transfers/validation |
| `--concurrency` | `4` | Global pooled object/range request ceiling, 1–32 |
| `--ranges-per-blob` | `1` | Concurrent ranges per blob, 1–32 and no greater than concurrency; 1 uses full GET |
| `--range-size` | `8388608` | Bytes per range spool, 65536–67108864 |
| `--sequential` | Off | Use one pooled request at a time; conflicts with explicitly supplied concurrency/range ceilings |
| `--legacy-transport` | Off | Original serial transport; rejects explicit sequential, concurrency, ranges-per-blob, retry and scratch controls |
| `--download-retries` | Resolved pooled default `3` | Retry override 0–10; zero disables |
| `--scratch-dir` | Private artifact staging | Existing caller-trusted root for private bounded range scratch |
| `--help` | — | Installed command help |

All byte/object/depth limit options require positive integers. Library-only budgets
are listed in [artifact limits](../operations/artifacts.md#limits). The six shared
options `--max-manifest-bytes`, `--max-objects`, `--max-depth`,
`--max-total-bytes`, `--max-archive-bytes` and `--max-archive-input-bytes`
also apply to [recursive validation](layout.md#layout-validate) and
[layout push](layout-push.md#options), including dry-run. The config/metadata caps
in this pull table are selection-only, not layout validation/push options.

Source tags must fully match ASCII `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`.
Digests use `sha256:` plus 64 or `sha512:` plus 128 lowercase hex characters.
References must embed a registry and nonempty repository; URL schemes,
credentials/userinfo, traversal, backslashes, whitespace/controls, queries,
fragments, and percent forms are rejected, not sanitized. A nonempty registry
port must be numeric and within the parser's port range; bracketed Internet
Protocol version 6 (IPv6) is supported. Pull preflight currently accepts an empty
port delimiter, such as `registry.example:/repo:tag` or `[::1]:/repo:tag`;
do not rely on it rejecting those spellings. In contrast,
[push destination validation](layout-push.md#reference-resolution) rejects them.
Destination paths reject parent components and symlinks. Preflight precedes
credential lookup, but does not reserve the destination; publication repeats
ownership/collision checks.

If the destination already exists, preflight exits 1 before telemetry opens
`--log-file`, credential lookup, or downloads. The error quotes its absolute path
with control characters escaped, states that existing content was not modified, and directs the caller
to choose a new `--output` path.
Overwrite and resume are unsupported; nothing is automatically removed.
See the [existing-output diagnostic and recovery example](../../docs/guides/artifact-pull.md#failure-recovery-and-migration).

`--log-file` must not identify the same path as an initially absent `--output`.
Equivalent paths are rejected with usage exit 2 before telemetry can create
either entry. On Linux, ambiguous same-parent absent names equivalent after
case folding or Unicode normalization fail closed; choose clearly distinct names.

Global `--insecure`, `--verbose`, and `--log-file` precede `artifact`.
Treat diagnostic files as sensitive; never supply or paste signed
URLs/credentials as source references.
`--json`, JSON telemetry, nonterminal stderr, and `--no-progress` suppress
all animated rows. Progress/diagnostics use stderr, not stdout.
Redirecting stdout alone leaves terminal stderr progress enabled. The same
object row moves from receipt (`Downloading`/`Downloaded`) through local
`Validating` to `Completed` only after local validation succeeds. The validation bar resets
without changing received-byte counts; local work has no network rate.
Packaging, publication and diagnostics remain later gates: completed object
rows are not a completed artifact result. A failed/interrupted output sink is
not redrawn, and a final `Cancelled` frame requires a usable sink and returned
control, not forced process termination.

The [captured validation-progress reference](../../docs/library/validation-progress.md#terminal-rows-and-controls)
shows the exact aligned row through all four states, monochrome/failure frames
and compact `Validate`/`Done`/`Copying` statuses. Only scoped bars/statuses gain
phase colors (cyan receipt, yellow local work, green acceptance, red failure,
yellow cancellation); bytes/padding
stay neutral and object/digest kind colors are unchanged. Empty Unicode cells
are `-`, with `=`/`-` fallback. Other command displays keep their prior behavior.
No telemetry or report is needed for progress; detailed reports remain
separately opt-in as described above.

For selected pulls, text adds selected identity/platform/scope and JSON adds
nullable-by-policy `selection` only when selection occurred. `source` and
`resolved_reference` remain source-root identity; `root` is the published image.
Source-only metadata counters are separate from stored content. Metadata
receipt rows are not selected-content acceptance. Original image digests,
source-tag annotation, both formats and recursive push are preserved; subjects
must remain complete known same-platform image content before layers are read.

There are no `--part` or `--raw` extraction flags on this command.
Explicit selectors/filters require exactly one supported image; omitted selectors
retain the original complete graph. Duplicate platform/version flags,
comma-separated selectors, version without platform and selection-only metadata
policy without a selector/filter fail before effects. See the
[selected-image workflow](../../docs/guides/select-artifact-platform.md).
Standalone manifest/blob commands retain their existing semantics;
[config/layer component commands](components.md) select one registry blob from
a simple manifest, rather than a complete graph. Their embedded-data policy
differs: a missing registry blob fails even if the descriptor embeds bytes.

By default, manifests and indexes are resolved serially and graph/byte budgets
are reserved before independent blob downloads overlap. Eligible ranges share
the same global request ceiling; scratch stays within concurrency × range-size.
Downloaded files are validated while other downloads continue, and the complete
local graph is verified before publication. Progress rows may wait for earlier
unfinished objects before scrolling, without blocking downloads.
`--sequential` downloads one object at a time using pooled transport;
`--legacy-transport` uses the original serial transport.
Range size remains validated but unused with legacy transport.
See [range/retry behavior](../../docs/library/downloads.md).
The cap is per invocation, not machine-wide, and includes authentication and
redirects. With the default 8 MiB range size, range eligibility starts at
32 MiB. Ranges need usable complete-size metadata and a strong ETag; neither
range support nor that validator is an OCI requirement. Valid capability limits
select one full-stream fallback per blob; malformed data and digest mismatch
fail. Spooling adds writes/reads and its C*R bound excludes saved artifact
staging/archive bytes. Memory-backed scratch consumes RAM, not free disk.
See the [tuning and troubleshooting guide](../../docs/guides/parallel-downloads.md).

Pooled retries default to three per request beyond the initial attempt, sharing
the budget across authentication resends/probes. `--download-retries 0` disables
them; `--sequential --download-retries 5` deliberately combines serial pooled
scheduling and a larger budget. Exhausted 429 responses report the underlying
registry/HTTP error; lower concurrency/range count and deliberately adjust
the retry budget to recover. Unlike `blob get`, this command does not append a
flag-specific throttling hint. 429/503 `Retry-After` is honored with backoff and a
300-second maximum; larger delays fail rather than retrying early.
Full-stream bytes already committed to output/hash cannot be replayed. A private
uncommitted range may retry within its configured connection-error policy.
Integrity/protocol failures are not repaired by retry, and failures before
publication yield no success result. Cancellation wakes backoff but waits for
active reads/worker shutdown; a trickling peer can prevent a bounded join time.

Validator-change warnings remain enabled with `--json`, `--no-progress` and
nonterminal stderr. If a validator changes, one warning follows the complete
artifact result/error and worker/output cleanup; repeated references count once
per affected blob. Success states that fallback digests verified; failure says
the operation did not complete. Warnings use stderr and do not alter stdout,
JSON fields, publication or failure exit status.
No verbose/telemetry flag is required, and `NO_COLOR` does not suppress the
warning. An ETag rotation is not itself corruption: only a clean fallback
matching the original size/digest succeeds. It resets the affected blob's
accepted count/attempt after old jobs drain; received bytes remain cumulative.
See [warning wording and recovery](../../docs/guides/parallel-downloads.md#an-etag-changed-check-the-final-outcome).

## Completed output

Human output for an unselected pull contains exactly these fields in this order:
`Downloaded complete artifact.`, `Source`, `Resolved`, `Output`, `Format`,
`Objects`, `Shared references reused`. `Output` is absolute. The following
example uses `<temporary-parent>` for the temporary parent directory:

```text
Downloaded complete artifact.
Source: registry.example/source:moving
Resolved: registry.example/source@sha256:43ba918cc708b178c6abafac3998bf336f1e5cfa270e29fb09ea26fb05c42352
Output: <temporary-parent>/copy.tar.gz
Format: oci-tar-gzip
Objects: 3 indexes, 2 manifests, 2 blobs
Shared references reused: 5
```

`--json` serializes the following completed-result fields, not a progress
stream; selected pulls also include `selection` as described above.
JSON means JavaScript Object Notation.

| Field | JSON type | Meaning |
| --- | --- | --- |
| `source` | string | Selected registry/repository tag/digest reference |
| `resolved_reference` | string | Registry/repository pinned to the verified root digest |
| `root` | object | Descriptor wire form: `mediaType`, `digest`, `size`, plus applicable descriptor metadata, including tag annotation / `artifactType` |
| `output_path` | string | Absolute published path |
| `output_format` | string | `oci` or `oci-tar-gzip` |
| `indexes` | integer | Unique original index objects, excluding the wrapper |
| `manifests` | integer | Unique simple manifests |
| `blobs` | integer | Unique config/layer content addresses |
| `downloaded_objects` | integer | Successfully received network objects |
| `embedded_objects` | integer | Objects stored from embedded descriptor data |
| `reused_references` | integer | Repeated edges to already visited content |
| `bytes_downloaded` | integer | Successful network object bytes, excluding embedded data and failed attempts |
| `bytes_stored` | integer | Unique stored content bytes, excluding generated metadata |

For the example above these counts are respectively `3`, `2`, `2`, `7`,
`0`, `5`, `3260`, `3260`. SHA-256 and SHA-512 (Secure Hash Algorithm variants)
are distinct addresses; identical bytes under different algorithms are not
silently treated as one object.

The result is emitted **after** completed publication, renderer/scenario
diagnostics, and owned log close. Object completion is not artifact completion.
This is not a crash-durability guarantee: publication does not synchronize files
and containing directories with `fsync`. A host crash or power loss can therefore
lose or damage output even after a successful command.
No terminal controls are written to stdout. Usage failures exit 2; operation
failure/cancellation exits nonzero (normally 1) without a success result.
Errors after publication, including stdout/log failure, leave complete output
intact and still fail. A broken stdout can contain a partial write; always check
exit status rather than interpreting a partial record as success.

## Related surfaces

- [How-to, directory/archive layouts, captured frames, mock-safe example](../../docs/guides/artifact-pull.md)
- [Library signatures, observations, budgets, archive profile](../operations/artifacts.md)
- [Layout validation](layout.md#layout-validate)
- [Recursive push, destination tags, and partial outcomes](layout-push.md)
