# Inspect an installed version and verify a known-target upgrade

<!-- doc-type: how-to -->

Use the command-line interface (CLI) or Python library to identify an installed
RegShape package without Git, credentials, network access or a registry/container
daemon. This capability targets unreleased 0.2 development builds; the published
0.1.1 package does not contain it. The source package version is still `0.1.1`,
so fresh local-source, Git and editable installs from this development revision
report `regshape 0.1.1 (build dev, commit unavailable)`, despite containing the
new capability. The validation candidate below also uses package version
`0.1.1`, with a recorded build identity. Package version alone does not
distinguish these installations from the published 0.1.1 package. Merging the
implementation or this guide does not publish a release.

## Before you start

- Use Python 3.10 or later and an installation containing version reporting.
- Select the intended Python environment or executable. With multiple installs,
  the `regshape` found on your executable search path might not belong to the
  interpreter running your Python code.
- Obtain a trusted expected version/build/full-commit identity separately if
  verifying an upgrade. Reporting does not discover releases or order versions.

Installation and upgrades can need Git/network access; the subsequent identity
lookup does not. Run package-manager operations separately.

## 1. Inspect the installation offline

```bash
regshape --version
regshape --help
```

`--version` is an eager **root** option: it needs no subcommand and exits before
normal command setup or execution. Success is one newline-terminated stdout
line, empty stderr and exit 0. Errors use stderr and exit 1.
See [all five exact success/error forms](../library/version.md#root-command-output).
Help remains available even if installed identity metadata cannot be read.

To inspect the package selected by a specific Python interpreter:

```python
from regshape.libs.version import get_version_info

info = get_version_info()
print(info.version)
print(info.build_number)
print(info.source_commit)
```

The selected installed distribution supplies both the package version and build
record. A source checkout, current build variables or a matching Git tag cannot
override them at runtime. See the [API and errors](../library/version.md).

### Verified candidate example

The validation-only candidate retained by
[installation run 46568013224](https://github.com/toddysm/regshape/actions/runs/46568013224),
artifact `15448408999`, reports:

```text
regshape 0.1.1 (build release.20261201.356.1, commit ad90f44a47544c8079b536cf65ba984428433e77)
```

In this synthetic validation-only identifier, `RUN=356` is the **Tests**
workflow's run number, not a `publish.yml` release-workflow run number. The
installation job deliberately exercises the release-record format; it is not
an official release build. Official release identifiers use the
[release workflow's run number](../library/version.md#release-build-number-meaning).

For that candidate, the Python example prints:

```text
0.1.1
release.20261201.356.1
ad90f44a47544c8079b536cf65ba984428433e77
```

Its wheel installation, isolated source rebuild and native Homebrew installation
were verified in [#233's installation evidence](https://github.com/toddysm/regshape/issues/233#issuecomment-7299797252).
The Homebrew check ran on hosted macOS under the
[approved venue change](https://github.com/toddysm/regshape/issues/242), not on
the contributor's local Mac. The synthetic validation receipt is **not**
publication approval, and these bytes are not asserted to be available from
PyPI or the shared Homebrew tap. Retained artifacts expire; this is a dated
example, not a permanent package download location.

## 2. Choose the appropriate installation behavior

Release wheels and stamped source distributions (sdists) preserve their
originating `release.YYYYMMDD.RUN.ATTEMPT` and full verified release commit.
Downstream and Homebrew source rebuilds preserve that same identity, not a
new formula/bottle number or downstream checkout commit. The build identifier
is distinct from package version and byte-for-byte artifact identity; see
[build-number meaning](../library/version.md#release-build-number-meaning).

Fresh local-source and direct Git installations through pip or pipx, without
explicit release-build inputs, report `dev` and `commit unavailable`.
A Git tag matching the version is insufficient to reconstruct a workflow
number. Different unnumbered revisions of the same version can therefore
produce identical output.

Editable installation always reports `dev` with a null Python `source_commit`,
even when its source came from a stamped release archive. To install such an
archive editably, first extract it into a new private directory. Replace the
archive path and `X.Y.Z` below with your selected source archive:

```bash
mkdir regshape-editable
cd regshape-editable
tar -xzf /path/to/regshape-X.Y.Z.tar.gz
python -m pip install -e ./regshape-X.Y.Z
regshape --version
```

Pass the **extracted directory**, never the archive, to `pip install -e`.
Editable reporting does not identify subsequent source edits.
Older installed distributions without a build record report `unknown`; corrupt
or unreadable records fail rather than falling back to `unknown`.

## 3. Compare after a separately performed known-target upgrade

1. Record the current `regshape --version` output.
2. Separately install or upgrade to a **known target** through your package
   manager. For example, after a target has actually been published, replace
   `X.Y.Z` in `python -m pip install --upgrade "regshape==X.Y.Z"` with that
   package version. For Homebrew, follow the
   [upgrade procedure](homebrew-install.md#upgrade); the formula update must
   already be merged. Do not expect this validation-only candidate on either
   public installation path.
3. Run a **new** offline `regshape --version` invocation and compare its version,
   build and full commit with the trusted expected identity. For Python callers,
   start a fresh process in the selected environment and compare
   `get_version_info()` fields.
4. If they differ, check which executable/interpreter was upgraded and whether
   the selected formula/package actually contains the intended target. A
   repeated `dev`/unavailable result cannot distinguish same-version unnumbered
   source revisions and is not proof that an upgrade failed or succeeded.

RegShape performs no update check, version ordering, installation or upgrade as
part of reporting.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| `No such option: --version` | This is an older executable. Use `regshape --help` as a basic executable check; separately install a known build containing reporting. |
| Package metadata unavailable | Install RegShape into the Python environment being queried; running source through `PYTHONPATH` alone does not install distribution metadata. |
| Invalid build metadata | Reinstall a trusted package in that same environment. Do not edit the installed record or accept a missing release commit as a development result. |
| `commit unavailable` | Expected for `dev`/`unknown`; no current Git lookup is attempted. |
| Output still shows the old target | Check executable/interpreter selection and the package manager's completed target before comparing again. |

## Related

- [Installed identity API, immutable fields and exact CLI output](../library/version.md)
- [Homebrew installation](homebrew-install.md)
- [Developer build records](../../CONTRIBUTING.md#build-identity)
- [Candidate publication and safe recovery](../../CONTRIBUTING.md#releasing)
