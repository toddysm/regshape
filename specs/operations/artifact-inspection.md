# Artifact metadata inspection, filtering and selective pull

<!-- doc-type: concept -->

- Status: agreed design undergoing formal review and validation before the
  owner-authorized merge; not implemented. Runtime build requires separate authorization.
- Feature: [#291](https://github.com/toddysm/regshape/issues/291).
- Formal design publication: [#334](https://github.com/toddysm/regshape/issues/334).
- Discussion sources: [#331](https://github.com/toddysm/regshape/issues/331),
  [#332](https://github.com/toddysm/regshape/issues/332) and the
  [owner-requested empty-bracket clarification](https://github.com/toddysm/regshape/issues/332#issuecomment-7640813570).
- Target: [0.2 milestone](https://github.com/toddysm/regshape/milestone/1);
  milestone membership is not release availability.
- Format: combined product requirements and engineering design.
- Baseline: [main e39c224](https://github.com/toddysm/regshape/commit/e39c224e6fd8c677fda5f8a8555f2c6b43a6f693).
- Updated: 2026-12-12 UTC.

This document is the consolidated review source. Earlier issue bodies/comments
remain historical evidence, not competing current command contracts. In
particular, explicit metadata permission is now cumulative with automatic
inference when omitted, generic query output is a reference list, and layer
array expansion uses `[]`, not a function/binding expression.

## Part I - Product requirements

### 1. Executive overview

Inspect and filter registry artifact metadata without downloading layer
payloads, discover available image platforms, and explicitly pull one matching
image into a complete, valid Open Container Initiative (OCI) layout. All
capabilities belong to the Python software development kit (SDK); the
command-line interface (CLI) only exposes library operations and renders results.

The primary user is Todd, a registry-tool maintainer who needs to inspect
published images and automate reproducible artifact transfers. Python library
integrators with the same workflow are a secondary intended audience, not
validated additional customers. The 0.2 priority comes from the owner's
demonstrated all-platform transfer cost and request for annotation/config
selection: answer which image is wanted before paying to download its layers.

### 2. Problem and evidence

The owner's [captured Python 3.14 experiment](https://github.com/toddysm/regshape/issues/291)
found 106 unique config/layer blobs totaling 8,274,128,627 bytes in one tag
snapshot; one Linux ARM64 child needed approximately 411 MB. Current
[artifact pull](../../src/regshape/cli/artifact.py) downloads the entire graph.
The owner also needs filtering by annotations, config labels and other metadata,
not only platform, without knowing which layer contains an annotation.

> NOTE: Evidence is one owner request and one recorded mutable-tag snapshot,
> not a permanent size, savings or performance promise. No additional customer
> research, adoption target or latency baseline has been established.

The owner's need is the entire validated demand case for this release. There
are no recorded additional customer interviews, usage counts or market-size
claims. Treat 0.2 as an owner-driven capability, not a validated broad-market
launch; voluntary issue feedback after release can inform later prioritization.

### 3. Customer scenarios

1. **Find an image below an index.** Today Todd must retrieve the index,
   manually follow child digests and inspect manifest/config JSON to combine
   criteria; the existing full pull can download unwanted platforms first.
   With `artifact inspect -a docker.io/library/python:3.14`, descriptor,
   manifest and config conditions drive one bounded nested-index walk that
   returns matching fully qualified manifest references without layers.
2. **Locate an annotation without a layer number.** Today Todd must enumerate
   each manifest's layer descriptors and search their annotation maps himself.
   `manifest.layers[].annotations["com.example.role"] == "base"` finds a match
   on layer 5 just as on layer 0. The output identifies the containing image
   once, not the matching blob.
3. **Constrain work.** Today a hand-written traversal must implement its own
   fetch policy to avoid accidental config reads. Todd sets `--metadata
   manifests`: descriptor/manifest conditions can be combined, but a config
   condition fails before credentials/network, identifying its option number.
4. **Discover then pull.** Today Todd must obtain platform metadata and copy a
   child digest into a direct pull to avoid the full index closure. The new
   platform view explains candidates/provenance, then `pull --platform
   linux/arm64` selects one. Ambiguity is explicit; a direct manifest uses its
   verified config. Missing indexed platform claims follow the deliberate
   fail-closed policy in D3, not an automatic scan of sibling configs.
5. **Pin the inspected snapshot.** Today reusing a mutable tag can invalidate
   a manually chosen image between commands. For the new CLI, `manifest
   platforms` prints a `Resolved:` root reference (also `resolved_reference`
   in its JSON); Todd copies that digest reference into the later pull.
   Generic `inspect` prints only leaf references, which can instead be pulled
   directly. It does not report an index digest or pin a subsequent tag pull.
6. **Use the Python library without a terminal.** Today an integrator must
   write traversal, parsing and per-occurrence matching around low-level
   receipt functions. The caller supplies its configured client to
   `inspect_artifact(..., query=compile_filters(conditions))`, checks
   `result.complete` and `result.issues`, then consumes
   `result.matching_references` and `result.resolved_reference` directly.
   It can pass the pinned digest and a typed selector to `pull_artifact`.
   No Click import, CLI subprocess or stdout parsing is required.

### 4. Outcomes, requirements and scope

**Priority:** R1-R10 are all Must-have for this capability's 0.2 delivery.
None is a Should/Could item that may silently slip, including safety, unchanged
defaults and final user documentation. If the full slice cannot land, explicitly
replan its milestone rather than drop a requirement. Non-goals below are not
deferred mandatory delivery.

| Requirement | Outcome |
| --- | --- |
| R1 | Typed, framework-independent library scanning, filter parsing/evaluation, platform discovery and selection |
| R2 | Digest-pinned traversal of one referenced root and its supported nested index entries; no layer receipt during inspection |
| R3 | Source-qualified descriptor/manifest/config metadata, annotations and config labels without source flattening |
| R4 | Cumulative metadata ceilings, automatic minimum-depth inference and necessary-only verified receipt |
| R5 | Repeated AND filter conditions, fixed layer indexes and empty-bracket any-layer searches; 64-condition/64-KiB bounds |
| R6 | Fully qualified digest lists/JSON arrays, explicit no-match output and non-successful incomplete scans |
| R7 | Explicit single-image pulls; no-selector behavior remains today's all-platform pull with no host inference |
| R8 | Verified selected config, valid selected-root layouts, subject fencing, recursive validation/push and truthful scope/accounting |
| R9 | Existing authentication, pooled/legacy transport, limits, integrity, cancellation, progress and publication guarantees preserved |
| R10 | Controlled request-set/compatibility validation and final library reference, command reference and how-to documentation |

Non-goals: registry-wide tag/repository scanning, filesystem/vulnerability
scanning, layer extraction, arbitrary query code, host compatibility
certification, automatic host selection, multiple-image pull output,
reverse-referrer discovery, image conversion or a synthetic filtered index.

### 5. Existing internal solutions

Extend rather than replace existing [descriptor/platform models](../../src/regshape/libs/models/descriptor.py),
[manifest receipt](../../src/regshape/libs/manifests/download.py),
[strict JSON/graph helpers](../../src/regshape/libs/artifacts/graph.py),
[component receipt patterns](../../src/regshape/libs/components.py),
[artifact operations](../../src/regshape/libs/artifacts/operations.py) and
[shared CLI reference options](../../src/regshape/cli/options.py).
Existing metadata display alone does not provide generic bounded filtering.

### 6. Alternatives and rationale

Do not make `manifest info` fetch configs: it remains a header-only HEAD
operation. Do not select the first image when metadata matches multiple digests.
Do not merge annotations from different locations or fetch arbitrary descriptor
URLs. Do not preserve an original index with dangling sibling references or
rewrite that index while claiming its original digest.
Use `[]` for layer array expansion; the earlier function/binding proposal is
superseded, not an additional spelling.

#### External alternatives

- [Docker image pull](https://docs.docker.com/reference/cli/docker/image/pull/)
  already supports `--platform` for pulling into Docker's image store.
  [Buildx imagetools inspect](https://docs.docker.com/reference/cli/docker/buildx/imagetools/inspect/)
  displays registry platforms and offers raw manifest/Go-template output,
  including config access.
- [Skopeo inspect](https://github.com/containers/skopeo/blob/main/docs/skopeo-inspect.1.md)
  provides manifest/config inspection;
  [Skopeo copy](https://github.com/containers/skopeo/blob/main/docs/skopeo-copy.1.md)
  supports image transfers with OS/architecture overrides and all-image modes,
  including OCI-layout destinations.

These are viable existing workarounds, often combined with JSON-processing
scripts; selected pulls and metadata display are not unique to RegShape.
The reason to implement here is one directly usable Python API and matching CLI
contract for source-qualified, occurrence-aware conditions, bounded any-layer
annotation searches and digest-preserving selected layouts within RegShape's
existing verification, progress and reporting model. This is not a claim that
other tools cannot express equivalent workflows or a feature-parity survey.

### 7. Commands, parameters and metadata

Applicable surfaces are the Python SDK and CLI. Graphical/web user interfaces
(UI), infrastructure as code (IaC), new package formats/distributions and
deployment templates are not applicable; existing Python/CLI packaging remains.

```shell
# Generic query: fetch depth is inferred from these conditions.
regshape artifact inspect -a docker.io/library/python:3.14 \
  --filter 'descriptor.platform.os == "linux"' \
  --filter 'config.config.Labels["com.example.channel"] == "stable"'

# Search every layer descriptor, without layer payload downloads.
regshape artifact inspect -a registry.example/team/app:stable \
  --metadata manifests \
  --filter 'manifest.layers[].annotations["com.example.role"] == "base"' \
  --json

# Specialized platform view, then an explicitly selected pull.
regshape manifest platforms -a docker.io/library/python:3.14
regshape artifact pull -a docker.io/library/python:3.14 \
  --platform linux/arm64 -o ./python314-arm64

# Metadata filters may also narrow a selected image pull.
regshape artifact pull -a registry.example/team/app:stable \
  --filter 'manifest.annotations["com.example.channel"] == "stable"' \
  --platform windows/amd64 --os-version 10.0.20348.2402 -o ./app-windows
```

#### Generic inspection options

| Option | Type | Default / contract |
| --- | --- | --- |
| `--artifact`, `-a` | Registry/repository tag or digest reference | Required; registry embedded |
| `--filter` | Repeatable condition string | AND; no conditions enumerates supported leaf manifest references |
| `--metadata` | `descriptors`, `manifests`, `configs` | Omitted: infer required depth; explicit: cumulative ceiling |
| `--json` | Flag | Array of matching references, not metadata-dependent columns |
| `--no-progress` | Flag | Disable interactive progress, not diagnostics |
| `--max-manifest-bytes` | Positive integer | 16 MiB per root/nested index/manifest |
| `--max-config-bytes` | Positive integer | 16 MiB per inspected config |
| `--max-objects` | Positive integer | 100,000 distinct examined addresses |
| `--max-depth` | Positive integer | 64; queried root at depth zero |
| `--max-total-bytes` | Positive integer | 64 MiB (67,108,864 bytes) aggregate distinct received metadata bytes |

This is a metadata-only default, not the existing 1 TiB pull budget for layers
and other content. Config receipt also obeys its independent 16 MiB per-object
cap. Callers may explicitly raise inspection's aggregate limit for larger
queries; budget exhaustion fails clearly, never returns a truncated success.

Retain existing telemetry and root infrastructure options. New inspection and
platform commands use `artifact_option(..., legacy_aliases=False)`: preferred
artifact names only, no new deprecated image aliases. There is no registry
override, arbitrary Accept override or per-command username/password.
Use `regshape auth login` and stored credentials. Redirect stdout for a query
result file; inspection does not publish an OCI directory.

#### Cumulative metadata levels

| Option | Available filter sources |
| --- | --- |
| `--metadata descriptors` | `descriptor.*` |
| `--metadata manifests` | `descriptor.*` and `manifest.*` |
| `--metadata configs` | `descriptor.*`, `manifest.*` and `config.*` |

Omission permits all sources but does not eagerly fetch everything. Compile
conditions first, infer required depth, then evaluate cheaper conclusive
conditions before fetching more metadata. A descriptor-only query needs no
leaf configs; a config filter can require multiple candidate configs. An
explicit ceiling permits work but does not force unused deeper reads.
Root/nested index requests are structural traversal. A direct root manifest
must still be read to identify it at descriptor depth.

`--metadata configs` with a manifest annotation condition is valid.
`--metadata manifests` with a config-label condition is an input error before
credentials, telemetry or network. A source qualifier never falls back to
another source merely because that source contains similar values.

#### Annotation locations and other metadata

| Metadata location | Filter path |
| --- | --- |
| Image entry's descriptor in its containing index | `descriptor.annotations["com.example.channel"]` |
| Image manifest's own annotations | `manifest.annotations["com.example.channel"]` |
| Config blob's descriptor inside that manifest | `manifest.config.annotations["com.example.channel"]` |
| First layer's descriptor inside that manifest | `manifest.layers[0].annotations["com.example.channel"]` |
| Labels inside the fetched image-config document | `config.config.Labels["com.example.channel"]` |

The doubled `config.config` follows the image-config document's nested
`config` object. An annotation "on a blob" normally belongs to its referencing
descriptor, not its content. Two occurrences of one digest can have different
annotations. Config descriptor annotations need only the manifest; config
labels require the recognized config blob. Parent index annotations are not
inherited by a child. This leaf query does not add a root-index namespace;
existing `manifest get --part annotations` reads a queried index's own annotations.

Other fields include descriptor digest/media type/size/platform; manifest
media type, artifact type, subject and ordered config/layer descriptors; image
config platform, created time, author, labels, user, entrypoint, command,
working directory, exposed ports, rootfs and history metadata. Unknown config
media types remain opaque. Raw config contents, environment and build commands
are not printed by default or copied to diagnostics.

#### Filter conditions and empty brackets

Each condition is one comparison or existence/containment check. Repeated
`--filter` options combine using AND on the same candidate and descriptor
occurrence. No values are combined across different images or occurrences.

| Path | Meaning |
| --- | --- |
| `manifest.layers[0].annotations["com.example.role"]` | Inspect only the first layer descriptor |
| `manifest.layers[].annotations["com.example.role"]` | Match if at least one layer descriptor satisfies the condition |

Layer indexes are zero-based. For example:

```shell
regshape artifact inspect -a registry.example/team/app:stable \
  --filter 'manifest.layers[].annotations["com.example.role"] == "base"' \
  --filter 'manifest.layers[].annotations["com.example.trust"] == "verified"'
```

The two conditions can match different layers within the same candidate.
Empty brackets do not create a shared same-layer binding. Known positions can
still use fixed indexes. Correlating multiple conditions on one unknown layer
is not implied and introduces no extra grouping syntax in this design.
The result is the containing manifest reference once, not its matching blob
digest or one row per matching layer.

Limits are **64 filter conditions** and **65,536 UTF-8 bytes** across all
condition-option values without synthetic separators. One comparison counts
once regardless of layer count. Reject excess/invalid input; never truncate.

#### Platform view and selected pull options

`manifest platforms` uses the same scanner with a platform-specific view.
It accepts the source, progress, JSON and inspection resource limits, not generic
filter or metadata-ceiling options. Index platforms come from leaf descriptor
claims; a direct image's platform comes from a bounded verified config.
It never downloads layers or indexed leaf configs simply to print platforms.
An indexed image with missing/incomplete required platform claims is unresolved,
not silently skipped or recovered through sibling config reads; see D3.
Human output includes full digests, operating system (OS), architecture,
variant, OS version/features and descriptor/config provenance. Its detailed
JSON is distinct from generic inspection's array of references.

Existing `artifact pull` adds `--platform OS/ARCH[/VARIANT]`,
`--os-version VERSION`, repeatable `--filter`, `--metadata` and
`--max-config-bytes` and `--max-metadata-bytes` (64 MiB by default). The last
option controls selection-scanning metadata, while existing `--max-total-bytes`
still controls the entire pull and retains its 1 TiB default. Examined metadata
counts against both budgets; selected layers count only against the pull budget.
The SDK exposes the metadata budget through `inspection_limits.max_total_bytes`.
OS version requires a platform; duplicate platform/version
options and comma-separated selectors are rejected. Filter conditions and an
optional platform combine using AND. Explicit query ceilings govern selection
scanning, not the content required to pull/verify the chosen image. Even when
scanning is descriptor-only, the selected image's required config is fetched
and verified before its layers. A config filter above an explicit query ceiling
still fails before effects.

Without a platform or filter, preserve current all-platform behavior, output
keys and text. Selection-only `--metadata` without a selector/filter is an
error, as is `--max-metadata-bytes` without a selector/filter. Existing
format/output/concurrency/range/retry/telemetry controls remain.
The inspection-config cap does not introduce a new unfiltered-pull restriction.

### 7A. Rendered success and error output

All digests below are full-length synthetic examples, not live query results.
Generic match stdout contains no headers, columns or progress:

```text
registry.example/team/app@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
registry.example/team/app@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
```

The same successful query with `--json`:

```json
[
  "registry.example/team/app@sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "registry.example/team/app@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
]
```

A complete query with no matches exits 0 and prints:

```text
No matching artifacts found.
```

In JSON mode the complete no-match result is:

```json
[]
```

Invalid fetch ceiling, stderr and exit 2, empty stdout:

```text
Error: This filter requires config metadata, but --metadata permits only manifests.
Remove --metadata to infer requirements, or use --metadata configs.
```

Incomplete required metadata, stderr and exit 1, empty stdout in both formats:

```text
Error: Artifact inspection is incomplete: required config metadata is unsupported for 1 candidate.
No complete result list was emitted.
```

Specialized platform discovery:

```text
Artifact: registry.example/team/app:stable
Resolved: registry.example/team/app@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
Root type: application/vnd.oci.image.index.v1+json
Platform metadata: index descriptors; image configs not checked

PLATFORM        OS VERSION  OS FEATURES  EVIDENCE
linux/amd64     -           -            index-descriptor
  Manifest: sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
linux/arm64/v8  -           -            index-descriptor
  Manifest: sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc

2 platform candidates; 0 excluded entries; 0 unresolved entries.
Layers downloaded: 0
```

A direct-image view instead says `Platform metadata: verified image config`
and `EVIDENCE=config`. Excluded/unresolved entries get full identity/path/reason
details. Long metadata/digests are not truncated.

Selected-pull completion, after publication and required cleanup:

```text
Downloaded selected platform image.
Source: registry.example/team/app:stable
Resolved: registry.example/team/app@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
Selected: registry.example/team/app@sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
Platform: linux/arm64/v8
Scope: selected image closure; original index not retained
Output: /work/app-arm64
Format: oci
Objects: 0 indexes, 1 manifests, 3 blobs
Shared references reused: 0
```

Ambiguous pull, stderr and exit 1, no output publication:

```text
Error: Selection is ambiguous: 2 distinct image manifests match.
Refine the filter conditions, specify an explicit platform variant or OS version, or pull an exact image-manifest digest.
No output was published.
```

Actual ambiguity diagnostics also list matching full digests and known platform
fields. Progress, report diagnostics and errors remain on stderr according to
existing structured-output conventions. Incomplete queries never masquerade
as an empty successful list. No-match is normal for inspection but is an error
when a pull needs exactly one image.

Invalid filter input uses a one-based condition number and, when locatable,
a one-based UTF-8 byte offset within that option's value. For example, stderr
with exit 2 (also when `--json` was requested):

```text
Error: Filter condition 2 at UTF-8 byte 1: config source exceeds --metadata manifests.
```

The user can locate the second `--filter` without exposing its key or value.
There is no partial JSON success document on this error.

### 8. Success measures

Baseline: no generic scanner/filter engine and no selected remote artifact
pull. Before 0.2 delivery, controlled fixtures must prove zero inspection
layer requests, no unrelated selected-image layer requests, necessary-only
metadata reads, exact output/error contracts and validation/push round trips.
Platform-only pulls must not fetch unselected sibling configs. Config filters
may fetch candidate configs; measure/report this instead of promising otherwise.
Counter-metrics are default-behavior regressions, unsafe output, import coupling
and misleading incomplete results.

To test the motivating transfer-cost outcome, run paired full and selected pulls
against the same immutable controlled image graph with cold invocation caches.
Record server-observed config/layer response bytes, not just output file sizes.
The selected run must transfer exactly its verified unique required closure and
zero sibling payload bytes. Use a small scaled graph whose full/selected unique
config/layer bytes have a 20:1 ratio: the measured payload reduction must be 95%.
Report discovery metadata and total wire bytes separately, including retry
overhead, so the reduction cannot conceal expensive config-filter scans.
This models the roughly 95% payload opportunity in the recorded snapshot
(8.27 GB versus about 411 MB); it does not promise that saving for other tags.
The snapshot need not be downloaded again to pass the gate.

Adoption is intentionally not a 0.2 release gate or an automatically collected
metric. There is no validated user-count baseline. That measurement limitation
is explicit rather than substituting fixture correctness for real-world usage;
PM-3 describes the privacy boundary and available caller-owned measurements.

### 9. Pricing

Not applicable: no billing or packaging changes. Registry/network/storage
charges remain caller/provider controlled; no particular saving is guaranteed.

### 10. Performance and scale

A flat descriptor query reads one successful root response; nested indexes add
digest-deduplicated metadata requests. Manifest/config conditions add only
required surviving candidate reads, including verified embedded data where
available. Authentication/retries can add physical requests.
Iterative traversal uses existing object/edge/depth/JSON/byte budgets. Buffer
bounded matches until query completion to avoid partial success output.
Result bookkeeping counts toward traversal/object limits; memory is bounded by
configured metadata/results plus parser overhead, not a promised resident-size
constant. No latency percentile target has been measured. Gate request scope
and resource limits rather than a speculative elapsed-time improvement.

The initial supported workload profile to validate is **512 supported leaf
occurrences**, up to 64 conditions and 32 layer descriptors per leaf, with
flat and depth-eight nested-index variants. In the controlled profile,
combined index bodies are at most 1 MiB and each manifest/config at most
16 KiB, so scanning all unique manifests and configs needs at most 17 MiB
of metadata, below the 64 MiB default. This is a validation target, not a
latency guarantee or a replacement for hard limits.

For the flat, unique-content, no-embedded-data case, require one root receipt
for descriptor-only conditions, at most 512 additional manifest receipts for
manifest conditions, and at most 512 additional config receipts for config
conditions: **1 / 513 / 1,025 distinct receipts**, respectively, before
authentication/retries. Filters that reject early must reduce those counts.
Nested indexes add only their distinct structural receipts; repeated digests
must reuse content while keeping occurrence context. Record elapsed time,
metadata bytes and peak bookkeeping for these profiles during implementation,
without claiming measurements exist yet. Larger or unusually large-config
queries remain bounded/best-effort and may require an explicit higher metadata
budget or smaller source hierarchy; 100,000 objects is a safety cap, not an
interactive-sizing promise.

### 11. Observability and troubleshooting

Typed SDK results retain queried/resolved root, occurrence paths, provenance,
match state and issues. Errors identify safe paths/digests and recovery without
echoing entire conditions/configs, which can contain sensitive literals.
No match: correct a condition or source. Ambiguity: refine or pin a leaf.
Missing metadata: test existence or repair publisher metadata; unsupported
required configs cannot be guessed. Preserve existing authentication, transport
retry, progress and opt-in request-report guidance.

For invalid filter syntax, paths, operators or source ceilings, identify the
one-based `--filter` occurrence and UTF-8 byte position when known, plus a safe
reason code/message. Never quote arbitrary keys, condition literals or source
snippets, including in parser exceptions. A user with 64 conditions can locate
the failing option without dumping the others. The 65th condition or the value
that crosses the byte cap is identified similarly; non-filter policy errors
need no invented condition position. PM-2 defines the library error fields.

### 12. Security and privacy

Reuse configured clients, credential resolution, transport encryption and
origin/redirect authorization boundaries. Verify sizes/digests before parsing,
including embedded data. Never follow descriptor `urls`. Parse a restricted
language, never Python, shell or arbitrary function execution.
Do not print raw config environment/history commands or place condition
literals in automatic diagnostics. Metadata can itself be sensitive.
Inspection uses managed private temporary receipt with cleanup; it publishes
no layout. Selected output preserves existing Linux/macOS trusted-namespace
and native no-replace requirements; Windows publication remains fail-closed.
No new identity, permission scope, remote service or analytics store is added.

**Compliance applicability:** this adds no hosted data processor, billing,
identity system or new regulated-data store, and claims no new certification.
Existing dependency licensing, credential protection and any caller-required
privacy, retention or residency controls still apply; metadata can contain
regulated or confidential values. Service-specific compliance onboarding and
new analytics consent/retention processes are not applicable to this scope.
No independent legal assessment or blanket regulatory-compliance guarantee is
claimed; operators remain responsible for their registry/logging environment.

### 13. Risks

Key risks are confusing annotation locations (explicit namespaces/tables),
metadata/config conflict (selected-config check), cross-occurrence matching
(per-occurrence evaluation), resource exhaustion (caps and iterative traversal),
subject-scope expansion (preflight fence), and default graph/report regressions
(unchanged unfiltered path and compatibility tests). Labels claiming trust are
metadata, not cryptographic proof.

### 14. Rollout and gates

The owner settled the discussion and authorized this formal review PR.
Review/validate the document, then obtain explicit authorization to merge it
and to start a dependency-aware implementation breakdown. No runtime work
starts from document publication alone. Target 0.2 has no promised ship date.
The planning range is 9-14 engineer-days (roughly two to three working weeks for
one engineer) after separate implementation authorization, derived from PM-6.
It excludes review turnaround, scheduling interruptions and release coordination;
it is not a calendar commitment. No approved release date is recorded. Reassess
the range when filing the implementation breakdown, particularly subject fencing.
Library implementation precedes CLI exposure, integrated validation and final
user documentation; the capability becomes Implemented only after required
children and inventory close-out are merged. Hosted-service preview stages,
regional rollout and backfill are not applicable.

## Part II - Engineering design

### A. Abstract

Build a shared, terminal-free metadata scanner and restricted condition engine.
The scanner pins a registry root and keeps each index descriptor occurrence
separate while deduplicating verified content receipt. It interprets supported
nested indexes, leaf manifests and recognized image configs as needed by typed
filter conditions. Cumulative metadata ceilings bound optional reads; omission
infers the necessary depth. Evaluation combines conditions on one occurrence,
uses existential layer array steps for `[]`, and distinguishes known missing
metadata from required unavailable data. Generic queries return complete,
deduplicated manifest references; a specialized view reports platform details.
Selective pull reuses the same invocation's pinned metadata, verifies the
chosen image/config and subject fence before layer scheduling, and publishes
a standard complete layout rooted at that original image manifest. Existing
graph validation, pooled/legacy receipt, reporting and native publication remain
the authorities for content integrity and success. CLI handlers never own
matching, config interpretation or graph filtering.

### B. Prerequisites

Part I, [#291](https://github.com/toddysm/regshape/issues/291) and the
accepted discussion captured under [#332](https://github.com/toddysm/regshape/issues/332)
are the requirements baseline. Complete artifact pull, library/CLI separation,
parallel download and layout validation/push are existing foundations, not
new outstanding feature dependencies.

### C. Current gap

The existing artifact operation resolves one root and traverses its complete
graph, including all platform and subject content, in both serial and pooled
parallel paths. Selection must occur before `plan_graph`/acquisition, not after
the unwanted graph is already reserved or fetched. The current CLI must not
grow its own filtering or configuration parser.

### D. Components and flow

```text
Python caller / CLI arguments
            |
            v
Library condition compiler -> validated sources, bounds and fetch ceiling
            |
            v
Pinned root + iterative index traversal + per-occurrence descriptor context
            |
            v
Cheap conditions -> verified manifest -> required recognized config
            |
            +--> typed complete query --> reference list / platform view
            |
            v
Unique image selection -> config agreement -> subject manifest/config fence
            |
            v
Existing selected-root graph downloader -> recursive validation
            |
            v
Existing wrapper/archive/no-replace publication -> completed pull result
```

Place generic scanning in `regshape.libs.artifacts.inspection` and condition
parsing/evaluation in `regshape.libs.artifacts.filters`; export public operations
and types through the existing artifacts package. Platform discovery/selection
is a specialized operation over the scanner, not a second registry walker.
Reuse descriptor/platform wire types and existing strict JSON/receipt primitives.
Do not introduce a plugin system, new runtime dependency or terminal framework.

#### D1. Traversal, sources and completeness

1. Validate source, condition syntax/count/bytes, positive limits and callbacks
   before credentials, telemetry or network. Compute required namespaces.
2. Resolve/verify the root once using existing OCI/Docker negotiation. Retain
   its original bytes and digest. Fetch all subsequent addressed metadata by
   verified digest; never resolve the tag again inside that invocation.
3. Walk supported indexes depth-first in source order, preserving zero-based
   descriptor paths, immediate parent digest and ordinal. Detect cycles, bound
   repeated edge occurrences, and deduplicate content receipt by digest.
4. Evaluate each supported leaf manifest descriptor as a candidate. Generic
   inspection can report non-image/attestation manifests by their metadata;
   platform view and selected-image pull exclude known non-images/attestations.
   Unknown index-entry media types are visible unsupported entries and are not
   fetched. They do not make a valid index an immediate parse error or become
   silently classified image candidates.
5. Evaluate conclusive cheap conditions before fetching deeper candidate data.
   Fetch/verify a leaf manifest only when necessary. Fetch configs only for
   surviving required config conditions or direct-image platform discovery.
   Unknown config media types are opaque, not arbitrary JSON to interpret.
6. A direct manifest has a synthesized root descriptor with verified identity
   only; do not copy manifest annotations or config platform onto
   `descriptor.*`. No containing-index platform claim exists for that source.
7. Fetch no layer payload, explicit subject graph or reverse referrers during
   inspection. A subject descriptor is inspectable from the manifest, not an
   instruction to follow it.

Missing fields in successfully read metadata are known absence. Required
unfetched/unsupported metadata remains unresolved; a potentially matching
unresolved candidate makes the query incomplete. A conclusive false AND
condition can exclude a candidate without requiring irrelevant deeper data.
Structural corruption, integrity failure, network error and exhausted budgets
remain fatal, never skipped branches.

The complete generic list covers supported leaf manifest candidates, not an
assertion that unknown media types or opaque config formats were understood.
Unsupported structural entries are retained in SDK issues and surfaced as
safe stderr diagnostics; any unresolved required information prevents a
success list. Platform discovery additionally marks unusable supported-image
platform metadata incomplete rather than guessing.

#### D2. Restricted condition language

```text
condition  := path comparison scalar
            | exists(path)
            | contains(path, scalar)
comparison := == | != | < | <= | > | >=
path       := namespace ( "." identifier | "[" json-string "]"
                       | "[" nonnegative-integer "]" | "[]" )+
namespace  := descriptor | manifest | config
scalar     := JSON string | JSON number | true | false | null
```

`identifier` is an ASCII field name starting with a letter/underscore followed
by letters/digits/underscores. JSON-string keys preserve dots, slashes, escapes
and case literally. No recursive descent, regex, code, dynamic namespace,
lambda, user-defined function or general boolean/grouping expression.
AND is supplied by repeated condition options. Fixed indexes are zero-based;
one `[]` step is supported at `manifest.layers[]`, followed by descriptor
fields. Nested expansion and unknown-layer same-element grouping are not implied.
The complete option text, including whitespace, counts toward the byte cap.

Equality/inequality compare compatible present scalar values without coercion.
Explicit JSON null differs from missing. Numeric order comparisons require
non-boolean finite numbers; dates are not implicitly parsed or ordered.
`contains` means case-sensitive substring for strings or typed scalar
membership for scalar arrays. `exists` tests presence, including explicit null.
Reject statically invalid paths/operator combinations before network; report
runtime incompatible values as an explicit query/metadata error, not a match.

Expand `[]` over descriptor occurrences, not digest-deduplicated annotation
maps. A condition is true if one element conclusively matches, false if all
conclusively fail, otherwise unresolved. Missing keys and out-of-range fixed
indexes are absent; comparisons against them, including inequality, are false.
An empty valid layer array is false for an existential condition. A missing or
non-array required `layers` property is malformed, not an empty valid array.
`layers[].field != value` means at least one present unequal value, not that no
layer has the value. `exists(layers[].field)` means at least one field is present.
Use source-qualified full paths in actual conditions.

Across AND conditions, true requires all true, false follows a conclusive false,
otherwise the occurrence is unresolved. Evaluate repeated occurrences
independently, then deduplicate only completed matching manifest references.
Do not combine a condition satisfied on one occurrence with another occurrence.
If all conditions match on one occurrence, an unresolved occurrence of the
same digest cannot add a different output identity; retain its diagnostic
without manufacturing conflicting metadata or overriding integrity errors.

#### D3. Platform matching and consistency

Normalize OS/architecture/variant ASCII tokens to lowercase without architecture
aliases or host inference. OS and architecture match exactly. Omitted variant
is unconstrained, not an assumed `v8`; explicit variant requires known equal
evidence. OS version is exact and case-sensitive, not a range or compatibility
check. OS features are retained/displayed, not host-matched.

One distinct candidate digest succeeds; zero is no-match; multiple is ambiguity.
Repeated occurrences with compatible claims keep their paths; conflicting
known platform fields are an error, never first-match. Incomplete supported
platform metadata prevents platform-only selection, even when one displayed
candidate appears to match. A known non-image root cannot select an image.

This is intentional for an index whose supported image entries omit `platform`
or its required OS/architecture, even though OCI permits omission. Platform
discovery records `indexed-platform-incomplete`, reports `complete=false` and
exits 1; platform-only pull raises selection reason `incomplete` before layers
or publication. It does **not** fetch indexed leaf configs as an implicit
fallback. Missing optional variant/version/features are displayed as unknown;
they are unresolved for selectors that explicitly require them, not invented.
This preserves the no-unselected-sibling-config guarantee for platform-only use.

For such an index, a caller can explicitly use generic conditions on
`config.os` and `config.architecture` to inspect candidate configs, obtain
matching leaf references and pull an exact leaf digest. A direct-leaf pull with
an explicit platform verifies that leaf's config. This opt-in, potentially
more expensive route does not make `config.*` satisfy `descriptor.platform.*`.
Publishers can instead repair their index platform descriptors. Automatic
indexed-config recovery is not part of this design.

Verify the chosen manifest and recognized config before scheduling layers.
Required config OS/architecture must agree with descriptor claims; optional
variant/version/features supplied by both must agree (feature sets ignore
order). Missing optional config fields do not erase explicitly attributed
descriptor evidence. Effective platform uses present config fields then known
descriptor fields, with per-field provenance. A direct image has no
descriptor-platform fallback. Recheck explicit selector and required filters
against the selected pinned metadata; malformed/conflicting config fails.

#### D4. Selected closure and publication

Run selection inside the existing artifact pull's transport/report lifetime
with a private digest-keyed metadata cache. Do not call public inspect followed
by public pull on the original tag. Every metadata byte/address/edge counts
against invocation limits, including examined metadata not ultimately published.
Reuse verified root/selected config receipt without double charging content.

Root the published content at the byte-identical selected image manifest.
Generate the usual one-entry OCI wrapper, preserving the existing source-tag
annotation and selected descriptor platform metadata where known. Do not retain
the original index or nested ancestors, rewrite image bytes, copy parent index
annotations onto image bytes, or emit descriptors pointing to absent siblings.
Original-index attestations are not statements about a filtered/recreated index.

Preflight the selected manifest's explicit subject closure before layer
acquisition. Retain complete required subject edges only when they stay within
known same-platform image content. An index subject, excluded/different-platform
image, unknown/non-image graph, conflict, cycle or exhausted budget is a typed
scope error. Required subject-image configs may be inspected for this fence,
but unselected index siblings are not followed. No reverse-referrer collection
or sibling attestations. Ancestor-index subjects lie outside the selected root.

Feed the selected root/allowed closure into existing serial/parallel graph
acquisition, recursive acceptance, directory or gzip-tar packaging and native
no-replace publication. No validator bypass. Existing recursive push publishes
the selected image at the destination tag, not the original multi-platform root.
Failed preflight/selection publishes nothing; late post-publication diagnostic
failures preserve existing caller-owned completed-output semantics.

### PM-1. Requirements traceability

| Source obligation | Design and gate |
| --- | --- |
| #291 criterion 1: typed library capability/reuse | R1, D, PM-2; direct-Python/import-isolation tests |
| #291 criteria 2-3: discovery/provenance/output | R2-R3/R6, I.7-7A, D1; exact request/output tests |
| #291 criteria 4-6: selective/default/matching/pinning | R7, D3-D4; selected/default/moving-tag tests |
| #291 criterion 7: output root, subjects, round trip | R8, D4; original bytes, recursive validation/push |
| #291 criterion 8: cross-cutting compatibility | R9, PM-4, M; transport/report/progress/publication regression |
| #291 criterion 9: controlled focused tests | R10, PM-7; no mutable live tag dependency |
| #291 criterion 10: design and final documentation | R10, PM-6 and O; required final docs item |
| #332: cumulative sources/annotation locations | R3-R4, I.7, D1; mixed-prefix/inference/ceiling fixtures |
| #332 clarified layer syntax/limits | R5, D2; fixed/empty indexes, absent/inequality/64-65 boundaries |
| #332 digest/no-match/documentation carry-forward | R6/R10, I.7A, O; list/array/no-match/incomplete/doc gates |

### PM-2. Typed SDK and result contracts

Proposed public reference signatures (not executable statements):

```text
compile_filters(conditions: Sequence[str]) -> FilterQuery
inspect_artifact(
    client: RegistryClient, repo: str, reference: str, *,
    query: FilterQuery | None = None, metadata: MetadataLevel | None = None,
    limits: InspectionLimits | None = None,
    progress_callback: ArtifactProgressCallback | None = None,
) -> ArtifactInspectionResult
discover_platforms(
    client: RegistryClient, repo: str, reference: str, *,
    limits: InspectionLimits | None = None,
    progress_callback: ArtifactProgressCallback | None = None,
) -> PlatformDiscoveryResult
select_platform(
    discovery: PlatformDiscoveryResult, selector: PlatformSelector,
) -> PlatformCandidate
```

| Type | Required contract |
| --- | --- |
| `FilterQuery` | Frozen parsed conditions, required source depth, validated count/bytes; no executable code |
| `MetadataLevel` | String enum: descriptors/manifests/configs |
| `InspectionLimits` | Frozen ArtifactLimits extension overriding `max_total_bytes=64*1024*1024` for metadata and adding positive `max_config_bytes=16*1024*1024`; remaining inherited budgets unchanged |
| `MetadataOccurrence` | Parent digest/ordinal, zero-based path, original descriptor claims, namespaced fetched metadata and source states |
| `InspectionIssue` | Stable code, safe message and nullable digest/path; no raw sensitive literals |
| `ArtifactInspectionResult` | `source: str`, `resolved_reference: str`, `root: Descriptor`, `complete: bool`, ordered `matching_references: tuple[str, ...]`, occurrences and issues |
| `PlatformSelector` | Frozen normalized OS/architecture and nullable variant/OS version; library parser |
| `PlatformDiscoveryResult` | Source/resolved root, completeness, ordered typed candidates/exclusions/issues; `to_dict()` |
| `PlatformCandidate` | Full manifest descriptor, Platform value, descriptor/config evidence and all occurrences |
| `ArtifactSelectionResult` | `source_root: Descriptor`, `manifest: Descriptor`, `requested: PlatformSelector or null`, `filter_count: int`, effective `platform: Platform`, `field_evidence: dict[str, str]`, source-only `metadata_objects: int`/`metadata_bytes: int`, `scope="selected-image-closure"` |

Reuse existing mutable nested Descriptor/Platform values without claiming deep
immutability. Results contain no borrowed file handles, live client or payload
bytes. Library callers can inspect incomplete results/issues directly; the
CLI renders no success list when completeness is false.

Add keyword-only `platform`, `filters`, `metadata` and `inspection_limits` to
`pull_artifact` and matching policy to `preflight_artifact_pull`; defaults preserve
existing callers. Types are `PlatformSelector | None`, `FilterQuery | None`,
`MetadataLevel | None`, and `InspectionLimits | None`. Preflight validates
locally, never discovers the registry. Existing pull `limits` remain global;
inspection limits can narrow metadata budgets, never widen them.

Append nullable `selection=None` to ArtifactPullResult. On selected pulls,
existing `source`/`resolved_reference` identify the queried root while `root`
identifies the actual selected output root; `selection` makes this explicit.
Published-content object/stored-byte counts exclude discovery-only metadata,
which has separate counts under selection. Keep the existing default serializer
keys/text when selection is None. All actual physical metadata requests,
retries and authentication remain visible in opt-in reports even when their
objects are not published. Do not label examined source indexes as stored
selected-output content.

Generic `--json` success is always an array of fully qualified reference strings.
Specialized platform JSON is an object with `schema_version=1`, `source`,
`resolved_reference`, OCI `root`, `complete`, ordered `platforms`, `excluded`
and `issues`. A platform entry has OCI `manifest`, OCI `platform`, `evidence`
and ordered `occurrences` (parent digest/ordinal/path/original platform).
Absent optional OCI fields are omitted; source absence is explicitly null.
Each issue has `code`, safe `message`, nullable `digest`/`path`.
Platform incomplete JSON may report diagnostics with `complete=false` and exit 1;
it is never the generic success-array shape.

Example specialized platform JSON (synthetic metadata, optional OCI fields
omitted when absent):

```json
{
  "schema_version": 1,
  "source": "registry.example/team/app:stable",
  "resolved_reference": "registry.example/team/app@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "root": {
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "size": 512
  },
  "complete": true,
  "platforms": [{
    "manifest": {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
      "size": 1024
    },
    "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"},
    "evidence": "index-descriptor",
    "occurrences": [{
      "parent_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "ordinal": 0,
      "path": [0],
      "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}
    }]
  }],
  "excluded": [],
  "issues": []
}
```

For a direct root, its candidate has `evidence="config"` and one occurrence
with null parent/ordinal/original platform and `path=[]`. Exclusion entries have
`manifest`, `occurrences` and reason `attestation`, `non-image` or
`unsupported-media-type`.

Selected-pull JSON adds this `selection` value inside the existing result
object; it is not an additional standalone stdout document:

```json
{
  "source_root": {
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "size": 512
  },
  "manifest": {
    "mediaType": "application/vnd.oci.image.manifest.v1+json",
    "digest": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
    "size": 1024
  },
  "requested": {"os": "linux", "architecture": "arm64", "variant": null, "os_version": null},
  "filter_count": 0,
  "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"},
  "field_evidence": {"os": "config", "architecture": "config", "variant": "index-descriptor"},
  "metadata_objects": 1,
  "metadata_bytes": 512,
  "scope": "selected-image-closure"
}
```

`requested` is null for a filter-only selection. When present it includes both
nullable selector fields. Field-evidence keys use the effective platform's OCI
wire names. The example retains descriptor-only variant evidence when the
verified config omits variant. Count filters, but do not serialize raw condition
literals or a reversible query representation. An incompatible specialized
schema change needs a new schema version; the generic reference-array output
remains the simple lookup contract.

Syntax/count/ceiling/positive-policy errors raise ValueError-compatible library
validation errors and map to CLI exit 2. Filter-specific failures use
`FilterValidationError(ValueError)` with safe `reason: str`,
`condition_index: int or null` and `byte_offset: int or null`; both positions
are one-based. Reason codes distinguish syntax, path, operator, source-ceiling,
count-limit and byte-limit failures. The message and exception representation
contain no raw condition/key/literal; missing positional information is null,
not a fabricated offset. Existing auth/manifest/blob/transport/
ArtifactError taxonomy remains. Add a typed ArtifactSelectionError with reason
`no-match`, `ambiguous`, `incomplete`, `config-mismatch`, `unsupported-image`
or `subject-scope`, preserving safe candidate context and exit 1.
Observer exceptions propagate unchanged after owned cleanup.

### PM-3. Metrics, usage and cost

Measure request paths/counts, metadata versus selected-content verified bytes,
published counts and budget failures in controlled fixtures. Existing opt-in
request reports supply physical attempts/timings; no always-on customer
analytics/adoption backend is introduced. No per-customer retention or churn
metric is claimed for a local library/CLI. Cost is actual examined metadata
plus selected unique content, not guaranteed savings for arbitrary filters.

This is a deliberate **adoption-measurement gap**, not an assertion that local
tools cannot measure use. Do not add a phone-home service, persistent customer
identifier or silent local usage log for this feature. Embedding applications
can explicitly wrap SDK calls using their own instrumentation to persist
operation/feature counts, duration and outcome under their own privacy policy;
that does not give RegShape fleet-wide adoption, frequency or churn data.
Voluntary owner/user issue feedback is qualitative, not a usage denominator.
Any project-wide usage collection needs a separately authorized privacy/consent
design, rather than becoming an implicit requirement of this feature.

Map the owner's cost outcome to I.8's paired transfer measurement and I.10's
sized query profiles: verified selected-closure bytes and observed wire traffic
show whether the motivating waste was removed, while namespace/depth/config
read counts expose metadata cost. Correctness/cost gates can validate delivery;
they cannot establish adoption or retention after 0.2.

### PM-4. Authentication, authorization and networking

Borrow the caller's configured client and existing stored-credential construction
in CLI use. Keep one operation's auth/pool context across discovery/content.
No new scopes, identity, per-command credentials, network endpoint or trust
origin. Existing timeouts/backoff/range transport and insecure opt-in remain
transport-owned. No descriptor URL fetching, new firewall/private endpoint
configuration or cloud infrastructure.

### PM-5. Error and edge handling

| Condition | Behavior |
| --- | --- |
| Bad path/condition, excess count/bytes or explicit depth violation | Exit 2 before effects; safe condition number/byte position when applicable, no truncation |
| Known absent key/out-of-range index/empty valid layer array | Defined non-match; `exists` is false |
| Unsupported required config/potentially matching unresolved metadata | Incomplete SDK result; generic CLI exit 1 and no success stdout |
| Bad JSON/types/digest/size, nested cycle or exhausted budget | Fatal error; no skipped successful branch |
| Unknown child media type | Unsupported diagnostic; not parsed/fetched or assumed to be an image |
| Complete empty/no-match query | Exit 0; explicit text message or JSON empty array |
| Repeated digest with different descriptor annotations | Evaluate occurrences independently; deduplicate completed identities only |
| Conflicting image platform evidence | Actionable conflict, not first-match or inferred host default |
| Missing indexed OS/architecture or selector-required platform evidence | Incomplete platform view/selection; no implicit sibling-config fallback; explicit generic config-query/direct-leaf recovery |
| Zero/multiple selected images or subject escape | Error before layer scheduling/publication |
| Concurrent output creation/network exhaustion/cancellation | Preserve existing no-replace/error/cleanup contracts |

### E. Risk identification and mitigation

Public API/output compatibility is additive and selector-gated. Untrusted
metadata is bounded and strictly verified. Cross-source/occurrence ambiguity
is addressed by explicit contexts. Shared downloader/report/progress regressions
are covered by current-head tests. No new runtime package, credentials or
infrastructure is needed. A metadata filter is not a trust/signature verifier.

### F. Breaking changes

None intended for existing commands or library calls. `manifest info` stays
HEAD-only. Default pull remains full graph. New result fields have defaults and
are omitted from existing default JSON. Selected-root semantics and query
conditions are explicit new behavior; no deprecated aliases are added.

### G. Security risk management

Reuse SHA-256/SHA-512 verification, strict bounded UTF-8 JSON with duplicate-key,
non-finite and nesting rejection, safe paths and primary-safe cleanup.
Condition byte/count/path bounds prevent unbounded parsing; layer expansion
uses existing bounded descriptor arrays. No code evaluation, descriptor URL
fallback or secret-bearing automatic query/config dumps. Break mode stays
explicit and cannot turn bypassed integrity into a verified successful result.

### H. Privacy and data sovereignty

Metadata and condition literals can contain sensitive information. Default
stdout is references/platform fields, not complete configs or condition text.
Use existing diagnostic redaction, temporary-file ownership and user-controlled
log retention. No new backend, analytics retention or residency promise;
registry location remains provider/caller controlled.

### I. Operational observability

Report actual invocation scope and completeness through typed results and safe
errors. Metadata inspection receipts and selected published-content validation
have distinct lifetimes. Reuse existing terminal renderers without terminal
imports in libraries. Success waits for its own operation/publication completion;
failure callbacks and opt-in report attribution retain original identities.

### J. Dependencies

No new runtime dependency. Reuse current Python/Requests/Click and test tooling,
with library-to-CLI imports forbidden. Avoid public-operation cycles by sharing
low-level receipt and orchestration helpers rather than resolving tags twice.
No unrelated owner-approved layout-benchmark input is changed.

### K. Deployment and buildout

Additive packaging through existing release/continuous integration (CI).
No data migration, backfill, service deployment or feature flag: selector
omission preserves old behavior. This PR changes design/navigation/inventory
only. Formal PR review/merge and runtime Build remain separate gates.

### L. Multi-tenancy

Not a multi-tenant service. Clients, parsed queries, caches, temporary receipts
and scheduling ceilings are invocation/caller-owned; do not use global mutable
metadata caches. Existing registry throttling applies.

### M. Regression

Cover old default outputs/full graph, HEAD-only info, source options, both
formats, serial/pooled concurrency one/many, legacy transport, retries,
authentication origins, progress/callback cancellation, validation attribution,
request reporting and safe publication. Preserve strict complete-graph parser
defaults; discovery handles unsupported index entries without weakening them.

### N. Rollback

Revert additive integration before release if validation fails. Existing
unfiltered pulls remain available. Previously written selected layouts are
ordinary complete layouts needing no migration. No irreversible backend state.
Do not silently reinterpret released filter syntax to hide a defect.

### PM-6. Dependency-aware implementation plan

These are proposed delivery packages, not implementation work started by this PR.
Final filing/Build authorization remains separate.

| Package | Acceptance boundary | Prerequisite | Estimate |
| --- | --- | --- | --- |
| Library condition model/parser | Restricted typed language, [] evaluation, source inference, missing/unresolved/type/count/byte behavior and direct-Python tests | Reviewed/approved formal design | 1-2 days |
| Library metadata/platform scanning | Pinned iterative traversal, source contexts, necessary-only verified receipt, generic/platform results and request-set tests | Condition model | 2-3 days |
| Library selected pull | Shared pinned cache, config agreement, subject fence, output root, result/report/progress accounting and default regressions | Scanner/platform library | 3-4 days |
| CLI exposure | Commands/options, fixed list/array and specialized platform rendering, exit codes, existing progress/telemetry | All library packages | 1-2 days |
| Integrated validation | Controlled-server exact requests, moving tag, formats/transports, recursive validation/push and cancellation | Library and CLI integration | 1-2 days |
| Required final user documentation | Library reference, CLI reference and discovery/filter-to-selected-pull guide; validated examples/navigation | Validated behavior | 1 day |

Estimates include focused tests, not review turnaround or promised dates.
Subject fencing/accounting are the largest uncertainties. Inventory start and
close-out are normal delivery gates. No feature completion until required user
documentation and all required children are delivered and the close-out row
has merged.

### PM-7. Test plan and CI integration

Use existing pytest/CI runners, extending existing artifact/manifest/CLI tests
where practical and adding focused condition/scanner tests. Use immutable
synthetic metadata and controlled servers, not mutable public tags for gates:

1. Flat/nested OCI and Docker indexes, direct manifests, digest roots,
   source-order traversal and no second mutable-tag resolution.
2. Every namespace and annotation location; no source inheritance; duplicate
   digest/occurrence contexts cannot manufacture cross-occurrence AND matches.
3. `[0]` versus `[]`, nonzero matches, same/different matching layers across
   independent conditions, empty arrays, missing/null/out-of-range values,
   inequality, presence/containment, compatible types and no coercion.
4. Exactly 64 versus 65 conditions; 65,536 versus 65,537 UTF-8 bytes including
   non-ASCII text; wrong prefixes/paths/depth fail before credentials/network.
5. Automatic cheapest-required reads and explicit cumulative ceilings; matching
   descriptor rejection prevents config receipt; no inspection layer requests.
6. Unsupported media/config types, known non-images/attestations, invalid UTF-8,
   duplicate keys, caps, embedded config proof, bad digest/size and nested cycles.
7. Platform variants/versions/features, omitted versus explicit variants,
   repeated/conflicting evidence, absent config fields, no-match/ambiguity,
   direct-image config match/mismatch and pinning.
8. Selected pulls record zero unselected sibling layer paths; platform-only
   paths also record zero unrelated sibling config paths. Generic config
   conditions fetch only needed candidate configs and report those bytes.
9. Subject fence passes for allowed complete same-platform images and rejects
   escape before any layer request. Directory/archive bytes and roots validate
   recursively and push to the selected original remote manifest digest.
10. Default all-platform scope/output remains unchanged; pooled/legacy/retry,
    no-overwrite, cancellation, observer identity, progress/validation/report
    attribution and late publication failures preserve their contracts.
11. Text/JSON match/no-match/incomplete/error contracts; default stdout never
    leaks config/conditions; direct SDK import/use does not import Click/CLI.
12. Inspection and selected scanning default to 64 MiB metadata, independently
    of the unchanged pull-content budget. Exact-limit/one-byte-over fixtures
    fail closed, count reused metadata once and test explicit overrides.
13. Indexed missing platform/OS/architecture is incomplete with no implicit
    leaf-config reads; optional unknown fields and explicit-selector cases
    follow D3. The generic config-query/direct-leaf workaround is tested.
14. Paired cold-cache full/selected pulls assert server-observed transfer bytes
    and the scaled 20:1 case's 95% payload reduction, with metadata/retries
    accounted separately. Exercise all three 512-leaf query profiles in I.10;
    do not download the live 8.27 GB snapshot for validation.
15. Invalid condition 2/65 and byte-overflow diagnostics identify the correct
    one-based option/UTF-8 position; quotes, Unicode and sensitive keys/literals
    are not echoed through error strings or exception representations.

Assert actual request paths, not only file counts. New tests must join existing
explicit minimum-Click/legacy-transport selectors where applicable, with no
workflow-policy change hidden in design work. Prefer local Mac for new native
validation; existing required hosted checks remain binding. Do not rerun
unrelated approved benchmarks just for this documentation change.

### O. Required user documentation and next actions

The final SDK reference, command reference and filtering how-to must preserve:

- The cumulative-level table, inferred depth, valid mixed prefixes and explicit
  ceiling errors, with metadata-versus-payload request/cost examples.
- The annotation-location table and descriptor-versus-blob/source distinctions.
- Filter-condition terminology, repeated AND per occurrence, `[0]` versus `[]`,
  independent layer conditions, absence/null/inequality/presence examples and
  exact condition/UTF-8 byte limits.
- Fully qualified digest lists, JSON arrays, no-match text/empty array,
  deduplication and non-successful incomplete queries.
- Platform provenance/matching, separate-invocation tag pinning, config-filter
  cost, default all-platform behavior and selected layout validation/push.
- The metadata-specific 64 MiB default versus the unchanged pull-content
  budget, sized workload/read-count examples, missing-index-platform policy
  and explicit generic-config/direct-leaf recovery.
- Safe condition-number/UTF-8-offset troubleshooting and the distinct CLI
  root-pinning versus leaf-only generic-output workflows.

Review the formal document and proposed package order; authorize design merge
and runtime Build separately. No service partner/legal rollout checklist is
applicable beyond this library/CLI's tests, documentation and release gates.

### P. References

- [Original feature requirements](https://github.com/toddysm/regshape/issues/291).
- [Initial design discussion](https://github.com/toddysm/regshape/issues/331).
- [Filtering scope and clarifications](https://github.com/toddysm/regshape/issues/332).
- [Formal publication work item](https://github.com/toddysm/regshape/issues/334).
- [Complete artifact design](../cli/artifact-pull.md).
- [Artifact library reference](artifacts.md).
- [Artifact command reference](../cli/artifact.md).
- [SDK entry points and library/CLI boundary](../../docs/library/README.md).
- [OCI index specification](../../.github/skills/regshape-dev/references/oci-image-spec-source/image-index.md).
- [OCI config specification](../../.github/skills/regshape-dev/references/oci-image-spec-source/config.md).
