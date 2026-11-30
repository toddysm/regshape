# Contributing to RegShape

## Setting Up Your Environment

### Setting Up Visual Studio Code
Create an `.env` file in the root directory of the project and add the following:
```
PYTHONPATH=<your_workspace_folder_path>/src
```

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
current build environment.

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
   ID in the workflow summary. Test that candidate sdist on the local Mac with
   an isolated temporary Homebrew recipe; do not modify the shared tap. Retain
   the receipt below, including the exact tested recipe and tool versions.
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

### Local Homebrew receipt

The `homebrew_evidence` input is a JSON object with these fields. This is a
consistency-checked local test receipt, **not** cryptographic attestation; the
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