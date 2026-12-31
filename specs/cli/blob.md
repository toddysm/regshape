# CLI: blob

## Overview

The `blob` command group provides operations on OCI blobs stored in a registry.
Blobs are the raw content objects (image layers, config objects, arbitrary
artifact payloads) that are referenced by manifests.

All subcommands target one blob with `--artifact registry/repository@digest`. A
blob has no tag.

```
Usage: regshape blob [OPTIONS] COMMAND [ARGS]...
```

### Subcommands

| Command | Description |
|---|---|
| `head` | Check blob existence and retrieve metadata |
| `get` | Download a blob and verify its digest |
| `delete` | Delete a blob from the registry |
| `upload` | Upload a blob (monolithic or chunked) |
| `mount` | Mount a blob from another repository |

For download controls, scratch budgeting, SDK equivalents and recovery, use
the [parallel-download guide](../../docs/guides/parallel-downloads.md).

---

## Usage

```
regshape blob [OPTIONS] COMMAND [ARGS]...

  Manage OCI blobs (head, get, delete, upload, mount).

Options:
  --help  Show this message and exit.

Commands:
  delete  Delete a blob from the registry.
  get     Download a blob and verify its digest.
  head    Check blob existence and retrieve metadata without downloading content.
  mount   Mount a blob from another repository without a data transfer.
  upload  Upload a blob to a repository.
```

`--help` shows help for the group or any subcommand and exits.

### Blob Reference Format

```
registry.example.com/myrepo/myimage@sha256:<digest>
registry.example.com:5000/myorg/myimage@sha256:<digest>
```

A tag, a trailing slash, a missing or malformed digest, or URL syntax exits **2**
before credential lookup or any request. Repeating `--artifact` with different values
is also a usage error. These errors name the option instead of the reference:

```text
Error: Invalid value for --artifact: Blob reference must be registry/repository@digest, without a tag or trailing slash
```

Examples below use `$DIGEST`. Set it to the digest of your own blob first; the
`config` and `layers` entries in the output of `manifest get` list them:

```bash
DIGEST='sha256:5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03'
```

### Deprecated `--repo` and `--digest`

`--repo/-r` with `--digest/-d` names the same blob in two parts. Both are
deprecated in 0.2 and removed in 0.4. They still work, and print this warning on
stderr:

```text
Warning: --repo and --digest are deprecated in 0.2 and will be removed in 0.4; use --artifact registry/repository@digest.
```

| Before | After |
| --- | --- |
| `--repo registry.example.com/app --digest sha256:<digest>` | `--artifact registry.example.com/app@sha256:<digest>` |

The two options must be used together and cannot be combined with `--artifact`.
`--repo` accepts no tag, digest or trailing slash; ports and nested repositories
are preserved. An invalid `--repo` value exits **1**:

```text
Error [registry.example.com/myrepo:latest]: Repository must be a plain 'registry/repository' without a tag or digest
```

Unsafe input is rejected without being echoed:

```text
Error [--repo]: Use a registry/repository tag or digest, not a URL.
```

