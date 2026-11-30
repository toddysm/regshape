# Installed version and build identity

<!-- doc-type: reference -->

`regshape.libs.version.get_version_info() -> VersionInfo` reads the installed
package identity without a registry, login, daemon, Git executable or network
access. This additive API targets unreleased 0.2 development builds; it is not
present in the published 0.1.1 package. The build backend creates development or
explicitly opted-in release records; the root command delegates identity lookup
to this API. Runtime reporting never creates records.

## Python usage

```python
from regshape.libs.errors import VersionInfoError
from regshape.libs.version import get_version_info

try:
    info = get_version_info()
except VersionInfoError as error:
    print(str(error))      # Install/reinstall guidance
    print(error.detail)   # Safe diagnostic reason
else:
    print(info.version, info.build_number, info.source_commit)
```

Calls select the `regshape` distribution through this interpreter's
`importlib.metadata` search order. The same selected distribution supplies its
version and `regshape-build.json`, even when Python source imports resolve to
a different checkout. No version constant, checkout configuration, timestamps,
installation-origin record or current `CI`/`GITHUB_*`/build environment supplies
a fallback. Imports do not resolve metadata; every call reads the installed
identity afresh.

## VersionInfo

The returned frozen, slotted dataclass has these attributes:

| Attribute | Type | Contract |
| --- | --- | --- |
| `version` | `str` | Authoritative installed package version |
| `build_number` | `str` | `release.YYYYMMDD.RUN.ATTEMPT`, `dev` or `unknown` |
| `build_kind` | `Literal["release", "dev", "unknown"]` | Explicit identity category |
| `source_commit` | `str \| None` | Full 40-character lowercase hexadecimal commit for release; `None` for dev/unknown |
| `run_id` | `str \| None` | Optional recorded workflow run diagnostic, not a build number |

For a valid release record dated `20261127` with run `142` and attempt `2`,
`build_number` is `release.20261127.142.2`. The date and full commit are recorded
build inputs, not the current date or checkout. A valid dev record yields
`build_number="dev"` and no release commit. No record in an installed distribution
yields `build_number="unknown"` and no commit or run identifier. Neither state
claims unique revision identity for same-version development installations.

## Metadata validation

The reader accepts schema version **1**, encoded as UTF-8 JSON, at most **16 KiB**.
It accepts filesystem and local zip-backed `PathDistribution` metadata, including
installations without a `RECORD` file. Other metadata providers fail explicitly
because their generic readers cannot guarantee bounded reads and distinct
missing/unreadable results.

The record fields are `schema_version`, `kind`, `date`, `run_number`,
`run_attempt`, `source_commit` and optional `run_id`. Duplicate or unknown fields
are rejected. Schema, run and attempt values must be integers, not booleans or
floating-point values. Release records require a valid eight-digit Gregorian UTC
calendar date, positive run/attempt values and exactly 40 lowercase hexadecimal
commit characters. Dev records must omit or set all release-only fields to null.
An optional `run_id` must be null or a nonempty printable string. Output-control
characters are rejected in diagnostic strings and the installed version.

The standard metadata text reader can suppress permission/directory failures and
reads a whole file. The bounded reader therefore uses the selected
`PathDistribution`'s metadata location directly, with compatibility exercised on
Python 3.10-3.12. Filesystem records must be regular files; on Unix, nonblocking
opens prevent waiting for a FIFO writer. Unreadable ZIP members, including
encrypted members, unsupported compression and malformed compressed payloads,
raise the same typed metadata error. Underlying read-failure causes are
preserved. Reads do not modify metadata.
ZIP build records must use stored or DEFLATE compression. Declared oversized
members are rejected before opening their payload. BZIP2/LZMA build records are
rejected even with small declared sizes because those codecs can allocate
unbounded decompressed output inside a nominally bounded read. Stored/DEFLATE
records retain the bounded read and final size/CRC checks; header sizes are not
trusted as the only bound.

## VersionInfoError

`VersionInfoError` extends `RegShapeError`. Its message is ready for callers to
render; `detail` identifies the failure without echoing untrusted record values.
Underlying read or parse errors are retained in the exception chain.
Archive/decompression failures in the package's `METADATA` are also translated
to `VersionInfoError`, before build-record lookup.

Missing distribution/version:

```text
RegShape package metadata is unavailable. Install RegShape in this Python environment.
```

Invalid, unsupported, oversized or unreadable record:

```text
Invalid RegShape build metadata. Reinstall RegShape in this Python environment.
```

A release record with a missing/short/malformed commit is an error, never a
successful unavailable-commit result. Reinstall in the same Python environment
you are querying. These diagnostics are installed metadata, not tamper-proof
provenance; release-time checkout verification belongs to packaging/automation.

## Root command output

`regshape --version` is an eager root option requiring no subcommand. It prints
one newline-terminated stdout line and exits 0, with empty stderr. Illustrative
release output includes the full originating release commit:

```text
regshape 0.2.0 (build release.20261127.142.1, commit 9be40dfa9cc45c2708495bd42b9febf24b69d0d2)
```

An unnumbered development record and an absent build record respectively produce:

```text
regshape 0.1.1 (build dev, commit unavailable)
regshape 0.1.1 (build unknown, commit unavailable)
```

Metadata failures exit 1 with empty stdout and one newline-terminated stderr
line: `Error: ` followed by the corresponding install/reinstall message above.
An invalid release never falls back to `commit unavailable`. The option does
not run subcommands, read credentials, contact registries/daemons or invoke Git.
Imports, help and ordinary commands do not require identity metadata.
Use `regshape --help` to see the option alongside the existing root options.

## Related

- [Build inputs and frozen packaging](../../CONTRIBUTING.md#build-identity)
- [Approved design](../../specs/cli/version-reporting.md)
- [SDK overview](README.md)
- [Library source](../../src/regshape/libs/version.py)
