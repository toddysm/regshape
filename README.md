# RegShape

<!-- doc-type: overview -->

Read the [documentation site](https://toddysm.github.io/regshape/) for guides and command/library references.

![GitHub issues](https://img.shields.io/github/issues-raw/toddysm/regshape?link=https%3A%2F%2Fgithub.com%2Ftoddysm%2Fregshape%2Fissues)
![GitHub pull requests](https://img.shields.io/github/issues-pr-raw/toddysm/regshape?link=https%3A%2F%2Fgithub.com%2Ftoddysm%2Fregshape%2Fpulls)

<p align="center">
  <img src="./docs/media/regshape-logo.png" alt="RegShape" width="256">
</p>

<p align="center">
  <sub>
    Icon by <a href="https://www.instagram.com/graffitonic/">@graffitonic</a> on Instagram.
    Previous icon available <a href="./docs/media/regshape-logo-old.png">here</a>.
  </sub>
</p>

RegShape (from **REG**istry re**SHAPE**) is a command-line interface (CLI) tool and a Python library for
manipulating artifacts in an [Open Container Initiative (OCI)](https://opencontainers.org) registry. While
there are many other tools that can do this (see
[ORAS](https://oras.land),
[regclient](https://github.com/regclient/regclient), or Google's
[crane](https://github.com/google/go-containerregistry/tree/main/cmd/crane)),
the goal of RegShape is to provide flexibility to manipulate the requests with
an intention to break the consistency of the artifacts.

RegShape provides standard operations; expert / break mode is planned:

- **Standard mode** — interact with registries as you would with any other tool:
   pull and push manifests, blobs, tags, and more.
- **Expert / break mode** — planned, not yet available; see
   [#29](https://github.com/toddysm/regshape/issues/29). It will allow manually
   crafted requests to test registry implementations and security boundaries.

RegShape is written in Python and offers Python libraries that can be leveraged
to build your own tools. The CLI is built on top of the libraries and uses the
[Click](https://click.palletsprojects.com/) framework.

> **Note:** The tool is still in early development and the API is not stable yet.

## Installation

```bash
# Homebrew (macOS / Linux) — recommended
brew install toddysm/regshape/regshape

# pip (from PyPI)
pip install regshape

# From source
git clone https://github.com/toddysm/regshape.git
cd regshape
pip install -e .
```

## Quick Start

### On 0.1.1

The latest published release is **0.1.1**. With that version installed:

```bash
regshape ping --registry registry-1.docker.io
regshape tag list -i registry-1.docker.io/library/alpine
regshape manifest info -i mcr.microsoft.com/hello-world:latest
```

Use `registry-1.docker.io`, not `docker.io`, for Docker Hub references on 0.1.1.
This release does not provide root `--version`, the `-a` selector, tag-list
`--all`, `config`, `layer`, or `artifact` commands, or request reports.
Tag pagination uses `--n` and `--last`.

### 0.2 development builds (unreleased)

The following examples require development builds targeting 0.2, not the
published 0.1.1 release. Follow the **From source** commands in
[Installation](#installation) to install a development checkout; Homebrew and
PyPI currently install 0.1.1. A development build can still report `0.1.1` as its
installed package version. If `regshape --version` fails with `No such option`,
you are on the 0.1.1 release.

Development builds targeting 0.2 can report the installed package identity offline:

```bash
regshape --version
```

The output includes the package version, build number and full release commit.
Development/unknown builds show `commit unavailable`; see
[installed identity](docs/library/version.md#root-command-output) for the exact
output and install/reinstall errors. This is not a release announcement.
For installation boundaries, editable archives and offline comparison after
a separately performed known-target upgrade, follow the
[version-reporting guide](docs/guides/version-reporting.md).

Ping a registry to verify connectivity:

```bash
regshape ping --registry registry-1.docker.io
```

Retrieve a manifest:

```bash
regshape manifest get -a docker.io/library/alpine:latest
```

Development builds containing manifest progress show one live stderr row for a
manifest or index, completing only after output succeeds. Check installed help
for `--no-progress`. See the [manifest download workflow](docs/guides/live-transfer-progress.md#download-a-manifest-or-index)
for file/raw/part examples and the distinction between receipt and success.

Development builds targeting 0.2 offer an opt-in detailed request report after
supported pulls/pushes. Add leaf `--request-report` to collect and print it on
stderr; without it, no report storage is acquired and other diagnostics remain
independently available. Existing stdout payload/result schemas stay unchanged.
Use `--request-report --telemetry-format json` for a consolidated diagnostic
event; `--no-progress` does not suppress an explicitly requested report.
`--telemetry-verbosity 0` still overrides all telemetry flags, including reports.
Report storage requires Linux/macOS. On platforms without those primitives,
omit `--request-report` for otherwise-supported commands; this does not remove
an operation's own native storage requirements.
See [request-report workflows and recovery](docs/guides/request-reports.md)
and [command coverage](docs/cli/request-reports.md). This is not a release announcement.

List tags for a repository:

```bash
regshape tag list -a docker.io/library/alpine
```

Retrieve every page of tags:

```bash
regshape tag list -a docker.io/library/alpine --all
```

Use `--n` to set the all-pages request size and `--last` to start after a tag.
See the [tag command reference](specs/cli/tag.md) for pagination and output options.

`--artifact / -a` is the preferred selector in versions containing the 0.2
artifact-option change. Older `--image-ref / -i` aliases remain functional but
are deprecated in 0.2 help/docs; there is no runtime warning or removal date.
Check installed command help if using an older release. See the
[artifact-option migration guide](docs/guides/artifact-options.md) for those
aliases, and [canonical references](docs/guides/canonical-references.md) for blob
and push commands, pinned tags and the removal schedule.

Development builds targeting 0.2 add file-only component downloads:

```bash
regshape config get -a mcr.microsoft.com/hello-world:latest -o ./config.bin
regshape layer get -a mcr.microsoft.com/hello-world:latest --index 0 -o ./layer.bin
```

These new commands accept only the modern selector. They save exact verified
registry blob bytes to a **new file**, never stdout or an existing path; indexes
require an explicit child-manifest target. Embedded descriptor data is not a
fallback (use `artifact pull` for embedded-only content). Log and output must use
separate paths; on Linux, two absent same-directory filenames equivalent after
Unicode normalization and case folding are conservatively rejected. Use names
differing beyond case. Use command `--help`
for limits, progress and download controls. Always check the exit status:
post-publication failures retain the complete file, and late result/flush/warning
failures may also retain partial or complete metadata. See the
[component workflow](docs/guides/artifact-components.md),
[command reference](specs/cli/components.md), and
[SDK reference](docs/library/components.md).

## Documentation

Development builds targeting 0.2 also support
[complete artifact download, offline verification, and round-trip push](docs/guides/artifact-pull.md),
including all platforms and directory/gzip-tar output. **These operations require
Linux/macOS, a supported filesystem, and a trusted private namespace; Windows
fails closed.** See the guide's prerequisites before running them. This is not
a release announcement. For just one config or layer, use the
[component download workflow](docs/guides/artifact-components.md).

### Guides

- [Docker-free Credentials, macOS Keychain and Podman Interoperability](docs/guides/credential-setup.md)
- [Installed Version, Build Identity and Known-target Upgrade Verification](docs/guides/version-reporting.md)
- [Homebrew Installation and Verification Boundaries](docs/guides/homebrew-install.md)
- [Complete Artifact Download and Round-trip](docs/guides/artifact-pull.md)
- [Config and Zero-based Layer Downloads](docs/guides/artifact-components.md)
- [Parallel Downloads, Ranges and Throttling Recovery](docs/guides/parallel-downloads.md)
- [Creating OCI Layouts](docs/guides/create-oci-layout.md)
- [Inspecting Local OCI Layouts, Summaries and Show Migration](docs/guides/inspect-oci-layout.md)
- [Docker Desktop Integration](docs/guides/docker-desktop-integration.md)
- [Live Transfer Progress](docs/guides/live-transfer-progress.md)
- [Manifest/Index Download Progress](docs/guides/live-transfer-progress.md#download-a-manifest-or-index)
- [Library Transfer Callbacks](docs/library/transfer-progress.md)
- [Manifest Receive Observations](docs/library/transfer-progress.md#manifest-receive-observations)
- [Canonical References and Migration to 0.2](docs/guides/canonical-references.md)
- [Artifact Options and Migration](docs/guides/artifact-options.md)
- [Request Reports, Timing Interpretation and Failure Recovery](docs/guides/request-reports.md)

### Architecture & Design

- [Architecture Overview](specs/architecture.md)

### CLI Command Specs

| Command | Reference |
|---------|-----------|
| Root `--version` | [Installed identity](https://toddysm.github.io/regshape/library/version/#root-command-output) |
| Artifact | [CLI reference](https://toddysm.github.io/regshape/cli/artifact/) |
| Auth | [CLI reference](https://toddysm.github.io/regshape/cli/auth/) |
| Blob | [CLI reference](https://toddysm.github.io/regshape/cli/blob/) |
| Catalog | [CLI reference](https://toddysm.github.io/regshape/cli/catalog/) |
| Config / Layer Get | [CLI reference](https://toddysm.github.io/regshape/cli/components/) |
| Manifest | [CLI reference](https://toddysm.github.io/regshape/cli/manifest/) |
| Tag | [CLI reference](https://toddysm.github.io/regshape/cli/tag/) |
| Referrer | [CLI reference](https://toddysm.github.io/regshape/cli/referrer/) |
| Ping | [CLI reference](https://toddysm.github.io/regshape/cli/ping/) |
| Layout | [CLI reference](https://toddysm.github.io/regshape/cli/layout/) |
| Layout Push | [CLI reference](https://toddysm.github.io/regshape/cli/layout-push/) |
| Formatting | [specs/cli/formatting.md](specs/cli/formatting.md) |
| Request-report controls and coverage | [CLI reference](https://toddysm.github.io/regshape/cli/request-reports/) |

### Library Specs

- [Python SDK Overview](docs/library/README.md) — direct library entry points and usage references
- [Models](specs/models/) — Blob, Catalog, Error, Manifest, Referrer, Tags
- [Operations](specs/operations/) — Blobs, Catalog, Manifests, Referrers, Tags
- [Complete Artifact Library](specs/operations/artifacts.md) — pull, observations, limits, and snapshots
- [Component Download SDK](docs/library/components.md) — config/layer receipt, publication, callbacks and errors
- [Local Layout Inspection SDK](docs/library/layout-inspection.md) — typed inspection, summaries, limits and diagnostics (unreleased 0.2 development API)
- [Download Policy, Batch API and Typed Status](docs/library/downloads.md) — pooled defaults, retries, rollback and statistics
- [Library Telemetry](docs/library/telemetry.md) — framework-neutral configuration, scoped logs and cleanup (unreleased 0.2 development API)
- [Library Request Reports](docs/library/request-reports.md) — collector/export lifetime, schema, accounting and limits (unreleased 0.2 development API)
- [Library Authentication](docs/library/auth.md) — verify credentials or verify and persist a registry login (unreleased 0.2 development API)
- [Manifest Operations](docs/library/manifests.md) — protocol defaults and tag-to-digest resolution (unreleased 0.2 development API)
- [Registry Ping SDK](docs/library/ping.md) — connectivity and opt-in authentication-required results (unreleased 0.2 development API)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for instructions on setting up your
development environment.

## Security

To report a vulnerability, please see [SECURITY.md](SECURITY.md).

## License

This project is licensed under the Apache License 2.0 — see the [LICENSE](LICENSE) file for details.
