# Contributing to RegShape

## Setting Up Your Environment

### Setting Up Visual Studio Code
Create an `.env` file in the root directory of the project and add the following:
```
PYTHONPATH=<your_workspace_folder_path>/src
```

## Documentation site

See the [site contributor guide](website/README.md) for prerequisites, local
preview and validation, page changes, releases, theme upgrades, deployment,
and rollback.

## Testing

Install the package and its test dependencies, then run the test suite:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

The [test workflow](.github/workflows/tests.yml) runs the suite on Python 3.10,
3.11, and 3.12 for pull requests and pushes to `main`. Tests include mocked
registry interactions; they do not require a live registry or Docker daemon.

### Build identity

The in-tree [build backend](build_backend/regshape_build_backend.py) delegates
Python Enhancement Proposal (PEP) 517/660 hooks to setuptools. Ordinary source
and wheel builds use private source/output staging; no generated stamp is
written into tracked source files. Editable wheels target the real checkout.
The backend reserves `.regshape-build-*` entries throughout the source tree
and excludes those stages from source copies, including when concurrent builds
use different temporary directories inside the checkout.
Run focused unit and real isolated build/install/uninstall checks with:

```bash
python -m pytest -q src/regshape/tests/test_build_backend.py src/regshape/tests/test_version.py
```

Isolated checks install the declared build dependencies from the configured
package index. They do not publish packages or contact registries.
The installation selectors additionally install runtime dependencies and pipx
in temporary environments. Run just those cases with:

```bash
python -m pytest -q src/regshape/tests/test_build_backend.py -k installation
```

They verify a canonical wheel/source-distribution pair, a downstream rebuild
with conflicting build/date/checkout inputs, editable installation from an
**extracted directory**, pip/pipx source and locally tagged Git installations,
and an explicit pip upgrade between two temporary candidate versions. No
repository package version is changed. Each installed command and library
lookup runs in a new process outside the checkout with network/process
operations guarded; negative controls verify that ordinary exception handling
cannot hide name resolution, connection, datagram-send or subprocess attempts.
Socket allocation and urllib3's IPv6 loopback capability bind are permitted
because they exchange no data; subsequent network/process I/O terminates the
child. The package manager runs separately before that lookup.
The installed Click version is constrained to the test interpreter's version,
including the minimum-Click CI lane on Python 3.10-3.12. Same-version unnumbered
source installations intentionally share `dev`/`commit unavailable` output;
this is not revision identification or runtime update discovery.
The normal Python matrix covers minimum and current setuptools; the
minimum-Click lane runs installation checks with current setuptools only,
even if its preceding command-compatibility step fails. pipx checks use its
exposed application entry, and the upgrade candidates have distinct version,
build and commit values so stale installed identity cannot pass.

Local builds, including generic continuous integration (CI) and Git installs,
produce `dev` with a null release commit. Release identity requires
`REGSHAPE_BUILD_KIND=release` and all of:

| Environment variable | Required value |
| --- | --- |
| `REGSHAPE_BUILD_DATE` | Valid UTC calendar date, `YYYYMMDD`, captured once |
| `REGSHAPE_BUILD_RUN_NUMBER` | Positive decimal workflow run number |
| `REGSHAPE_BUILD_RUN_ATTEMPT` | Positive decimal artifact-building attempt |
| `REGSHAPE_BUILD_SOURCE_COMMIT` | Full verified 40-character lowercase hexadecimal commit |
| `REGSHAPE_BUILD_RUN_ID` | Optional nonempty printable diagnostic identifier |

`REGSHAPE_BUILD_KIND=dev` explicitly selects development identity. Unknown
kinds and incomplete/invalid opted-in release inputs fail. Generic `CI` or
`GITHUB_*` variables do not opt in. Hooks do not run Git or capture their own
clocks; the release workflow verifies the tagged checkout and supplies one
capture for all artifacts. Publication additionally requires the retained-bundle
and local Homebrew approval gates described below.

