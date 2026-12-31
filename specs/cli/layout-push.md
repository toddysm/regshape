# CLI: `layout push`

<!-- doc-type: reference -->

## Overview

The `layout push` command pushes a complete Open Container Initiative (OCI)
layout directory or supported gzip-tar archive to a registry. Strict private
snapshotting verifies every reachable index, manifest, explicit subject,
configuration and layer before credentials or network calls. Nested indexes
retain all platforms; original document bytes and identities are never rewritten.
This reference describes development builds targeting 0.2, not release
availability. **Linux/macOS and compatible native filesystems are required;
Windows fails closed.** Read the
[private-namespace prerequisites, space budgets, and recovery guidance](../../docs/guides/artifact-pull.md)
before planning or uploading.

`layout push` is the natural next step after building a layout with the
`init → add layer → generate config → generate manifest` pipeline. It bridges
the offline layout world and the online registry world.

### Push Algorithm

1. Copy the complete closure into private verified storage and resolve all
   literal publication tags, including overridden source annotations.
2. Upload each unique configuration/layer blob once, unless HEAD returns 200.
   Only a `404 Not Found` response means missing; an unclassified
   error is not permission to upload. Both upload modes support SHA-256/SHA-512.
3. Publish child documents and subjects by digest before their parents.
4. Publish requested root references last. A root also referenced by another
   document receives its digest publication early and its tag alias last.
   Deduplicate identical `(digest, reference)` operations.

The local wrapper is never published as the artifact root. Snapshot source paths
are never reopened after verification, and mutable source files are not hard-linked.

### Blob Existence Check

Before uploading each blob, the command issues a `HEAD` request to test
whether the registry already has it. This avoids redundant uploads (common
when layers are shared across images or when re-pushing after a partial
failure). The existence check can be disabled with `--force` to
unconditionally upload every blob.

---

## Usage

```
regshape layout push [OPTIONS]
```

---

## Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Complete OCI directory or supported gzip-tar archive, with at least one top-level root |
| `--artifact` | `-a` | string | required unless `--dest` is supplied | `registry/repo` or `registry/repo:tag`; an override requires exactly one top-level root, not one descendant |
| `--dest` | `-d` | string | | Deprecated in 0.2 and removed in 0.3; use `--artifact` |
| `--force` | | flag | `false` | Skip the `HEAD` existence check and upload every blob unconditionally |
| `--chunked` | | flag | `false` | Use the chunked (streaming) upload protocol for blobs instead of monolithic |
| `--chunk-size` | | positive integer | `65536` | Chunk size in bytes when `--chunked` is enabled; must be at least 1 |
| `--dry-run` | | flag | `false` | Validate the layout and print what *would* be pushed without making any network calls |
| `--json` | | flag | `false` | Preserve the structured result on stdout without animated progress |
| `--no-progress` | | flag | `false` | Disable interactive progress without changing transfers or telemetry |
| `--request-report` | | flag | `false` | Collect and print detailed request diagnostics using `--telemetry-format`; `--telemetry-verbosity 0` disables it |
| `--max-manifest-bytes` | | positive integer | 16777216 | Per-document and wrapper byte cap |
| `--max-objects` | | positive integer | 100000 | Unique content addresses |
| `--max-depth` | | positive integer | 64 | Graph depth; roots are depth zero |
| `--max-total-bytes` | | positive integer | 1099511627776 | Distinct stored object bytes |
| `--max-archive-bytes` | | positive integer | 2199023255552 | Expanded archive bytes |
| `--max-archive-input-bytes` | | positive integer | 2199023255552 | Compressed archive bytes |

`--help` shows command help and exits. Root options include `--insecure`,
`--verbose`, and `--log-file`; place them before `layout push`.
JSON and diagnostic options belong to `layout push`.
Format/log options alone do not enable reports, including on dry runs.
When enabled, the request report follows final output. See
[report controls and migration](../../docs/cli/request-reports.md).

Log files must be outside directory sources and uniquely linked.
A log file must not alias archive input. These checks occur before telemetry
starts, including in dry-run mode.

## Diagnostic options

| Option | Description |
| --- | --- |
| `--unsafe-urls` | Disable URL redaction in diagnostic output, including logs. **Can print live credentials and signed access tokens.** |
| `--telemetry-verbosity`, `-tv` | Set telemetry verbosity: `0` off, `1` normal, or `2` verbose |
| `--telemetry-format` | Select `text` or `json` telemetry and request-report output |
| `--metrics` | Display aggregate performance metrics |
| `--debug-calls` | Print request and response headers for each network call |
| `--time-scenarios` | Print execution time for multi-step workflows, including local planning and dry runs |
| `--time-methods` | Print execution time for individual method calls |

---

## Reference Resolution

The `--artifact` option follows the same `registry/repo[:tag]` format used
by other regshape commands:

