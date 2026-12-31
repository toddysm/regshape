# CLI: `referrer`

## Overview

The `referrer` command group discovers OCI referrers (supply-chain artifacts
such as SBOMs, signatures, and attestations) linked to a manifest via the
OCI Referrers API.

| Subcommand | Method | Endpoint |
|---|---|---|
| `list` (tag resolution only) | `HEAD` | `/v2/<name>/manifests/<tag>` |
| `list` | `GET` | `/v2/<name>/referrers/<digest>[?artifactType=<type>]` |

> **Note:** The referrers endpoint is read-only — referrers are created
> implicitly when a manifest with a `subject` field is pushed via
> `manifest put`. No `create` or `delete` subcommand is needed.

---

## Usage

```
regshape referrer list [OPTIONS]
```

Use `regshape referrer --help` for command group help.

---

## Diagnostic options

Accepted by `referrer list`.

| Option | Description |
|---|---|
| `--unsafe-urls` | Disable URL redaction in diagnostic output, including logs. **Warning: can print live credentials and signed access tokens.** |
| `--telemetry-verbosity INTEGER`, `-tv` | Telemetry verbosity: `0` off, `1` normal, `2` verbose |
| `--telemetry-format [text\|json]` | Telemetry output format: `text` or `json` |
| `--metrics` | Display aggregate performance metrics |
| `--debug-calls` | Print request/response headers for each HTTP call |
| `--time-scenarios` | Print execution time for multi-step workflows |
| `--time-methods` | Print execution time for individual method calls |

---

## Artifact Reference Format

The `referrer list` subcommand prefers `--artifact` / `-a` using the existing
reference syntax with the registry always embedded. Tags are
resolved to a digest with a manifest `HEAD` request before querying the referrers
API. Digest references are used directly, with no manifest lookup.

This page documents RegShape 0.2. Check installed command help before using it
with older packages.

Legacy `--image-ref` / `-i` remains supported
with the help/documentation notice **Deprecated in 0.2; use --artifact / -a.
Retained for compatibility.** No runtime warning is emitted and no removal
version is scheduled. Legacy spellings remain valid; examples below prefer the new option. Identical repeats
select one target; differing values cause usage exit 2 before credential/network
access. `--artifact-type` remains an independent filter. See the
[migration guide](../../docs/guides/artifact-options.md).

| Subcommand | Accepted formats | Notes |
|---|---|---|
| `list` | `registry/repo:tag` | Resolve the tag using `Docker-Content-Digest` |
| `list` | `registry/repo@sha256:...`, `registry/repo@sha512:...` | Use the digest directly |
| `list` | `registry/repo` | Resolve the default tag, `latest`, and warn on stderr |

> **Authentication:** Run `regshape auth login` before using referrer commands
> against authenticated registries. Credentials are resolved automatically
> from the Docker credential store. Commands return exit code 1 with an
> authentication error if no stored credentials exist for the registry.

---

## Subcommands

### `referrer list`

List referrers for the manifest identified by tag or digest in ARTIFACT.

#### Options

| Option | Short | Type | Default | Description |
|---|---|---|---|---|
| `--artifact` | `-a` | string | required | Artifact reference with embedded registry and tag or digest; legacy aliases documented above |
| `--artifact-type` | `-t` | string | none | Filter referrers to this artifact type (e.g., `application/vnd.example.sbom.v1`) |
| `--all` | | flag | false | Follow pagination and return all referrers (default: single page only) |
| `--json` | | flag | false | Output the full OCI Image Index JSON object instead of plain text |
| `--output` | `-o` | path | stdout | Write output to this file instead of stdout |
| `--help` | | flag | false | Show command help and exit |

#### Behavior

1. Parse `--artifact` (or a legacy alias) to extract registry, repository, and reference. Explicit
   digest references must use `sha256` or `sha512` with a valid payload.
   Unsupported algorithms and malformed `sha256` or `sha512` payloads
   are rejected with exit code 2.
