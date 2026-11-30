# Package version and build reporting: functional requirements and engineering design

- **Status:** Agreed design direction; implementation not started.
- **Feature:** [#129](https://github.com/toddysm/regshape/issues/129).
- **Target:** [0.2 milestone](https://github.com/toddysm/regshape/milestone/1);
  not a release or package-version bump commitment.
- **Author:** RegShape owner requirements, developed with the coding assistant.
- **Date / inspected baseline:** 2026-11-27 /
  `9be40dfa9cc45c2708495bd42b9febf24b69d0d2`.
- **Approval:** The owner agreed to date/run/attempt build identifiers and the
  library-owned reporting, packaging-owned identity and thin root option design.
  On 2026-11-29, the owner also approved displaying the full release commit hash,
  requiring it for release builds and showing `commit unavailable` otherwise.
  This document records those decisions and the detailed implementation contract.
- **Authorization:** The owner authorized design publication and hosted CI/review
  on 2026-11-29, including a review checkpoint on the tracking issue.
  Implementation, native child-issue creation, merges and release publication
  require separate authorization.

This combined product requirements document (PRD) and engineering design document
(EDD) describes future behavior, not an available command. Command-line interface
(CLI), application programming interface (API), software development kit (SDK),
continuous integration (CI), Coordinated Universal Time (UTC), source distribution
(sdist) and Python Package Index (PyPI) are abbreviated below.

## Part I: functional requirements

### 1. Overview

Let users identify the installed RegShape package and its originating build with
`regshape --version`. Show a readable build date and a traceable workflow run and
attempt, plus the full Git commit hash of the tagged release, while explicitly
distinguishing unnumbered development installations.
Python callers receive the same identity through a library API.

### 2. Problem and evidence

The owner noticed that the command has no `--version` flag and requested version
and build-number reporting in [#129](https://github.com/toddysm/regshape/issues/129).
The owner subsequently approved a date-plus-run format and requested the Git
commit that triggered the release in the default output. This commit-output
extension is recorded as R10 below, without changing the original issue body.

At the inspected baseline, the [root command](../../src/regshape/cli/main.py)
has no version option. [Package configuration](../../pyproject.toml) declares
version `0.1.1`; the [release workflow](../../.github/workflows/publish.yml)
validates that version against the release tag, but does not record build
identity. Source changes can therefore share a package version. The
[Homebrew guide](../../docs/guides/homebrew-install.md) already recommends the
unsupported command; [#62](https://github.com/toddysm/regshape/issues/62)
tracks that bounded documentation issue.

> NOTE: Evidence is the owner request and repository inspection. Additional
> named customers, adoption analytics and quantified support impact are not
> available; this design makes no claims about them.

### 3. Scenarios

- **S1 - Installed release.** Todd is testing a registry interaction and needs
  to report which RegShape installation produced a result. He runs
  `regshape --version` without a registry or login. Instead of an unsupported
  option error, he receives the installed version, originating release build
  identity and full tagged-release commit hash. Installing that release through
  pip, pipx or Homebrew reports the same identity and commit.
- **S2 - Source development.** Todd installs a Git revision or an editable local
  checkout while testing unreleased changes. He sees the installed package
  version, `build dev` and `commit unavailable`, rather than a fabricated release
  number or inherited release commit. Later editable source changes do not
  falsely claim an immutable release build.
- **S3 - Missing or broken metadata.** Todd runs the new reporting API against
  an installation with no build record and sees `build unknown` and
  `commit unavailable`. A corrupt record, including a release record missing its
  required commit hash, instead produces an actionable error, not success-shaped
  output.
  This does not retrofit the flag into old RegShape releases.
- **S4 - Python diagnostics.** Todd's Python tool obtains the same version/build
  information without importing Click or invoking a command. It can attach
  recorded commit/run identifiers to a diagnostic report without querying Git
  or GitHub at runtime.

### 4. Outcomes, priorities and scope

The outcome is a truthful installed-build identifier suitable for test evidence,
upgrade checks and issue reports, with an exact source commit for releases.

| Requirement | Priority | Acceptance boundary |
| --- | --- | --- |
| R1 | Must | Root `--version` emits one documented stdout line, empty stderr and exit 0 without a subcommand; root help exposes it. |
| R2 | Must | Version comes from installed distribution metadata, with no second manually maintained version constant. |
| R3 | Must | Release identity is `release.YYYYMMDD.RUN.ATTEMPT`, captured at build time in UTC. |
| R4 | Must | Recorded identity survives sdist, wheel, pip/pipx and Homebrew installation; runtime environment and Git cannot change it. |
| R5 | Must | Unnumbered source/editable builds show `dev`; missing records show `unknown`; invalid records fail explicitly. |
| R6 | Must | The SDK owns identity retrieval and validation; the CLI only presents it. |
| R7 | Must | No credential lookup, network, daemon access or subprocess is needed; normal help and subcommands remain compatible. |
| R8 | Must | Focused CLI/SDK and real packaging/installation tests validate these contracts and rerun boundaries. |
| R9 | Must | Final user/developer documentation and the capability inventory describe actual availability and coordinate with #62. |
| R10 | Must | Release output includes the full 40-character tagged-release commit hash, verified and embedded during the build. Dev/unknown output shows `commit unavailable`; missing/invalid release hashes fail explicitly. |

In scope: build metadata including the full release commit, the SDK reporting
API, the root option, narrow build automation changes and related
tests/documentation.

Out of scope: a package-version bump, release publication, calendar-based package
versioning, a new development-artifact workflow, automatic upgrades, new JSON or
short version flags, abbreviated commit output, runtime Git discovery and unrelated
Homebrew tap changes. Existing CI editable installs remain development builds;
running tests in CI does not itself create a numbered release artifact.

### 5. Existing solution and reuse

Reuse setuptools packaging, Click's eager-option mechanics and Python's
`importlib.metadata`. Extend the existing release workflow; do not replace the
build system or add a manually maintained runtime version.
The [formula updater](../../.github/scripts/bump_formula.py) selects the
published PyPI sdist, so preservation through sdist-to-wheel installation is
the relevant Homebrew path.

### 6. External conventions

Date-plus-sequence and workflow-only identifiers are both established conventions,
not a universal industry standard. [Azure Pipelines](https://learn.microsoft.com/en-us/azure/devops/pipelines/process/run-number?view=azure-devops)
documents date-plus-revision numbering. RegShape retains GitHub's workflow-wide
run counter rather than implementing a counter that resets each day.
Package versions remain separate from this build identifier.

### 7. User experience

The root flag needs no other arguments and exits before normal command execution.
Root help describes it as showing the installed package version, build number
and release commit, and states that unnumbered development builds show `dev`
with `commit unavailable`.
No registry, credential store, Docker/Podman daemon or Git executable is required.

Python callers use `get_version_info()` from the library described in PM-2.
pip/pipx installation of a release wheel or sdist preserves its build record.
Homebrew preserves the originating RegShape release identity, not a new bottle
or formula rebuild number. Release output includes the full recorded commit
without abbreviation; this is the tagged release's source commit, not a downstream
rebuild's checkout. Editable installs always identify as development with an
unavailable release commit.

Graphical interfaces, infrastructure provisioning templates and hosted service
endpoints are not applicable: this is a local package/CLI capability.

### 7A. Output samples

These are specified future outputs with illustrative version/run/commit values, not
captured current behavior. Each successful line ends with a newline.

Release, stdout, exit 0:

```text
regshape 0.2.0 (build release.20261127.142.1, commit 9be40dfa9cc45c2708495bd42b9febf24b69d0d2)
```

Unnumbered development installation, stdout, exit 0:

```text
regshape 0.1.1 (build dev, commit unavailable)
```

Installed distribution with no recorded build metadata, stdout, exit 0:

```text
regshape 0.1.1 (build unknown, commit unavailable)
```

Invalid build metadata, stderr, empty stdout, exit 1:

```text
Error: Invalid RegShape build metadata. Reinstall RegShape in this Python environment.
```

Missing installed distribution metadata, stderr, empty stdout, exit 1:

```text
Error: RegShape package metadata is unavailable. Install RegShape in this Python environment.
```

### 8. Success criteria and metrics

By implementation completion, all R1-R10 acceptance tests must pass. Baseline:
there is no root version flag or recorded build identity. Target: exact output
and equal identity/commit across the supported installation paths, with zero runtime
network, credential, daemon or Git calls in guarded tests.

Release readiness requires distribution verification and final documentation.
No new usage telemetry or adoption targets are introduced. Support-volume
reduction is a motivation, not an asserted measurable result.

### 9. Pricing

No pricing or billing impact; this is an addition to the existing local tool.

### 10. Performance and scale

Reporting reads only installed package metadata and one small build record;
it does not scan repositories or artifacts. Reads and memory use must be bounded
by that record, and reporting must not add metadata work to ordinary commands
unless the version flag is requested. No service throughput or availability
target applies.

> NOTE: No CLI latency percentile or benchmark threshold was requested or
> approved. Validate bounded local work and side-effect freedom rather than
> inventing a release-blocking timing threshold.

### 11. Troubleshooting

Users copy the stdout line into reports. `dev` means no immutable numbered build
was recorded; `unknown` means the installation lacks the record. Neither is a
numeric build or proof of release origin. A metadata error directs the user to
install/reinstall in the same Python environment. Developer diagnostics can
include the full recorded release commit and optional run identifier via the SDK.
`commit unavailable` is expected for dev/unknown installations; a release record
without its required commit is invalid, not an unavailable-commit success case.

### 12. Security

Runtime reporting requires only permission to read installed package metadata.
No authentication/authorization change, network path or additional secret is
introduced. Build inputs are allowlisted scalar metadata, never an environment
dump. Validate fields before formatting, including rejection of line breaks
and terminal control characters. Installed metadata is diagnostic information,
not a signature, attestation or guarantee that editable sources are unchanged.

### 13. Risks

The principal risks are regenerated identity during downstream builds, stale
release identity in editable installs, loss of custom metadata during packaging,
and premature metadata access breaking unrelated commands. The lifecycle,
failure policy and installation tests below mitigate them.

### 14. Rollout and milestones

1. Record and review this design; agree the concrete implementation breakdown.
2. Implement SDK/build metadata and the root option with passing focused tests.
3. Verify real distribution/install paths and minimum supported dependencies.
4. Complete user/developer documentation and the reviewed inventory close-out.

Target the existing 0.2 milestone. There is no dated release commitment, preview
service rollout or regional buildout. Publishing a release remains a separate
owner action; merge alone does not make the flag available in existing releases.

## Part II: engineering design

### A. Abstract

RegShape will expose installed package/build identity through a library API and
an eager top-level CLI option. The package version remains sourced from installed
distribution metadata. A small setuptools-backed build hook records release
identity using a UTC date, the release workflow's run number and the attempt that
actually builds the artifacts, together with the verified full tagged-release
commit hash. The record is frozen in the sdist and carried into
wheel and installed distribution metadata, so pip, pipx and Homebrew preserve the
originating RegShape build and commit. Fresh source builds and editable installations
use an explicit development record and unavailable release commit rather than a
fabricated number or inherited release hash. An absent build
record is a documented unknown boundary; a malformed record is an error. Runtime
reporting performs only local metadata reads, with no Git, CI environment,
credential or network lookup. Packaging round trips and compatibility tests
protect both identity preservation and ordinary command behavior.

### B. Pre-requisites

Requirements are Part I and [#129](https://github.com/toddysm/regshape/issues/129),
with the owner's 2026-11-27 date/run/attempt and architecture approval and
2026-11-29 commit-output extension recorded above. Python 3.10+, setuptools and
Click remain the supported foundation.
Hosted CI/review is selected for the design pull request. Build authorization
and native child work-item creation are still pending; this document does not
grant them.

### C. Introduction

The root command lacks the option, and distributions currently carry only the
package version. Adding a flag alone would not solve build identification.
The root cause is missing durable build metadata, so packaging creates the
identity and the library reads it; the CLI is a thin presentation layer.

### D. Design

#### D1. Components and data flow

```text
Release workflow: verify tagged commit; capture date + run + attempt + full commit
    |
    v
Setuptools-backed hook -> frozen sdist record
    |                         |
    | direct wheel            | downstream wheel build, including Homebrew
    v                         v
Wheel / installed distribution metadata: regshape-build.json
    |
    v
SDK get_version_info() <- installed distribution version
    |
    +-> Python diagnostic caller
    |
    +-> root eager --version option -> version + build + full commit, exit
```

The new library module is proposed as `src/regshape/libs/version.py`; it must not
import Click or `regshape.cli`. The build hook remains build tooling, not a CLI
function. [Package configuration](../../pyproject.toml) connects the hook to
setuptools. [The root group](../../src/regshape/cli/main.py) registers the option.
[The release workflow](../../.github/workflows/publish.yml) supplies explicit
build inputs and verifies the resulting record before publication.

#### D2. Canonical release identifier

```text
release.YYYYMMDD.RUN.ATTEMPT
```

- `YYYYMMDD` is the valid UTC calendar date captured once at the start of the
  artifact-building step, not the package's release date or installation date.
- `RUN` is `GITHUB_RUN_NUMBER`, a positive integer counting runs of the existing
  release workflow. It does not reset daily and is not a product release count.
- `ATTEMPT` is `GITHUB_RUN_ATTEMPT`, a positive integer for the attempt that
  creates the artifacts.
- `release` names this workflow scope. Run numbers are workflow-local; a future
  development-artifact workflow must define a distinct scope before use.

Capture date and inputs once for a build invocation, including one crossing
midnight. A new artifact-building attempt can produce
`release.20261127.142.2`; an attempt on the next UTC day can produce
`release.20261128.142.2`. Publication-only retries retain the original artifacts'
identity. Rebuilding an sdist retains its frozen date/run/attempt regardless of
the downstream date or environment.

This is the originating source-build identity, not a byte-for-byte artifact
identifier. Its wheel and sdist share the identifier even though their bytes
differ. Existing PyPI version immutability remains binding: a new attempt number
does not permit overwriting a published package version.

#### D3. Metadata schema and authority

Store a versioned JSON record named `regshape-build.json` in the generated source
archive and the installed distribution's `.dist-info` metadata. The build hook
must preserve it through wheel creation and include it in the wheel's file
records. Source-archive placement is build tooling, not a runtime lookup path.
Use the same selected distribution object for its version and build record;
do not mix checkout package data with a different installed distribution.

| Field | Type | Contract |
| --- | --- | --- |
| `schema_version` | integer | Exactly `1`; unsupported versions fail explicitly. |
| `kind` | string | `release` or `dev`; `unknown` is a runtime result for an absent record. |
| `date` | string or null | Valid `YYYYMMDD` UTC build date for release; null for dev. |
| `run_number` | integer or null | Positive release workflow number; null for dev. |
| `run_attempt` | integer or null | Positive artifact-building attempt; null for dev. |
| `run_id` | string or null | Optional recorded GitHub run identifier for diagnostics. |
| `source_commit` | string or null | Required full tagged-release commit: exactly 40 lowercase hexadecimal characters for this repository; null for dev. |

Require the release date/run/attempt and full commit together; reject inconsistent
kinds, invalid types, invalid dates, abbreviated/nonhex commit hashes and control
characters. A missing/invalid release commit is a build or metadata error, never
`commit unavailable`. The authoritative package version is not duplicated in the
record. The optional run identifier never substitutes for the build number or
commit. Schema version 1 is still an unimplemented design, so this addition does
not require migration of a published schema. Build inputs contain no credentials.

#### D3A. Tagged-release commit capture

For the release event, `GITHUB_SHA` identifies the commit in the tagged release,
not the latest commit on main. Check out that immutable event commit and verify
that `git rev-parse HEAD` equals `GITHUB_SHA` and the release tag's resolved commit.
Resolve annotated tags to their commit rather than recording a tag-object hash.
If the checked-out source differs from the expected release commit, fail before
building or publishing; do not stamp unrelated source with the event's hash.

Capture the verified full hash once in `source_commit` with the date/run/attempt,
and preserve it unchanged through sdist-to-wheel and Homebrew rebuilds.
Git is used only by the release build's verification step; runtime reporting
reads only installed metadata. Dev records set `source_commit` to null, and an
absent record yields a null SDK commit. These states display `commit unavailable`
without consulting a mutable checkout or pip's installation-origin metadata.

#### D4. Build and installation lifecycle

1. **Official release:** the workflow supplies explicitly opted-in release
   inputs, verifies the tagged-release checkout as specified in D3A, captures
   the UTC date once, and records the full verified source commit.
   Merely finding `CI` or `GITHUB_*` in the environment is not release opt-in.
   Incomplete or invalid opted-in release inputs fail the build.
2. **Fresh sdist:** the hook writes a frozen record into the staged archive,
   without committing generated metadata or modifying source files.
3. **Wheel from that sdist:** preserve the frozen record. A downstream CI
   environment must not overwrite it with its own run number or checkout commit.
4. **Direct wheel from source:** use explicitly supplied release inputs, or
   generate a `dev` record with a null release commit when no release identity
   is supplied.
5. **Editable installation:** always install a `dev` record, even when the
   source came from a numbered sdist. Sources are mutable; a captured release
   stamp must not masquerade as the current checkout's identity; reset
   `source_commit` to null rather than retaining the archived release hash.
6. **Direct Git installation:** pip/pipx builds source without official release
   inputs and reports `dev` with `commit unavailable`. A Git tag matching a
   package version does not manufacture a release-workflow number.
7. **Homebrew:** its PyPI sdist rebuild preserves the frozen release identity
   and full commit. No tap permission or formula change is assumed necessary.
8. **Absent record:** return `unknown`; do not infer a build from timestamps,
   installed filenames, the current process environment or Git.

Use a small setuptools-backed hook and reuse standard build/install mechanisms.
Cover metadata preparation and final wheel generation consistently, including
editable hooks and the build backend's presence in the sdist. Do not rely on an
ad hoc release-only command that pip's isolated builds would bypass.

### PM-1. Requirements traceability

| Requirements / scenarios | Design element | Verification |
| --- | --- | --- |
| R1; S1 | Eager root option; exact line in 7A | Flag/help and stream/exit tests |
| R2; S1-S4 | One installed distribution supplies version and record | Installed-version authority test |
| R3; S1 | D2 capture/date/run/attempt contract | Rerun and midnight-boundary tests |
| R4; S1 | D3-D4 frozen metadata lifecycle | Real sdist/wheel/install round trips |
| R5; S2-S3 | Explicit dev/unknown/error policy | Source/editable/missing/corrupt cases |
| R6; S4 | PM-2 library API | Fresh-process import isolation |
| R7; S1-S4 | Lazy local metadata reporting | Side-effect guards and CLI regressions |
| R8 | PM-7 test plan and existing CI | Targeted test and build verification |
| R9 | Required documentation and close-out | Verified guidance and truthful inventory |
| R10; S1-S4 | D3-D3A required full commit, D4 preservation and PM-2 formatting | Tagged-checkout mismatch, invalid/missing commit, exact output and install-round-trip tests |

The optional run identifier supplements R3-R6; R10 makes the release commit a
required output field. No new runtime network or usage-tracking component is
introduced. The original captured issue obligations remain unchanged; R10 is
an owner-approved design extension whose linked scope item must be captured
before Build, with separate authorization for issue creation.

### PM-2. API contract

Proposed library entry point: `regshape.libs.version.get_version_info() -> VersionInfo`.
`VersionInfo` is an immutable typed value:

| Attribute | Type | Meaning |
| --- | --- | --- |
| `version` | `str` | Authoritative installed distribution version |
| `build_number` | `str` | Complete release identifier, `dev` or `unknown` |
| `build_kind` | `Literal["release", "dev", "unknown"]` | Explicit origin category |
| `source_commit` | `str` or `None` | Full validated commit for release; `None` for dev/unknown |
| `run_id` | `str` or `None` | Recorded workflow run identifier, if available |

The library validates and constructs the build-number value. For release,
the CLI renders
`regshape {version} (build {build_number}, commit {source_commit})`, using the
full validated hash without shortening. For dev/unknown, it explicitly renders
`regshape {version} (build {build_number}, commit unavailable)`.
There is no unavailable fallback for a release record missing its commit.
The CLI maps library errors to exit 1.
Expose a `VersionInfoError` using the
[existing error hierarchy](../../src/regshape/libs/errors.py).
An absent build record returns unknown, whereas a missing distribution or
invalid/unreadable metadata raises the error with the messages specified in 7A.

The API is additive and read-only. It has no mutation retries or authentication.
Resolve lazily when requested, not during package imports or ordinary commands.
Do not introduce a separate `__version__` constant or inspect the checkout's
configuration as a runtime fallback.

### PM-3. Metrics, usage and cost

R1-R8 and R10 map to test results, distribution inspection and guarded subprocess
invocations, not a new telemetry backend. Build verification can log the public
version/build/commit line and retain it with existing workflow artifacts.
Runtime output is the customer-visible diagnostic signal.

No per-user usage tracking, persistent customer backend or additional telemetry
is authorized. Their absence is intentional for an offline local diagnostic
flag, not a claim that adoption or churn is measured.
Incremental runtime cost is bounded local metadata reads; build-test cost is
measured through existing CI job duration before any additional hosted work.
No hosted-cost or runtime-latency amount has been established.

### PM-4. Authentication, authorization and networking

No new runtime identities, permissions, credentials or network paths. Retain
existing release checkout, PyPI publication and Homebrew automation permissions;
build stamping requires none of their secrets. Authentication stores and daemon
clients must not be consulted by version reporting.

### PM-5. Error handling and edge cases

| Condition | Required behavior |
| --- | --- |
| Valid release/dev record | SDK result; one stdout line; exit 0 |
| No record in an installed distribution | Explicit unknown result; stdout; exit 0 |
| No installed distribution/version | Library error; stderr guidance; exit 1 |
| Invalid JSON, schema, types, date or required release fields | Library/build error; no successful-looking fallback |
| Unreadable existing record | Explicit metadata error, not unknown |
| Invalid opted-in release inputs | Build fails before publication |
| Missing, abbreviated or malformed required release commit | Build/library error; no `commit unavailable` success fallback |
| Checkout differs from event commit or resolved release tag | Release build fails before artifact creation |
| Rebuild under unrelated CI variables | Frozen sdist identity preserved |
| New build attempt or midnight boundary | D2 semantics; no per-hook date regeneration |
| Editable source changes | Still dev with unavailable commit; no false immutable release identity |
| Root help or ordinary command | No new mandatory metadata lookup |

Bound record input, reject conflicting/duplicate identity fields and invalid
integer values, and report unsupported schema versions explicitly. Use narrow
exception handling at the library/build boundary. Avoid silent defaults, broad
catches and retries for corrupt local metadata.
Write only to per-build staging/metadata directories; separate invocations must
not share a generated source stamp. Runtime reporting never mutates metadata.

### E. Risk assessment

| Area | Assessment / mitigation |
| --- | --- |
| Breaking changes / root initialization | Additive option; lazy reporting plus help/subcommand regression tests |
| Security / metadata injection | Strict scalar validation; no control characters or environment dump |
| Privacy | Only package/build identifiers; no customer data or new telemetry |
| Dependencies | Existing setuptools/Click; real isolated build tests cover backend integration |
| Infrastructure / authentication | No new services, permissions, credentials or network calls |
| Deployment / packaging | Verify event/tag/checkout equality; preserve frozen build/commit metadata through installs |
| Multi-tenancy / concurrency | No service tenancy; per-build staging avoids concurrent checkout writes |
| Regression | SDK import isolation, root CLI and release/Homebrew paths covered in PM-7 |

### F. Breaking changes

No existing API or successful command syntax is removed. `--version` changes
from unsupported to supported. Build-hook changes can affect installations;
isolated packaging tests must pass before release automation uses them.
No feature flag or deprecation is needed for this additive root option.

### G. Security risk management

The new trust boundary is build input to installed diagnostic metadata. Validate
the versioned record without executing it, and reject output-control characters.
Use a bounded record read and validate size/type before parsing/formatting.
No cryptographic, key-management or secret lifecycle change is introduced.
Recorded metadata must not be advertised as tamper-proof provenance.

### H. Privacy and data sovereignty

No customer content, registry addresses, credentials or personal identifiers are
collected. The record persists with the installation until uninstall; no new
runtime logs are uploaded or moved across regions.

### I. Observability

Exact stdout/stderr and exit status define runtime health. SDK callers receive
structured identity or a typed error. Existing CI checks observe build-input
failures and compare wheel/sdist identities before publication.
Diagnosis follows section 11; there are no background monitors or service
availability indicators for this local read-only operation.

### J. Dependencies

No new runtime dependency is planned. Reuse standard-library metadata/JSON,
setuptools, Click and the existing test/build tools. Missing build metadata from
a legacy installation remains a defined boundary; a broken build hook is a
failed packaging check, not an excuse to emit an invented build number.

### K. Deployment and buildout

Ship the build hook and library before or with CLI integration, then gate release
publication on verified distributions. The existing release workflow remains the
publication mechanism. No existing distribution is backfilled or overwritten.
Update the Homebrew guide with availability boundaries so old releases are not
promised a flag they lack. New regions or hosted services are not involved.

### L. Multi-tenancy

Not a multi-tenant service. Concurrent builds use their own staged metadata;
runtime operations read one installed distribution without shared mutable state.

### M. Regression

The package root and library must remain importable without Click/CLI imports.
Ordinary root options, help, error mapping and all registered subcommands retain
their behavior. The release tag/version check and formula updater remain intact.
Mixed old/new installations follow the explicit unknown/error policy rather than
assuming every distribution has a build record.

### N. Rollback

Before publication, revert the hook/option integration together and rerun existing
packaging and command tests. No customer data migration needs reversal.
After publication, users can install a previous release, which may lack the flag;
fixes ship under a new package version rather than rewriting published artifacts.
Retained sdists continue to carry their original identity through rebuilds.

### PM-6. Implementation breakdown and estimates

Create the concrete native child issues only with separate authorization.
Suggested units and dependencies:

| Item | Scope / acceptance | Depends on | Planning estimate |
| --- | --- | --- | --- |
| Design | Review this contract and record the agreed breakdown | None | This document; hosted review authorized |
| SDK and packaging | Typed reporting, required full release commit and tagged-checkout verification, schema/error validation, build hook and release inputs; unit and real build tests | Design | 2-3 engineering days |
| CLI integration | Eager root flag, exact version/build/full-commit output and unavailable boundaries, streams/exits, help and side-effect/compatibility tests | SDK and packaging | 0.5-1 engineering day |
| Installation validation | pip/pipx, sdist/wheel, Git/editable and local Homebrew evidence; CI selectors | SDK and packaging; CLI integration | 1-2 engineering days |
| Final documentation | SDK/CLI/developer guidance, installation boundaries, #62 coordination and reviewed inventory close-out | Installation validation | 0.5-1 engineering day |

Estimates include implementation, testing and integration/reversion effort, not
release publication. They are planning ranges, not owner deadlines or approved
issue obligations. Packaging-hook compatibility and Homebrew installation are
the main uncertainty. Select local or hosted validation before build work or
operations that trigger hosted usage; required repository checks remain binding.

### PM-7. Test plan and CI integration

- **SDK/CLI:** test the exact samples, streams/exits, root help, absence of a
  subcommand, distribution-version authority, dev/unknown/error cases, malformed
  metadata and invalid opted-in build inputs. Cover date validity, positive
  run/attempt values, midnight capture and rerun semantics. Assert the complete
  40-character release hash, dev/unknown unavailable output, and failure for
  missing, abbreviated or malformed release hashes.
- **Release checkout:** use a temporary Git repository to test lightweight and
  annotated release tags. Verify the event commit and checked-out HEAD agree,
  including a release tag older than main; reject mismatches before stamping.
- **Isolation:** fresh-process library imports must not import Click/CLI.
  Guard runtime network, credential resolution, daemon access and subprocess
  entry points so any attempted call fails the test. Changing runtime
  `GITHUB_*` or build inputs cannot change an installed identity.
- **Packaging:** build a stamped sdist and wheel in isolated temporary paths;
  install the wheel and separately build/install from the sdist with no Git
  checkout or stamp environment. Assert identical version/build/full-commit
  values. Repeat downstream rebuilding under a conflicting CI environment and
  different checkout commit; neither may replace the originating release hash.
  Verify direct-wheel and metadata-preparation paths, installed file records,
  uninstall behavior, and that builds do not modify tracked source files.
- **Installation:** exercise local source, editable source (including a stamped
  sdist installed editably), and a temporary local Git repository through pip
  and pipx. Confirm dev reporting without fabricating a release stamp.
  Verify the Homebrew PyPI-sdist path on the local Mac using the candidate
  package; do not publish a release or modify a shared tap just to test.
- **Compatibility:** run focused root/subcommand checks on Python 3.10-3.12
  and minimum supported Click 8.1.0. Add relevant selectors to
  [existing CI](../../.github/workflows/tests.yml), including its minimum-Click
  job. Keep packaging checks independent of registry/daemon fixtures.
- **Release gate:** extend distribution verification in the
  [release workflow](../../.github/workflows/publish.yml) to assert that wheel
  and sdist carry the expected frozen identity and full verified release commit
  before artifact publication.
  CI verifies proposed build behavior; it does not authorize an actual release.
- **Documentation:** final examples must run against the candidate installation,
  and #62 closes only after its own verification criteria are satisfied.
  Capability status stays Planned/In progress until required delivery, including
  documentation, is complete.

No new service, performance benchmark suite or remote registry test environment
is needed for this metadata feature. Use existing tools; add only build/test
dependencies demonstrated necessary by the selected validation path.

### O. Next actions

Review the recorded detailed contract through the authorized design pull request
and agree the native child-issue breakdown before authorizing its creation.
The required final documentation item must cover SDK usage, root help/output,
the full release commit and development/unknown unavailable boundaries, release
stamping and Homebrew verification. No partner/legal review or hosted service
launch checklist is applicable.

### P. References

- [Captured feature requirements: #129](https://github.com/toddysm/regshape/issues/129)
- [Related Homebrew verification: #62](https://github.com/toddysm/regshape/issues/62)
- [Capability inventory](../../docs/project-state.md)
- [Python SDK boundary](../../docs/library/README.md)
- [GitHub workflow variables](https://docs.github.com/en/actions/reference/workflows-and-actions/variables)
- [Release event commit and tag semantics](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#release)
- [Installed distribution metadata specification](https://packaging.python.org/en/latest/specifications/recording-installed-packages/)
- [Python version identification: PEP 440](https://peps.python.org/pep-0440/)