| `--artifact` value | Registry | Repo | Tag / Reference |
|----------------|----------|------|-----------------|
| `registry.io/myrepo/myimage` | `registry.io` | `myrepo/myimage` | Taken from the manifest's `org.opencontainers.image.ref.name` annotation; if absent, falls back to the manifest digest |
| `registry.io/myrepo/myimage:v1.0` | `registry.io` | `myrepo/myimage` | `v1.0` (overrides the annotation for single-root layouts, including index roots) |

A reference with a digest, alone or with a tag, exits 2 before any request.

`--dest/-d` still works and prints this warning on stderr:

```text
Warning: --dest is deprecated in 0.2 and will be removed in 0.3; use --artifact.
```

Matching `--artifact` and `--dest` values are accepted; different values exit 2.

### Multi-manifest layouts

More than one top-level root prohibits a destination tag override. A single
index root with many descendants permits it. Without an override, use each
root's ref-name tag, or its digest when untagged; never invent `latest`.

Explicit destination tags and present source ref-name annotations must fully
match ASCII `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`, even with an override.
Digest destinations, query/fragment/percent forms, controls and invalid tags
are rejected before credential resolution. Tags are not trimmed or decoded.
An authority port delimiter requires a nonempty numeric port:
`registry.example:/repo` and `[::1]:/repo` are rejected before credentials.
Bracketed Internet Protocol version 6 (IPv6) literals remain supported with
or without a port, including `[::]/repo` and `[::1]:5000/repo`.

---

## Behaviour

Local snapshotting and publication planning finish before credential resolution
or registry client construction. Uploads use the verified snapshot.
Document PUT requests require `201 Created` and validate any reported digest
against the exact submitted bytes. An absent digest header is allowed after
verification of the submitted payload.

