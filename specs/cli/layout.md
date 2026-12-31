# CLI: `layout`

<!-- doc-type: reference -->

## Overview

The `layout` command group creates and manages
[Open Container Initiative (OCI) Image Layouts](https://github.com/opencontainers/image-spec/blob/main/image-layout.md)
on the local filesystem. An OCI Image Layout is a directory that stores
manifests, configs, and layer blobs content-addressed under `blobs/sha256/`,
with a top-level `oci-layout` marker and an `index.json` as the entry point.

Authoring and validation operate on the local filesystem. The separately
documented [`layout push`](layout-push.md) performs registry operations unless
`--dry-run` is selected. Development builds targeting 0.2 add
[complete-artifact directory/archive workflows](../../docs/guides/artifact-pull.md).
**Recursive validation and push require Linux/macOS, compatible native
filesystems, and the trusted-private namespace contract; Windows fails closed.**

Development builds targeting 0.2 add `layout inspect` for a connected
local content tree, optional evidence-based summaries and matching hierarchical JSON.
See the [layout inspection guide](../../docs/guides/inspect-oci-layout.md)
for output examples and recovery guidance.
Inspection requires Linux/macOS safe read-only filesystem primitives but does
not require a private writable namespace. Legacy `layout show` stays independent,
with unchanged entry-point JSON and a plain stderr deprecation warning in 0.2.
It is scheduled for removal in 0.3; see [migration guidance](#migrating-from-layout-show).

### Primary Workflow

```
layout init  →  layout add layer (×N)  →  layout generate config  →  layout generate manifest
```

State between commands is tracked in a staging file (`.regshape-stage.json`)
automatically created by `layout init` inside the layout directory.

## Usage

```
regshape layout init                      [OPTIONS]
regshape layout add layer                 [OPTIONS]
regshape layout annotate layer            [OPTIONS]
regshape layout annotate manifest         [OPTIONS]
regshape layout generate config           [OPTIONS]
regshape layout generate manifest         [OPTIONS]
regshape layout update config             [OPTIONS]
regshape layout status                    [OPTIONS]
regshape layout show                      [OPTIONS]
regshape layout inspect                   [OPTIONS]
regshape layout validate                  [OPTIONS]
regshape layout push                      [OPTIONS]
```

`add`, `annotate`, `generate`, and `update` are subgroups of `layout`.
All groups and commands accept `--help` to show help and exit.
Missing required options and invalid option values are usage errors (exit 2).
The options for [`layout push`](layout-push.md#options) are documented separately.

## Diagnostic options

All commands listed above accept these options; place them after the command name.

| Option | Description |
| --- | --- |
| `--unsafe-urls` | Disable URL redaction in diagnostic output, including logs. **Can print live credentials and signed access tokens.** |
| `--telemetry-verbosity`, `-tv` | Set telemetry verbosity: `0` off, `1` normal, or `2` verbose |
| `--telemetry-format` | Select `text` or `json` telemetry output |
| `--metrics` | Display aggregate performance metrics |
| `--debug-calls` | Print request and response headers for each network call |
| `--time-scenarios` | Print execution time for multi-step workflows |
| `--time-methods` | Print execution time for individual method calls |

---

## Subcommands

### `layout inspect`

Inspect an explicit local OCI layout using the
[Software Development Kit (SDK) inspection API](../../docs/library/layout-inspection.md). Every reachable
index and manifest remains individually visible by default; config and layer/content nodes
are opaque locations, not decoded payloads. Inspection does not hash payloads,
verify signatures, extract files, contact registries or read credentials.
Provide a stable directory: bounded observations are not an atomic snapshot.

| Option | Short | Type | Default | Description |
| --- | --- | --- | --- | --- |
| `--path` | `-p` | path | required | Local layout directory; invalid roots fail through the SDK |
| `--json` | | flag | false | Emit the SDK's selected expanded or summary hierarchical JSON verbatim |
| `--summary` | | flag | false | Retain every index; condense eligible contiguous manifest runs using SDK classifications and counts |
| `--ascii` | | flag | false | Force ASCII connectors and reversible escapes for non-ASCII values; incompatible with `--json` |

```shell
regshape layout inspect -p ./my-image
regshape layout inspect --path ./my-image --json
regshape layout inspect -p ./my-image --ascii
regshape layout inspect -p ./my-image --summary
regshape layout inspect -p ./my-image --summary --json
regshape layout inspect -p ./my-image --summary --ascii
```

The default connected tree preserves full digests, filenames, annotation strings,
source descriptor positions/order and repeated occurrences. Descriptor platforms
and annotations stay under their containing document. Absent optional fields are
omitted; present empty collections remain visible. `schemaVersion` is a document
schema discriminator, not the OCI release number.

`--summary` consumes the [SDK summary](../../docs/library/layout-inspection.md#summarize_layout),
without additional filesystem reads or CLI classification/recounting. All indexes,
their own metadata and source descriptor blocks remain visible. Eligible contiguous
manifest runs become `Manifest group` nodes with category, optional artifact type,
source positions, exact reference/unique counts, layer-count distribution and stored
bytes. Mixed shapes show the complete histogram, never an unsupported "Each" claim.
Incomplete/unknown branches remain expanded with their errors.

Summary root labels are `Unique objects`, `Object references`, `Subject references`,
`Stored bytes` and `Statistics complete`. Storage counts distinct existing contained
digest addresses and stat sizes once; reference counts describe slots in distinct
parsed metadata documents, including repeated/missing targets. Subjects count
separately. Group storage totals are not additive when groups share content.
Incomplete results show observed totals and `Statistics complete: false`.
Even complete statistics do not verify digests, signatures or global referrer completeness.
Recognized tag-schema indexes show `Tag-schema association` with Tag/Source/Status
and either a full Digest or unresolved Algorithm/Prefix, never a guessed subject.

Text uses Unicode connectors when the output encoding supports them,
otherwise ASCII. Untrusted backslashes, control/format characters and Unicode
line/paragraph separators are escaped,
including in paths, keys and diagnostic messages; unencodable characters are never
replaced with `?`. Compact platform and non-string annotation values retain valid
JSON escaping, including surrogate pairs for unencodable non-BMP characters.
Terminal output uses cyan labels, default-foreground values,
gray connectors and bold type-colored headings. Redirected output, JSON and a
nonempty `NO_COLOR` suppress ANSI.

Heading colors are magenta for indexes, cyan for manifests/groups, yellow for
configs and blue for layers/content. Error labels are bold red but remain
explicit without color. There is no color-control or digest-shortening flag.

The shared `--time-scenarios` option reports one `layout inspect` timing through
library telemetry on stderr, including failed inspections, without modifying
tree/JSON stdout. `--telemetry-format json` selects a JSON telemetry event;
`--telemetry-verbosity 0` disables it. Scenario output honors stderr's encoding,
including strict ASCII, and uses the same controlled delivery-failure policy:
missing/failed stderr exits 1 without redirecting telemetry onto stdout or
retrying failed buffered writes at interpreter shutdown.

JSON is the SDK's two-space, ASCII-safe, newline-terminated
[version-1 expanded/summary schema](../layout/layout-inspect.schema.json), not legacy
`show` JSON. Raw logical values round-trip through standard JSON escaping.
Invalid roots and output-budget failures produce no stdout. Descendant failures
retain trustworthy partial output and repeat ordered diagnostics on stderr;
missing files remain distinct from unreadable/malformed objects.

| Exit | Meaning |
| --- | --- |
| 0 | Structurally complete inspection, including valid empty indexes/layer arrays |
| 1 | Invalid/unsupported root, partial inspection, traversal/output limit or write failure |
| 2 | Missing required arguments or incompatible flags |

Output is preflighted against the SDK result's byte budget before stdout is
written, including escapes, indentation, newlines and generated ANSI. A broken
pipe or other delivery failure still exits 1 and reports `OUTPUT_WRITE_FAILED`
when stderr is writable; interrupted delivery cannot promise complete output.
Already-reported buffered failures are protected from interpreter-shutdown
flush retries, preserving exit 1 without closing borrowed output streams.
The destination must use a stream character encoding; domain-name codecs
(`idna` and `punycode`) are rejected before stdout with `OUTPUT_WRITE_FAILED`
and exit 1.
The configured process-stream encoding is honored, including explicit ASCII;
Click does not automatically upgrade inspection output or diagnostics to UTF-8.
Missing or closed standard streams also fail with exit 1. Diagnostics are sent
only to writable stderr, never substituted onto stdout; absent streams remain absent.
There are no CLI budget overrides or automatic retries. For `LIMIT_REACHED`,
use a separately prepared smaller valid layout or the SDK with deliberately
reviewed named limits; do not modify the inspected original. For `OUTPUT_LIMIT`,
explicitly selecting `--summary` may fit the output budget; only the selected view
is preflighted, not expanded output first. Otherwise use a reviewed SDK
`max_output_bytes` increase. Summary never bypasses traversal limits or repairs
partial results. See the [pinned BusyBox/referrer walkthrough and recovery examples](../../docs/guides/inspect-oci-layout.md)
and the [`layout show` migration guidance](#migrating-from-layout-show).

---

### `layout init`

Initialise a new, empty OCI Image Layout directory.

Creates the `oci-layout` marker, `blobs/sha256/` directory, an empty
`index.json`, and the staging file `.regshape-stage.json`.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Directory path to initialise as an OCI Image Layout |
| `--json` | | flag | `false` | Output JSON |

#### Behaviour

On success, print the path of the initialised layout and exit 0.
If the directory is already initialised or a filesystem error occurs,
print the error message and exit 1.

#### Output (plain text)

```
Initialised OCI Image Layout at /path/to/layout
```

#### Output (`--json`)

```json
{
  "layout_path": "/path/to/layout"
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Layout initialised successfully |
| 1 | Layout already exists at the path, or I/O error |

#### Examples

```bash
regshape layout init --path ./my-image
```

---

## `layout add` subgroup

Commands under `layout add` add content to the layout's blob store and record
it in the staging file.

### `layout add layer`

Add a layer to the layout and stage it for inclusion in the manifest.

The command prepares the input file for staging. Use `--compress-format`
to force a compression format; when omitted, compression is auto-detected
from file magic bytes. The original file is never modified.

After writing, the command appends the layer descriptor — including any
`--annotation` values — to the staging file. Annotations can also be added
or changed later with `layout annotate layer`.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--file` | `-f` | path | required | Path to the layer file |
| `--compress-format` | | format | auto-detected | Force compression format; auto-detected from file magic bytes when omitted |
| `--media-type` | | string | inferred | Override the layer media type; derived from compression when omitted |
| `--annotation` | | key=value | `None` | Annotation to store on the layer descriptor; may be specified multiple times |
| `--json` | | flag | `false` | Output JSON |

#### Compression Detection

Compression is auto-detected from file magic bytes unless
`--compress-format` is supplied.

When compression is applied the user is informed before the blob is written:

```
Input file is not compressed. Compressing with gzip...
```

#### Media Type Inference

Resolved after any compression is applied:

| Resulting format | Proposed Media Type |
|-----------------|---------------------|
| gzip-compressed tar | `application/vnd.oci.image.layer.v1.tar+gzip` |
| zstd-compressed tar | `application/vnd.oci.image.layer.v1.tar+zstd` |
| uncompressed tar | `application/vnd.oci.image.layer.v1.tar` |
| unknown | no default; user must supply `--media-type` |

#### Interactive Prompting

If `--media-type` is not given:

```
Detected media type for layer.tar.gz:
  application/vnd.oci.image.layer.v1.tar+gzip
Accept? [Y/n]:
```

If the user types `n`, they are prompted to enter the media type manually:

```
Enter media type: _
```

#### Behaviour

Read `--file`, prepare the layer content, and store its descriptor and
annotations in the staging file. Print the staged descriptor and exit 0
on success; on error, print the message and exit 1.

#### Output (plain text)

```
Staged layer:
  digest: sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
    size: 1048576
    type: application/vnd.oci.image.layer.v1.tar+gzip
```

#### Output (`--json`)

```json
{
  "digest": "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "size": 1048576,
  "media_type": "application/vnd.oci.image.layer.v1.tar+gzip",
  "annotations": {}
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Layer staged successfully |
| 1 | Layout not found / not initialised, file not found, compression error, or I/O error |

#### Examples

```bash
# Already compressed: use as-is, confirm media type interactively
regshape layout add layer --path ./my-image --file ./layer.tar.gz

# Raw tar input
regshape layout add layer --path ./my-image --file ./layer.tar

# Raw tar: explicitly select zstd compression
regshape layout add layer \
  --path ./my-image \
  --file ./layer.tar \
  --compress-format zstd

# Add with layer annotations
regshape layout add layer \
  --path ./my-image \
  --file ./layer.tar.gz \
  --annotation org.opencontainers.image.created=2026-03-08 \
  --annotation com.example.layer.role=base

# Explicit media type, no interactive prompt
regshape layout add layer \
  --path ./my-image \
  --file ./layer.tar.gz \
  --media-type application/vnd.oci.image.layer.v1.tar+gzip
```

---

## `layout annotate` subgroup

Commands under `layout annotate` add or replace annotations after the initial
staging or generation step. Layer annotations update only the staging file;
manifest annotations re-generate the manifest blob (producing a new digest).

### `layout annotate layer`

Add or replace annotations on a staged layer descriptor.

Looks up the layer by its 0-based index (as shown by `layout status`) and
merges the provided annotations into the descriptor in the staging file.
The blob file itself is not changed — only the descriptor metadata is updated.

These annotations are embedded in the manifest's `layers` array when
`layout generate manifest` is called.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--index` | `-i` | integer | required | 0-based index of the staged layer to annotate (see `layout status`) |
| `--annotation` | | key=value | required (≥1) | Annotation to add; may be specified multiple times |
| `--replace` | | flag | `False` | Replace all existing annotations on this layer instead of merging |
| `--json` | | flag | `false` | Output JSON |

#### Behaviour

Check that `--index` identifies a staged layer, then merge the annotations
or replace them when `--replace` is supplied. Update the staging file
atomically and print the updated descriptor. Success exits 0;
errors print a message and exit 1.

#### Output (plain text)

```
Updated layer [0]:
  digest: sha256:e3b0...
    type: application/vnd.oci.image.layer.v1.tar+gzip
  annotations:
    org.opencontainers.image.created = 2026-03-08
```

#### Output (`--json`)

```json
{
  "index": 0,
  "digest": "sha256:e3b0...",
  "media_type": "application/vnd.oci.image.layer.v1.tar+gzip",
  "annotations": {
    "org.opencontainers.image.created": "2026-03-08"
  }
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Annotations updated in staging file |
| 1 | Layout or staging file not found, index out of range, or I/O error |

#### Examples

```bash
# Add an annotation to layer 0
regshape layout annotate layer \
  --path ./my-image \
  --index 0 \
  --annotation org.opencontainers.image.created=2026-03-08

# Replace all annotations on layer 1
regshape layout annotate layer \
  --path ./my-image \
  --index 1 \
  --annotation com.example.role=patches \
  --replace
```

---

### `layout annotate manifest`

Add or replace manifest-level annotations on the registered manifest.

Reads the manifest blob from the blob store, updates its `manifest.annotations`
field, re-serialises, writes a new manifest blob, and updates both `index.json`
and the staging file. Because the manifest is content-addressed, this produces
a new digest.

**Only available after `layout generate manifest` has been called.**

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--annotation` | | key=value | required (≥1) | Manifest-level annotation to add; may be specified multiple times |
| `--replace` | | flag | `False` | Replace all existing `manifest.annotations` instead of merging |
| `--json` | | flag | `false` | Output JSON |

#### Behaviour

Update the generated manifest's annotations and store a new manifest blob.
Remove the old manifest blob, then update its descriptor in `index.json`
and the staging file. Preserve the reference name and media type while
updating the digest and size. Print the updated descriptor and exit 0
on success; errors print a message and exit 1.

#### Output (plain text)

```
Updated manifest:
      digest: sha256:newdigest...
        size: 789
  media-type: application/vnd.oci.image.manifest.v1+json
    ref-name: latest
  annotations:
    org.opencontainers.image.version = 1.0.0
```

#### Output (`--json`)

```json
{
  "digest": "sha256:newdigest...",
  "size": 789,
  "media_type": "application/vnd.oci.image.manifest.v1+json",
  "ref_name": "latest",
  "annotations": {
    "org.opencontainers.image.version": "1.0.0",
    "org.opencontainers.image.ref.name": "latest"
  }
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Manifest updated; `index.json` reflects new digest |
| 1 | Manifest not yet generated, layout not initialised, or I/O error |

#### Examples

```bash
# Add version and creation-date annotations
regshape layout annotate manifest \
  --path ./my-image \
  --annotation org.opencontainers.image.version=1.0.0 \
  --annotation org.opencontainers.image.created=2026-03-08

# Replace all manifest annotations
regshape layout annotate manifest \
  --path ./my-image \
  --annotation org.opencontainers.image.title="My Image" \
  --replace
```

---

## `layout generate` subgroup

Commands under `layout generate` build OCI artifacts from staged content.

### `layout generate config`

Generate an OCI Image Config JSON from the staged layers.

Reads the layers from the staging file, builds a config JSON containing the
layer diff IDs, writes it to the blob store, and records the config descriptor
in the staging file.

If `--architecture` or `--os` are not provided, the command proposes sensible
defaults and asks for confirmation.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--architecture` | | string | `amd64` | Target CPU architecture (proposed as default; confirmed interactively if not given) |
| `--os` | | string | `linux` | Target operating system (proposed as default; confirmed interactively if not given) |
| `--media-type` | | string | `application/vnd.oci.image.config.v1+json` | Config media type; proposed as default and confirmed interactively if not given |
| `--annotation` | | key=value (multiple) | `None` | Annotation to add to the config descriptor |
| `--json` | | flag | `false` | Output JSON |

#### Interactive Prompting

If `--architecture` is not supplied:

```
Architecture [amd64]:
```

(User presses Enter to accept, or types an alternative.)

If `--os` is not supplied:

```
OS [linux]:
```

If `--media-type` is not supplied:

```
Config media type [application/vnd.oci.image.config.v1+json]:
```

#### Behaviour

Require staged layers. Resolve architecture, operating system, and media type
from the supplied options or interactive prompts, then generate and store
the config. Print its descriptor and exit 0 on success;
errors print a message and exit 1.

#### Output (plain text)

```
Generated config:
  digest: sha256:abc123...
    size: 234
    type: application/vnd.oci.image.config.v1+json
```

#### Output (`--json`)

```json
{
  "digest": "sha256:abc123...",
  "size": 234,
  "media_type": "application/vnd.oci.image.config.v1+json"
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Config generated and staged |
| 1 | No layers staged, layout not initialised, or I/O error |

#### Examples

```bash
# Interactive prompts for all fields
regshape layout generate config --path ./my-image

# Provide all fields explicitly (no prompts)
regshape layout generate config \
  --path ./my-image \
  --architecture arm64 \
  --os linux \
  --media-type application/vnd.oci.image.config.v1+json \
  --annotation org.opencontainers.image.version=1.0.0
```

---

### `layout generate manifest`

Generate an OCI Image Manifest from the staged config and layers, and
register it in `index.json`.

Reads the config descriptor and layer descriptors from the staging file,
builds a manifest JSON — including any `--annotation` values — writes it to
the blob store, and appends its descriptor to `index.json`.

If `--ref-name` or `--annotation` are not provided, the command prompts for
values (user may leave them blank to skip). To add or update manifest
annotations after generation, use `layout annotate manifest`.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--ref-name` | | string | `None` | Human-readable reference name (e.g. `latest`, `v1.2.3`); prompted if not given |
| `--media-type` | | string | `application/vnd.oci.image.manifest.v1+json` | Manifest media type; proposed as default and confirmed interactively if not given |
| `--annotation` | | key=value (multiple) | `None` | Annotations embedded in the manifest JSON |
| `--json` | | flag | `false` | Output JSON |

#### Interactive Prompting

If `--ref-name` is not supplied:

```
Reference name (e.g. latest) [skip]:
```

If `--media-type` is not supplied:

```
Manifest media type [application/vnd.oci.image.manifest.v1+json]:
```

If `--annotation` is not supplied:

```
Add manifest annotations? [y/N]:
```

If the user enters `y`, they are prompted for `key=value` pairs one at a
time; an empty line finishes input.

#### Behaviour

Require staged layers and a generated config; run `layout generate config`
first if the config is missing. Resolve the reference name, media type,
and annotations, then generate and register the manifest.
Print its descriptor and exit 0 on success;
errors print a message and exit 1.

#### Output (plain text)

```
Generated manifest:
      digest: sha256:def456...
        size: 742
  media-type: application/vnd.oci.image.manifest.v1+json
    ref-name: latest
```

#### Output (`--json`)

```json
{
  "digest": "sha256:def456...",
  "size": 742,
  "media_type": "application/vnd.oci.image.manifest.v1+json",
  "ref_name": "latest",
  "annotations": {
    "org.opencontainers.image.ref.name": "latest"
  }
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Manifest generated and registered in `index.json` |
| 1 | Config not yet generated, layout not initialised, or I/O error |

#### Examples

```bash
# Interactive prompts
regshape layout generate manifest --path ./my-image

# Explicit options
regshape layout generate manifest \
  --path ./my-image \
  --ref-name latest \
  --annotation org.opencontainers.image.version=1.0.0
```

---

## `layout update` subgroup

Commands under `layout update` modify previously generated artifacts in the
staging file, replacing the old blob and descriptor with a freshly generated one.

### `layout update config`

Re-generate the OCI Image Config with updated parameters.

Useful when you want to change the architecture, OS, or labels after an initial
`generate config` call, without re-starting the pipeline. The staging file is
updated with the new config descriptor. If a manifest has already been generated,
a warning is printed advising you to re-run `layout generate manifest`.

**Only available after `layout generate config` has been called.**

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an initialised OCI Image Layout |
| `--architecture` | | string | *(keep existing)* | New target CPU architecture; omit to keep current value |
| `--os` | | string | *(keep existing)* | New target OS; omit to keep current value |
| `--annotation` | | key=value | `None` | Annotation to merge into `config.Labels`; may be specified multiple times |
| `--replace-annotations` | | flag | `False` | Replace all existing `config.Labels` with the `--annotation` values |
| `--json` | | flag | `false` | Output JSON |

#### Behaviour

Require a previously generated config. Update only explicitly supplied fields,
store the new config blob, remove the old blob, and replace the staged config
descriptor. If a manifest has already been generated, warn that
`layout generate manifest` must be run again to reference the updated config.
Print the updated descriptor and exit 0 on success;
errors print a message and exit 1.

#### Output (plain text)

```
Updated config:
  digest: sha256:newcfg...
    size: 241
    type: application/vnd.oci.image.config.v1+json

Warning: a manifest has already been generated. Re-run 'layout generate manifest'
to reference the updated config.
```

#### Output (`--json`)

```json
{
  "digest": "sha256:newcfg...",
  "size": 241,
  "media_type": "application/vnd.oci.image.config.v1+json",
  "warning": "manifest already generated; re-run 'layout generate manifest'"
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Config updated in staging file |
| 1 | Config not yet generated, layout not initialised, or I/O error |

#### Examples

```bash
# Change only the architecture
regshape layout update config \
  --path ./my-image \
  --architecture arm64

# Add labels to the config
regshape layout update config \
  --path ./my-image \
  --annotation org.opencontainers.image.version=1.0.0 \
  --annotation org.opencontainers.image.vendor=Acme

# Replace all labels
regshape layout update config \
  --path ./my-image \
  --annotation org.opencontainers.image.title="My Image" \
  --replace-annotations
```

---

### `layout status`

Show the current staging state (staged layers, generated config, generated
manifest) from `.regshape-stage.json`.

Useful to check progress through the `add layer → generate config → generate manifest`
pipeline.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an OCI Image Layout |
| `--json` | | flag | `false` | Output JSON |

#### Behaviour

Print the staging state and exit 0 on success.
If the layout or staging file cannot be read, print the error message and exit 1.

#### Output (plain text)

```
Staging state for /path/to/layout:

  Layers (2):
    [0] sha256:e3b0c44... (1048576 bytes, application/vnd.oci.image.layer.v1.tar+gzip)
    [1] sha256:f5cd3d4... ( 524288 bytes, application/vnd.oci.image.layer.v1.tar+gzip)

  Config:
    sha256:abc123... (234 bytes, application/vnd.oci.image.config.v1+json)

  Manifest:
    sha256:def456... (742 bytes, application/vnd.oci.image.manifest.v1+json)
```

If config or manifest have not been generated yet, those fields show `(not yet generated)`.

#### Output (`--json`)

The raw contents of `.regshape-stage.json`:

```json
{
  "schema_version": 1,
  "layers": [
    {"digest": "sha256:e3b0c44...", "size": 1048576, "media_type": "application/vnd.oci.image.layer.v1.tar+gzip"},
    {"digest": "sha256:f5cd3d4...", "size": 524288,  "media_type": "application/vnd.oci.image.layer.v1.tar+gzip"}
  ],
  "config":   {"digest": "sha256:abc123...", "size": 234, "media_type": "application/vnd.oci.image.config.v1+json"},
  "manifest": {"digest": "sha256:def456...", "size": 742, "media_type": "application/vnd.oci.image.manifest.v1+json"}
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Status printed |
| 1 | Layout not found or staging file missing/malformed |

#### Examples

```bash
regshape layout status --path ./my-image
```

---

### `layout show`

Print the `index.json` of an OCI Image Layout. **Deprecated in 0.2; scheduled
for removal in 0.3.** Use [`layout inspect`](#layout-inspect) to explore the
content tree, or [read the original entry-point file](#migrating-from-layout-show)
when a script needs the old schema.

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Root directory of an OCI Image Layout |

#### Behaviour

1. On invocation, print exactly this plain warning to stderr, followed by LF:

   ```text
   Warning: 'layout show' is deprecated in 0.2 and will be removed in 0.3; use 'layout inspect'.
   ```

2. Read the layout's `index.json`.
3. Print the index as pretty-printed JSON and exit 0. Stdout
   remains unchanged; the warning never contaminates JSON.
4. On a layout or filesystem error, print the error to stderr and exit 1
   without JSON stdout. The warning precedes the error.

Help and argument-validation failures do not invoke the command and
therefore emit no runtime warning. `layout --help` marks `show` as deprecated;
`layout show --help` explains migration.
Existing options, including telemetry options,
remain unchanged; there is no `show --json` flag. The warning is readable without
color and is not suppressed by `NO_COLOR` or telemetry verbosity zero.

#### Output

Pretty-printed `index.json`:

```json
{
  "schemaVersion": 2,
  "mediaType": "application/vnd.oci.image.index.v1+json",
  "manifests": [
    {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:def456...",
      "size": 742,
      "annotations": {
        "org.opencontainers.image.ref.name": "latest"
      }
    }
  ]
}
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Existing path is not a valid layout, `index.json` malformed, or an I/O failure |
| 2 | Argument/option error, including a nonexistent `--path` |

#### Examples

```bash
regshape layout show --path ./my-image
```

#### Migrating from `layout show`

For human inspection, use `regshape layout inspect --path ./my-image`. For
machine-readable inspection, add `--json` to that command.
**The new JSON describes a hierarchical content graph, not the old
entry-point-only OCI Image Index schema.** `show` is not an alias for `inspect`;
scripts cannot simply substitute `inspect --json` and expect the same fields.

To read the original entry-point file without walking the graph:

```shell
cat ./my-image/index.json
# Optional: parse and pretty-print the entry-point JSON.
python -m json.tool ./my-image/index.json
```

Direct file reads do not perform layout validation and preserve source fields;
`cat` preserves source bytes rather than `show`'s normalized pretty-printing.
Only the CLI `show` command is deprecated.
See the [layout creation guide](../../docs/guides/create-oci-layout.md#viewing-the-index)
for this migration in the authoring workflow.

---

### `layout validate`

Validate an OCI layout. The default is the existing shallow check; use
`--recursive` to verify every reachable index, manifest, config, layer, and
explicit subject in a directory or supported gzip-tar archive. The recursive
path creates a private verified snapshot and does not modify the source.
It requires the [native storage/trust prerequisites](../../docs/guides/artifact-pull.md#before-you-start-supported-storage-and-trust).

#### Options

| Option | Short | Type | Default | Description |
|--------|-------|------|---------|-------------|
| `--path` | `-p` | path | required | Directory, or supported archive with `--recursive` |
| `--recursive` | | flag | false | Verify the complete graph, not just the shallow structure |
| `--no-progress` | | flag | false | Suppress interactive local progress; harmless in shallow mode |
| `--max-manifest-bytes` | | positive integer | 16777216 | Per-document/wrapper cap |
| `--max-objects` | | positive integer | 100000 | Unique content addresses |
| `--max-depth` | | positive integer | 64 | Root depth zero |
| `--max-total-bytes` | | positive integer | 1099511627776 | Unique content bytes |
| `--max-archive-bytes` | | positive integer | 2199023255552 | Expanded tar stream |
| `--max-archive-input-bytes` | | positive integer | 2199023255552 | Compressed gzip input |

Defaults in the table are the effective recursive policy. Supplying any limit
without `--recursive` is a usage error; archive input without it is rejected.
There is **no `--json` option** on `layout validate`.
The [diagnostic options](#diagnostic-options) remain available.

#### Behaviour

1. Perform shallow validation by default, or verify the complete graph
   from a private snapshot with `--recursive`.
2. Recursive validation renders local copy/hash/archive work on terminal
   stderr, with `Validating`/`Completed` object states. `--no-progress`,
   `--telemetry-format json` and nonterminal stderr suppress all live progress,
   not validation or requested telemetry/logs. Redirected stdout alone does
   not suppress terminal stderr. Shallow validation shows no live progress.
   Copying may show `Copying` before acceptance; copy success never
   means `Completed`. Copy history and a later acceptance row may share
   the same ordinal.
   See [captured rows and controls](../../docs/library/validation-progress.md#terminal-rows-and-controls)
   for scoped phase colors, neutral bytes, monochrome and compact forms.
3. Print the success message and exit 0 only after snapshot and display cleanup.
   A passed object does not establish whole-command success.
4. On validation, archive, budget, or filesystem failure, print the error and
   exit 1. Recursive validation rejects incomplete markers, missing/corrupt
   objects, unsafe paths/archives, unsupported required documents, and exhausted
   budgets; it does not fetch missing content.

Progress and output failures propagate without replacing an underlying
operation error, including failures during display cleanup.

Recursive validation copies content into private temporary storage and hashes
the snapshot; archive input additionally needs an expanded-tar spool before
copying/hashing. It is not metadata-only inspection. A static counter reports
last observed work, not a heartbeat or proof of deadlock. Allow interruption
and cleanup to unwind before retrying or inspecting retained storage; never
delete another invocation's staging. See
[costs and safe recovery](../../docs/library/validation-progress.md#cost-troubleshooting-and-recovery).
This local command has no `--request-report` option and collects no network
request report. Transfer commands such as `artifact pull` opt into reports
separately; progress itself requires neither reports nor telemetry.

#### Output (plain text)

Success:
```
Layout at /path/to/layout is valid.
```

Failure (example):
```
Error: blob sha256:deadbeef... referenced by index.json does not exist
```

#### Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Selected validation mode succeeded; only recursive mode establishes full closure integrity |
| 1 | Validation, archive, budget, or filesystem failure |
| 2 | Invalid command usage, including limits without `--recursive` |

#### Examples

```bash
regshape layout validate --path ./my-image
regshape layout validate --path ./downloaded-layout --recursive
regshape layout validate --path ./downloaded.tar.gz --recursive --max-depth 64
regshape layout validate --path ./downloaded.tar.gz --recursive --no-progress
```

---

## End-to-End Example

Build an OCI Image Layout for a two-layer container image:

```bash
# 1. Initialise the layout
regshape layout init --path ./my-image

# 2. Add the base layer, explicitly selecting gzip compression
regshape layout add layer \
  --path ./my-image \
  --file ./rootfs.tar \
  --compress-format gzip \
  --annotation com.example.layer.role=base
# → "Input file is not compressed. Compressing with gzip..."
# → "Accept media type application/vnd.oci.image.layer.v1.tar+gzip? [Y/n]:" → Y

# 3. Add a second layer (already gzip — used as-is)
regshape layout add layer \
  --path ./my-image \
  --file ./patches.tar.gz

# 4. Add annotations to layer 1 after the fact
regshape layout annotate layer \
  --path ./my-image \
  --index 1 \
  --annotation com.example.layer.role=patches

# 5. Check staging state
regshape layout status --path ./my-image

# 6. Generate the image config
regshape layout generate config \
  --path ./my-image \
  --architecture amd64 \
  --os linux

# 7. (Optional) Modify the config to correct the architecture
regshape layout update config \
  --path ./my-image \
  --architecture arm64

# 8. Generate the manifest and register in index.json
regshape layout generate manifest \
  --path ./my-image \
  --ref-name latest \
  --annotation org.opencontainers.image.version=1.0.0

# 9. (Optional) Add more manifest annotations after the fact
regshape layout annotate manifest \
  --path ./my-image \
  --annotation org.opencontainers.image.created=2026-03-08

# 10. Show the final index.json
regshape layout show --path ./my-image

# 11. Validate the layout
regshape layout validate --path ./my-image
```

---

## Error Messages

| Scenario | Message |
|----------|---------|
| `--path` already initialised | `Error: <path> is already an OCI Image Layout` |
| `--path` not an initialised layout | `Error: <path> is not an OCI Image Layout (missing oci-layout file)` |
| `--file` not found | `Error: File not found: <path>` |
| Unknown extension, no `--media-type` given | `Error: cannot infer media type for '<ext>'; use --media-type` |
| Compression error | `Error: failed to compress <path>: <reason>` |
| Layer index out of range | `Error: layer index <N> out of range (staged layers: <count>)` |
| No layers staged | `Error: no layers have been staged; run 'layout add layer' first` |
| Config not yet generated | `Error: config not generated; run 'layout generate config' first` |
| Manifest not yet generated | `Error: manifest not generated; run 'layout generate manifest' first` |
| `index.json` malformed | `Error: index.json at <path> is not a valid OCI Image Index` |
| Blob digest mismatch | `Error: digest mismatch for <digest>: expected <expected>, got <actual>` |
| Missing blob during validate | `Error: blob <digest> referenced by <manifest-digest> does not exist` |