2. Resolve credentials from the Docker credential store for the extracted
   registry. Digest references are used directly without a manifest lookup.
   Tags are resolved with a manifest `HEAD` request accepting all supported
   manifest media types. Use the returned `Docker-Content-Digest` as the subject
   digest. A missing or blank digest header, authentication failure, missing
   tag, transport failure, or local credential-construction failure produces
   exit code 1 without querying referrers or writing the output file.
3. If `--all` is set, follow `Link` pagination headers to retrieve every page
   and return a merged result. Otherwise, retrieve a single page.
4. The response is an OCI Image Index.
5. If `--artifact-type` was provided but the registry did not apply
   server-side filtering (missing `OCI-Filters-Applied` header), results
   are filtered locally.
6. If `--json` is set, print the full Image Index JSON object. Otherwise,
   when referrers exist, print a table on stdout with `DIGEST`, `ARTIFACT TYPE`,
   and `SIZE` headers. With `--output`, write one space-separated line per
   referrer without headers:
   ```
   <digest> <artifactType> <size>
   ```
7. If `--output` is given, write to that file instead of stdout.

#### Exit Codes

| Code | Meaning |
|---|---|
| 0 | Success (including when there are zero referrers) |
| 1 | Reference parsing error, local credential-construction failure, tag resolution failure (including a missing digest header), or registry/transport error |
| 2 | Command usage error, unsupported explicit digest algorithm, or malformed `sha256`/`sha512` digest payload |

#### Examples

Digest values containing `...` are placeholders; replace them with a complete valid digest.

```bash
# Log in first
regshape auth login -r acr.io -u alice

# List referrers by tag (automatically resolved to a digest)
regshape referrer list -a acr.io/myrepo/myimage:v1.0

# Resolve a tag, fetch all pages, filter, and save JSON
regshape referrer list -a acr.io/myrepo/myimage:v1.0 --all \
    --artifact-type application/vnd.example.sbom.v1 --json -o referrers.json

# List referrers for a manifest by digest (single page)
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123...

# List all referrers across all pages
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123... --all

# Filter referrers by artifact type (only SBOMs)
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123... \
    --artifact-type application/vnd.example.sbom.v1

# Output as JSON
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123... --json

# Save referrer list to a file
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123... -o referrers.txt

# Count signatures (requires jq)
regshape referrer list -a acr.io/myrepo/myimage@sha256:abc123... --all \
    --artifact-type application/vnd.cncf.notary.signature --json | jq '.manifests | length'
```

---

## Output Format

### Plain text (default)

When referrers exist, stdout displays a table with `DIGEST`, `ARTIFACT TYPE`,
and `SIZE` headers, followed by one row per referrer.

With `--output`, the file contains space-separated lines without headers:

```
sha256:a1b2c3d4e5f6... application/vnd.example.sbom.v1 1234
sha256:f6e5d4c3b2a1... application/vnd.cncf.notary.signature 567
```

When no referrers exist, output is empty (no output, exit code 0).

### JSON (`--json`)

Full OCI Image Index response:

```json
{
  "schemaVersion": 2,
  "mediaType": "application/vnd.oci.image.index.v1+json",
  "manifests": [
    {
      "mediaType": "application/vnd.oci.image.manifest.v1+json",
      "digest": "sha256:a1b2c3d4e5f6...",
      "size": 1234,
      "artifactType": "application/vnd.example.sbom.v1",
      "annotations": {
        "org.opencontainers.image.created": "2025-06-15T10:30:00Z"
      }
    }
  ]
}
```

---

## Error Messages

| Scenario | Message | Exit Code |
|----------|---------|-----------|
| Unsupported digest algorithm | `Error [<ref>]: digest references must use sha256 or sha512` | 2 |
| Tag HEAD response lacks a digest | `Error [<ref>]: Cannot resolve tag '<tag>'` with detail `HEAD response is missing Docker-Content-Digest` | 1 |
| Auth failure | `Error [<ref>]: Authentication failed for <registry>: <detail>` | 1 |
| Tag not found | `Error [<ref>]: Manifest not found: <registry>/<repo>:<tag>` | 1 |
| Manifest not found | `Error [<ref>]: Manifest not found: <registry>/<repo>@<digest>` | 1 |
| Connection error | `Error [<ref>]: <exception message>` | 1 |