Strict source operations require the Linux/Darwin native safe-filesystem backend
and a trusted private namespace. Windows fails closed. This is not isolation
from hostile processes with the same user identity or root privileges.
The [source snapshot/archive contract](../operations/artifacts.md#safe-storage-and-snapshot-consumers)
specifies no-follow handles, native operations, independent input/metadata caps,
and system temporary-parent requirements. The original source is not modified.

Errors do not delete uploaded remote content. A lost final root response reports
**outcome uncertain**: the registry may already have committed it; explicitly
verify the destination before retrying. No successful result is emitted on failure.

### Dry-run mode (`--dry-run`)

Dry-run enters the identical verified snapshot/plan and prints intended operations.
It constructs no registry client, invokes no credential helper and performs no
HEAD or other network call. It does not claim that uploads were acknowledged or
predict which blobs already exist:

```
[dry-run] Layout ./l -> localhost:1/demo

[dry-run] Would upload blob sha256:f11983b5ea3b (121 B)
[dry-run] Would upload blob sha256:6b199e879a32 (121 B)
[dry-run] Would upload blob sha256:960b5940c8f8 (103 B)
[dry-run] Would upload blob sha256:d96912cae540 (21 B)
[dry-run] Would upload blob sha256:bf5d6744ff6f (411 B)
[dry-run] Would push manifest sha256:04fd1c9d2b6a as 'latest'
```

Dry-run shortens `sha256` digests to `sha256:` plus 12 hexadecimal characters,
without an ellipsis. Sizes use 1024-based scaling with `B`, `KB`, `MB`, or
`GB` labels.

With `--dry-run --json`, the exact top-level keys are `dry_run` (true),
`layout_path` (string), `destination` (registry/repository string, without the
override tag), and `manifests` (ordered publication list). Each publication has
`digest`, `reference`, `media_type`, and `blobs`; each blob has `digest`, `size`,
and `media_type`. Index publications have an empty `blobs` list. There are no
`action`, `status`, or acknowledged `summary` fields in a dry-run result.

---

## Output Format

### Plain text (default)

On an interactive standard-error terminal, the shared renderer replaces one
row per unique blob through transfer, retry, verification/commit and final
state. The `done` and `skipped` counters count unique digests. A repeated shared
blob does not append another row or downgrade an Uploaded row.

Example final screen (intermediate states overwrite these same rows):

```
Pushing layout ./my-image -> registry.io/myrepo/myimage

Preparing OCI layout ... done
Blob 1 [1 done/0 skipped] sha256:aaaa... Uploaded 1.0 MiB/1.0 MiB
Blob 2 [1 done/1 skipped] sha256:cccc... Already present; skipped
Blob 3 [2 done/1 skipped] sha256:eeee... Uploaded 312 B/312 B

Push complete: 1 manifest(s), 2 blob(s) uploaded, 1 blob(s) skipped.
```

Non-TTY output (e.g. piped to a file):

```
Pushing layout ./my-image -> registry.io/myrepo/myimage

Push complete: 1 manifest(s), 2 blob(s) uploaded, 1 blob(s) skipped.
```

Live rows use shortened digests and binary byte units (B, KiB, MiB, GiB);
optional fields are omitted on narrow terminals. Final result counters use occurrence-based skip counts,
including repeated references across manifests; live counters are unique.

### JSON (`--json`)

The following is an illustrative schema example with abbreviated, non-runnable
digests. For executable real-operation captures without a registry, use the
[mock-safe workflow](../../docs/guides/artifact-pull.md#try-the-workflow-without-a-registry).
`destination` is the registry/repository without a tag; each `reference` records
the exact tag/digest publication. `manifests` also includes indexes and required
aliases, in publication order. Index entries have `blobs: []`.

The `summary` fields are:

- `manifests_pushed`: acknowledged manifest/index publications, including required tag aliases; this can exceed the number of top-level roots.
- `blobs_uploaded`: unique blobs uploaded.
- `blobs_skipped`: skipped blob occurrences, including repeated references across manifests.
- `bytes_uploaded`: total bytes of unique uploaded blobs.

```json
{
  "layout_path": "./my-image",
  "destination": "registry.io/myrepo/myimage",
  "manifests": [
    {
      "digest": "sha256:def456...",
      "reference": "latest",
      "media_type": "application/vnd.oci.image.manifest.v1+json",
      "blobs": [
        {
          "digest": "sha256:aaa...",
          "size": 1048576,
          "media_type": "application/vnd.oci.image.layer.v1.tar+gzip",
          "action": "uploaded"
        },
        {
          "digest": "sha256:bbb...",
          "size": 524288,
          "media_type": "application/vnd.oci.image.layer.v1.tar+gzip",
          "action": "skipped"
        },
        {
          "digest": "sha256:ccc...",
          "size": 312,
          "media_type": "application/vnd.oci.image.config.v1+json",
          "action": "uploaded"
        }
      ],
      "status": "pushed"
    }
  ],
  "summary": {
    "manifests_pushed": 1,
    "blobs_uploaded": 2,
    "blobs_skipped": 1,
    "bytes_uploaded": 1048888
  }
}
```

---

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | All planned document publications acknowledged, or local dry-run completed (not uploaded) |
| 1 | Validation failure, authentication error, blob upload error, manifest push error, or I/O error |
| 2 | Invalid command usage or destination syntax, including a nonexistent `--path` |

---

## Error Messages

| Scenario | Message |
|----------|---------|
| No top-level roots | `index.json contains no manifests` |
| Tag override with multiple roots | `tag override supplied but index.json has <N> manifests`, with `omit the tag or push a single-root layout` |
| Digest-qualified/URL-like destination | `Push destination must be registry/repository[:tag], not a digest or URL` |
| Lost final root response | `Root publication outcome uncertain; verify the destination before retrying` |

These are diagnostic message fragments, not fabricated full terminal captures.
The command prefixes operation failures with safe destination context through
its normal error formatter. Graph, archive, budget, authentication and upload
errors retain their stage-specific detail; do not infer remote rollback from
any failure message.

---

## Examples

```bash
# Basic push — single manifest with tag from ref.name annotation
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage

# Override the tag
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage:v2.0

# Force re-upload of all blobs (skip existence checks)
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage:latest \
  --force

# Use chunked uploads for large layers
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage:latest \
  --chunked \
  --chunk-size 1048576

# Dry-run to see what would be pushed
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage:latest \
  --dry-run

# Push to an insecure (HTTP) registry with verbose output
regshape --insecure --verbose layout push \
  --path ./my-image \
  --artifact localhost:5000/myimage:latest

# JSON output for scripting
regshape layout push \
  --path ./my-image \
  --artifact registry.io/myrepo/myimage:latest \
  --json

```

---

## End-to-End Example

Build a layout and push it in one session:

```bash
# Build the layout (offline)
regshape layout init --path ./my-image
regshape layout add layer --path ./my-image --file ./rootfs.tar.gz
regshape layout add layer --path ./my-image --file ./app.tar.gz
regshape layout generate config \
  --path ./my-image --architecture amd64 --os linux
regshape layout generate manifest \
  --path ./my-image --ref-name latest

# Validate before pushing
regshape layout validate --path ./my-image --recursive

# Push to registry
regshape layout push \
  --path ./my-image \
  --artifact myregistry.azurecr.io/myapp:latest
```

---

## Progress Bars

Routine progress redraws are limited to ten per second; lifecycle transitions
appear immediately. Only a blob with a trusted size has a percentage.
Preparation is indeterminate, and no whole-image byte percentage is shown.

`--json`, structured telemetry, `--no-progress`, and noninteractive stderr
suppress animation and per-state progress lines. Stdout result schemas remain
unchanged. Text telemetry/logging is coordinated with the active row; progress
controls never enter log files.

See the [progress guide](../../docs/guides/live-transfer-progress.md) for
single-row snapshots.
