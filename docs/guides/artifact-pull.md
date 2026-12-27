# Download, verify, and republish a complete artifact

<!-- doc-type: how-to -->

Use this workflow to keep a byte-preserving, all-platform copy of an Open
Container Initiative (OCI) artifact and publish it to another repository.
It describes the development implementation targeting **0.2**, not a released
package promise. Check `regshape artifact pull --help` in your installation.
See the [command reference](../../specs/cli/artifact.md) and
[Python application programming interface (API)](../../specs/operations/artifacts.md)
for exact options, types, budgets, and return values.

## Before you start: supported storage and trust

**Linux and macOS only, on filesystems supporting the required native operations.
Windows is unsupported and fails closed before credentials or registry access.**
Passing platform tests is not certification of every operating system,
filesystem, mount, or access-control configuration.

- Use Python 3.10–3.12 for the tested development configurations. No Docker
  daemon is needed. Use a registry/repository you may read, and a test destination
  you may write. Authenticate through [registry login](../../specs/cli/auth.md),
  not credentials embedded in a reference or command.
- Use an existing writable parent and a **new** destination. Files, empty
  directories, and symlinks already at the destination are errors. There is no
  overwrite, merge, or resume mode.
- Paths must have no symlink components, parent (`..`) components, or special
  files. On macOS, use the actual `/private/...` path rather than a `/var` or
  `/tmp` symlink alias where applicable. Do not normalize an untrusted path to
  bypass a rejected component; select and inspect a safe parent instead.
