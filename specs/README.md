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

- [Artifact metadata inspection, filtering and selective pull](operations/artifact-inspection.md) -
  consolidated requirements and engineering design for
  [#291](https://github.com/toddysm/regshape/issues/291), published under
  [#334](https://github.com/toddysm/regshape/issues/334).
  Includes cumulative fetch ceilings/inference, source-qualified annotations,
  `layers[]` conditions, digest-list output, platform discovery, library/CLI
  ownership and selected-layout semantics. Targets 0.2; formal review,
  design merge and implementation remain separate gates.

- [Validation progress](validation-progress.md) -
  locked same-row download/validation experience and proposed SDK/CLI
  implementation for [#289](https://github.com/toddysm/regshape/issues/289).
  Preserves existing aligned rows with replacing trailing statuses and phase
  colors; defines aggregate/viewport behavior, typed
  observations, file ownership, profiling and the dependency-aware breakdown.
  Engineering review and implementation authorization remain pending.

- [Push/pull request reporting](request-reporting.md) -
  owner-approved locked design for [#254](https://github.com/toddysm/regshape/issues/254):
  automatic text, existing telemetry suppression/format/log controls, every
  authentication/asset attempt and redirect, precise timings and library-owned
  collection. Design delivery [#256](https://github.com/toddysm/regshape/issues/256)
  is authorized for merge after all review fixes and green hosted CI;
  implementation and release remain unauthorized.

- [Package version and build reporting](cli/version-reporting.md) -
  agreed date/run/attempt build identity and SDK/packaging/CLI design for
  [#129](https://github.com/toddysm/regshape/issues/129); implemented on main.
  See the [library and root command reference](../docs/library/version.md) and
  [installation and upgrade guide](../docs/guides/version-reporting.md).
  Implementation does not imply release publication.
