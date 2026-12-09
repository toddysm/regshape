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
  [local validation observations](../../specs/operations/artifacts.md#local-validation-observations)
  for actual byte counters, pass purpose and cleanup lifetimes. Archive
  preparation/packing byte observations and CLI rendering in the
  [approved validation-progress design](../../specs/validation-progress.md#pm-2-api-contracts-and-compatibility)
  remain separate integration work.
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