- The output parent and the system temporary parent used for verification/push
  must meet the [private-namespace policy](../../specs/operations/artifacts.md#safe-storage-and-snapshot-consumers).
  Retained ancestors must be root/effective-user owned and deny group/other
  writes, except protected sticky ancestors. Linux extended access/default
  access-control lists (ACLs) and macOS allow ACL entries are rejected;
  deny-only macOS ACLs are permitted. Unknown ACL policy fails closed.
- **Trust boundary:** exclude hostile processes with the same user identifier
  (UID) and privileged/root access to the private namespace **and its bootstrap
  parent**, from initial acquisition until all children close. Mode `0700`,
  random names, and ACL checks do not isolate those actors or detect their
  presence. Use an isolated identity/environment, or do not run the operation,
  if you cannot satisfy this precondition.
- Native no-replace rename support is required: Linux
  `renameat2(RENAME_NOREPLACE)` or macOS `renameatx_np(RENAME_EXCL)`, plus
  handle-relative/no-follow operations. A private probe checks the filesystem
  before registry access. Archive publication additionally requires an exclusive
  hard link on the output filesystem. Unsupported/cross-device operations fail;
  there is no overwrite, pathname-copy, or ordinary-rename fallback.
- Budget disk space: let **U** be unique uncompressed stored object bytes,
  **C** the compressed layout archive, and **T** its expanded tar stream.
  Directory pull needs approximately U; archive creation peaks at U+C;
  directory validation/push needs a separate U snapshot; archive import peaks
  at T+U, in addition to the existing input archive. Allow bounded metadata
  and filesystem overhead too. Default limits are policies, not reserved space.

All platforms and explicit subjects can increase transfer/storage cost.
Hashes establish byte integrity, not publisher identity or signature trust.
Payloads may contain sensitive data; use appropriate filesystem encryption.
Do not put secrets or signed download URLs in examples, logs, or issue reports.
This feature does not add payload previews or signed-URL diagnostics.

## 1. Select the root and a new output

Replace the example registry/repository/tag with an accessible artifact.
The following shell commands are templates for an authorized registry; they
are **not** a live public demo. For an executable network-free example, jump to
[Try the workflow without a registry](#try-the-workflow-without-a-registry).

```bash
ARTIFACT='registry.example/team/package:stable'
regshape artifact pull --artifact "$ARTIFACT" --output ./package-layout
```

The existing current directory must satisfy the prerequisites. Do not run
`layout init` first: pull creates the complete output itself.

| Source | Root received | What is copied |
| --- | --- | --- |
| `registry/repo:tag` | Simple manifest | That manifest, config, layers/content, and explicit subject closure |
| `registry/repo@digest` | Simple manifest | The pinned manifest and the same complete closure |
| `registry/repo:tag` | Index | The selected index, all nested indexes/platforms, manifests, blobs, and explicit subjects |
| `registry/repo@digest` | Index | The pinned index and the same all-platform closure |

Use a full real digest (`sha256:` plus 64 lowercase hexadecimal characters,
or `sha512:` plus 128). To pin a later copy, use `resolved_reference` from a
successful result as `--artifact`, with a different new output path.

The root is fetched **once**, without a resolution HEAD request or progress-only
refetch (existing authentication/request retries are separate). A tag is a
snapshot of that received root: if it changes remotely mid-operation, descendants
are still fetched by the selected digests. There is no platform selection.

Original manifest/index bytes, unknown fields, annotations, and descriptor
edges remain unchanged. Every edge is validated, but each unique content address
is downloaded/stored once. Config shared as a layer still has one object row.
Explicit `subject` descriptors are followed recursively in the same repository,
subject first; **reverse referrers discovery is not performed**. Attached
signatures not explicitly reachable are not automatically copied. Descriptor
URLs are retained but never fetched directly: externally available-only required
content fails. Valid embedded descriptor data is verified and stored locally.

### Control parallel acquisition

Supported clients default to four pooled request slots and one full stream per
blob (C=4/W=1). This is one **per-invocation** cap across object, range,
authentication and redirect requests, not a machine-wide limit or C times W.
Documents are discovered serially and all unique graph/byte limits are
reserved before independent blobs overlap. For eligible blobs at least four
times the range size, opt into parallel byte ranges:

```bash
regshape artifact pull -a "$ARTIFACT" -o ./parallel-layout \
  --concurrency 4 --ranges-per-blob 2 --range-size 8388608 --download-retries 3
```

Object and range requests share the same four-slot cap; range scratch is bounded
by concurrency times range size, in addition to stored artifact bytes. Scratch
defaults to the private artifact staging namespace; `--scratch-dir` selects an
existing caller-trusted root instead. Pooled retries default to three, including
429 throttling; `--download-retries 0` disables them.
Retries belong to each request, not the artifact as a whole; committed full
streams cannot replay. A memory-backed scratch root uses RAM, and ranges add
spool writes/reads in addition to saved artifact I/O. With the default range
size, eligible blobs start at 32 MiB. Ranges and strong ETags are optional
registry/storage capabilities; valid limitations select one full-stream
fallback per blob, while malformed data or digest mismatch fails.
HTTP ranges are not in-order OCI chunked uploads.

Use `--sequential` for one-at-a-time acquisition on pooled transport; do not
combine it with explicit concurrency/range ceilings. For genuine rollback,
use `--legacy-transport` alone, without explicit pooled scheduling, retry or
scratch controls. SDK custom clients without a safe fork keep their original
serial path when options are omitted; explicit unsupported pooled requests fail
before effects. See [download policy](../library/downloads.md).

If an ETag changes, the affected blob may restart as a full stream. One bounded
warning is emitted after the entire result/error and cleanup, counting unique
affected blobs rather than repeated references. This remains active when
progress is disabled and leaves stdout/JSON unchanged. Rotation alone is not
corruption; success requires a clean fallback matching the original digest/size.
Discarded attempts can increase received bytes. The warning uses plain stderr
at normal verbosity, including with `--json`, nonterminal stderr and `NO_COLOR`;
failure wording says the operation did not complete.

For scratch/tmpfs budgeting, exact warning text, retry configuration precedence,
SDK examples and 429 recovery, follow the
[parallel-download guide](parallel-downloads.md). Its cancellation guidance
includes the unbounded join latency possible with trickling peers.

## 2. Choose directory or archive

Directory (`--format oci`, the default) produces this organization. Angle-bracket
names illustrate full hexadecimal digest filenames, not literal file names:

```text
package-layout/
  oci-layout                  layout version 1.0.0
  index.json                  generated wrapper: one original-root descriptor
  blobs/
    sha256/
      <root-index-hex>         original index bytes, if the root is an index
      <nested-index-hex>       original nested index, when present
      <manifest-hex>           original manifest bytes
      <subject-hex>            explicitly referenced document, when present
      <config-hex>             config blob, even for non-image content
      <layer-hex>              original layer/content; never unpacked
    sha512/
      <hex>                   when a SHA-512 address is referenced
```

The local `index.json` is **not the original index**. It wraps even a simple
manifest. For tag sources its root descriptor gains
`org.opencontainers.image.ref.name`; digest sources, including a tag combined with
a digest, get no tag.
The wrapper is never pushed as the artifact root.

For a single portable file:

```bash
regshape artifact pull -a "$ARTIFACT" -o ./package.tar.gz --format oci-tar-gzip
```

The archive has `oci-layout`, `index.json`, and `blobs/...` **at its root**, not
inside `package-layout/`. It holds exactly the same verified closure. Existing
compressed layers remain untouched; neither format extracts payloads or produces
a root filesystem. Filename suffixes do not choose a format.

The supported archive profile is one gzip member with a Portable Operating
System Interface (POSIX) tar stream: regular layout files and optional allowed
directories; bounded per-file `path`, `size`, and finite decimal `mtime`
extensions only. Header/trailer cyclic redundancy checks (CRC), lengths,
checksums, padding/end markers, and all independent input/metadata budgets are
checked. Concatenated gzip members or trailing bytes, links, traversal,
duplicates, sparse/special files, global/GNU extensions, unknown attributes,
and unreferenced archive content are rejected. Arbitrary tar archives are not
supported. See [archive validation details](../../specs/operations/artifacts.md#archive-reader-and-reusable-source-selection).

## 3. Verify offline and use bounded automation

```bash
regshape layout validate --path ./package-layout --recursive
regshape layout validate --path ./package.tar.gz --recursive
```

Exit zero plus `Layout at <path> is valid.` means strict recursive verification succeeded
for that snapshot. It validates every reachable digest/size, including configs
and explicit subjects. Default validation without `--recursive` remains shallow;
archives and explicitly supplied limits require recursive mode. Validation
creates private temporary storage but does not modify the source.

Set independent positive budgets to fit your environment. For example, this
allows 1 GiB of unique content (one gibibyte is 1,073,741,824 bytes):

```bash
regshape artifact pull -a "$ARTIFACT" -o ./bounded-layout \
  --max-manifest-bytes 16777216 --max-objects 100000 --max-depth 64 \
  --max-total-bytes 1073741824 --max-archive-bytes 2147483648 \
  --max-archive-input-bytes 2147483648 --json
```

Those same six limit flags work on recursive validation and push/dry-run.
Raising one does not raise another. Further library-only limits protect graph
edges, JSON nesting, the layout marker, gzip headers, archive entries, and
extension metadata; see [all budgets](../../specs/operations/artifacts.md#limits).

`--json` emits one final JavaScript Object Notation (JSON) success record on
standard output (stdout), without animation. `--no-progress` suppresses animation
but keeps the human summary. Nonterminal standard error (stderr) and JSON
telemetry also suppress all object/local-phase rows. No terminal controls enter
stdout. Check exit status before accepting any result: stdout is written only
after publication, display/scenario diagnostics, and owned log close.

## 4. Plan, then publish to a registry

Choose a destination you are authorized to modify. An explicit tag **replaces
that remote tag**, without compare-and-swap protection.

```bash
DEST='registry.example/dest:copy'
regshape layout push --path ./package-layout --artifact "$DEST" --dry-run --json
regshape layout push --path ./package-layout --artifact "$DEST" --json
```

The archive is accepted directly; do not extract it first:

```bash
regshape layout push --path ./package.tar.gz --artifact "$DEST" --dry-run
regshape layout push --path ./package.tar.gz --artifact "$DEST" --chunked --no-progress
```

Dry-run performs the same strict local snapshot and tag planning, but constructs
no registry client, calls no credential helper, and makes no network requests.
It describes intended operations, not successful writes or known remote blobs.

An override requires **one top-level root**; an index with many descendants
qualifies. Without a tag (`--artifact registry.example/dest`), each root uses its
wrapper ref-name annotation, or its digest when untagged. It never invents
`latest`. A digest-qualified **destination** is invalid; to publish only by
digest, pull a digest source and use an untagged destination. Tags must match
ASCII `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}`. Even overridden source annotations
are validated before credentials/uploads.

Push uploads unique blobs first, then acknowledges children and explicit
subjects by digest before their parents. Final root references come last;
a root also used as a child gets its digest publication before its final tag
alias. Confirmed existing blobs may be skipped; only a genuine 404 permits a
missing-blob upload. `--force` bypasses existence checks.

An acknowledged push preserves the root digest and original document bytes.
Verify the destination explicitly by pulling its tag to a new output and
comparing `root.digest` with the original result, then recursively validating it.
See [push results and failure boundaries](../../specs/cli/layout-push.md).

## Progress: captured screens, not an overall percentage

These are wide-terminal captures using the repository's
[nested/shared fixture](../../src/regshape/tests/artifact_fixtures.py) and
[command terminal harness](../../src/regshape/tests/test_artifact_pull_cli.py).
Digests are shortened **display labels**, not runnable inputs. The fixture
contains opaque payloads, not an executable image.

The initial root row is upgraded in place when its kind/digest becomes known:

```text
Manifest 1          -                       [----■---------------]                  0 B / ?  Preparing
```

Successive snapshots of the same tiny config row include:

```text
Blob 1 (config)     sha256:99c78239400e...  [--------------------]               0 B / 25 B  Downloading
Blob 1 (config)     sha256:99c78239400e...  [■■■■■■■■■■■■■■■■■■■■]              25 B / 25 B  Verifying
Blob 1 (config)     sha256:99c78239400e...  [■■■■■■■■■■■■■■■■■■■■]              25 B / 25 B  Received
Blob 1 (config)     sha256:99c78239400e...  [■■■■■■■■■■■■■■■■■■■■]              25 B / 25 B  Downloaded
Blob 1 (config)     sha256:99c78239400e...  [--------------------]              25 B / 25 B  Validating
Blob 1 (config)     sha256:99c78239400e...  [■■■■■■■■■■■■■■■■■■■■]              25 B / 25 B  Completed
```

These are overwritten states, not six retained rows. The local-validation bar
resets while the received-byte count stays fixed. Blob transport can also
verify before its Received event; graph/storage verification is still required.
Receipt or 100% transferred is not stored success. No artificial delay is added
for the 25-byte config. Routine redraws are throttled, so very short states need
not be visibly distinct on every terminal.

Final archive screen, with one row per unique object (numeric history order
within each kind; active completion timing can vary):

```text
Index 1             sha256:43ba918cc708...  [■■■■■■■■■■■■■■■■■■■■]            974 B / 974 B  Completed
Index 2             sha256:b572bf153499...  [■■■■■■■■■■■■■■■■■■■■]            183 B / 183 B  Completed
Index 3             sha256:e169cf10b886...  [■■■■■■■■■■■■■■■■■■■■]            586 B / 586 B  Completed
Manifest 1          sha256:6ffc2b1d3ab2...  [■■■■■■■■■■■■■■■■■■■■]            736 B / 736 B  Completed
Manifest 2          sha256:4f8254f069e3...  [■■■■■■■■■■■■■■■■■■■■]            724 B / 724 B  Completed
Blob 1 (config)     sha256:99c78239400e...  [■■■■■■■■■■■■■■■■■■■■]              25 B / 25 B  Completed
Blob 2 (layer)      sha256:59e5ca540bed...  [■■■■■■■■■■■■■■■■■■■■]              32 B / 32 B  Completed
Packaging OCI archive ... done
Finalizing local artifact ... done
```

Index 2 is the explicit subject; Index 3 is nested. Shared references reuse
five edges, not five more transfers. The directory variant has only
`Finalizing local artifact`, not `Packaging OCI archive`. These local phases
are separate from network throughput; stored objects alone do not mean the
local artifact is finalized.

The [renderer fixtures](../../src/regshape/tests/test_artifact_pull_cli.py)
exercise unknown totals, local sources, cancellation, and failure.
Unknown totals display `received / ?` and a moving indeterminate cell, with no
percentage or remaining-time estimate. Embedded/local rows show
`Stored (embedded)` or `Stored (local)` before local acceptance, then `Completed`,
without network rates; duplicates do not create fake skipped rows. Each bar has
exactly 20 cells. Object keywords/roles/digests keep their kind colors; only
scoped bars/statuses use phase colors (cyan receipt, yellow local work, green
acceptance, red failure). Byte counts, numbers and padding stay neutral.
Manifest-cyan/config-yellow can overlap the phase colors; read the trailing
word and local bar reset, not just color. A non-empty
`NO_COLOR` disables styles without changing visible column positions, and
incompatible encodings use `=`/`-` instead of `■`/`-`.
The bounded live view prioritizes active work, rotating oversubscribed rows.
Later accepted objects may wait for earlier ordinals before scrolling, without
blocking downloads/validation. During object work there is no permanent
summary/header/footer; summary-only preparation/packing uses an activity line.
Recursive `layout validate` uses the same local progress for directories and
archives; `--no-progress` disables it without changing validation or stdout.
Result JSON, structured JSON telemetry and nonterminal stderr suppress pull
progress too. Redirecting stdout alone does not suppress terminal stderr.
See [download columns and compact-terminal behavior](live-transfer-progress.md#read-aligned-download-rows).
The [validation-progress reference](../library/validation-progress.md#terminal-rows-and-controls)
adds captured monochrome, full-work failure, ASCII and narrow
`Validate`/`Done`/`Copying` frames and the SDK-owned acceptance rules.
Final stdout field order and the full result schema are in the
[command reference](../../specs/cli/artifact.md#completed-output).

The current pooled simple-root missing-config capture retains an already
`Completed` manifest and a `Failed` config row, then emits the Hypertext Transfer
Protocol (HTTP) 404 error. These are the affected-object/diagnostic excerpts:

```text
Manifest 1          sha256:8787b60a8035...  [■■■■■■■■■■■■■■■■■■■■]            543 B / 543 B  Completed
Blob 1 (config)     sha256:023288e5045e...  [--------------------]               0 B / 19 B  Failed
Error [registry.example/source:moving]: Blob not found : HTTP 404
```

The earlier accepted manifest does not reopen or establish whole-command success.
Other pending blobs can show `Cancelled`, and the final validation summary
reports failure. Cancellation at the same mocked request boundary instead
retains a `Cancelled` config row and the accepted manifest, followed by:

```text
Aborted!
```

Both invocations exited 1, wrote no stdout, and left no output in the owned
temporary parent. Those are fixture observations, not a promise that cleanup
can always succeed. A final cancellation frame requires a usable output sink
and control returning outside an observer call. Failed/interrupted sinks are
not redrawn; forced termination cannot guarantee a final frame or cleanup.

## Failure, recovery, and migration

| Situation | What to do |
| --- | --- |
| Unsupported native operation, unsafe parent/ACL, Windows | Use a supported Linux/macOS environment meeting the trust contract; do not disable safety checks. |
| Existing output | Choose a new `--output` path. Preflight leaves the existing destination unchanged, opens no telemetry log, and performs no credential lookup or downloads. Overwrite and resume are unsupported. |
| Missing/corrupt object, invalid source/tag, exhausted budget | Fix the source or deliberately adjust the named budget; retry to a new destination. A partial graph is not success. |
| HTTP 429 / retry exhaustion | Wait for quota, reduce `--concurrency`/`--ranges-per-blob` or use pooled `--sequential`, and deliberately choose `--download-retries N`. Do not bypass integrity checks. |
| Missing range metadata or ETag-change warning | Check the selected strategy/final outcome, not just transferred bytes; a safe full fallback can succeed only after digest/size verification. See [fallback recovery](parallel-downloads.md#4-handle-capability-fallback-and-retries). |
| Scratch disk/memory pressure | Budget C*R on top of output staging/archive costs. Use trusted disk scratch or reduce C/R; tmpfs uses memory and verify-only ranges still spool. |
| Cancellation or handled failure before publication | Active row fails/cancels; no success JSON. Owned incomplete storage is cleaned when safe. Keyboard interruption retains `Aborted!` behavior. |
| Cleanup failure, replacement race, or process kill | Inspect the reported retained path. Do not blindly remove `.regshape-*` paths or another process's data; automatic takeover is not supported. |
| Summary/diagnostic/log failure **after publication** | Exit is nonzero, but complete output is retained. Verify that output before retrying; failure is not proof that the destination is absent. |
| Partial push | Previously uploaded blobs/documents remain; no rollback deletes them. Correct the failure, inspect remote state, and explicitly retry. |
| Lost response to final root PUT | Outcome is uncertain: the tag may have changed remotely. Verify destination identity before retrying; do not assume unchanged state. |

Repeating a successful pull with the same output path exits 1. For example,
when `/safe/package-layout` already exists, the diagnostic is:

```text
Error: Artifact destination already exists: '/safe/package-layout'
Existing content was not modified. Choose a new --output path.
Artifact pulls do not support overwrite or resume.
```

Keep the existing copy and retry with a different, absent destination under a
safe parent, for example `--output ./package-layout-copy`. The diagnostic quotes
the absolute path and escapes control characters so filenames cannot inject
terminal controls or extra diagnostic lines. This applies to
directory and archive output, including with `--json` (no success record is
emitted). Nothing is automatically deleted, merged, overwritten, or resumed.
The unchanged-content statement describes this preflight rejection, not every
failure after transfer or publication.

Recursive validation needs a private copy and hashing even for an already
downloaded layout. Archive input can peak at expanded tar plus copied content;
archive output rehashes content while packing. Progress does not add payload
rescans, but does not remove these integrity costs. A stationary counter is
last-observed work, not proof of deadlock; check disk/storage health and allow
safe interruption/cleanup. Do not repair corruption in another invocation's
owned staging. Fix/refetch the source and retry to a new destination.
See [validation cost and recovery boundaries](../library/validation-progress.md#cost-troubleshooting-and-recovery).

If you use `--log-file`, select a path distinct from `--output`. An initially
absent shared path (including equivalent spellings) is a usage error, rejected
before telemetry creates either entry. Existing destinations are still rejected
by preflight first.

Readers must wait for successful completion and validate the output. Directory
installation is no-replace, but there is **no atomic whole-directory visibility
guarantee**. Recursive validation/push reject `.regshape-incomplete`. After
publication, the output is caller-owned; later modification is outside the
operation's safety guarantee. Publication is not `fsync`-backed crash durability:
host crash or power loss can lose or damage even successfully published output.

For development builds containing this change, push now always performs strict
recursive validation. Previously accepted incomplete, malformed, or
size-inconsistent layouts fail before upload. Invalid ref-name annotations and
digest destinations also fail before credentials, even when a valid tag override
is supplied. Valid flat layouts retain their result keys and callback semantics;
directory authoring extras are ignored, while archive extras are rejected.

Standalone `manifest get` still retrieves one parsed/raw/selected document,
and `blob get` still retrieves a selected digest; their overwrite/output/progress
semantics have **not** become complete-artifact semantics. Separate config or
layer-position downloads are available through the
[component workflow](artifact-components.md) in development builds targeting 0.2.
They require a new file, a simple manifest and a registry-resident selected
blob; unlike full pull, embedded descriptor data is not a fallback.
Full pull includes those blobs but adds no
`--part`, `--raw`, `--platform`, or component selector.
No release or package-version change is implied by these docs.
Cancellation stops scheduling before joining active readers. Socket-inactivity
timeouts do not bound elapsed read time; a continuously trickling peer can delay
cleanup indefinitely. Do not remove scratch or staging while it is still owned.

## Try the workflow without a registry

Run this Python block from a repository checkout with development dependencies,
using `PYTHONPATH=src python3` (paste it into that interpreter, or pass it on
standard input). It uses the existing **test-only** fake store, not a public
library fixture. No sockets or credential lookup occur. Native filesystem
operations are real and still require the prerequisites above.

The code exercises actual command-line interface (CLI) pull/validate/push and
library pull for both directory/archive formats. Assertions verify every stored
byte and destination root; temporary output is removed when the block exits.
Only the known temporary parent is canonicalized for macOS aliases.

```python
"""Network-free command/library round trips through the delivered operations."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from click.testing import CliRunner
from regshape.cli.main import regshape
from regshape.libs.artifacts import (
    ArtifactFormat, ArtifactLimits, preflight_artifact_pull, pull_artifact,
)
from regshape.libs.layout.operations import push_layout, validate_layout
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.tests.artifact_fixtures import address, nested_registry
from regshape.tests.test_artifact_push import ObjectRegistry

_, root, objects = nested_registry()
runner = CliRunner()
with TemporaryDirectory() as temporary:
    parent = Path(temporary).resolve()
    for output_format in ArtifactFormat:
        store = ObjectRegistry(root, objects)
        output = parent / output_format.value
        with (
            patch("regshape.libs.transport.client.resolve_credentials",
                  return_value=(None, None)),
            patch("requests.request", side_effect=store.respond) as send,
            patch("requests.Session.request", side_effect=send),
        ):
            pulled = runner.invoke(regshape, [
                "artifact", "pull", "-a", "registry.example/source:moving",
                "-o", str(output), "--format", output_format.value, "--json",
            ])
            assert pulled.exit_code == 0, pulled.output
            data = json.loads(pulled.stdout)
            assert data["root"]["digest"] == address(root)
            assert data["bytes_stored"] == sum(map(len, objects.values()))
            assert "\x1b" not in pulled.stdout
            checked = runner.invoke(regshape, [
                "layout", "validate", "--path", str(output), "--recursive",
            ])
            assert checked.exit_code == 0, checked.output
            planned = runner.invoke(regshape, [
                "layout", "push", "--path", str(output),
                "--artifact", "registry.example/dest:copy", "--dry-run", "--json",
            ])
            assert planned.exit_code == 0, planned.output
            assert not store.objects
            pushed = runner.invoke(regshape, [
                "layout", "push", "--path", str(output),
                "--artifact", "registry.example/dest:copy", "--json",
            ])
            assert pushed.exit_code == 0, pushed.output
            assert store.references["copy"] == address(root)
            assert store.objects == objects

            events, phases = [], []
            library_output = parent / (output_format.value + "-library")
            limits = ArtifactLimits(max_total_bytes=1024**3)
            preflight_artifact_pull(
                "registry.example", "source", address(root), library_output,
                output_format=output_format, limits=limits,
            )
            client = RegistryClient(TransportConfig(registry="registry.example"))
            result = pull_artifact(
                client, "source", address(root), library_output,
                output_format=output_format, limits=limits,
                progress_callback=events.append, phase_callback=phases.append,
            )
            assert result.root.digest == address(root)
            assert not result.root.annotations  # Digest source: no invented tag.
            validate_layout(str(library_output), recursive=True, limits=limits)
            published = push_layout(
                str(library_output), client, "dest", limits=limits,
            )
            assert published.manifests_pushed > 0
            assert store.references[address(root)] == address(root)
            assert store.objects == objects
            assert events and phases
```

This proves the synthetic closures under the local test environment, not
interoperability or performance with every live registry. The existing
[four-case command tests](../../src/regshape/tests/test_artifact_pull_cli.py#L157)
add simple/index × tag/digest × directory/archive coverage and a pull-back check.
