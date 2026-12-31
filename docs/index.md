# RegShape Overview

<!-- doc-type: overview -->

![RegShape](media/regshape-logo.png)

Read the [documentation site](https://toddysm.github.io/regshape/) for guides and command/library references.

RegShape (from REGistry reSHAPE) is a command-line interface (CLI) tool and a Python library for manipulating
artifacts in an [Open Container Initiative (OCI)](https://opencontainers.org) registry. While there are many other tools that can do this
(see [ORAS](https://oras.land), [regclient](https://github.com/regclient/regclient)
or Google's [crane](https://github.com/google/go-containerregistry/tree/main/cmd/crane)),
the goal of RegShape is to provide flexibility to manipulate the requests with
an intention to break the consistency of the artifacts.

RegShape supports standard registry operations. Expert / break mode for manually
crafting requests to test registry implementations and security boundaries is
planned, not yet available; see [#29](https://github.com/toddysm/regshape/issues/29).

RegShape is written in Python and offers Python libraries that can be leveraged
to build your own tools. The CLI tool is built on top of the libraries and uses
[click](https://click.palletsprojects.com/) framework.

## Guides and references

- [Install and get started](../README.md#installation)
- [Python SDK overview](library/README.md)
- [Installed version/build identity and exact CLI output](library/version.md) (unreleased 0.2 development API)
- [Inspect an installation and verify a known-target upgrade](guides/version-reporting.md)
- [Homebrew installation and verification boundaries](guides/homebrew-install.md)
- [Developer build records and release recovery](../CONTRIBUTING.md#build-identity)
- [Download, verify, and republish a complete artifact](guides/artifact-pull.md)
- [Discover/filter remote metadata and pull one platform](guides/select-artifact-platform.md)
- [Remote metadata and selected-image Python API](library/artifact-inspection.md)
- [Download a config or zero-based layer](guides/artifact-components.md)
- [Config/layer command reference](../specs/cli/components.md)
- [Component download SDK](library/components.md)
- [Tune parallel downloads, ranges and throttling recovery](guides/parallel-downloads.md)
- [Download policy, batch API and typed status](library/downloads.md)
- [Artifact pull command reference](../specs/cli/artifact.md)
- [Complete-artifact library reference](../specs/operations/artifacts.md)
- [Recursive layout push reference](../specs/cli/layout-push.md)
- [Create an OCI layout](guides/create-oci-layout.md)
- [Inspect a local OCI layout, summaries and show migration](guides/inspect-oci-layout.md)
- [Layout inspect command reference](../specs/cli/layout.md#layout-inspect)
- [Inspect a local layout from Python](library/layout-inspection.md) (unreleased 0.2 development API)
- [Docker Desktop integration](guides/docker-desktop-integration.md)
- [Monitor live transfer progress](guides/live-transfer-progress.md)
- [Download a manifest or index with progress](guides/live-transfer-progress.md#download-a-manifest-or-index)
- [Library transfer callbacks](library/transfer-progress.md)
- [Local validation callbacks, row states and recovery](library/validation-progress.md) (unreleased 0.2 development API)
- [Library telemetry configuration and sessions](library/telemetry.md) (unreleased 0.2 development API)
- [Read and capture request reports, including failures](guides/request-reports.md)
- [Request-report command coverage and output controls](cli/request-reports.md)
- [Request-report collector, schema and lifetime](library/request-reports.md) (unreleased 0.2 development API)
- [Request-report compatibility and measured resource limits](library/request-report-validation.md)
- [Library credential verification and login](library/auth.md) (unreleased 0.2 development API)
- [Set up Docker-free credentials, macOS Keychain and Podman interoperability](guides/credential-setup.md)
- [CLI authentication, Docker Hub credential aliases and safe recovery](../specs/cli/auth.md)
- [Manifest defaults and tag-to-digest resolution](library/manifests.md) (unreleased 0.2 development API)
- [Registry ping SDK and authentication-required results](library/ping.md) (unreleased 0.2 development API)
- [Manifest receive observations](library/transfer-progress.md#manifest-receive-observations)
- [Canonical references and migration to 0.2](guides/canonical-references.md)
- [Artifact options and legacy-flag migration](guides/artifact-options.md)
- [Implemented capabilities and remaining work](project-state.md)

Complete-artifact workflows describe development builds targeting 0.2, not
release availability. **Linux/macOS and compatible native filesystems are
required; Windows fails closed.** Read the
[private-namespace prerequisites](guides/artifact-pull.md#before-you-start-supported-storage-and-trust)
before using pull, recursive validation, or push.