See the [SDK parsing contract](../../docs/guides/artifact-options.md#parse-plain-repositories-and-reject-unsafe-input)
for direct library use and the explicit SDK-only conformance opt-out.

---

## Diagnostic options

All five blob subcommands accept the diagnostic options listed below.

| Option | Description |
|--------|-------------|
| `--unsafe-urls` | Disable URL redaction in diagnostics, including logs; **can print live credentials and signed access tokens** |
| `--telemetry-verbosity` (`-tv`) | Telemetry level: `0` off, `1` normal, `2` verbose |
| `--telemetry-format` | Select `text` or `json` telemetry output |
| `--metrics` | Display aggregate performance metrics |
| `--debug-calls` | Print request/response headers for each Hypertext Transfer Protocol (HTTP) call |
| `--time-scenarios` | Print execution time for multi-step workflows |
| `--time-methods` | Print execution time for individual method calls |

---

## Subcommands

### `blob head`

Check whether a blob exists in the registry and retrieve its metadata without
downloading any content.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--artifact` | `-a` | `TEXT` | none | Blob reference, `registry/repository@digest`. Required unless `--repo` and `--digest` are given. See [deprecated options](#deprecated---repo-and---digest) |

#### Behavior

1. Resolve credentials for the registry embedded in `--artifact`.
2. Issue `HEAD /v2/{name}/blobs/{digest}`.
3. Print a JSON object containing metadata from the response headers to stdout.
4. Exit `0` on success.

#### Exit Codes

| Code | Condition |
|------|-----------|
| `0` | Blob exists; metadata written to stdout |
| `1` | Blob not found (404) |
| `1` | Authentication error |
| `1` | Any other error (network, registry error) |
| `2` | Missing, incomplete or mixed blob target, or an invalid or conflicting `--artifact` |

#### Examples

```bash
# Check existence and print metadata
regshape blob head --artifact "registry.example.com/myrepo@$DIGEST"

# Short flag
regshape blob head -a "registry.example.com/myrepo@$DIGEST"
```

#### Output Format

```json
{
  "digest": "sha256:abc123...",
  "content_type": "application/vnd.oci.image.layer.v1.tar+gzip",
  "size": 4194304
}
```

#### Error Messages

| Condition | Message |
|-----------|---------|
| Blob not found | `Error [<reference>]: Blob not found: registry.example.com/myrepo@sha256:abc123` |
| Auth failure | `Error [<reference>]: Authentication failed for registry.example.com` |
| Registry error | `Error [<reference>]: Registry error for registry.example.com/myrepo` |

---

### `blob get`

Download a blob and verify its digest. When `--output` is provided the blob
content is streamed to that file path. When `--output` is omitted the blob
content is still consumed and verified before metadata is printed to stdout.
Unlike `blob head`, this transfers the entire blob.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--artifact` | `-a` | `TEXT` | none | Blob reference, `registry/repository@digest`. Required unless `--repo` and `--digest` are given. See [deprecated options](#deprecated---repo-and---digest) |
| `--output` | `-o` | `PATH` | `None` | File path to write blob content to |
| `--chunk-size` | | `INT` | `65536` | Positive streaming I/O buffer bytes, not HTTP range size |
| `--no-progress` | | `FLAG` | `False` | Disable interactive stderr progress |
| `--concurrency` | | `INT` | `4` | Global pooled request ceiling, 1..32 |
| `--ranges-per-blob` | | `INT` | `1` | Per-blob ceiling, 1..32 and no greater than `--concurrency`; 1 uses full GET |
| `--range-size` | | `BYTES` | `8388608` | Range/spool bytes, 65536..67108864 |
| `--sequential` | | `FLAG` | `False` | Use pooled concurrency=1/ranges-per-blob=1 |
| `--legacy-transport` | | `FLAG` | `False` | Use the original serial transport without pooled status/retry controls |
| `--download-retries` | | `N` | resolved `3` | Pooled retry override, 0..10; 0 disables retries |
| `--scratch-dir` | | `PATH` | system temporary root | Existing trusted parent for private bounded range scratch |
| `--request-report` | | `FLAG` | `False` | Collect and print a detailed request report; see [Global Behaviour](#global-behaviour) |

#### Behavior

1. Validate download controls and conflicts before resolving credentials.
2. Resolve credentials and issue full or eligible ranged `GET /v2/{name}/blobs/{digest}`.
3. If `--output` is provided: stream/hash into that caller-trusted path,
   overwriting an existing file. Pooled I/O buffers are at most 64 KiB;
   ranges are assembled/hashed in original byte order.
4. After the last byte is written, compare the computed digest against
   the reference digest. If they differ: delete the partial file and exit `1` with
   an error message.
5. If `--output` is not provided: consume bounded chunks, verify the digest,
   and discard the content without buffering the complete blob.
6. Print the blob metadata JSON to stdout and exit `0`.

Pooled downloads retry failed requests up to three times by default,
including HTTP 429. A full-stream failure after bytes have been written or
hashed is not replayed. `--chunk-size` remains an I/O buffer size, not an HTTP
range size. With `--ranges-per-blob` above one, the first real range negotiates
size and a strong ETag; blobs below four range sizes use full receipt.
Downloaded ranges are hashed in byte order. Verify-only does not save a whole
blob. Capability limitations select an explicit one-time full-stream fallback.
Malformed ranges, wrong lengths and digest failures fail. If an established
ETag changes, RegShape stops the old attempt, resets the output, digest
computation and progress, and verifies one fresh full GET against the original
size and digest.

`--sequential` conflicts with explicitly supplied `--concurrency` or
`--ranges-per-blob`, even if their values match defaults. `--legacy-transport`
conflicts with explicit sequential/concurrency/range-count/retry/scratch controls;
`--range-size` remains validated but unused. Legacy keeps the original transport
and retry behavior; sequential keeps pooled behavior. Pooled retry backoff honors
bounded `Retry-After` and cancellation. The budget is per request, including its
authentication resends/probe, not a whole-blob retry allowance after commitment.
429/503 delays above 300 seconds fail explicitly. Exhausted throttling errors
identify the retry and concurrency controls. For example, the diagnostic suffix
is `registry throttled the download. Adjust --download-retries or reduce
--concurrency/--ranges-per-blob (or use --sequential).`

Both object/range requests and authentication/redirect traffic share one
per-invocation cap; other commands/SDK calls have separate caps. Range scratch
is bounded by concurrency times range size, excluding output and metadata.
Temporary memory-backed storage consumes RAM; spooling adds a write and ordered
read even when no output is saved. HTTP ranges require a strong validator and
usable size metadata, not necessarily an `Accept-Ranges` header. They are not
the in-order POST/PATCH/PUT protocol used by chunked uploads.

Standalone output is **not transactional**. Most transport/disk/callback failures
and cancellation can leave overwritten partial bytes. Pooled digest-mismatch
cleanup deletes the invalid output filename after identity checks, even after overwrite; no
original contents are restored. With a trusted symlink output, only the link
is removed and the target may retain invalid bytes. Legacy unbounded receipt
instead unlinks the output pathname without identity checks on mismatch and
only logs deletion errors; it does not protect replacement files.
Verify-only discards bytes
after hashing, but still downloads the full content and can use bounded range
scratch. Finite socket-inactivity timeouts do not bound cancellation-to-join
latency for a trickling peer; cleanup waits for workers to stop.

The command emits any changed-ETag warning only after cleanup and the flushed
JSON result. Failure warnings do not claim verification. If writing progress or
warnings to stderr fails, the original error is raised and no formatted error
or warning is written to that stream; `--output` write failures are reported as
normal errors (exit `1`).
Warnings use plain stderr at normal verbosity, including `--no-progress`,
nonterminal stderr and non-empty `NO_COLOR`. A successful warning asserts a
verified full fallback; a failure warning says the operation did not complete.
ETag rotation alone is not corruption. See
[exact warning text and partial-output rules](../../docs/guides/parallel-downloads.md#an-etag-changed-check-the-final-outcome).

#### Exit Codes

| Code | Condition |
|------|-----------|
| `0` | Blob downloaded (or verified) and metadata written to stdout |
| `1` | Blob not found (404) |
| `1` | Digest mismatch after download |
| `1` | Authentication error |
| `1` | Output path is not writable |
| `1` | Any other error |
| `2` | Missing, incomplete or mixed blob target, or an invalid or conflicting `--artifact` |
| `2` | Invalid or conflicting download controls |

#### Examples

```bash
# Replace with a real config/layer digest in this repository.
REPO='registry.example.com/myrepo'
DIGEST='sha256:5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03'

# Download a blob to a trusted path (can overwrite).
regshape blob get \
  --artifact "$REPO@$DIGEST" --output ./layer.blob

# Verify all bytes and print metadata without retaining content.
regshape blob get --artifact "$REPO@$DIGEST"

# Streaming buffer size is independent of ranges (pooled maximum 64 KiB).
regshape blob get --artifact "$REPO@$DIGEST" --chunk-size 65536

# Request up to three concurrent 8 MiB ranges for an eligible >=32 MiB blob.
regshape blob get --artifact "$REPO@$DIGEST" \
  --concurrency 4 --ranges-per-blob 3 --range-size 8388608

# Lower pressure and deliberately override the retry budget, including zero.
regshape blob get --artifact "$REPO@$DIGEST" --sequential --download-retries 5
regshape blob get --artifact "$REPO@$DIGEST" --download-retries 0

# Explicitly roll back transport; no pooled retry/scratch overrides.
regshape blob get --artifact "$REPO@$DIGEST" --legacy-transport
```

#### Output Format

Pooled receipt reports verified digest and consumed entity size, while legacy
reports header-derived metadata. The digest below is abbreviated for display,
not a valid input.

```json
{
  "digest": "sha256:abc123...",
  "content_type": "application/vnd.oci.image.layer.v1.tar+gzip",
  "size": 4194304
}
```

#### Error Messages

| Condition | Message |
|-----------|---------|
| Blob not found | `Error [<reference>]: Blob not found: registry.example.com/myrepo@sha256:abc123` |
| Digest mismatch | `Error [<reference>]: Digest mismatch: expected sha256:abc123, got sha256:def456` |
| Output path not writable | `Error [<reference>]: Cannot write to output path: ./layer.tar.gz` |
| Auth failure | `Error [<reference>]: Authentication failed for registry.example.com` |

---

### `blob delete`

Delete a blob from the registry. Exits `0` on `202 Accepted` (the OCI spec
response for a successful deletion).

> **Warning**: Blob deletion may break manifests that reference the deleted
> blob if the registry does not enforce referential integrity. Use with care.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--artifact` | `-a` | `TEXT` | none | Blob reference, `registry/repository@digest`. Required unless `--repo` and `--digest` are given. See [deprecated options](#deprecated---repo-and---digest) |

#### Behavior

1. Resolve credentials for the registry.
2. Issue `DELETE /v2/{name}/blobs/{digest}`.
3. On `202 Accepted`: print a confirmation JSON object to stdout and exit `0`.
4. On any other status: print an error message to stderr and exit `1`.

#### Exit Codes

| Code | Condition |
|------|-----------|
| `0` | Blob deleted (`202 Accepted`) |
| `1` | Blob not found (404) |
| `1` | Operation not supported by the registry (405) |
| `1` | Authentication error |
| `1` | Any other error |
| `2` | Missing, incomplete or mixed blob target, or an invalid or conflicting `--artifact` |

#### Examples

```bash
regshape blob delete \
  --artifact "registry.example.com/myrepo@$DIGEST"
```

#### Output Format

```json
{
  "digest": "sha256:abc123...",
  "status": "deleted"
}
```

#### Error Messages

| Condition | Message |
|-----------|---------|
| Blob not found | `Error [<reference>]: Blob not found: registry.example.com/myrepo@sha256:abc123` |
| Not supported | `Error [<reference>]: Operation not supported by this registry` |
| Auth failure | `Error [<reference>]: Authentication failed for registry.example.com` |

---

### `blob upload`

Upload a blob from a local file. By default uses the monolithic upload
protocol (POST + PUT). When `--chunked` is specified, uses the chunked upload
protocol (POST + N×PATCH + PUT), which is suitable for large blobs.

Use `--chunked` for pipe-backed or virtual files.

Both modes verify the confirmed digest returned by the registry against
the reference digest before reporting success.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--artifact` | `-a` | `TEXT` | none | Blob reference, `registry/repository@digest`. Required unless `--repo` and `--digest` are given. See [deprecated options](#deprecated---repo-and---digest) |
| `--file` | `-f` | `PATH` | required | Local file to upload |
| `--media-type` | | `TEXT` | `application/octet-stream` | Content-Type for the blob |
| `--chunked` | | `FLAG` | `False` | Use chunked (streaming) upload protocol |
| `--chunk-size` | | `INT` | `65536` | Chunk size in bytes (chunked mode only) |
| `--max-offset-recoveries` | | `INT` `0`–`100` | `3` | Offset reconciliations allowed per upload session; `0` fails fast (requires `--chunked`) |
| `--final-chunk-in-put/--no-final-chunk-in-put` | | `FLAG` | `False` | Send the last chunk on the closing PUT instead of a PATCH (requires `--chunked`) |
| `--no-progress` | | `FLAG` | `False` | Disable interactive stderr progress |
| `--request-report` | | `FLAG` | `False` | Collect and print a detailed request report; see [Global Behaviour](#global-behaviour) |

#### Behavior (monolithic, default)

1. Resolve credentials for the registry.
2. Open `--file` as a binary stream; do not buffer the complete file.
3. Issue `POST /v2/{name}/blobs/uploads/` to initiate the session.
4. Issue `PUT <upload-url>?digest={digest}` with a counted, length-aware file body.
   Replayable authentication/retry/307 redirect attempts rewind this source.
5. Require `201 Created` and confirm the `Docker-Content-Digest` response
   header matches the reference digest; sending every byte alone is not success.
6. Print a JSON summary to stdout and exit `0`.

#### Behavior (chunked, `--chunked`)

1. Resolve credentials for the registry.
2. Open `--file` as a binary stream.
3. Issue `POST /v2/{name}/blobs/uploads/` to initiate the session.
4. Loop: read `--chunk-size` bytes, issue `PATCH <upload-url>` with
   `Content-Range` header; advance the session offset. A `416` or mismatched
   `Range` is reconciled through an upload-status `GET` up to
   `--max-offset-recoveries` times per session; see the
   [blob upload protocol](../operations/blobs.md).
5. When the source is exhausted, issue `PUT <upload-url>?digest={digest}`
   with an empty body. With `--final-chunk-in-put`, the last chunk is sent
   on this PUT with `Content-Range` instead of a final PATCH.
6. Require a final PUT with `201 Created` and confirm the
   `Docker-Content-Digest` response header matches the reference digest.
7. Print a JSON summary to stdout and exit `0`.

#### Exit Codes

| Code | Condition |
|------|-----------|
| `0` | Blob uploaded successfully; confirmed digest matches |
| `1` | File-open error after path validation (for example, a directory) |
| `1` | Confirmed digest does not match the reference digest |
| `1` | Upload session not found (chunked: session expired mid-upload) |
| `1` | Authentication error |
| `1` | Any other error |
| `2` | Missing, incomplete or mixed blob target, or an invalid or conflicting `--artifact` |
| `2` | Missing or unreadable `--file` path |
| `2` | `--max-offset-recoveries` outside `0`–`100`, or given (even as `3`) without `--chunked` |
| `2` | `--final-chunk-in-put` or `--no-final-chunk-in-put` given without `--chunked` |

#### Examples

```bash
# $DIGEST must be the digest of the file you upload, not of an existing blob.
# Linux: DIGEST="sha256:$(sha256sum layer.tar.gz | cut -d' ' -f1)"
# macOS: DIGEST="sha256:$(shasum -a 256 layer.tar.gz | cut -d' ' -f1)"

# Monolithic upload
regshape blob upload \
  --artifact "registry.example.com/myrepo@$DIGEST" \
  --file ./layer.tar.gz

# Chunked upload with custom media type
regshape blob upload \
  --artifact "registry.example.com/myrepo@$DIGEST" \
  --file ./layer.tar.gz \
  --media-type application/vnd.oci.image.layer.v1.tar+gzip \
  --chunked

# Chunked upload with 4 MB chunks
regshape blob upload \
  --artifact "registry.example.com/myrepo@$DIGEST" \
  --file ./layer.tar.gz \
  --chunked \
  --chunk-size 4194304
```

#### Output Format

`size` is the logical payload bytes actually uploaded, excluding retry traffic,
not a post-upload file stat. `location` preserves the registry's final
`Location` header verbatim, including absolute URLs and query strings; only an
absent/empty header uses the canonical path shown below.

```json
{
  "digest": "sha256:abc123...",
  "size": 4194304,
  "location": "/v2/myrepo/blobs/sha256:abc123..."
}
```

#### Error Messages

| Condition | Message |
|-----------|---------|
| Missing or unreadable `--file` path | Usage error (exit `2`), for example `Error: Invalid value for '--file' / '-f': Path './layer.tar.gz' does not exist.` |
| File-open error after path validation | `Error [d]: [Errno 21] Is a directory: 'd'` (exit `1`) |
| Digest mismatch | `Error [<reference>]: Digest mismatch: expected sha256:abc123, registry confirmed sha256:def456` |
| Session not found | `Error [<reference>]: Upload session not found: <session-id>` |
| Invalid digest | `Error [<reference>]: Invalid upload: <registry detail>` |
| Auth failure | `Error [<reference>]: Authentication failed for registry.example.com` |

---

### `blob mount`

Mount a blob from another repository in the same registry, avoiding a
full upload when the registry supports cross-repository blob mounting.

A `201 Created` response indicates the mount succeeded. A `202 Accepted`
response indicates the registry does not support mounting or cannot access
the source repository; the operation exits `1` with a message directing
the caller to use `blob upload` instead.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--artifact` | `-a` | `TEXT` | none | Destination blob reference, `registry/repository@digest`. Required unless `--repo` and `--digest` are given. See [deprecated options](#deprecated---repo-and---digest) |
| `--from-repo` | | `TEXT` | required | Source repository name (without registry prefix) |
| `--request-report` | | `FLAG` | `False` | Collect and print a detailed request report; see [Global Behaviour](#global-behaviour) |

#### Behavior

1. Resolve credentials for the registry.
2. Issue `POST /v2/{name}/blobs/uploads/?from={from-repo}&mount={digest}`.
3. On `201 Created`: print a JSON summary to stdout and exit `0`.
4. On `202 Accepted`: print an error message to stderr and exit `1` —
   the registry did not perform the mount; the caller must upload the blob
   directly.
5. On any other status: print an error message to stderr and exit `1`.

#### Exit Codes

| Code | Condition |
|------|-----------|
| `0` | Blob mounted successfully (`201 Created`) |
| `1` | Registry did not accept the mount (`202 Accepted`) |
| `1` | Source blob not found |
| `1` | Authentication error |
| `1` | Any other error |
| `2` | Missing, incomplete or mixed blob target, or an invalid or conflicting `--artifact` |

#### Examples

```bash
# Mount a layer from another repository
regshape blob mount \
  --artifact "registry.example.com/targetrepo@$DIGEST" \
  --from-repo sourcerepo/myimage
```

#### Output Format

`location` preserves the mount response's `Location` header verbatim, with
the canonical path below only as an absent/empty-header fallback. Mount JSON
contains `digest`, `status` and `location`; no content size is invented or queried.

```json
{
  "digest": "sha256:abc123...",
  "status": "mounted",
  "location": "/v2/targetrepo/blobs/sha256:abc123..."
}
```

#### Error Messages

| Condition | Message |
|-----------|---------|
| Mount not accepted | `Error [<reference>]: Blob mount not accepted for registry.example.com/targetrepo@sha256:abc123: registry returned 202 — retry with blob upload` |
| Auth failure | `Error [<reference>]: Authentication failed for registry.example.com` |
| Registry error | `Error [<reference>]: Registry error for registry.example.com/targetrepo` |

---

## Live progress (`get` and `upload`)

On interactive stderr, each blob has one row whose byte count, retry,
verification/commit, and final state are overwritten in place. Routine redraws
are limited to ten per second; phase changes and final states flush immediately.
Known nonzero sizes show a percentage; unknown sizes show bytes without an
invented total or estimated completion. Retries reset logical byte/rate tracking.
Failed or cancelled transfers never receive a successful final label.

Progress never enters stdout; stdout contains the JSON result.
Use `--no-progress` to disable the display without changing transfer protocols
or validation. Noninteractive stderr and `--telemetry-format json` telemetry also
disable animation and per-state progress lines. Text telemetry is coordinated
with the active row; log files receive telemetry only, not terminal controls.

For examples and callback semantics, see the
[progress guide](../../docs/guides/live-transfer-progress.md) and
[library reference](../../docs/library/transfer-progress.md).

## Global Behaviour

- Successful result data goes to **stdout** in JSON format; progress and
  enabled telemetry use their separate stderr destinations.
- Formatted errors go to **stderr** with an `Error [<reference>]: ` prefix.
  `<reference>` is the local `--file` path for upload local I/O and
  network/transport errors, the blob reference (`registry/repository@digest`)
  for other operation and credential failures, or the rejected `--repo` value
  for repository errors.
  Unsafe `--repo` input uses `Error [--repo]: ` without echoing the input.
  Usage errors, including an invalid `--artifact` or a missing or unreadable
  `--file` path, start with `Error: ` and exit 2.
- Credential-construction failures exit `1` without emitting result JSON.
- `get`, `upload` and `mount` additionally accept `--request-report` (off by
  default) to collect/print detailed request diagnostics. Reports use
  `--telemetry-format`; `--telemetry-verbosity 0` disables them even when requested.
  Format/log settings do not enable reports. Enabling a request report does not
  alter normal results, progress, warnings/errors or independent telemetry. See
  [report controls and migration](../../docs/cli/request-reports.md).
- Blob commands do not expose `--dry-run`; `blob head` checks existence without
  downloading the body.
