# Design and implementation specifications

Specifications are organized by domain. They describe approved or proposed
behavior; see the [capability inventory](../docs/project-state.md) for delivery
and release-availability boundaries.

## Authentication designs

- [Docker Hub hostname normalization and credential aliases](auth/docker-hub-identity.md) -
  owner-approved design for [#147](https://github.com/toddysm/regshape/issues/147),
  published for agent review under [#248](https://github.com/toddysm/regshape/issues/248).
  Covers library-owned API routing, read-only credential aliases, strict
  authentication-origin boundaries and the approved
  [login-safeguard supplement #253](https://github.com/toddysm/regshape/issues/253).
  Implementation is not authorized; design merge requires settled reviews and
  green current-head hosted CI.

## CLI feature designs

- [Package version and build reporting](cli/version-reporting.md) -
  agreed date/run/attempt build identity and SDK/packaging/CLI design for
  [#129](https://github.com/toddysm/regshape/issues/129); implemented on main.
  See the [library and root command reference](../docs/library/version.md) and
  [installation and upgrade guide](../docs/guides/version-reporting.md).
  Implementation does not imply release publication.
