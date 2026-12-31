# CLI: `catalog`

## Overview

The `catalog` command group lists repositories hosted on an OCI registry.
It provides a single subcommand:

| Subcommand | Method | Endpoint |
|---|---|---|
| `list` | `GET` | `/v2/_catalog[?n=<n>&last=<last>]` |

The catalog endpoint is registry-scoped, not repository-scoped. The input
is a bare registry hostname, not an image reference.

> **Note:** The catalog endpoint is non-standard (absent from the OCI
> Distribution Spec v1.1 normative table) but widely implemented. Registries
> that do not support it return `404` or `405`; this is surfaced to the user
> as a specific "not supported" exit code (see Exit Codes below) so callers
> can distinguish it from other errors.

---

## Usage

```
regshape catalog list [OPTIONS]
```

Use `regshape catalog --help` for command group help.

---

## Diagnostic options

Accepted by `catalog list`.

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

## Subcommands

### `catalog list`

List repositories hosted on a registry, with optional pagination.

#### Options

| Option | Short | Type | Default | Description |
|---|---|---|---|---|
| `--registry` | `-r` | string | required | Registry hostname (e.g. `registry.example.com` or `acr.io`) |
| `--n` | | integer | none | Maximum number of repositories to return per page (OCI `n` parameter) |
| `--last` | | string | none | Return repositories lexicographically after this value — pagination cursor (OCI `last` parameter) |
| `--all` | | flag | false | Fetch all pages and return the merged result; incompatible with `--last` |
| `--json` | | flag | false | Output the full `RepositoryCatalog` JSON object instead of one repository per line |
| `--output` | `-o` | path | stdout | Write output to this file instead of stdout |
| `--help` | | flag | false | Show command help and exit |

#### Behavior

1. Validate options: if both `--all` and `--last` are supplied, print an
   error and exit `2`.
2. Connect to the registry specified by `--registry` using stored credentials.
3. If `--all` is set, follow pagination and return a single merged list.
   Otherwise, retrieve one page using `--n` and `--last` when provided.
4. If `--json` is set, output the full response as a JSON object.
   Otherwise print one repository name per line.
5. If `--output` is given, write to that file instead of stdout.

**Credentials** are resolved automatically from the Docker credential store
(same as all other commands). Run `regshape auth login -r <registry>` first
for authenticated registries.

#### Exit Codes

| Code | Meaning |
|---|---|
| `0` | Success |
| `1` | Credential-construction failure, authentication failure, HTTP error, or transport error |
| `2` | Usage error (including `--all` and `--last` supplied together) |
| `3` | Registry does not support the catalog API (`404` / `405`) |

Exit code `3` is specific to catalog so that scripts can distinguish
"endpoint not available" from a general request failure without parsing
error message text.

#### Examples

```bash
# Log in first (if the registry requires authentication)
regshape auth login -r acr.io -u alice

# List all repositories (single page, registry default page size)
regshape catalog list -r acr.io

# Limit to first 50 repositories
regshape catalog list -r acr.io --n 50

# Paginate manually (second page starting after myrepo/other)
regshape catalog list -r acr.io --n 50 --last myrepo/other

# Fetch ALL repositories across all pages
regshape catalog list -r acr.io --all

# Output as JSON
regshape catalog list -r acr.io --json

# Save to a file
regshape catalog list -r acr.io --all -o repos.txt
```

#### Output Format

**Default (one repository per line):**

```
library/ubuntu
myrepo/myimage
myrepo/other
```

**`--json`:**

```json
{
  "repositories": [
    "library/ubuntu",
    "myrepo/myimage",
    "myrepo/other"
  ]
}
```

#### Error Messages

| Scenario | Exit | Message |
|---|---|---|
| `--all` and `--last` both set | `2` | `Error [acr.io]: --all and --last are mutually exclusive` |
| Registry does not support catalog | `3` | `Error [acr.io]: Registry does not support the catalog API` |
| Auth failure | `1` | `Error [acr.io]: Authentication failed for acr.io` |
| Connection error | `1` | `Error [acr.io]: <transport error>` |
| Other registry error | `1` | `Error [acr.io]: <error message>` |

Error format: `Error [<registry>]: <message>` — consistent with the pattern
used by `tag`, `blob`, and `manifest` command groups.

---

## OCI Spec References

- **Listing repositories**: `GET /v2/_catalog` — non-normative, widely
  implemented. Supports `?n=<count>&last=<last-repo>` pagination with
  `Link` response header for the next page.
