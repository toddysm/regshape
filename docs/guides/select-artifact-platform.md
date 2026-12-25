# Discover metadata and pull one platform image

<!-- doc-type: how-to -->

Use unreleased 0.2 development builds to query remote metadata before downloading
layers, then explicitly select one image. Published 0.1.1 may not provide these
commands. This is metadata selection, not host compatibility certification.

## Before you start

- Use Linux/macOS with compatible native filesystems and an existing trusted
  output parent. Windows receipt/publication fails closed. Exclude hostile
  same-user/privileged access to private staging throughout the operation; see
  [storage prerequisites](artifact-pull.md#before-you-start-supported-storage-and-trust).
- For authenticated registries, configure credentials using the
  [auth-first setup guide](credential-setup.md). Query/pull commands resolve the
  Docker-compatible store and do not accept username/password flags.
- References must embed registry/repository, with tag or digest. Examples below
  use fictional `registry.example` content; replace it with an accessible image.
  No command infers the host platform.

## 1. Discover available platforms

```bash
regshape manifest platforms -a registry.example/team/app:stable
regshape manifest platforms -a registry.example/team/app:stable --json
```

Text includes the queried source, resolved root, full candidate identities,
OS/architecture/variant, OS version/features, descriptor/config evidence and
occurrence paths. Index views do not fetch sibling configs or layers. A direct
image reads its recognized config. Specialized JSON has `schema_version=1`,
`source`, `resolved_reference`, `root`, `complete`, `platforms`, `excluded`,
`issues`; it is not the generic reference-array output.

Optional unknown fields are not invented. Missing indexed OS/architecture
produces `indexed-platform-incomplete`, `complete=false` and exit 1, without
silently downloading sibling configs. Exclusions distinguish known
attestations/non-images/unsupported formats.

To keep later commands on the same immutable root, copy `resolved_reference`
from a **complete** platform view. For example:

```bash
set -euo pipefail
ROOT_REF=$(regshape manifest platforms -a registry.example/team/app:stable --json \
  | python3 -c 'import json,sys; v=json.load(sys.stdin); assert v["complete"]; print(v["resolved_reference"])')
regshape artifact pull -a "$ROOT_REF" --platform linux/arm64 -o ./app-arm64
```

Separate invocations using `:stable` do **not** share a pin or metadata cache.
The pull itself resolves its source once. Generic inspection exposes matching
leaves only; its JSON array does not contain a resolved-root field.

## 2. Query namespaced metadata when needed

```bash
regshape artifact inspect -a registry.example/team/app:stable \
  --filter 'manifest.annotations["com.example.channel"] == "stable"' --json

regshape artifact inspect -a registry.example/team/app:stable \
  --metadata configs --filter 'config.os == "linux"' \
  --filter 'config.architecture == "arm64"'

regshape artifact inspect -a registry.example/team/app:stable \
  --filter 'manifest.layers[].annotations["com.example.role"] == "base"' \
  --filter 'manifest.layers[].annotations["com.example.trust"] == "verified"'
```

Each repeated filter condition is AND on one occurrence. `layers[0]` means
only the first layer; `layers[]` includes nonzero positions. Two empty-bracket
conditions may match different layers. Literal annotation keys require quoted
brackets; parent annotations do not inherit.

The [annotation/source table](../library/artifact-inspection.md#annotation-locations-and-conditions)
distinguishes index-entry, manifest, config descriptor, layer descriptor and
config-label metadata. In particular, config labels are
`config.config.Labels["key"]`, not manifest annotations.
`--metadata` is a cumulative ceiling, not eager receipt:
`descriptors` permits descriptor sources, `manifests` adds manifest sources,
`configs` adds config sources. Omission infers minimum necessary reads.
Manifest-only filters with `--metadata configs` are valid. Config filters with
`--metadata manifests` fail before credentials, telemetry or network.

Success stdout is one deduplicated full `registry/repository@digest` per line,
or a JSON array with `--json`. Complete no-match exits 0 and prints exactly:

```text
No matching artifacts found.
```

JSON no-match is `[]`. Incomplete required metadata exits 1 with **empty
generic stdout**, not a partial list or misleading `[]`. Safe diagnostics go
to stderr. Invalid conditions/ceilings/limits exit 2, identifying the one-based
filter option and UTF-8 byte offset when available, without echoing literals.
There are at most 64 conditions and 65,536 combined UTF-8 bytes.

If an index lacks platform claims, explicitly query `config.os` and
`config.architecture` as above, inspect the matching leaf references, and pass
one exact leaf reference to a platform-selected pull. This opt-in route can
read multiple candidate configs; it does not make `config.*` satisfy
`descriptor.platform.*`. A direct-leaf selector verifies that leaf's config.

## 3. Pull one explicit image and verify its scope

```bash
regshape artifact pull -a registry.example/team/app:stable \
  --platform linux/arm64/v8 -o ./app-arm64

regshape artifact pull -a registry.example/team/app:stable \
  --platform windows/amd64 --os-version 10.0.20348.2402 \
  --filter 'manifest.annotations["com.example.channel"] == "stable"' \
  --format oci-tar-gzip -o ./app-windows.tgz --json
```

OS/architecture/variant tokens lowercase; there are no aliases or assumed `v8`.
An omitted variant is unconstrained and can be ambiguous. OS versions are exact,
case-sensitive literals, not ranges. `--os-version` requires `--platform`.
Repeated platform/version options and comma-separated selectors are rejected.
Exactly one distinct image must match; never select the first returned item.

Selected text names `Source`, source-root `Resolved`, selected `Selected`,
`Platform`, and `Scope: selected image closure; original index not retained`.
Selected JSON adds `selection` to the ordinary completed result.
`root.digest` is the original selected image; `resolved_reference` is the
queried pinned root. Without a selector/filter, the original all-platform
behavior, result keys and text remain unchanged.

The selected manifest/config/layers keep their original bytes/digests in a
one-entry OCI wrapper with source-tag annotation and known platform. Explicit
required subjects must be complete same-platform images. Index/different-platform/
unknown/non-image subjects, conflicting evidence, cycles and exhausted budgets
fail before publication. No reverse referrers or sibling attestations are added.
An ambiguous selection reports full matching digests and asks for refinement;
zero matches is an error for pull, unlike inspection.

```bash
regshape layout validate --path ./app-arm64 --recursive
regshape layout push --path ./app-arm64 --artifact registry.example/team/app:arm64
```

Directory and explicit `oci-tar-gzip` output use the same recursive validation
and push contract. Push publishes the original selected image digest, not a
filtered or incomplete source index. Existing output is never overwritten or
resumed: choose a new `--output`. No failed selection publishes output; a later
diagnostic failure does not delete already completed output.

## Budgets, progress and recovery

| Scope | Default | Override |
|---|---|---|
| Inspection metadata total | 64 MiB | `inspect`/`platforms --max-total-bytes` |
| Selected metadata total | 64 MiB, bounded by whole pull | `pull --max-metadata-bytes` |
| Whole pull | 1 TiB | `pull --max-total-bytes` |
| Each manifest/index | 16 MiB | `--max-manifest-bytes` |
| Each inspected/selected config | 16 MiB | `--max-config-bytes` |

Examined metadata spends both selected budgets, reused addresses once; layers
spend only the whole-pull budget. Required chosen-config verification cannot be
bypassed with `--metadata descriptors`. `--metadata` or
`--max-metadata-bytes` without a selector/filter is an input error; config caps
do not restrict unfiltered pulls. Raise budgets deliberately, not to hide
incomplete/corrupt metadata. The
[SDK reference](../library/artifact-inspection.md#source-levels-and-costs) explains
sized read-count examples and explicit complete-policy overrides.

`--json` and `--no-progress` disable animation. Progress/errors/timing/request
reports stay on stderr. Metadata rows mean verified receipt, not acceptance into
selected output; content rows complete only after graph acceptance. Opt-in
`--request-report` records actual authentication, redirects, retries and requests;
ordinary result counters cover stored selected content, with source-only
metadata counted separately. Reports redact URLs by default; `--unsafe-urls`
can expose credentials. Do not log raw configs, environment/build commands or
filter literals; shell history/process listings can still contain CLI arguments.

| Failure | Recovery |
|---|---|
| Safe condition/byte usage error, exit 2 | Locate the numbered `--filter`; fix syntax/source ceiling without copying sensitive literals into logs |
| Incomplete indexed platform | Repair publisher descriptors, or explicitly query configs and select an exact leaf |
| Ambiguous/no-match pull | Refine filters, variant/version or exact image digest; do not choose first |
| Config mismatch/subject scope | Correct inconsistent/escaping source content; changing host defaults cannot repair it |
| Metadata/global budget exhaustion | Inspect measured scope, then explicitly adjust the correct cap |
| Existing destination | Preserve it and choose a new output path |

Controlled 20:1 unique config/layer fixtures measured exactly 95% **payload**
reduction (822,720 to 41,136 bytes). Their completed HTTP response totals were
850,409 versus 46,671 bytes, measured separately. These are synthetic acceptance
results, not a guarantee of 95% total-wire savings, lower latency or adoption for
arbitrary registries/filters. Config filters may need many sibling configs.