Every source distribution includes root `PKG-INFO`, `regshape-build.json`,
`regshape-sdist.json` and the backend module. The marker uses format
`regshape-sdist-v1` and SHA-256 of the exact build-record bytes. Both generated
files must be present, valid and consistent with RegShape's package version;
partial bundles or bad markers/digests fail explicitly. A complete copied bundle
is also frozen input, even inside a Git checkout: this validates archive format,
not source provenance or tamper resistance.

Wheels retain all supplied prepared metadata bytes (including custom files),
otherwise the validated frozen source record takes precedence over current
environment inputs. Prepared/frozen source conflicts fail. Final wheel
`RECORD` hashes/sizes are regenerated, including the build-record entry, so pip
tracks and removes it on uninstall. Editable preparation always replaces
inherited release identity with `dev`/null; the final editable wheel preserves
that prepared development record. A supplied release editable record fails.
Installed reporting uses the [library API](docs/library/version.md), never the
current build environment. The authoritative runtime paths are the selected
distribution's `METADATA` (`Version`) and sibling `regshape-build.json` inside
its `.dist-info` directory; neither archive-root records nor a source checkout
are runtime lookup paths. `unknown` is a runtime result for an absent record,
not a build kind to stamp.

The complete record/marker paths and hook precedence are specified in the
[build design](specs/cli/version-reporting.md#d3b-concrete-setuptools-backed-hook).
Prepared `.dist-info` metadata belongs to the build invocation that produced it:
pass its directory unchanged through the standard frontend/backend flow. Do
not regenerate its record from later environment variables or hand-edit
generated files. Release builds should use the existing workflow capture, not
manually invented run numbers or an unverified checkout hash. A complete copied
sdist bundle preserves identity even inside a checkout; it does not prove that
the source bytes are unmodified.

For editable archive input, extract the archive before passing its directory
to `pip install -e`; see the
[installation guide](docs/guides/version-reporting.md#2-choose-the-appropriate-installation-behavior).
Editable hooks override inherited release identity with `dev`/null because the
source is mutable. Direct source/Git builds without release opt-in likewise
report development identity, even with a version-matching Git tag.

Wheel stamping retains carried ZIP timestamps, compression and file permissions,
including executable bits. Newly added metadata and regenerated `RECORD` use
the wheel's `WHEEL` timestamp and regular-file mode `0644`, preserving setuptools'
`SOURCE_DATE_EPOCH` timestamp behavior. This is not a guarantee of byte-identical
builds across toolchain versions.

## Releasing

### Version Tagging Convention

Release tags follow the format `vX.Y.Z` (e.g., `v0.1.0`, `v1.0.0`). The version
in the tag **must** match the `version` field in `pyproject.toml`.

### How to Create a Release

1. Update the `version` field in `pyproject.toml` to the new version.
2. Commit the version bump: `git commit -am "Bump version to X.Y.Z"`.
3. Push the commit to `main`.
4. Create a GitHub Release:
   - Go to **Releases** → **Draft a new release**.
   - Create a new tag `vX.Y.Z` targeting `main`.
   - Add release notes describing the changes.
   - Click **Publish release**.
5. The [release workflow](.github/workflows/publish.yml) builds and retains a
   candidate only. It does **not** publish automatically.
6. Download the exact candidate using the run ID, building attempt and artifact
   ID in the workflow summary. Test that candidate sdist on an authorized Mac
   or hosted macOS runner with an isolated temporary Homebrew recipe; do not
   modify the shared tap. Retain the receipt below, including the exact tested
   recipe and tool versions. See the
   [approved venue decision](https://github.com/toddysm/regshape/issues/242)
   for the contributor-machine endpoint restriction and hosted validation venue.
7. Dispatch the same workflow **from `main`** with the original `release_tag`,
   `bundle_run_id`, `building_attempt`, `bundle_artifact_id` and matching
   `homebrew_evidence` JSON. The `pypi` environment must require the repository
   owner as its **sole required reviewer**. Review the selected bundle and
   receipt before approving the deployment.

This is a release-owner operation, not a side effect of merging or running tests.
There is no package-version bump or publication implied by the automation changes.

### What the Workflow Does

The `publish.yml` GitHub Actions workflow:

1. **Build candidate** — Checks out immutable release-event `GITHUB_SHA`,
   requires HEAD/event/resolved-tag equality (including annotated tags and
   tags older than `main`), and preserves the tag/package-version check.
   Captures the UTC date, run number, building attempt and full commit once.
   Any PyPI file for this version blocks a new build. Builds/verifies the
   wheel and sdist, then records exact filenames, SHA-256 digests and shared
   identity in `publication.json`.
2. **Retain** — Stores those three files in immutable artifact
   `release-<run-id>-<building-attempt>` for 90 days. The artifact ID, not a
   mutable "latest dist" name, selects publication/recovery. Download and
   retain this bundle before expiry; missing or expired originals block recovery.
3. **Publish/recover** — The manually dispatched, owner-approved job verifies
   the original release run, artifact selection, archive records/digests, tag,
   local receipt, approval policy and actual owner approval for the current
   run/environment (a different administrator's bypass is insufficient).
   Only attempt 1 of a fresh publication dispatch is allowed, because GitHub's
   approval history covers a whole run and cannot authenticate a later rerun.
   Missing/invalid `GITHUB_RUN_ATTEMPT` or any value other than `1` blocks upload;
   this is separate from the candidate's original **building attempt**.
   It rechecks PyPI immediately before
   staging upload: no files uploads the bundle; matching partial state uploads
   only missing original files; matching complete state is a verified no-op.
   Unexpected filenames/digests stop as immutable-file conflicts. There is no
   rebuild, overwrite or blanket `skip-existing`. After upload (or a no-op), a
   fresh PyPI read must exactly match the retained manifest before downstream
   success. This catches disjoint external uploads as well as digest conflicts.
   Missing files, including a not-yet-propagated index, fail explicitly; retry
   later with a fresh dispatch of the same bundle. This is a point-in-time
   check, not a lock against future external changes. Upload uses OpenID
   Connect (OIDC) trusted publishing.
4. **Homebrew formula** — After successful publication (including verified
   no-op recovery), the existing updater opens/updates its formula pull request.
   It uses the original package version, not the recovery dispatch's Git ref.

Official attempts serialize by release tag with cancellation disabled. This
does not lock out external publishers: an upload race fails explicitly. Retry
with a **new workflow dispatch**, selecting the same original bundle, so the
remote files and fresh owner approval are rechecked. Do not use **Re-run jobs**
or **Re-run failed jobs** for publication; an earlier attempt's approval must not
authorize a later attempt. Candidate-building reruns retain their own building
attempt semantics; this restriction applies to publication/recovery.
Publication retries retain the original date/run/attempt/commit and may reuse
the same matching local receipt. A new candidate bundle needs new evidence.
An unrecoverable partially published version cannot be filled with rebuilt files.

### Inspect and recover the original bundle

The `canonical` directory must contain **only three files**: the wheel, the
sdist and the exact `publication.json`, with their original names and bytes.
Extra entries, including a Finder `.DS_Store` file or saved test logs, cause
verification to fail. Keep receipts and other evidence outside this directory.
From the repository root, offline verification can use the same helper that
publication uses:

```python
from pathlib import Path
import runpy

release = runpy.run_path(".github/scripts/release.py")
manifest = release["read_bundle"](Path("canonical"))
print(manifest["version"], manifest["build"]["source_commit"])
```

This requires the project's build dependencies. It rechecks archive identities,
filenames and SHA-256 digests without rebuilding or contacting PyPI. It does not
approve a release or replace the artifact/run/owner checks in publication.

If publication stops partway through, preserve the original artifact selection
and receipt. Inspect the failure, then start a **fresh dispatch on `main`** with
the same original identifiers and a fresh owner environment approval. The
workflow computes whether upload is missing, partial or already complete.
Do not rebuild, select another attempt, alter the manifest, delete remote files,
use `--skip-existing`, or use GitHub's rerun button to repair a partial upload.
Missing/expired originals or mismatching remote filenames/digests are explicit
recovery blockers, not permission to synthesize replacement artifacts.

### Native Homebrew receipt

The `homebrew_evidence` input is a JSON object with these fields. This is a
consistency-checked native test receipt, **not** cryptographic attestation; the
owner must inspect its evidence before approving the publication environment.
Installation validation owns producing real evidence; unit tests use controlled
fixtures and are not release approval.

| Field | Required value |
| --- | --- |
| `format` | `regshape-homebrew-v1` |
| `result`, `platform`, `backend_succeeded` | `passed`, `macos`, JSON `true` |
| `run_id`, `building_attempt`, `artifact_id` | Original run ID string, building attempt integer, artifact ID string |
| `sdist_sha256`, `manifest_sha256` | SHA-256 of exact candidate sdist and exact `publication.json` bytes |
| `recipe`, `recipe_sha256` | Exact tested temporary local recipe text and SHA-256 of its UTF-8 bytes |
| `homebrew_version`, `python_version` | Recorded single-line `Homebrew <version>` and `Python 3.x.y` |
| `version_output` | Exact installed `regshape <version> (build release.YYYYMMDD.RUN.ATTEMPT, commit <full-commit>)` line, without trailing newline |

The JSON input is limited to 128 KiB by verification (GitHub's workflow input
limit may be lower). Missing, failed, malformed, mismatched or unapproved
evidence blocks publication, even if archive identity verification passed.
Keep credentials and unrelated machine details out of receipts. The successful
publication attempt retains its approved receipt for 90 days.

The owner-approved [venue change](https://github.com/toddysm/regshape/issues/242)
replaces the local-machine-only requirement for installation validation with
one GitHub-hosted macOS runner. The `homebrew-installation` job in the existing
test workflow builds a validation-only canonical bundle from the exact delivery
commit, tests the pinned native recipe and retains the bundle, recipe, command
logs and digest-bound receipt for 90 days. It does not publish or approve a
release. Do not retry policy-blocked package hosts on a contributor's machine.
The driver stops validation after 20 minutes, with separate bounded cleanup
time and an upload step inside a longer job deadline. SDK and console exit
status, stdout and stderr are saved before checking identity, including on
mismatches, so failure artifacts retain actionable runtime diagnostics.
Each native command has its own process group; either deadline terminates its
build/pip descendants before cleanup and receipt writing proceed.
The existing Windows lane also exercises portable recipe/diagnostic helpers;
native-execution and Unix-signal deadline cases are skipped there because the
driver supports only macOS and Linux.

If GitHub cannot provide the macOS runner, the owner authorizes running that
single job on `ubuntu-latest` instead. This is a Linux-only Homebrew check, not
proof of macOS compatibility. Its receipt records `platform: linux` and is
**not accepted** by the unchanged macOS publication verifier. An installation
failure on an available Mac is not grounds to select the fallback.

The test workflow currently selects this Linux fallback after repeated macOS
queue cancellations without runner assignment. It exposes the Ubuntu runner's
preinstalled Homebrew on `PATH` before invoking the same validation driver.
Other platform jobs and the macOS publication verifier are unchanged.

Passing native evidence is mandatory and **digest-bound**, whether produced
on an authorized local Mac or hosted macOS runner. A different sdist, manifest,
recipe, originating run/attempt/artifact or expected output invalidates the old
receipt. The owner must review the matching evidence before approving the
publication environment; neither a green installation job nor a consistent
receipt grants approval by itself.

The [completed installation validation](https://github.com/toddysm/regshape/issues/233#issuecomment-7299797252)
used hosted macOS under [#242](https://github.com/toddysm/regshape/issues/242).
Its bundle and synthetic artifact identifier `1` are validation-only, not a
retained release-event selection acceptable for publication. The
[user guide](docs/guides/version-reporting.md#verified-candidate-example) records
the candidate's actual installed output. That evidence does not complete the
independently tracked shared-tap documentation/verification in
[#62](https://github.com/toddysm/regshape/issues/62), and does not waive the
macOS receipt requirement for any real release.

The shared driver is `python -m regshape.tests.validate_homebrew --output <new-directory>`;
it requires the development dependencies and GitHub run identifiers. Its
synthetic artifact identifier is explicitly validation-only. The installed
SDK/console assertions and caught-operation offline negative controls are the
same ones used by the pip/pipx installation tests; Homebrew's pinned Click
version is recorded separately rather than constrained to the test interpreter.

For a real release candidate (rather than the test workflow's synthetic bundle),
use the following procedure on an authorized Mac or hosted macOS runner:

1. Download the **original retained bundle**, revalidate it with the
   [release verifier](.github/scripts/release.py), and keep its wheel, sdist and
   manifest unchanged. Record the delivery commit and the actual originating
   run/attempt/artifact identifiers. A synthetic development candidate can test
   the installation path, but must be labeled validation-only; invented workflow
   identifiers or a locally passing receipt never grant publication approval.
2. Read the existing [tap recipe](https://github.com/toddysm/homebrew-regshape/blob/main/Formula/regshape.rb)
   at an immutable tap commit and retain its original text/digest. Create a
   uniquely named temporary local tap/formula with `brew tap-new`. Change only
   the temporary formula's class/name and candidate source URL/checksum; preserve
   its Python dependency, dependency resources and installation method. Use a
   `file://` URL pointing to the exact candidate sdist. Do not edit the shared
   tap or an installed production formula.
3. Use `brew install --build-from-source --skip-link <temporary-tap/formula>` and
   retain the command's exit status and build logs. Do not disable Homebrew's
   sandbox or substitute a pip-only installation for this gate. Inspect the
   log for successful invocation of the in-tree backend, then run
   `brew test --force <temporary-tap/formula>`: Homebrew's supported `--force`
   option runs the formula test while it remains intentionally unlinked; it
   does not bypass the test or sandbox. Run the installed formula's private executable directly
   so another `regshape` on the search path cannot produce a false pass.
4. Compare the exact installed version/build/full-commit output and
   `get_version_info()` fields with the selected bundle, in fresh offline
   processes. Record the installed formula's Python version and `brew --version`,
   and hash the exact tested recipe, candidate sdist and manifest **after** the
   test as well. A changed candidate or recipe requires a new run/receipt.
5. Retain the receipt above alongside the original recipe, sanitized command
   results and logs. Verify it against the release verifier's `verify_homebrew`
   function using the selected bundle/artifact ID. Publication still needs the
   separate repository-owner environment approval enforced by
   `prepare_publication`; a receipt cannot approve itself. Keep failed results
   explicitly failed. If the existing recipe bypasses/fails the backend, stop
   release readiness and obtain separate formula-integration authorization.
6. After retaining evidence, uninstall only the uniquely named validation
   formula and untap only its temporary tap. Do not upgrade, relink, uninstall
   or otherwise disturb an existing production installation.

Run the enforcing gate's offline tests with:

```bash
python -m pytest -q src/regshape/tests/test_release.py
```

### Verifying the Published Package

After the workflow completes, verify the package at
https://pypi.org/project/regshape/. You can also install it with:

```
pip install regshape==X.Y.Z
```

### Trusted Publishing Setup (One-Time)

PyPI trusted publishing must be configured once by the repository owner:

1. On [PyPI](https://pypi.org/), go to **Account** → **Publishing** → **Add a
   new pending publisher**.
2. Fill in: Owner = `toddysm`, Repository = `regshape`, Workflow = `publish.yml`,
   Environment = `pypi`.
3. On GitHub, create an environment named `pypi` under **Settings** →
   **Environments**. Set the repository owner as its **sole required reviewer**.
   This is mandatory: an unprotected environment or alternative reviewers fail
   the publication gate. Automation does not change this setting for you.
