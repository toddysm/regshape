# Project state

<!-- doc-type: overview -->

Download delivery reconciled on **2026-11-19 (UTC)** against
[main at 5c2cc7b](https://github.com/toddysm/regshape/commit/5c2cc7b6521928ed39a2de983ed93c7e3597fd45)
and current issue states, native sub-issues and merged pull requests.
The original baseline was captured on 2026-10-30 at
[ed17d2e](https://github.com/toddysm/regshape/commit/ed17d2eef64da73528998e5c0917dff4e91820c5);
unchanged capability evidence is retained below. Parallel-download foundations,
functional interleaved progress, ranged blob downloads and parallel artifact
acquisition are merged, along with visual formatting, final user documentation
and owner-accepted compatibility/performance/registry validation. All 11 direct
children of [#131](https://github.com/toddysm/regshape/issues/131) and nested
retry-documentation [#143](https://github.com/toddysm/regshape/issues/143) are
closed as completed. Controlled Linux performance passed; the macOS ranged
performance limitation and Docker Hub backend-pinning exception remain explicit.
This inventory distinguishes implemented behavior from partial capabilities,
unmerged proposals, and planned work. It is a dated snapshot, not an assertion
that every registry or platform has been tested.

CLI/library separation is **Implemented** under
[#163](https://github.com/toddysm/regshape/issues/163), captured on **2026-11-21 (UTC)** at
[main at ad24f24](https://github.com/toddysm/regshape/commit/ad24f249953b9dee91cb98c61bba7a805e3874a7).
All twelve implementation items are delivered. Libraries own every capability
and are usable directly from Python without importing Click or `regshape.cli`.
The CLI only parses/validates arguments, prompts, renders text/JSON/progress
and maps library exceptions to exit codes. Fresh-process tests check root and
telemetry import isolation. Additive SDK APIs preserve existing callers; see the
[SDK overview](library/README.md) for entry points and compatibility contracts,
and the [capability inventory](#capability-inventory) for delivery evidence.

The owner approved the final documentation on 2026-11-22 (UTC), and tracking
issue [#163](https://github.com/toddysm/regshape/issues/163) is closed by the
pull request that records this approval. **Implemented** describes the
delivered capability on main, not release availability; it is targeted for the
[0.2 milestone](https://github.com/toddysm/regshape/milestone/1).

Artifact-oriented option naming is implemented under
[#87](https://github.com/toddysm/regshape/issues/87). The approved
[functional/engineering specification](../specs/cli/artifact-options.md),
shared support, eight-command integration and final user documentation have
all merged; the four required child issues are closed and unblocked.

Manifest GET progress is **Implemented** under
[#90](https://github.com/toddysm/regshape/issues/90). Its
[approved functional/engineering design](../specs/cli/manifest-progress.md)
and native breakdown are recorded in
[design PR #106](https://github.com/toddysm/regshape/pull/106); runtime
implementation of [library observations #105](https://github.com/toddysm/regshape/issues/105)
is merged through [#108](https://github.com/toddysm/regshape/pull/108).
Command integration [#104](https://github.com/toddysm/regshape/issues/104) is merged
through [#109](https://github.com/toddysm/regshape/pull/109). Final user documentation
[#102](https://github.com/toddysm/regshape/issues/102) is merged through
[#110](https://github.com/toddysm/regshape/pull/110). All four required design,
implementation and documentation children are closed and unblocked. This
inventory close-out records the delivered capability; no release is implied.

Complete artifact download and recursive layout push are **Implemented** under
[#91](https://github.com/toddysm/regshape/issues/91). The
[approved functional/engineering specification](../specs/cli/artifact-pull.md)
covers all-platform tag/digest roots, directory/gzip-tar output, config-inclusive
progress and nested-index push round-trip. Design [#120](https://github.com/toddysm/regshape/pull/120)
is merged. Raw receive, graph, archive, recursive push and command/progress
delivery are merged through [#122](https://github.com/toddysm/regshape/pull/122),
[#123](https://github.com/toddysm/regshape/pull/123),
[#124](https://github.com/toddysm/regshape/pull/124),
[#125](https://github.com/toddysm/regshape/pull/125), and
[#126](https://github.com/toddysm/regshape/pull/126). The final
[user workflow](guides/artifact-pull.md), [command reference](../specs/cli/artifact.md),
and [library reference](../specs/operations/artifacts.md) merged through
[final documentation #127](https://github.com/toddysm/regshape/pull/127),
closing [#119](https://github.com/toddysm/regshape/issues/119). All seven required
design, implementation and documentation children are closed and unblocked.
This inventory close-out records completion, not release publication.
Native operations require Linux/macOS with
compatible filesystems and a trusted private namespace; Windows fails closed.
Config and zero-based layer-content downloads are separately **Implemented**
under [#112](https://github.com/toddysm/regshape/issues/112), reconciled on
**2026-11-23 (UTC)** against
[main at 0e37f18](https://github.com/toddysm/regshape/commit/0e37f184a1a53879cd152d65f5c58956f50a75cb).
This is not a required child of #91. All four native design, SDK, CLI and
documentation work items are closed. Approved design
[#198](https://github.com/toddysm/regshape/issues/198) merged through
[#202](https://github.com/toddysm/regshape/pull/202); SDK
[#199](https://github.com/toddysm/regshape/issues/199) through
[#204](https://github.com/toddysm/regshape/pull/204); CLI
[#200](https://github.com/toddysm/regshape/issues/200) through
[#205](https://github.com/toddysm/regshape/pull/205); and final documentation
[#201](https://github.com/toddysm/regshape/issues/201) through
[#206](https://github.com/toddysm/regshape/pull/206). Documentation covers the
[component workflow](guides/artifact-components.md),
[command reference](../specs/cli/components.md) and
[SDK reference](library/components.md). The SDK owns selection, verified receipt
and output safety; `config get` and `layer get` expose those capabilities.
Output is file-only and never overwrites existing entries. Native publication
requires compatible Linux/macOS filesystems; Windows fails closed. This close-out
records delivery on main, not release publication.
Both capabilities target the open 0.2 milestone.

Local Open Container Initiative (OCI) layout inspection is **Implemented** under
[#130](https://github.com/toddysm/regshape/issues/130), reconciled on
**2026-12-01 (UTC)** against
[main at 3440f591](https://github.com/toddysm/regshape/commit/3440f591bab9673ebb744121968b39669d19d0f1).
The approved designs merged through [#218](https://github.com/toddysm/regshape/pull/218)
and [#219](https://github.com/toddysm/regshape/pull/219); the In progress
transition merged through [#220](https://github.com/toddysm/regshape/pull/220).
SDK inspection/summary, expanded/summary CLI forms, the 0.2 `show` warning and
offline compatibility/resource validation are delivered through
[#221](https://github.com/toddysm/regshape/pull/221),
[#222](https://github.com/toddysm/regshape/pull/222),
[#223](https://github.com/toddysm/regshape/pull/223),
[#224](https://github.com/toddysm/regshape/pull/224),
[#225](https://github.com/toddysm/regshape/pull/225) and
[#226](https://github.com/toddysm/regshape/pull/226).
The [SDK reference](library/layout-inspection.md),
[CLI reference](../specs/cli/layout.md#layout-inspect) and
[inspection/how-to and migration guide](guides/inspect-oci-layout.md) document
those contracts. Final documentation
[#217](https://github.com/toddysm/regshape/issues/217) merged through
[#227](https://github.com/toddysm/regshape/pull/227) on 2026-11-27 at
[9be40dfa](https://github.com/toddysm/regshape/commit/9be40dfa9cc45c2708495bd42b9febf24b69d0d2).
All nine required 0.2 design, implementation, validation and documentation
children are closed as completed. This inventory close-out records the
implemented 0.2 capability, not release publication; no runtime tests or
benchmarks were rerun for this documentation-only reconciliation.
The parent remains open for deferred
[0.3 `show` removal #209](https://github.com/toddysm/regshape/issues/209),
which is not a prerequisite for 0.2 inspection delivery. Removal still requires
the warning to have shipped in the actual 0.2 release, not merely merged.
SDK `read_index` is not deprecated.

Tracking is **issues-only** because Project access is unavailable in this
workspace. The linked issues and pull requests remain authoritative for newer
changes. Blob/image live-progress design revision 2 remains in its feature issue, not a
separate design document. All five required implementation/documentation items
are closed and no longer dependency-blocked.

Package version, build-number and release-commit reporting is **Implemented**
under [#129](https://github.com/toddysm/regshape/issues/129). Library, packaging,
root `--version`, release automation, installation validation and final
documentation merged through [#237](https://github.com/toddysm/regshape/pull/237),
[#238](https://github.com/toddysm/regshape/pull/238),
[#239](https://github.com/toddysm/regshape/pull/239),
[#240](https://github.com/toddysm/regshape/pull/240),
[#241](https://github.com/toddysm/regshape/pull/241) and
[#243](https://github.com/toddysm/regshape/pull/243).
Native Homebrew validation passed on hosted macOS under the approved venue
decision [#242](https://github.com/toddysm/regshape/issues/242), not on the local
Mac. This close-out records delivered behavior, not release publication or
approval to publish a particular candidate.

Automatic push/pull request reporting is **Implemented** under
[#254](https://github.com/toddysm/regshape/issues/254), reconciled on
**2026-12-07 (UTC)** against
[main at 02b23b2](https://github.com/toddysm/regshape/commit/02b23b2d27e6ae5366332a53b1fb4eafa66daf3e).
The approved design merged through [#265](https://github.com/toddysm/regshape/pull/265);
library collection, physical observation, pull/push attribution, command rendering
and integrated validation merged through
[#272](https://github.com/toddysm/regshape/pull/272),
[#273](https://github.com/toddysm/regshape/pull/273),
[#274](https://github.com/toddysm/regshape/pull/274),
[#275](https://github.com/toddysm/regshape/pull/275),
[#276](https://github.com/toddysm/regshape/pull/276) and
[#277](https://github.com/toddysm/regshape/pull/277).
Final [workflow/recovery guidance](guides/request-reports.md),
[library reference](library/request-reports.md) and
[command reference](cli/request-reports.md) merged through
[#278](https://github.com/toddysm/regshape/pull/278).
All eight required design, implementation, validation and documentation children
are closed as completed. This close-out records delivered behavior, not release
publication or acceptance of performance/security budgets. Legacy telemetry
remains **Partial**, and the documented native-storage, incomplete-accounting and
metadata-only resource-evidence limits remain explicit.

Homebrew distribution and release-driven formula updates are **Implemented**
under [#63](https://github.com/toddysm/regshape/issues/63), reconciled on
**2026-12-07 (UTC)** against
[main at 2a8f034](https://github.com/toddysm/regshape/commit/2a8f034e912c5e190e63591dd6c4fb9349d566fd).
All six required publication, tap, formula, automation, validation and
documentation children are closed as completed. The final verification
correction [#62](https://github.com/toddysm/regshape/issues/62) is delivered through
[#243](https://github.com/toddysm/regshape/pull/243), with
[verified command and native Homebrew evidence](https://github.com/toddysm/regshape/issues/62#issuecomment-7320649783).
The [installation guide](guides/homebrew-install.md) and
[developer release procedure](../CONTRIBUTING.md#releasing) distinguish installed
releases from validation-only candidates. End-to-end execution of the new
release-to-publication-to-formula-bump flow remains unverified; this close-out
does not publish a release, update the shared tap or certify its current contents.

Docker Hub hostname normalization and credential aliases are **Implemented**
under [#147](https://github.com/toddysm/regshape/issues/147), reconciled against
the same main on **2026-12-07 (UTC)**. All five required design, routing,
credential-resolution, login-safeguard and documentation children are closed
as completed. Routing and credential/login delivery merged through
[#255](https://github.com/toddysm/regshape/pull/255),
[#264](https://github.com/toddysm/regshape/pull/264),
[#266](https://github.com/toddysm/regshape/pull/266) and
[#267](https://github.com/toddysm/regshape/pull/267). Final documentation
[#251](https://github.com/toddysm/regshape/issues/251) and its owner-reviewed
corrections merged through [#268](https://github.com/toddysm/regshape/pull/268),
[#269](https://github.com/toddysm/regshape/pull/269) and
[#270](https://github.com/toddysm/regshape/pull/270). The
[library reference](library/auth.md) and
[command reference](../specs/cli/auth.md) document network identity, credential
precedence, helper failures and recovery. This records unreleased 0.2 delivery,
not live-registry certification.

Docker configuration identity-token refresh support is **Implemented** under
[#148](https://github.com/toddysm/regshape/issues/148), reconciled on
**2026-12-07 (UTC)** against
[main at 4b9d619](https://github.com/toddysm/regshape/commit/4b9d619a6ae539248d9420ff3274989eb00cb87e).
All four required design, credential-resolution, authentication and documentation
children are closed as completed. The approved
[design](../specs/auth/docker-identitytoken-refresh.md) merged through
[#287](https://github.com/toddysm/regshape/pull/287); credential resolution
[#283](https://github.com/toddysm/regshape/issues/283) and ordinary/pooled
authentication [#284](https://github.com/toddysm/regshape/issues/284) merged
together through [#288](https://github.com/toddysm/regshape/pull/288).
Final workflow documentation [#285](https://github.com/toddysm/regshape/issues/285)
merged through [#292](https://github.com/toddysm/regshape/pull/292).
The [library reference](library/auth.md#identity-token-authentication),
[credential-setup guide](guides/credential-setup.md#reuse-an-existing-identity-token-login)
and [command reference](../specs/cli/auth.md#identity-tokens-and-recovery) cover
credential snapshots, identity-token negotiation and recovery. This close-out
records unreleased 0.2 delivery, not release publication or live-provider/Keychain
certification.

Docker-free, macOS Keychain and Podman authentication guidance is **Implemented**
under [#86](https://github.com/toddysm/regshape/issues/86), reconciled on
**2026-12-07 (UTC)** against
[main at ac3a1ac](https://github.com/toddysm/regshape/commit/ac3a1ac26823601bf319de82d52e89a4e1677bef).
The [credential-setup guide](guides/credential-setup.md),
[authentication command reference](../specs/cli/auth.md),
[library storage contract](library/auth.md) and related navigation merged through
[#281](https://github.com/toddysm/regshape/pull/281). The owner authorized
documentation close-out after that merge. This standalone documentation item has
no required children. Its delivery covers configuration discovery, stale-helper
recovery, Keychain setup, explicit Podman sharing, safe verification and migration;
it adds no runtime behavior. Documentation syntax, relative links/anchors,
synthetic configuration/helper checks and command help passed, along with hosted
tests and bot review on the delivered head. No live Keychain, Podman login or
authenticated registry certification was performed, and no documentation build
or Markdown linter is configured. This records unreleased 0.2 documentation
delivery, not release publication or native Podman auth-file discovery.

Local artifact/layout validation progress is **Implemented** under
[#289](https://github.com/toddysm/regshape/issues/289), reconciled on
**2026-12-14 (UTC)** against
[main at c6a41c2](https://github.com/toddysm/regshape/commit/c6a41c2e457e86a891a7c174f61dd62180c99d55).
The [approved design](../specs/validation-progress.md), typed library observations,
directory/archive instrumentation, bounded same-row renderer and command
integration are delivered. All eight original work items and four related
correction/refinement items are closed as completed; final documentation
[#314](https://github.com/toddysm/regshape/issues/314) merged through
[#344](https://github.com/toddysm/regshape/pull/344), and the external report
prerequisite [#326](https://github.com/toddysm/regshape/issues/326) is completed.
All thirteen native descendants, including nested
[#325](https://github.com/toddysm/regshape/issues/325), target milestone 0.2.
Acceptance [#313](https://github.com/toddysm/regshape/issues/313) closed by
[explicit owner acceptance of deviations](https://github.com/toddysm/regshape/issues/313#issuecomment-7630919560):
the <=5% no-op overhead target was not demonstrated and the prescribed
color/monochrome operator exercise was not fully evidenced. Those limitations
remain explicit; no passing performance budget or formal exercise is claimed.
Performance follow-up [#330](https://github.com/toddysm/regshape/issues/330)
remains open, deferred and non-blocking for this capability's close-out.
This inventory-only reconciliation does not rerun runtime tests or benchmarks,
publish a release or implement that follow-up.

**Implemented does not mean released.** Live progress, artifact options and complete-artifact operations target the open
[0.2 milestone](https://github.com/toddysm/regshape/milestone/1); this work did
not publish a release or change the package version.

## Status meanings

- **Implemented:** the described capability is present on the captured main.
- **Partial:** useful behavior exists, but the stated gaps remain.
- **In progress:** implementation is authorized or underway, but the capability
  is not yet complete on main.
- **Planned:** tracked work that has not been implemented.
- **Deferred:** explicitly postponed follow-up work; existing related capabilities
  remain implemented where separately documented.

The **PRD doc** column can link either a product requirements document or an
issue-backed design. Documentation links are classified by purpose. A dash
means no corresponding artifact or verified landing date is recorded here.
Landing dates are UTC dates for the cited addition or extension, not necessarily
the first version of every operation in that row.

## Capability inventory

| Capability | State | Tracking | PRD doc | Docs (arch/dev) | Docs (user) | Landed |
| --- | --- | --- | --- | --- | --- | --- |
| Registry authentication and Docker credential resolution | Implemented | - | - | - | [Command reference: authentication](../specs/cli/auth.md), [How-to: credential setup](guides/credential-setup.md) | - |
| Docker Hub hostname normalization and credential aliases | Implemented | [#147](https://github.com/toddysm/regshape/issues/147), [final documentation #251](https://github.com/toddysm/regshape/issues/251) | [Owner-approved design: Docker Hub identity](../specs/auth/docker-hub-identity.md) | [Library reference: network identity and credential resolution](library/auth.md) | [Command reference: authentication and recovery](../specs/cli/auth.md) | 2026-12-07 |
| Docker configuration identity-token refresh support | Implemented | [#148](https://github.com/toddysm/regshape/issues/148), [#283](https://github.com/toddysm/regshape/issues/283), [#284](https://github.com/toddysm/regshape/issues/284); combined implementation [#288](https://github.com/toddysm/regshape/pull/288); final documentation [#285](https://github.com/toddysm/regshape/issues/285) through [#292](https://github.com/toddysm/regshape/pull/292) | [Reviewed identity-token design](../specs/auth/docker-identitytoken-refresh.md); [design #282](https://github.com/toddysm/regshape/issues/282), merged through [#287](https://github.com/toddysm/regshape/pull/287) | [Credential snapshot/resolution reference](library/auth.md#resolve_auth_credentials); [ordinary/pooled authentication](library/auth.md#identity-token-authentication) | [How-to: credential setup and recovery](guides/credential-setup.md#reuse-an-existing-identity-token-login); [command reference: identity tokens and recovery](../specs/cli/auth.md#identity-tokens-and-recovery) | 2026-12-07 |
| Docker-free, macOS Keychain and Podman authentication guidance | Implemented | [#86](https://github.com/toddysm/regshape/issues/86) | [Documentation requirements](https://github.com/toddysm/regshape/issues/86) | [Storage contract: authentication](library/auth.md) | [How-to: credential setup](guides/credential-setup.md), [Command reference: authentication](../specs/cli/auth.md) | 2026-12-07 |
| Manifest retrieval, metadata, push, and deletion | Implemented | - | - | [API reference: manifests](../specs/operations/manifests.md) | [Command reference: manifests](../specs/cli/manifest.md) | - |
| Metadata/platform discovery, generic filtering and explicit single-platform artifact pull | Implemented | [#291](https://github.com/toddysm/regshape/issues/291); typed filters [#348](https://github.com/toddysm/regshape/pull/348), scanner [#349](https://github.com/toddysm/regshape/pull/349), selected pull [#354](https://github.com/toddysm/regshape/pull/354), CLI [#355](https://github.com/toddysm/regshape/pull/355), controlled validation [#356](https://github.com/toddysm/regshape/pull/356), required final documentation [#357](https://github.com/toddysm/regshape/pull/357); target unreleased 0.2 | [Approved design](../specs/operations/artifact-inspection.md), merged through [#335](https://github.com/toddysm/regshape/pull/335); [#331](https://github.com/toddysm/regshape/issues/331) complete, [#332](https://github.com/toddysm/regshape/issues/332) explicitly superseded by independent `layers[]` conditions | [Library reference: metadata and selection](library/artifact-inspection.md); [Developer reference: pull/validation contracts](../specs/operations/artifacts.md); [Validation evidence: controlled wire/resource gates](../src/regshape/tests/test_artifact_metadata_integration.py) | [How-to: discovery/filter-to-selected-pull](guides/select-artifact-platform.md); [Command reference: artifact](../specs/cli/artifact.md); [Command reference: platform discovery](../specs/cli/manifest.md#manifest-platforms) | 2026-12-16 |
| Blob retrieval/verification, monolithic and chunked upload, mounting, and deletion | Implemented | - | - | [API reference: blobs](../specs/operations/blobs.md) | [Command reference: blobs](../specs/cli/blob.md) | - |
| Registry ping and catalog listing, including catalog pagination | Implemented | - | - | [API reference: catalog](../specs/operations/catalog.md) | [Command references: ping](../specs/cli/ping.md), [catalog](../specs/cli/catalog.md) | - |
| Tag listing/deletion and automatic pagination | Implemented | [#69](https://github.com/toddysm/regshape/issues/69), [merged #70](https://github.com/toddysm/regshape/pull/70) | [Issue specification: #69](https://github.com/toddysm/regshape/issues/69) | [API reference: tags](../specs/operations/tags.md) | [Command reference: tags](../specs/cli/tag.md) | 2026-10-30 |
| Referrer listing/filtering/pagination, including tag-to-digest resolution | Implemented | [#46](https://github.com/toddysm/regshape/issues/46), [merged #68](https://github.com/toddysm/regshape/pull/68) | - | [API reference: referrers](../specs/operations/referrers.md) | [Command reference: referrers](../specs/cli/referrer.md) | 2026-10-30 |
| Local Open Container Initiative (OCI) image-layout authoring, validation, and registry push | Implemented | - | - | [Design: layout creation](../specs/layout/oci-layout-create.md), [design/reference: layout push](../specs/cli/layout-push.md) | [How-to: create layouts](guides/create-oci-layout.md), [command reference: layouts](../specs/cli/layout.md) | - |
| Docker daemon image listing, export/conversion, and registry push | Implemented | - | - | [Design: Docker integration](../specs/docker/docker-desktop-integration.md) | [How-to: Docker integration](guides/docker-desktop-integration.md) | - |
| Opt-in request diagnostics, timing, metrics, and log output | Partial | Ordinary-transfer coverage gaps are not separately filed | - | [Design: telemetry](../specs/telemetry-enhancements.md) | [Option reference: current telemetry flags](#telemetry-options-current-baseline) | - |
| Automatic push/pull request reports, endpoint timings and remote activity summaries | Implemented | [#254](https://github.com/toddysm/regshape/issues/254) | [Locked product and engineering design](../specs/request-reporting.md) | [Developer reference: collector/schema](library/request-reports.md), [validation/resource reference](library/request-report-validation.md) | [How-to: workflow/recovery](guides/request-reports.md), [command reference: coverage](cli/request-reports.md) | 2026-12-07 |
| Quiet-by-default detailed request reports with explicit opt-in | Implemented | [#326](https://github.com/toddysm/regshape/issues/326), [merged #333](https://github.com/toddysm/regshape/pull/333); delivered prerequisite for [final documentation #314](https://github.com/toddysm/regshape/issues/314) | [Captured scope](https://github.com/toddysm/regshape/issues/326) | [Library reference: collector/factory and collection/output policy](library/request-reports.md#collection-and-output-policy) | [Command reference: controls and migration](cli/request-reports.md#migration-from-automatic-development-build-reports), [how-to: workflow](guides/request-reports.md) | 2026-12-13 |
| Request-report group heading colors matching download-progress rows | Implemented | [#305](https://github.com/toddysm/regshape/issues/305), [implementation #351](https://github.com/toddysm/regshape/pull/351); target 0.2 | [Captured presentation requirements](https://github.com/toddysm/regshape/issues/305) | [Library-owned group/reference metadata](library/request-reports.md), [shared renderer contract](library/transfer-progress.md#shared-cli-renderer-contract) | [Command reference: group heading colors](cli/request-reports.md#group-heading-colors) | 2026-12-15 |
| Useful request-report URLs with targeted secret redaction and explicit unsafe mode | Implemented | [Bug #290](https://github.com/toddysm/regshape/issues/290); [safe policy #301](https://github.com/toddysm/regshape/pull/301), [observation/provenance #302](https://github.com/toddysm/regshape/pull/302), [diagnostic safety #303](https://github.com/toddysm/regshape/pull/303), [unsafe opt-in #304](https://github.com/toddysm/regshape/pull/304), [final documentation #347](https://github.com/toddysm/regshape/pull/347) | [Approved design revision 4](../specs/url-redaction.md) | [Library reference: context, collector/schema and privacy](library/request-reports.md), [telemetry/diagnostic safety](library/telemetry.md), [validation/resource evidence and limits](library/request-report-validation.md) | [Command reference: safe/unsafe controls](cli/request-reports.md), [How-to: URL examples, private diagnosis and recovery](guides/request-reports.md) | 2026-12-15 |
| Framework-independent Python library and thin CLI | Implemented | [Feature #163](https://github.com/toddysm/regshape/issues/163); delivered [telemetry #164](https://github.com/toddysm/regshape/issues/164) ([#177](https://github.com/toddysm/regshape/pull/177)), [auth login #165](https://github.com/toddysm/regshape/issues/165) ([#178](https://github.com/toddysm/regshape/pull/178)), [reference validation #169](https://github.com/toddysm/regshape/issues/169) ([#179](https://github.com/toddysm/regshape/pull/179)), [manifest defaults #168](https://github.com/toddysm/regshape/issues/168) ([#180](https://github.com/toddysm/regshape/pull/180)), [referrer resolution #166](https://github.com/toddysm/regshape/issues/166) ([#183](https://github.com/toddysm/regshape/pull/183)), [layer preparation #167](https://github.com/toddysm/regshape/issues/167) ([#184](https://github.com/toddysm/regshape/pull/184)), [stale-manifest reporting #172](https://github.com/toddysm/regshape/issues/172) ([#185](https://github.com/toddysm/regshape/pull/185)), [repository parsing #170](https://github.com/toddysm/regshape/issues/170) ([#186](https://github.com/toddysm/regshape/pull/186)), [blob results #171](https://github.com/toddysm/regshape/issues/171) ([#187](https://github.com/toddysm/regshape/pull/187)), [ping state #173](https://github.com/toddysm/regshape/issues/173) ([#188](https://github.com/toddysm/regshape/pull/188)), [Docker push #174](https://github.com/toddysm/regshape/issues/174) ([#189](https://github.com/toddysm/regshape/pull/189)), [formatting cleanup #175](https://github.com/toddysm/regshape/issues/175) ([#190](https://github.com/toddysm/regshape/pull/190)) | [Issue-backed design: #163, revision 13](https://github.com/toddysm/regshape/issues/163) | [Telemetry boundary](../specs/architecture.md#8-telemetry-decorators), [manifest resolution/defaults](../specs/operations/manifests.md#resolve_digest), [tag delete contract](../specs/operations/tags.md#delete_tag), [layout preparation API](../specs/layout/oci-layout-create.md#prepare_layer_content), [config-update result API](../specs/layout/oci-layout-create.md#update_config_with_result), [blob parsing contract](../specs/cli/blob.md#blob-reference-format), [blob result APIs](../specs/operations/blobs.md#additive-upload-and-mount-result-apis), [ping contract](library/ping.md), [Docker push API](../specs/docker/docker-desktop-integration.md#push_image) | [Telemetry library usage](library/telemetry.md), [authentication API](library/auth.md), [manifest SDK](library/manifests.md), [reference validation](guides/artifact-options.md#classify-and-validate-sdk-references), [repository parser](guides/artifact-options.md#parse-plain-repositories-and-reject-unsafe-input), [SDK layout workflow](guides/create-oci-layout.md#prepare-and-stage-a-layer-from-python), [SDK config updates](guides/create-oci-layout.md#post-generation-update-helpers), [SDK blob results](library/transfer-progress.md#upload-and-mount-results), [ping SDK](library/ping.md), [Docker push SDK](guides/docker-desktop-integration.md#supplying-a-registry-client-from-python) | 2026-11-21 |
| Break Mode request mutation | Planned | [#29](https://github.com/toddysm/regshape/issues/29) | [Issue requirements: #29](https://github.com/toddysm/regshape/issues/29) | [Architecture: Break Mode](../specs/architecture.md) | - | - |
| Break Mode telemetry integration | Planned | [#38](https://github.com/toddysm/regshape/issues/38); depends on #29 | [Issue requirements: #38](https://github.com/toddysm/regshape/issues/38) | [Design: telemetry enhancements](../specs/telemetry-enhancements.md) | - | - |
| Documentation website on GitHub Pages | Implemented | [#372](https://github.com/toddysm/regshape/issues/372); [site #392](https://github.com/toddysm/regshape/issues/392), [command reference #393](https://github.com/toddysm/regshape/issues/393), [deployment #394](https://github.com/toddysm/regshape/issues/394), [final documentation #395](https://github.com/toddysm/regshape/issues/395); version menu follow-up [#396](https://github.com/toddysm/regshape/issues/396); delivered PRs [#398](https://github.com/toddysm/regshape/pull/398), [#399](https://github.com/toddysm/regshape/pull/399), [#400](https://github.com/toddysm/regshape/pull/400) | [Approved design, revision 1](https://github.com/toddysm/regshape/issues/372#issuecomment-8263227143) | [Site contributor guide](../website/README.md) | [Documentation site](https://toddysm.github.io/regshape/) | 2026-12-31 |
| Python Package Index (PyPI) release publication | Implemented | [Closed #57](https://github.com/toddysm/regshape/issues/57), [v0.1.1 release](https://github.com/toddysm/regshape/releases/tag/v0.1.1) | - | [Developer guide: contributing](../CONTRIBUTING.md) | [Overview/install reference](../README.md) | - |
| Homebrew distribution and release-driven formula updates | Implemented | [Tracker #63](https://github.com/toddysm/regshape/issues/63), [completed documentation #62](https://github.com/toddysm/regshape/issues/62) | - | [Developer release procedure](../CONTRIBUTING.md#releasing) | [How-to: Homebrew installation](guides/homebrew-install.md) | 2026-12-07 |
| Package version, build-number and release-commit reporting | Implemented | [#129](https://github.com/toddysm/regshape/issues/129) | [Functional requirements](../specs/cli/version-reporting.md#part-i-functional-requirements) | [Engineering design](../specs/cli/version-reporting.md#part-ii-engineering-design), [Build and release guidance](../CONTRIBUTING.md#build-identity) | [Library and root command reference](library/version.md), [Installation and upgrade guide](guides/version-reporting.md) | 2026-12-01 |
| OCI image-specification guidance for the development skill | Implemented | [Closed #66](https://github.com/toddysm/regshape/issues/66), [merged #67](https://github.com/toddysm/regshape/pull/67) | [Issue requirements: #66](https://github.com/toddysm/regshape/issues/66) | [Development skill](../.github/skills/regshape-dev/SKILL.md), [image-specification reference](../.github/skills/regshape-dev/references/oci-image-spec.md) | - | 2026-11-16 |
| Live progress for blob get/upload and layout/Docker push | Implemented | [Feature #72](https://github.com/toddysm/regshape/issues/72), merged [#80](https://github.com/toddysm/regshape/pull/80), [#81](https://github.com/toddysm/regshape/pull/81), [#82](https://github.com/toddysm/regshape/pull/82), [#83](https://github.com/toddysm/regshape/pull/83), [#84](https://github.com/toddysm/regshape/pull/84) | [Lightweight design: #72, revision 2](https://github.com/toddysm/regshape/issues/72) | [Developer reference: transfer callbacks](library/transfer-progress.md), [API reference: blobs](../specs/operations/blobs.md) | [How-to: live transfer progress](guides/live-transfer-progress.md) | 2026-11-03 |
| Artifact-oriented CLI options with compatible legacy aliases | Implemented | [Feature #87](https://github.com/toddysm/regshape/issues/87), merged [#96](https://github.com/toddysm/regshape/pull/96), [#97](https://github.com/toddysm/regshape/pull/97), [#98](https://github.com/toddysm/regshape/pull/98), [#99](https://github.com/toddysm/regshape/pull/99) | [Functional requirements: artifact options](../specs/cli/artifact-options.md#part-i-functional-requirements) | [Engineering design: artifact options](../specs/cli/artifact-options.md#part-ii-engineering-design), [API source: reference parsers](../src/regshape/libs/refs.py) | [How-to: artifact options and migration](guides/artifact-options.md) | 2026-11-04 |
| Canonical artifact, manifest and blob references | Implemented | [#88](https://github.com/toddysm/regshape/issues/88), target unreleased 0.2: [typed references #375](https://github.com/toddysm/regshape/issues/375), [digest verification #381](https://github.com/toddysm/regshape/issues/381), [missing-tag warning #376](https://github.com/toddysm/regshape/issues/376), [blob references #377](https://github.com/toddysm/regshape/issues/377), [push destinations #378](https://github.com/toddysm/regshape/issues/378), [final documentation #379](https://github.com/toddysm/regshape/issues/379), [digest error guidance #390](https://github.com/toddysm/regshape/issues/390). Remaining: scheduled removals in 0.3 ([#380](https://github.com/toddysm/regshape/issues/380), [#382](https://github.com/toddysm/regshape/issues/382)) and 0.4 ([#373](https://github.com/toddysm/regshape/issues/373)) | [Requirements and engineering design](../specs/cli/canonical-references.md) | [Design: parsers, objects and compatibility](../specs/cli/canonical-references.md#part-ii-engineering-design), [API reference: manifests](../specs/operations/manifests.md) | [How-to: canonical references and migration](guides/canonical-references.md), [Command reference: blobs](../specs/cli/blob.md) | 2026-12-27 |
| Live progress for manifest/index GET | Implemented | [Feature #90](https://github.com/toddysm/regshape/issues/90), merged [library #108](https://github.com/toddysm/regshape/pull/108), [command #109](https://github.com/toddysm/regshape/pull/109) and [final docs #110](https://github.com/toddysm/regshape/pull/110) | [Approved functional requirements](../specs/cli/manifest-progress.md#part-i-functional-requirements) | [Approved engineering design](../specs/cli/manifest-progress.md#part-ii-engineering-design), [Callback reference](library/transfer-progress.md#manifest-receive-observations), [API reference](../specs/operations/manifests.md#get_manifest) | [How-to: manifest/index download](guides/live-transfer-progress.md#download-a-manifest-or-index), [Command reference](../specs/cli/manifest.md#manifest-get) | 2026-11-05 |
| Complete artifact download, compressed OCI layout and recursive index push | Implemented | [Feature #91](https://github.com/toddysm/regshape/issues/91), [runtime merged through #126](https://github.com/toddysm/regshape/pull/126), [final docs #127](https://github.com/toddysm/regshape/pull/127) | [Approved functional requirements](../specs/cli/artifact-pull.md#part-i-functional-requirements) | [Approved engineering design](../specs/cli/artifact-pull.md#part-ii-engineering-design), [API reference](../specs/operations/artifacts.md) | [How-to: complete-artifact workflow](guides/artifact-pull.md), [command reference](../specs/cli/artifact.md) | 2026-11-06 |
| Config and zero-based layer-content selection from artifact manifests | Implemented | [Feature #112](https://github.com/toddysm/regshape/issues/112), [design #198](https://github.com/toddysm/regshape/issues/198) ([#202](https://github.com/toddysm/regshape/pull/202)), [SDK #199](https://github.com/toddysm/regshape/issues/199) ([#204](https://github.com/toddysm/regshape/pull/204)), [CLI #200](https://github.com/toddysm/regshape/issues/200) ([#205](https://github.com/toddysm/regshape/pull/205)), [final docs #201](https://github.com/toddysm/regshape/issues/201) ([#206](https://github.com/toddysm/regshape/pull/206)) | [Approved requirements and engineering design](../specs/operations/artifact-components.md) | [SDK reference](library/components.md) | [How-to: component downloads](guides/artifact-components.md), [command reference](../specs/cli/components.md) | 2026-11-23 |
| Local OCI layout graph display with per-index metadata | Implemented | [#130](https://github.com/toddysm/regshape/issues/130), [final documentation #217](https://github.com/toddysm/regshape/issues/217) ([#227](https://github.com/toddysm/regshape/pull/227)) | [Approved requirements and contracts](../specs/layout/layout-inspect.md) | [Locked hierarchy, metadata and colors](../specs/cli/layout-inspect.md), [approved recursive JSON schema](../specs/layout/layout-inspect.schema.json) | [SDK inspection/summary reference](library/layout-inspection.md), [command reference](../specs/cli/layout.md#layout-inspect), [how-to and show migration](guides/inspect-oci-layout.md) | 2026-12-01 |
| Parallel artifact blobs and ranged blob downloads | Implemented | [Feature #131](https://github.com/toddysm/regshape/issues/131), [merged design #140](https://github.com/toddysm/regshape/pull/140), [interleaved renderer #154](https://github.com/toddysm/regshape/pull/154), [ranged blobs #155](https://github.com/toddysm/regshape/pull/155), [parallel graph #156](https://github.com/toddysm/regshape/pull/156), [validation #159](https://github.com/toddysm/regshape/pull/159), [final docs #160](https://github.com/toddysm/regshape/pull/160); target 0.2 | [Approved requirements and engineering design](../specs/operations/parallel-downloads.md) | [Download policy, pooled transport and batch/status reference](library/downloads.md), [artifact API](../specs/operations/artifacts.md), [blob API](../specs/operations/blobs.md), [validation evidence and limitations](library/download-validation.md) | [How-to: parallel and ranged downloads](guides/parallel-downloads.md), [artifact command](../specs/cli/artifact.md), [blob command](../specs/cli/blob.md) | 2026-11-19 |
| Download progress colors, aligned columns and 20-cell bars | Implemented | [#141](https://github.com/toddysm/regshape/issues/141), [merged #157](https://github.com/toddysm/regshape/pull/157) | [Visual requirements and acceptance criteria](https://github.com/toddysm/regshape/issues/141) | [Shared renderer contract](library/transfer-progress.md#shared-cli-renderer-contract) | [How-to: live transfer progress](guides/live-transfer-progress.md), [artifact workflow](guides/artifact-pull.md) | 2026-11-18 |
| Local artifact/layout validation progress | Implemented | [#289](https://github.com/toddysm/regshape/issues/289), [profiling baseline #307](https://github.com/toddysm/regshape/issues/307), [usability correction #323](https://github.com/toddysm/regshape/issues/323), [scrolling refinement #325](https://github.com/toddysm/regshape/issues/325), [numeric ordering bug #327](https://github.com/toddysm/regshape/issues/327), [incremental single-row follow-up #328](https://github.com/toddysm/regshape/issues/328) and [final documentation #314](https://github.com/toddysm/regshape/issues/314) through [#344](https://github.com/toddysm/regshape/pull/344); all descendants target 0.2 | [Approved experience and engineering design](../specs/validation-progress.md) | [Library reference: typed observations, validation work and accepted evidence limits](library/validation-progress.md), [shared renderer contract](library/transfer-progress.md#shared-cli-renderer-contract) | [How-to: live transfer and validation progress](guides/live-transfer-progress.md), [artifact workflow](guides/artifact-pull.md), [artifact command](../specs/cli/artifact.md), [layout command](../specs/cli/layout.md) | 2026-12-14 |
| Validation observation and progress-bar rendering performance improvements | Deferred | [Follow-up #330](https://github.com/toddysm/regshape/issues/330); target 0.2, explicitly outside the required #289 delivery gate | [Captured scope and retained measurement goals](https://github.com/toddysm/regshape/issues/330) | [Current evidence and accepted limitations](library/validation-progress.md) | [Current validation-cost guidance](guides/live-transfer-progress.md); improvement results not yet delivered | - |
| Persistent resume for interrupted blob and artifact downloads | Deferred | [Follow-up #142](https://github.com/toddysm/regshape/issues/142); release unassigned | [Captured future scope](https://github.com/toddysm/regshape/issues/142) | - | - | - |
| Chunked upload conformance review and follow-up improvements | Implemented | [Epic #133](https://github.com/toddysm/regshape/issues/133); milestone 0.2; work items [#360](https://github.com/toddysm/regshape/issues/360)–[#364](https://github.com/toddysm/regshape/issues/364) through [#366](https://github.com/toddysm/regshape/pull/366), [#367](https://github.com/toddysm/regshape/pull/367), [#368](https://github.com/toddysm/regshape/pull/368), [#369](https://github.com/toddysm/regshape/pull/369) and [#370](https://github.com/toddysm/regshape/pull/370) | [Design: chunked uploads](../specs/operations/chunked-uploads.md) | [Chunked upload API](../specs/operations/blobs.md#upload_blob_chunked); [delegated upload origins](../specs/operations/blobs.md#delegated-upload-origins); [library progress and recovery](library/transfer-progress.md#ownership-unknown-totals-and-replay); [delegated upload hosts](library/auth.md#delegated-upload-hosts) | [Command reference: blob upload](../specs/cli/blob.md#blob-upload); [How-to: chunked protocol and recovery](guides/live-transfer-progress.md#what-the-chunked-protocol-sends-and-how-it-recovers); [How-to: delegated upload hosts](guides/credential-setup.md#delegated-upload-hosts) | 2026-12-17 |

## Completed parallel-download delivery

The design [#132](https://github.com/toddysm/regshape/issues/132), worker-client
foundation [#134](https://github.com/toddysm/regshape/issues/134), coordinator
[#135](https://github.com/toddysm/regshape/issues/135), public batch/status
interfaces [#144](https://github.com/toddysm/regshape/issues/144), and regression
follow-up [#151](https://github.com/toddysm/regshape/issues/151) are closed.
Their changes merged through [#140](https://github.com/toddysm/regshape/pull/140),
[#146](https://github.com/toddysm/regshape/pull/146),
[#149](https://github.com/toddysm/regshape/pull/149),
[#150](https://github.com/toddysm/regshape/pull/150), and
[#152](https://github.com/toddysm/regshape/pull/152), respectively.

Functional interleaved progress [#145](https://github.com/toddysm/regshape/issues/145)
merged through [#154](https://github.com/toddysm/regshape/pull/154) on 2026-11-17
at `f4cdc6332dba304dc24e65506e89c9c21adf556e`. Ranged blob downloads and command
controls [#136](https://github.com/toddysm/regshape/issues/136) merged through
[#155](https://github.com/toddysm/regshape/pull/155) on 2026-11-17 at
`6b772222224c5375c9ddf018d52c83d4e718e90a`. Parallel artifact graph acquisition
[#137](https://github.com/toddysm/regshape/issues/137) merged through
[#156](https://github.com/toddysm/regshape/pull/156) on 2026-11-18 at
`ff8f89c9c4511aa34d401bd9acb9165e5386638c`. All three issues are closed.

| Completed item | Dependencies (all implemented) | Delivery evidence |
| --- | --- | --- |
| [#141: visual progress formatting](https://github.com/toddysm/regshape/issues/141) | #145; separate from download-engine correctness | [#157](https://github.com/toddysm/regshape/pull/157), merged 2026-11-18 at `1493511432612f4cba434d295b8c8e37475534aa` |
| [#138: compatibility, performance and registry validation](https://github.com/toddysm/regshape/issues/138) | #136, #137 | [#159](https://github.com/toddysm/regshape/pull/159), merged 2026-11-18 at `ec7715dbe37498498e94d8bbde1dbb347fb95ec8` under the acceptance scope below |
| [#143: retry/throttling guidance](https://github.com/toddysm/regshape/issues/143) | #136, #137; delivered through #139 | [#160](https://github.com/toddysm/regshape/pull/160); [verified completion checkpoint](https://github.com/toddysm/regshape/issues/143#issuecomment-6999113294) |
| [#139: final user documentation](https://github.com/toddysm/regshape/issues/139) | #134, #135, #136, #137, #138, #144, #145; includes completed #143 | [#160](https://github.com/toddysm/regshape/pull/160), merged 2026-11-19 at `5c2cc7b6521928ed39a2de983ed93c7e3597fd45` |

The [owner's explicit validation acceptance](https://github.com/toddysm/regshape/issues/138#issuecomment-6995228540)
covers controlled Linux results: object parallelism **3.7429x**, ranges **1.5715x**
and all three p95 guardrails passing. The original complete macOS ranged result
was **1.4209x**, below the 1.5x gate; no macOS or universal performance pass is
claimed. Harbor deployment pins and actual Docker Hub storage redirects are
recorded, but the approved Docker Hub managed-service/backend-pinning exception
does not prove independently implemented registry backends. See the
[validation runbook](library/download-validation.md) for environments, raw
evidence, registry scope and retained limitations. No benchmarks or live-registry
trials were rerun for this inventory reconciliation.

All required delivery and documentation items are complete. GitHub automatically
closed [#131](https://github.com/toddysm/regshape/issues/131) when #160 merged,
before the inventory close-out. This reconciliation in
[#158](https://github.com/toddysm/regshape/pull/158) supplies that missing
inventory record; it does not claim that closure originally followed the
required ordering or that version 0.2 was released.
The [deferred resume work](https://github.com/toddysm/regshape/issues/142)
(release-unassigned) and the
[upload review](https://github.com/toddysm/regshape/issues/133) (now milestone
0.2, see the capability inventory) are separate follow-ups, not prerequisites
for this download delivery.

### Tracking corrections

- [#66](https://github.com/toddysm/regshape/issues/66) is closed through
  [#67](https://github.com/toddysm/regshape/pull/67), merged on 2026-11-16 at
  `10c3af8db4e192e80f816a6bd5a980b5f4bee436`, an ancestor of the captured
  baseline. The development-skill guidance is implemented, not still in review.
- [#143](https://github.com/toddysm/regshape/issues/143) follows the approved
  revision-4 design and merged [download policy](library/downloads.md#policy),
  not the superseded default-off proposal. Pooled downloads default to three
  retries unless an explicit caller policy applies; an explicit download
  override wins, including zero. Legacy transport retains its original retry
  policy. Its #136/#137 runtime prerequisites and final documentation in
  [#160](https://github.com/toddysm/regshape/pull/160) are merged; all eight
  criteria were verified before #143 was closed as completed.
- [#145](https://github.com/toddysm/regshape/issues/145) is closed through
  [#154](https://github.com/toddysm/regshape/pull/154), not merely dependency-ready.
  Visual columns/colors are also implemented through
  [#141/#157](https://github.com/toddysm/regshape/pull/157).
- [#63](https://github.com/toddysm/regshape/issues/63) has six completed native
  children, including [#62](https://github.com/toddysm/regshape/issues/62).
  Its verification correction and command execution were
  [verified before closure](https://github.com/toddysm/regshape/issues/62#issuecomment-7320649783).
  The inventory now records implementation completion while retaining the
  unverified end-to-end release-bump boundary below.

## Evidence and important boundaries

### Registry and image operations

The command implementations live in [the command package](../src/regshape/cli/).
Their library counterparts are in [authentication](../src/regshape/libs/auth/),
[manifests](../src/regshape/libs/manifests/),
[blobs](../src/regshape/libs/blobs/),
[catalog](../src/regshape/libs/catalog/),
[tags](../src/regshape/libs/tags/),
[referrers](../src/regshape/libs/referrers/),
[layouts](../src/regshape/libs/layout/), and
[Docker integration](../src/regshape/libs/docker/).
Docker push exports/converts a daemon image to a local layout before uploading;
this is not a general registry-to-local full-image pull command. Its existing
multi-manifest tag-override restriction remains: select a platform for those
exports. Live progress did not add multi-platform index publication.

Automatic tag pagination is opt-in. It includes a client safety limit of ten
consecutive empty linked pages; a terminal empty page completes normally, and
received tags reset the counter. This is a client policy, not an OCI-mandated
page limit. Referrer tag resolution and tag pagination are both merged.

### Telemetry coverage remains partial

Direct Python [telemetry configuration](../src/regshape/libs/decorators/__init__.py)
defaults to disabled. Supported CLI transfers offer explicit local request
reports; they are not remote monitoring exporters. The quiet-default change in
[#326](https://github.com/toddysm/regshape/issues/326) landed through
[#333](https://github.com/toddysm/regshape/pull/333) on 2026-12-13; it is
implemented, not released. Runtime, integrated validation
and final documentation for [#254](https://github.com/toddysm/regshape/issues/254)
are merged through #272-#278, reconciled on 2026-12-07 against
[main at 02b23b2](https://github.com/toddysm/regshape/commit/02b23b2d27e6ae5366332a53b1fb4eafa66daf3e).
The request-report capability is **Implemented**; this does not complete the
legacy diagnostics/metrics accounting described below or imply release publication.

- [Docker push](../src/regshape/cli/docker.py) now exposes all six common
  telemetry controls and opt-in registry request reporting.
- [Ordinary token exchanges](../src/regshape/libs/auth/registryauth.py) now use
  the shared debug/metrics wrapper and explicit Authentication attribution.
- The [new collector](library/request-reports.md) records physical dispatches,
  redirect hops, failures and consumed-body timing independently of legacy
  metrics. [Integrated validation](library/request-report-validation.md) records
  measured metadata costs; owner performance/security acceptance remains separate.
- [Request telemetry](../src/regshape/libs/decorators/call_details.py) records
  responses, not pre-response transport failures. Streaming byte metrics rely
  on response length metadata; per-request timing ends before subsequent body
  consumption. Outer method/workflow timers can still measure that consumption.
- [Nested scenario timing](../src/regshape/libs/decorators/scenario.py) resets
  shared counters, so an outer push summary can omit earlier nested requests.

Issue [#38](https://github.com/toddysm/regshape/issues/38) is specifically about
Break Mode logging, not these ordinary-transfer gaps. No additional telemetry
issues were created as part of this bootstrap.

#### Telemetry options (current baseline)

Use these leaf-command options where the command's `--help` lists them, including
`docker push`. Legacy method/scenario/debug/metrics diagnostics remain opt-in.
In this checkout, supported transfers collect request reports only with
`--request-report` at verbosity 1/2; format selects their representation and
root log-file mirrors explicitly enabled reports. Without opt-in, no report
storage or metadata is collected; other telemetry remains independent.
Direct Python reporting remains opt-in. See the
[full report command reference](cli/request-reports.md).

| Option | Placement | Default | Behavior |
| --- | --- | --- | --- |
| `--time-methods` | After the leaf command | Off | Collect timing for instrumented methods. |
| `--time-scenarios` | After the leaf command | Off | Render timing summaries for instrumented workflows. |
| `--debug-calls` | After the leaf command | Off | Trace instrumented request/response headers and elapsed time. |
| `--metrics` | After the leaf command | Off | Show aggregate request, byte, status, and timing metrics, subject to the limitations above. |
| `--request-report` | After a supported transfer leaf | Off | Collect/print a detailed report; independent telemetry remains available without it. |
| `--telemetry-format` | After the leaf command | `text` | Select `text` or `json` telemetry events; JSON events are newline-delimited. This does not change ordinary command output. |
| `--telemetry-verbosity`, `-tv` | After the leaf command | `1` | Select `0` (off), `1` (normal), or `2` (verbose). Zero overrides enable flags, including report acquisition/output. |
| `--log-file PATH` | Before the command group | None | Append enabled diagnostics, including explicitly requested reports, as well as standard error. It does not enable diagnostics/report collection by itself. |

For example, keep the tag result on standard output and mirror enabled
telemetry events to a log file:

```bash
regshape --log-file telemetry.log tag list \
  -a registry.example.com/team/image --json \
  --time-methods --time-scenarios --metrics --debug-calls \
  --telemetry-format json
```

### Live transfer progress

For blob/image transfers, the shared [renderer](../src/regshape/cli/progress.py) serves `blob get`,
both modes of `blob upload`, `layout push`, and `docker push`. It retains one
row per unique blob and overwrites that row for byte updates, retry,
verification/commit, and final state. Image pushes show indeterminate
preparation and unique done/skipped counts; shared references do not duplicate
rows or downgrade an uploaded blob.
Download workers deliver serialized immutable parent-object snapshots to the
invoking thread. The renderer preserves object identities/ordinals through
interleaving and attempt changes; chunk progress does not create child rows,
and full byte counts do not finalize verification/storage.

The [library callback contract](library/transfer-progress.md) reports actual
logical bytes with trusted or unknown totals. File-backed uploads and integrity
checks use bounded reads; replayable monolithic uploads reset counts on retry.
Both streamed upload protocols require a final PUT with `201 Created` and
applicable digest checks before reporting completion.

`--no-progress`, explicit layout/Docker `--json`, structured telemetry, and
noninteractive stderr suppress animation without changing transfer protocols
or validation. Blob result JSON on stdout alone does not disable stderr progress.
Existing result schemas and
legacy layout callbacks remain compatible. These progress observations do not
repair the separate telemetry gaps above.

Feature [#72](https://github.com/toddysm/regshape/issues/72) is implemented
through [#73](https://github.com/toddysm/regshape/issues/73),
[#74](https://github.com/toddysm/regshape/issues/74),
[#75](https://github.com/toddysm/regshape/issues/75),
[#76](https://github.com/toddysm/regshape/issues/76), and the required final
documentation item [#77](https://github.com/toddysm/regshape/issues/77).
The [user guide](guides/live-transfer-progress.md) contains single-row snapshots,
output-channel rules, retry/error semantics, and supported command examples.

### Manifest/index GET progress

`manifest get` uses the same renderer for one persistent logical manifest/index
row, including byte progress, unknown totals, processing, writing, failure and
cancellation. Final `Downloaded` follows required output and in-context diagnostics,
not merely body receipt. Progress uses interactive stderr; `--no-progress`,
noninteractive stderr and structured telemetry suppress animation. Ordinary
manifest JSON on stdout does not suppress it. The row is temporarily suspended
around stdout output and restored below the result without erasing partial output.

The optional [library observations](library/transfer-progress.md#manifest-receive-observations)
preserve the existing decoded-text tuple and identify each invocation without
requiring a known digest. Observed requests consume actual bytes, close owned
responses, preserve primary failures, and bypass optional response caching.
Buffered calls without an observer retain cache reuse. Request debug previews
remain absent and request timing ends at headers; operation timing includes
consumption. This does not add digest verification, partial-body resume,
credential refresh, or progress-only network probes.

The [manifest workflow](guides/live-transfer-progress.md#download-a-manifest-or-index)
documents tag/digest, raw, part and file variants, exact row snapshots and
recovery. Raw output is decoded text, not byte-exact export. Fetching a manifest
or index does not recursively download its referenced content; full-artifact
download is separately implemented under [#91](https://github.com/toddysm/regshape/issues/91).

### Complete artifact downloads and round trips

`artifact pull` resolves a tag once or verifies a digest root, preserves original
manifest/index bytes, and downloads the complete all-platform graph including
explicit subjects, configuration and layer/content blobs. Shared addresses are
stored once; reverse referrer discovery and arbitrary external descriptor-URL
fetches are not performed. The default output is an OCI directory; explicit
`oci-tar-gzip` output packages the same layout without extracting payloads.

The shared display includes every unique index, manifest and config/layer blob.
Local packaging/publication is separate from network progress. Suppression and
structured-output rules preserve stdout/file data. `layout validate --recursive`
and `layout push` use verified directory/archive snapshots; publication sends
dependencies and subjects before parents, with root aliases last. These are not
resume or registry transaction/rollback features. Parallel graph/range
acquisition and its final documentation are implemented through #131, with
the accepted validation scope recorded above and tuning/recovery documented in
the [parallel-download guide](guides/parallel-downloads.md).

Safe native operations require supported Linux/macOS filesystems and the
documented trusted-private namespace. Windows fails closed. Completed publication
does not promise power-loss durability; partial remote uploads are not deleted
on failure. See the [complete workflow and recovery guidance](guides/artifact-pull.md)
and [API contracts](../specs/operations/artifacts.md) for precise limits,
input/profile requirements, trust boundaries and compatibility notes.

### Artifact-oriented options and migration

The eight manifest/tag/referrer selectors now prefer `--artifact / -a`.
Legacy `--image-ref / -i` remains functional but is deprecated in 0.2
help/documentation, with no runtime warning or scheduled removal date.
Identical repeated targets execute once; different raw values fail with a
generic usage error before credentials or registry requests.

The shared [option helper](../src/regshape/cli/options.py) preserves existing
command parameter names, result schemas and operation semantics. #88 later made
`parse_artifact_ref` return a typed reference and deprecated `parse_image_ref`.
Docker's local-image `--image / -i`, layout layer `--index / -i`, destination
option names, and blob split target flags remain unchanged.

The [migration guide](guides/artifact-options.md) covers the exact command
matrix, old/new spellings, errors and Python usage. This does not implement
full artifact pull ([#91](https://github.com/toddysm/regshape/issues/91)),
canonical-reference redesign ([#88](https://github.com/toddysm/regshape/issues/88)),
or manifest GET progress ([#90](https://github.com/toddysm/regshape/issues/90)).
Full artifact pull is separately Implemented; canonical references are Implemented under #88, with removals scheduled. Manifest
GET progress is now separately Implemented under #90; it was not part of the
artifact-option work.

### Release and Homebrew state

The [release workflow](../.github/workflows/publish.yml) implements publication
and release-triggered formula updates. Version 0.1.1 is published. Tap
installation/test/audit validation was repaired in
[toddysm/homebrew-regshape#1](https://github.com/toddysm/homebrew-regshape/pull/1);
the merged change passed on macOS and Linux during that work.

The complete release-to-PyPI-to-formula-bump flow remains unverified.
All six children of [#63](https://github.com/toddysm/regshape/issues/63) are
closed as completed, including the guide correction
[#62](https://github.com/toddysm/regshape/issues/62). The guide recommends
`regshape --help` generally and `--version` only for reporting-capable builds.
Verified local command execution and retained hosted macOS candidate evidence
support #62's completion, not publication approval or the shared tap's contents.
The post-merge
[macOS/Linux validation run](https://github.com/toddysm/homebrew-regshape/actions/runs/40769639129)
also passed; it did not test a release-driven formula bump.

## Validation baseline and maintenance

The [test workflow](../.github/workflows/tests.yml) covers Python 3.10, 3.11,
and 3.12. The final download-documentation head
`7576f7240d945690fd6cfa1703296ea85673ba62` passed all seven standard test jobs
(the three Python versions, legacy Requests/urllib3, minimum Click, and native
macOS/Windows selectors) plus Python/Actions CodeQL and its aggregate check in
[#160](https://github.com/toddysm/regshape/pull/160). The dispatch-only benchmark
job was skipped in ordinary pull-request CI; it is not additional performance
evidence. The separate controlled Linux run and retained macOS limitation are
recorded in the [validation runbook](library/download-validation.md).

Historical complete-artifact validation is retained for its original scope.
The final artifact-documentation head
`ecb06871fb0285bf1f5c55b9c308e76988c33041` passed
**3,140 tests per version**, plus **1,302 minimum-Click 8.1.0 compatibility tests**
and **1,469 legacy Requests/urllib3 tests** on Python 3.10, in
[run 42135118482](https://github.com/toddysm/regshape/actions/runs/42135118482),
with successful Python/Actions CodeQL analyses and current-head agent review.
Its signed merge has the same tree as the tested head. The existing auth-command
Click deprecation warning remains unrelated to this feature.
The same run passed **674 macOS filesystem/command tests** and **266 Windows
parser/unsupported-platform tests**, with **408 native-operation skips** on
Windows. Those skips do not establish native Windows support.

Focused production type checks and lint/security baseline comparisons found no
new findings. Documentation validation checked links, command help, callback
signatures, exact display snapshots, and executable examples with mocked
transport. Final artifact documentation verified **216 local links/anchors**,
seven Python and 41 Bash snippets, mocked directory/archive round trips,
help/signatures/result shapes and actual renderer captures; **414 scoped local
tests** also passed. Independent security review during graph delivery verified
the redirected-challenge credential fix; it is not blanket registry/OS certification.
No documentation builder or Markdown linter is configured. The tests
mock registry and Docker boundaries; they do not certify every live registry
or daemon.

Update this inventory when related work lands or a tracking decision changes.
Do not mark a feature Implemented merely because its design or a pull request
exists. Completion requires all required implementation/documentation items
and a merged inventory close-out before the tracking issue is closed.
