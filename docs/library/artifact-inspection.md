# Remote metadata inspection and image selection

<!-- doc-type: reference -->

These Python application programming interfaces (APIs) target unreleased 0.2
development builds, not the published 0.1.1 package. Import them from
`regshape.libs.artifacts`; no Click context or `regshape.cli` import is required.
See the [workflow](../guides/select-artifact-platform.md) and
[complete-pull API](../../specs/operations/artifacts.md).

## Entry points and ownership

```text
compile_filters(conditions: Sequence[str]) -> FilterQuery
inspect_artifact(client, repo, reference, *, query=None, metadata=None,
                 limits=None, progress_callback=None, download_options=None,
                 download_status_callback=None) -> ArtifactInspectionResult
discover_platforms(client, repo, reference, *, limits=None,
                   progress_callback=None, download_options=None,
                   download_status_callback=None) -> PlatformDiscoveryResult
PlatformSelector.parse("OS/ARCH[/VARIANT]", *, os_version=None) -> PlatformSelector
select_platform(discovery, selector) -> PlatformCandidate
```

`client` is a borrowed configured `RegistryClient`; `repo` is its relative
repository and `reference` a tag or lowercase SHA-256/SHA-512 digest. Scans
resolve a tag once and use an invocation-private verified content cache.
They inspect supported nested Open Container Initiative (OCI)/Docker indexes
without downloading layers, following descriptor URLs, subjects or reverse
referrers. Configs are read only when necessary for the query or a direct-image
platform view. Authentication, retry and transport errors retain their existing
types. Receipt currently uses private native Linux/macOS staging; Windows fails
closed. Apply the [storage trust prerequisites](../../specs/operations/artifacts.md#safe-storage-and-snapshot-consumers).

Results own metadata values, not open files, temporary namespaces or live clients.
Records are frozen but nested mappings and existing
[Descriptor/Platform values](../../src/regshape/libs/models/descriptor.py) are
not deeply immutable. Callbacks are synchronous; their exceptions propagate
unchanged after owned cleanup. Download policy and status callbacks follow the
[shared transport contract](downloads.md); status callbacks require pooled mode.

| Result/type | Contract |
|---|---|
| `ArtifactInspectionResult` | `source`, `resolved_reference`, `root`, `complete`, ordered unique `matching_references`, all `occurrences`, safe `issues` |
| `MetadataOccurrence` | `parent_digest`, `ordinal`, zero-based `path`, original `descriptor`, separate fetched `manifest`/`config`, `source_states`, tri-state `match` |
| `InspectionIssue` | Safe `code`/`message`, nullable `digest`/`path`; no condition literals or config contents |
| `PlatformDiscoveryResult` | Source/root identity, `complete`, ordered `platforms`, `excluded`, `issues`; `to_dict()` returns specialized schema version 1 |
| `PlatformCandidate` | Full manifest descriptor, combined known platform claims, `evidence` (`index-descriptor` or `config`), every compatible occurrence |
| `PlatformExclusion` | Manifest/occurrences and `attestation`, `non-image` or `unsupported-media-type` reason |
| `FilterQuery` | Frozen parsed conditions, `required_metadata`, `condition_count`, UTF-8 `byte_count`; raw text is not retained in its representation |
| `FilterMatch` | Compare `MATCH`, `NO_MATCH`, `UNRESOLVED` explicitly, never by truthiness |

Unavailable namespaces are not empty mappings. A potentially matching unresolved
leaf makes `complete=False`; never present its partial matches as complete.
Unsupported structural entries can instead be nonfatal issues with a complete
supported-leaf result. Inspect issues even when complete. The CLI surfaces safe
issues on stderr and emits no generic success list when incomplete.

## Source levels and costs

`metadata` accepts `MetadataLevel`, not an instruction to fetch everything:

| Cumulative ceiling | Permitted condition sources |
|---|---|
| `DESCRIPTORS` / `descriptors` | `descriptor.*` |
| `MANIFESTS` / `manifests` | descriptor and `manifest.*` |
| `CONFIGS` / `configs` | descriptor, manifest and `config.*` |

Omission infers the minimum required depth. Mixed prefixes are valid under a
sufficient ceiling. `CONFIGS` with a manifest-only condition is valid but does
not force configs. A config condition under `MANIFESTS` fails before effects.
Structural root/nested index reads remain necessary even at descriptor depth;
a direct root manifest must be received to identify it.

`InspectionLimits()` defaults to 64 MiB total distinct received/used embedded
metadata, 16 MiB per manifest/index, 16 MiB per config, 100,000 addresses,
500,000 edges and depth 64. Values are positive non-boolean integers. Unreceived
layer sizes do not reserve metadata bytes. Repeated addresses are charged once,
while occurrence paths remain separate. Raising a cap is explicit; exhaustion
raises rather than returning truncated success.

The controlled 512-leaf, 64-condition, up-to-32-layer profiles use combined
indexes under 1 MiB and per-manifest/config bodies at most 16 KiB:

| Flat workload requiring every leaf | Distinct receipts before auth/retries |
|---|---|
| Descriptors | 1 |
| Manifests | 513 |
| Configs | 1,025 |

Depth-eight variants add seven structural receipts. Measured config-profile
metadata stays below 17 MiB; this is a fixture bound, not a general registry
guarantee. Actual elapsed time, HTTP response bytes and occurrence/issue/reference
bookkeeping are retained by the
[controlled integration gates](../../src/regshape/tests/test_artifact_metadata_integration.py)
in CI observation artifacts. No latency or adoption benefit is inferred.

## Annotation locations and conditions

| Location | Path |
|---|---|
| Index entry referencing a leaf | `descriptor.annotations["com.example.channel"]` |
| Image manifest itself | `manifest.annotations["com.example.channel"]` |
| Config descriptor in the manifest | `manifest.config.annotations["com.example.channel"]` |
| Layer descriptor | `manifest.layers[0].annotations["com.example.role"]` |
| Labels inside the fetched config | `config.config.Labels["com.example.channel"]` |

Quoted keys are literal, preserving dots, slashes and case. Parent index
annotations are not inherited. A direct root has an identity-only descriptor:
its config platform never becomes `descriptor.platform.*`. Config-descriptor
annotations require only a manifest; config labels require recognized config
receipt.

Each condition is one typed comparison, `exists(path)` or `contains(path, scalar)`.
Repeated conditions combine with AND on the **same occurrence**. Conditions
cannot combine separate occurrences' annotations, even for one digest. Matching
identities are deduplicated after evaluation.

- `[0]` means the first element; `layers[]` means any layer, including nonzero
  positions. Two `layers[]` conditions may match different layers; no shared
  same-layer binding is implied.
- Missing keys, out-of-range positions and known absence never satisfy a
  comparison, including `!=`. Null is a present JSON value for `exists`, but
  cannot be traversed as an object/array. Known field/container types remain
  enforced; malformed typed arrays are errors, not missing data.
- `contains` means case-sensitive substring containment for strings or typed
  scalar membership for arrays. No boolean/string/number coercion is applied.
- Limits are exactly **64 conditions** and **65,536 combined UTF-8 bytes** in
  option values, without inserted separators. Input is rejected, never truncated.

See [pure condition details](README.md#pure-filter-conditions) for decimal/null,
container and operator rules. `FilterValidationError(ValueError)` has safe
`reason`, nullable one-based `condition_index` and UTF-8 `byte_offset`.
Messages/representations omit keys and literals; CLI usage errors exit 2.

## Platform selection and selected output

`PlatformSelector` is frozen: `os`, `architecture`, nullable `variant`,
nullable `os_version`. OS/architecture/variant ASCII tokens lowercase; there
are no architecture aliases, host inference or assumed `v8`. Omitted variant
is unconstrained, not a default. OS version is an exact case-sensitive literal.
OS features are displayed and checked for consistent evidence, not host-matched.

Indexed platforms come from descriptor evidence without implicit sibling-config
fallback. Missing required indexed OS/architecture makes discovery incomplete.
Explicitly requested unknown variant/version is unresolved. Compatible repeated
claims share a candidate; conflicting known claims fail, never first-match.
A direct image instead uses its verified recognized config.
`select_platform` is pure: one distinct matching image succeeds, zero is
`no-match`, multiple is `ambiguous`, incomplete evidence is `incomplete`.

`pull_artifact` and `preflight_artifact_pull` accept keyword-only `platform`,
`filters: FilterQuery`, `metadata` and `inspection_limits`. Selection happens
inside one pinned pull/transport/report lifetime, not public inspect followed by
a second mutable-tag pull. Pure `preflight_artifact_inspection` and
`preflight_artifact_selection` validate source/policy before credentials,
telemetry or filesystem effects; see the [preflight reference](../../specs/operations/artifacts.md#python-application-programming-interface).

The selected config is mandatory even for descriptor-only scanning. Its
OS/architecture and shared optional fields must agree with descriptor evidence.
Effective fields use config values then compatible known descriptor values,
with per-field provenance. Source-wide claims remain relevant when a filter
rejects an occurrence. Combined selection skips conclusive platform mismatches
before deeper config reads.

The 64 MiB selected metadata budget is separate from the unchanged **1 TiB**
whole-pull default. Examined metadata spends both budgets; layers spend only the
whole-pull budget. Reused content is not double charged. An explicit
`InspectionLimits` is a complete policy, including its default total; when
lowering whole-pull bytes, also set an explicit metadata total no larger than it.
The [complete-policy example](../../specs/operations/artifacts.md#explicit-single-image-selection)
shows config-cap overrides.

Required subject closure is fenced before layers. Only complete known
same-platform images are allowed; index/different-platform/unknown/non-image
subjects, cycles, role conflicts and exhausted budgets fail before publication.
Unselected siblings and reverse referrers are not collected. Original selected
manifest/config/layer bytes are retained under their original digests inside the
usual one-entry OCI wrapper, with source-tag annotation and known selected
platform. No incomplete source index or invented filtered-index digest is emitted.
Recursive validation/push and directory/gzip-tar formats use the normal path.

`ArtifactPullResult.selection` is nullable and omitted from default `to_dict()`.
Selected serialization adds:
`source_root`, `manifest`, nullable `requested`, `filter_count`, `platform`,
`field_evidence`, `metadata_objects`, `metadata_bytes`,
`scope="selected-image-closure"`. Metadata counters cover examined addresses
**absent from stored output**; ordinary result counters cover published content.
`source`/`resolved_reference` identify the queried root, while `root` identifies
the selected image. Raw condition literals are never serialized.

`ArtifactSelectionError(ArtifactError).reason` is `no-match`, `ambiguous`,
`incomplete`, `config-mismatch`, `unsupported-image` or `subject-scope`.
Other malformed graph, integrity, storage and budget failures retain their
existing taxonomy. No-selector/no-filter calls retain the complete all-platform
graph path. Failed selection publishes nothing; failures after completed
publication retain the existing completed-output ownership semantics.

## Direct library workflow

```python
from regshape.libs.artifacts import (
    PlatformSelector, compile_filters, inspect_artifact, pull_artifact,
)
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="registry.example"))
query = compile_filters([
    'manifest.annotations["com.example.channel"] == "stable"',
    'config.os == "linux"', 'config.architecture == "arm64"',
])
scan = inspect_artifact(client, "team/app", "stable", query=query)
for issue in scan.issues:
    print(issue.code, issue.digest, issue.path)  # safe diagnostics, not raw config
if not scan.complete:
    raise RuntimeError("Required metadata is incomplete")
if len(scan.matching_references) != 1:
    raise RuntimeError("Refine the query until exactly one image matches")

# Consume the returned immutable leaf identity; never choose the first of many.
leaf_digest = scan.matching_references[0].rsplit("@", 1)[1]
result = pull_artifact(
    client, "team/app", leaf_digest, "./app-arm64",
    platform=PlatformSelector.parse("linux/arm64"),
)
assert result.selection is not None
print(result.root.digest, result.selection.field_evidence)
```

Use a new output under an existing trusted parent. Results contain potentially
sensitive metadata mappings: do not log raw configs, environment or build
commands. Progress `scope="metadata"` is verified receipt, not selected-content
acceptance; reused bytes keep their transfer identity across scopes. Opt-in
[request reports](request-reports.md) retain actual physical requests, retries
and authentication separately from stored selected content.
