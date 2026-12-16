# Python SDK overview

<!-- doc-type: overview -->

Use `regshape.libs` directly to build Python tools without a Click command
context. The libraries own every capability; the CLI only adapts user input and
presentation. This overview links registry operations and the entry points
delivered by [#163](https://github.com/toddysm/regshape/issues/163). New APIs
described here target unreleased 0.2 development builds. Linked interfaces may
differ from the published 0.1.1 package, including methods and arguments absent
from that release; do not assume a PyPI installation supports these examples.
Click is still installed for the CLI, but importing the library does not import
Click or `regshape.cli`.

## Client setup

Import `RegistryClient` and `TransportConfig` from `regshape.libs.transport`.
Construct a client with `RegistryClient(TransportConfig(registry="registry.example.com"))`,
using your ASCII registry hostname (optionally with a port, without a URL scheme),
then pass the caller-owned client to registry operations. See the
[client setup example](manifests.md#protocol-defaults) and
[scoped authentication and ownership](downloads.md#scoped-authentication-and-ownership).
Non-ASCII registry authorities raise `ValueError` during configuration validation,
before credential lookup or request preparation in either transport. Use the
ASCII punycode spelling for an internationalized domain name.

Bare `docker.io`, `index.docker.io` and `registry-1.docker.io` (ASCII case-insensitive)
dispatch directly to `registry-1.docker.io` in ordinary and pooled transports.
`client.config.registry` retains the supplied spelling; `client.base_url` exposes
the dispatch URL. Explicit ports, trailing dots, whitespace, paths, userinfo and
lookalike hosts do not receive this mapping. Authentication trusts only the
actual API origin, not redirected alias hosts; valid external token realms and
successful content-delivery-network redirects remain supported. This routing
uses [fixed read-only credential aliases](auth.md#resolve_credentials) as well.
Storage and logout remain exact-key-only; reference defaults and repository
names do not change. See [helper faults and recovery](auth.md#helper-faults-and-safe-recovery)
for the distinction between absent credentials and a broken configured helper.

## Entry points

- **Installed identity:** `get_version_info` in `regshape.libs.version` returns
  an immutable installed version/build/full-release-commit identity, using only
  local metadata. See the [identity API reference](version.md) for dev/unknown
  boundaries, explicit errors and exact CLI output. Follow the
  [installation and known-target upgrade guide](../guides/version-reporting.md)
  for frozen release identities, direct source/Git and editable behavior.
- **Telemetry:** `TelemetryConfig` and `telemetry_session` in
  `regshape.libs.decorators` configure scoped diagnostics and cleanup; see
  [managed telemetry scopes](telemetry.md#managed-telemetry-scopes).
- **Request reports:** `RequestReportCollector` in `regshape.libs.decorators`
  collects opt-in transfer metadata without a CLI context. See
  [collection, export and failure inspection](request-reports.md),
  [the versioned schema](request-reports.md#schema-version-2) and
  [compatibility/resource evidence](request-report-validation.md).
- **Authentication:** `verify_credentials` and `login` in `regshape.libs.auth`
  verify explicit credentials, with optional persistence through login.
  `validate_login_configuration` checks Hub read/write-helper consistency
  before an application collects input. `RegistryCredentials` and
  [`resolve_auth_credentials`](auth.md#resolve_auth_credentials) carry stored
  username/password and Docker identity-token material separately.
  `RegistryClient` owns automatic ordinary/pooled negotiation; use
  [`TransportConfig.identity_token`](auth.md#identity-token-authentication)
  for an explicit in-memory token. The legacy `resolve_credentials` tuple API
  supports password/anonymous results and rejects identity-bearing snapshots.
  See [credential verification](auth.md#verify_credentials), [login](auth.md#login)
  and [identity-token recovery](../guides/credential-setup.md#identity-token-recovery).
- **Manifests:** `regshape.libs.manifests` owns
  [protocol defaults](manifests.md#protocol-defaults) and `resolve_digest` for
  [tag-to-digest resolution before listing referrers](manifests.md#resolve-a-tag-and-list-referrers).
- **References:** `regshape.libs.refs` provides
  [digest classification and validation](../guides/artifact-options.md#classify-and-validate-sdk-references)
  and [plain-repository parsing with an unsafe-input guard](../guides/artifact-options.md#parse-plain-repositories-and-reject-unsafe-input).
- **Typed metadata conditions:** `compile_filters`, `FilterQuery`,
  `MetadataLevel`, `FilterMatch` and `FilterValidationError` in
  `regshape.libs.artifacts` compile and evaluate in-memory conditions without
  registry access. See [pure filter conditions](#pure-filter-conditions).
  Registry scanning is exposed separately through
  [bounded metadata inspection](#bounded-registry-metadata-inspection).
  [Remote metadata and selected-image API reference](artifact-inspection.md)
  documents the delivered inspection, platform selection and pure preflight APIs;
  follow the [discovery-to-pull workflow](../guides/select-artifact-platform.md).
- **Layout preparation and updates:** `prepare_layer_content` in
  `regshape.libs.layout` prepares bytes and media types for
  [staging layers](../guides/create-oci-layout.md#prepare-and-stage-a-layer-from-python);
  `update_config_with_result` reports
  [whether this update made the manifest stale](../guides/create-oci-layout.md#post-generation-update-helpers),
  not its overall validity or pre-existing staleness.
- **Local layout inspection:** `inspect_layout` in `regshape.libs.layout`
  returns a bounded immutable occurrence tree with source-owned metadata,
  partial diagnostics and versioned hierarchical JSON. See the
  [inspection SDK reference](layout-inspection.md) for Linux/macOS safe-open
  requirements, independent limits and the metadata-only boundary.
  `summarize_layout` produces pure in-memory
  [evidence-based groups and observed counts](layout-inspection.md#summarize_layout)
  without rescanning files or hiding individual indexes.
  Follow the [local inspection walkthrough](../guides/inspect-oci-layout.md)
  for CLI forms, the pinned BusyBox/referrer example and incomplete recovery.
  [`read_index`](layout-inspection.md#read_index) remains an unchanged,
  non-deprecated entry-point-only reader.
  The contributor-only [validation profiling baseline](validation-profiling.md)
  documents bounded offline pass/I/O measurements, not a performance acceptance
  result.
- **Typed validation observations:** `ValidationProgress`,
  `ValidationProgressCallback`, `ValidationScope`, `ValidationState` and
  `ValidationPhase` in [`regshape.libs.validation`](../../src/regshape/libs/validation.py)
  provide immutable in-process metadata without importing transport or command-line
  modules. Counts are absolute per pass; `is_acceptance_pass` identifies the
  SDK-designated object-acceptance pass, never its success. Copying and packing
  are not acceptance passes, and packing starts its own verified-object count.
  Interleaved activities retain independent cumulative counts and object
  deduplication when their unfinished pass is resumed; terminal passes never reopen.
  The three enums are closed within a compatible release line; expanding or
  reinterpreting their members is breaking. There is no wire-serialization
  contract or schema version. `pull_artifact`, `snapshot_layout`,
  `DirectorySnapshot`, `ArchiveSnapshot` and recursive `validate_layout` accept
  an optional keyword-only `validation_callback`; see
  [validation-progress reference](validation-progress.md) for all fields,
  implemented pass mappings, archive preparation/packing counters, callback
  errors and cleanup lifetimes. The
  [captured CLI frames](validation-progress.md#terminal-rows-and-controls)
  show aligned receipt/acceptance rows, phase colors and output controls.
- **Blob results:** `upload_blob_stream_result`, `upload_blob_chunked_result`
  and `mount_blob_result` in `regshape.libs.blobs` return library-owned
  [upload/mount result metadata](transfer-progress.md#upload-and-mount-results);
  see the [full blob operations reference](../../specs/operations/blobs.md#public-operations)
  for retrieval, verification, upload, mounting and deletion.
- **Ping:** `ping` and `PingResult` in `regshape.libs.ping` expose connectivity
  and opt-in [authentication-required results](ping.md#ping).
- **Docker push:** `push_image` in `regshape.libs.docker` accepts a
  [caller-provided registry client](../guides/docker-desktop-integration.md#supplying-a-registry-client-from-python)
  and returns library-owned push totals.

Each linked reference documents inputs, results, errors and compatibility.
Additive result APIs preserve the older descriptor/digest-string APIs; consult
the operation reference before opting in to new result shapes or behavior.

## Bounded registry metadata inspection

`inspect_artifact(client, repo, reference, *, query=None, metadata=None,
limits=None, progress_callback=None, download_options=None,
download_status_callback=None)` accepts a caller-configured registry client.
It resolves the root once, traverses supported nested OCI/Docker indexes in
source order, and returns an `ArtifactInspectionResult`. It never fetches layer
payloads, follows descriptor URLs, traverses subjects or enumerates referrers.

```python
from regshape.libs.artifacts import compile_filters, inspect_artifact

# client is an existing configured RegistryClient.
result = inspect_artifact(client, "team/app", "stable", query=compile_filters([
    'descriptor.platform.os == "linux"',
    'config.config.Labels["com.example.channel"] == "stable"',
]))
if not result.complete:
    raise RuntimeError("Required metadata was unresolved; inspect result.issues")
references = result.matching_references
pinned_root = result.resolved_reference
```

An empty query enumerates supported leaf references. `matching_references`
contains fully qualified digest references, deduplicated **after** matching
each occurrence independently. `occurrences` preserves root/index/leaf/opaque
entry paths, immediate parent digest, ordinal, original descriptor claims,
separate manifest/config mappings, namespace `source_states`, and leaf `match`.
Missing fields in available metadata are known absence; unfetched or unsupported
namespaces remain unresolved. Unsupported structural entries produce safe
`InspectionIssue` diagnostics rather than becoming image candidates. An
unresolved potentially matching leaf makes `complete=False`; callers must not
present its partial reference list as a complete answer. Fatal integrity,
malformed metadata, network and budget errors still raise.

`metadata` accepts `MetadataLevel` and is a cumulative ceiling, not a request
to eagerly read configs. Conclusive descriptor/manifest rejection avoids deeper
receipt. Reused content is verified once but each descriptor occurrence retains
its own annotations and source path. A direct manifest has a synthesized
identity-only root descriptor: its manifest annotations and config platform
never become `descriptor.*`.

`InspectionLimits` extends `ArtifactLimits`, overriding aggregate
`max_total_bytes` to **64 MiB** and adding **16 MiB** `max_config_bytes`.
`max_manifest_bytes` remains **16 MiB**; the inherited 100,000-address,
500,000-edge, depth-64 and JSON-depth-128 bounds remain. Budgets accept exact
limits and reject overages; explicit positive integer overrides are supported.
Only distinct received/used embedded metadata is byte-charged, not unreceived
layer sizes. Receipt uses existing private Linux/macOS staging and removes it
before returning, including on exceptions/cancellation. Results hold metadata
values, not payload bytes, file handles or a live client. Records are frozen,
but nested metadata mappings and existing `Descriptor`/`Platform` values are
not deeply immutable. Config metadata numbers with fractions/exponents use
`decimal.Decimal`, preserving their original precision for conditions.

`discover_platforms(client, repo, reference, *, limits=None,
progress_callback=None, download_options=None, download_status_callback=None)`
uses the same walker. `PlatformDiscoveryResult.platforms` contains ordered
`PlatformCandidate` values with manifest, platform, evidence and occurrences.
Indexed leaves use `evidence="index-descriptor"` without fetching sibling
manifests/configs. A direct image uses its verified recognized config and
`evidence="config"`. Missing indexed OS/architecture yields
`indexed-platform-incomplete` and `complete=False`, with no implicit config
fallback. Explicit generic `config.os`/`config.architecture` queries can instead
recover direct leaf references. Optional variant/version/features remain
unknown when absent; tokens are normalized without architecture aliases or
host inference. Optional null platform fields in a direct image config also
mean unknown; indexed descriptor platform fields retain strict validation.
Conflicting known claims for a digest raise `ArtifactError`.
Known attestations, non-images and unsupported types appear in `excluded`.
`to_dict()` returns the version-one platform JSON shape with provenance,
nullable source locations and safe issues; it never includes config documents.

Both operations borrow caller authentication/transport and reuse pooled or
explicit legacy download policy, artifact progress and opt-in request reporting.
Status callbacks require pooled transport. Input policy/callback errors occur
before effects. Existing auth/manifest/blob/transport exceptions retain their
taxonomy; observer exceptions propagate unchanged after owned cleanup. This
library slice is also exposed by the thin metadata commands and explicit
selected-pull adapters; see the [full API contract](artifact-inspection.md).

## Pure filter conditions

Compile a sequence containing one comparison, `exists(path)` or
`contains(path, scalar)` per string. Conditions use `descriptor.*`, `manifest.*`
or `config.*` wire-format paths. JSON-string keys preserve dots, slashes and
case; fixed array indexes are zero-based. Comparisons are `==`, `!=`, `<`, `<=`,
`>` and `>=`; ordering requires finite numbers, without boolean/string coercion.
Numeric literals retain decimal precision, so integer, decimal and exponent
spellings of the same value compare identically even above `2**53`. In-memory
integers and `decimal.Decimal` values are exact; finite floats use their
JSON-roundtrippable decimal spelling. To preserve original fractional metadata
precision, decode it with `json.loads(..., parse_float=Decimal)` before evaluation;
precision already lost by an earlier float conversion cannot be recovered.
`contains` tests case-sensitive string substrings or typed membership in scalar
arrays. Known path shapes are enforced at evaluation: an array-valued field
cannot satisfy substring containment by supplying a string, nor can a
string-valued field satisfy array membership. Known string arrays require every
element to be a string; generic config-extension arrays may mix scalar types
without treating booleans as numbers. Fixed-index access still validates
non-nullable elements in known typed arrays; it cannot treat a malformed null
element as a nullable property. Generic extension-array nulls remain present
JSON values.
General functions, boolean/grouping expressions, executable code and
recursive paths are rejected.
Known object containers such as `config.config.Healthcheck` support presence and
null comparisons, not scalar comparison, ordering or containment; invalid
container operators fail during compilation. Healthcheck child keys remain
generic JSON, so `contains(config.config.Healthcheck.Test, "CMD")` and
`config.config.Healthcheck.Test[0] == "CMD"` are valid.

```python
from regshape.libs.artifacts import (
    FilterMatch, MetadataLevel, compile_filters,
)

query = compile_filters([
    'manifest.layers[].annotations["com.example.role"] == "base"',
    'manifest.layers[].annotations["com.example.trust"] == "verified"',
])
query.validate_metadata(MetadataLevel.MANIFESTS)
result = query.evaluate(manifest={
    "layers": [
        {"annotations": {"com.example.role": "base"}},
        {"annotations": {"com.example.trust": "verified"}},
    ],
})
assert result is FilterMatch.MATCH
```

Repeated conditions combine with AND on **one candidate/descriptor occurrence**.
Each `layers[]` condition is independent, so the example can match different
layers of the same image. `[0]` targets only the first layer; no other array
expansion or unknown-layer same-element grouping is supported. Preserve
occurrences even when their content digests repeat. Do not combine source
mappings from different occurrences, inherit index annotations or merge
descriptor/config/manifest annotations.

`query.required_metadata` and `query.validate_metadata()` report minimum source
depth; they do not fetch anything. An explicit ceiling is cumulative:
`DESCRIPTORS` permits descriptor conditions, `MANIFESTS` adds manifest conditions,
and `CONFIGS` adds config conditions. A higher ceiling does not require unused
reads. `validate_metadata` rejects conditions above it before effects.

Pass borrowed, structurally verified wire mappings to `query.evaluate`;
neither they nor the option sequence are retained or mutated. An omitted/`None`
source is unfetched or unsupported and produces `FilterMatch.UNRESOLVED` when
needed. An available empty mapping has known-absent keys. Missing keys,
out-of-range indexes and valid empty layer arrays do not match comparisons,
including inequality. Explicit null is present for `exists`, equals null and
differs from non-null values; it cannot be traversed as an object/array.
Null-literal equality/inequality also accepts nullable config containers such as
`config.config.Labels == null` and `config.config.Entrypoint != null`. Present
non-null containers differ from null; missing containers match neither
comparison. This does not enable non-null object/array equality or permit
malformed required manifest layer arrays.
An any-layer inequality means at least one present unequal value, not universal
inequality. A conclusive false AND condition gives `NO_MATCH` despite another
unresolved condition. Compare enum members explicitly, not their truthiness.
Invalid supplied container/value types raise `ArtifactError`, even when another
condition determines the result. The evaluator is not a replacement for
whole-document Open Container Initiative (OCI) structural/integrity validation.

The compiler accepts at most **64 conditions** and **65,536 combined UTF-8 bytes**,
counting all whitespace and no synthetic separators. One `[]` comparison counts
once, regardless of the number of layers. An empty query matches and requires
only descriptors. `FilterValidationError` is a `ValueError` with safe `reason`,
`condition_index` and `byte_offset` fields. Positions are one-based; byte offsets
refer to the offending option and are `None` when unknown. Count overflow
identifies option 65; byte overflow identifies the crossing option/byte.
Messages, exception representations and query representations omit condition
keys/literals. Do not log original options, configs or private parsed fields.
These APIs perform no credential lookup, telemetry, network or filesystem work.

## Other registry operations and downloads

- [Tags](../../specs/operations/tags.md#public-operations) list one or all pages
  and delete tags through `regshape.libs.tags`.
- [Catalog](../../specs/operations/catalog.md#public-operations) lists registry
  repositories with pagination through `regshape.libs.catalog`.
- [Referrers](../../specs/operations/referrers.md#public-operations) discover
  attached artifacts by subject digest through `regshape.libs.referrers`.
- [Complete artifacts](../../specs/operations/artifacts.md#python-application-programming-interface)
  use `regshape.libs.artifacts` for directory/archive receipt and verification;
  read the [native storage and private-namespace prerequisites](../../specs/operations/artifacts.md#safe-storage-and-snapshot-consumers)
  before use. Windows is unsupported and fails closed.
- **Selected components:** `download_config`, `download_layer` and
  `preflight_component_download` in `regshape.libs.components` save only the
  selected registry blob from one pinned simple manifest. See the
  [SDK reference and direct Python examples](components.md)
  and [source reference](../../src/regshape/libs/components.py). A new file is
  required; no stdout, overwrite, index traversal, embedded/URL fallback or
  payload transformation is supported. Native publication requires Linux/macOS;
  Windows fails closed. A complete file remains after errors occurring after
  publication, including late observer/cleanup failures. Even verified private
  bytes are cleaned after prepublication failure when safe; staging handoff is
  not publication.
- [Downloads](downloads.md) covers `DownloadOptions`, batch blob acquisition
  and typed status/statistics, including retry and caller-ownership contracts.

## Related documentation

- [Library/CLI architecture boundary](../../specs/architecture.md#librarycli-boundary)
- [Capability inventory and delivery evidence](../project-state.md#capability-inventory)
- [All guides and references](../index.md#guides-and-references)
