# CLI: `tag`

## Overview

The `tag` command group manages OCI artifact tags. It provides two subcommands
that map to the OCI Distribution Spec endpoints:

| Subcommand | Method | Endpoint |
|---|---|---|
| `list` | `GET` | `/v2/<name>/tags/list[?n=<n>&last=<last>]` |
| `delete` | `DELETE` | `/v2/<name>/manifests/<tag>` |

Tag creation and movement are implicit side-effects of `manifest put` and are
not exposed here.

Both subcommands resolve stored credentials automatically and support
diagnostic output.

---

## Usage

```
regshape tag list   [OPTIONS]
regshape tag delete [OPTIONS]
```

Use `regshape tag --help` for command group help.

---

## Diagnostic options

Accepted by `tag list` and `tag delete`.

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

Both subcommands prefer `--artifact` / `-a` using the existing reference syntax
with the registry always embedded. This page documents the unreleased 0.2
interface; check installed command help before using it with older packages.

Legacy `--image-ref` / `-i` remains supported, with the help/documentation
notice **Deprecated in 0.2; use --artifact / -a. Retained for compatibility.**
There is no runtime warning or scheduled removal. Older spellings remain
valid; examples below prefer the new option. Identical repeats select one target; different values fail with usage
exit 2 before credentials or network access. See the
[artifact options](artifact-options.md) and
[migration guide](../../docs/guides/artifact-options.md).

| Subcommand | Accepted formats | Notes |
|---|---|---|
| `list` | `registry/repo`, `registry/repo:tag` or `registry/repo@digest` | Tag/digest suffix is ignored for list operations |
| `delete` | `registry/repo:tag` or `registry/repo` | **Without a tag, `latest` is deleted**, with a warning on stderr; references with a digest are rejected |

> **Authentication:** Run `regshape auth login` before using tag commands
> against authenticated registries. Credentials are resolved automatically
> from the Docker credential store. Commands return exit code 1 with an
> authentication error if no stored credentials exist for the registry.

---

## Subcommands

### `tag list`

List one page of tags, or opt into automatic traversal of all remaining pages.

#### Options

| Option | Short | Type | Default | Description |
|---|---|---|---|---|
| `--artifact` | `-a` | string | required | Repository reference with embedded registry; legacy aliases documented above |
| `--n` | | integer | none; 100 with `--all` | Tags requested per page; must be positive with `--all` |
| `--last` | | string | none | Return tags lexicographically after this value (pagination cursor) |
| `--all` | | flag | false | Retrieve and aggregate every remaining page after the optional cursor |
| `--json` | | flag | false | Output the raw `TagList` JSON object instead of one tag per line |
| `--output` | `-o` | path | stdout | Write output to this file instead of stdout |
| `--help` | | flag | false | Show command help and exit |

#### Behavior

1. Parse `--artifact` (or a legacy alias) to extract registry and repository (tag or digest is
   ignored if present).
2. Resolve credentials from the Docker credential store for the extracted
   registry.
3. Without `--all`, issue one `GET /v2/<name>/tags/list`, appending `?n=<n>`
   and/or `?last=<last>` when provided. Single-page requests allow `--n 0`.
   With `--all`, retrieve every remaining page using a positive page size
   (default 100) and the optional initial tag cursor. Follow next links when
   present; otherwise continue full pages using the last returned tag value.
4. Read the tags from the registry response.
5. If `--json` is set, print the JSON object. Otherwise, print one tag per
   line (suitable for scripting with `xargs` or other tools).
6. If `--output` is given, write to that file instead of stdout. All-pages
   results are emitted only after the entire traversal succeeds; a later-page
   failure does not print a successful partial list or overwrite an output file.
   Repeated tags, including partial overlap between pages, fail with exit code 1
   rather than producing duplicates or silently deduplicating the response.
   A page that includes an excluded `--last` or server-provided cursor tag also
   fails instead of returning that tag.
   If concurrent repository changes cause overlap, retry once the listing is
   stable.

Pagination follows [OCI Distribution Specification v1.1.1, Listing
Tags](https://github.com/opencontainers/distribution-spec/blob/v1.1.1/spec.md#listing-tags).
`Link` is optional; when present, its `next` target takes precedence even for
short/empty pages. Without a next link, a full page advances using an exclusive
tag-value cursor. The effective page size can change in a server-provided link.
See the [library operation](../operations/tags.md#list_tags_all) for safety
checks and stopping rules. The 100-tag default is a client policy, not an OCI
requirement, and `--n` does not limit the total size of an all-pages result.
Registry and continuation URL authorities must use ASCII spelling; use the
punycode hostname for an international domain.

As a client safety policy, `--all` fails on the **tenth consecutive empty page
with a next link**, even when continuation links change. Receiving tags resets
the counter; an empty page without a next link completes normally. This limit
is not an OCI requirement or a cap on total pages. Failure exits with code 1,
prints no partial list, and leaves output files untouched.
All-pages results and `--last`/linked tag cursors must also satisfy the OCI
tag-name grammar (at most 128 ASCII characters); malformed tags fail before
output or cursor encoding. See the library reference above for the exact grammar.

#### Exit Codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | Local credential-construction failure, registry/transport error, invalid response, or unsafe/non-progressing pagination |
| 2 | Usage error, including non-positive `--n` with `--all` |

#### Examples

```bash
# Log in first
regshape auth login -r acr.io -u alice

# List one page using registry defaults
regshape tag list -a acr.io/myrepo/myimage

# Retrieve every tag (100 requested per page by default)
regshape tag list -a acr.io/myrepo/myimage --all

# Retrieve all remaining tags after v1.5, requesting 10 per page
regshape tag list -a acr.io/myrepo/myimage --all --n 10 --last v1.5

# List with pagination (first 10 tags)
regshape tag list -a acr.io/myrepo/myimage --n 10

# List tags after v1.5 (pagination cursor)
regshape tag list -a acr.io/myrepo/myimage --n 10 --last v1.5

# Output as JSON
regshape tag list -a acr.io/myrepo/myimage --json

# Save tag list to a file
regshape tag list -a acr.io/myrepo/myimage -o tags.txt

# Save the complete aggregated response
regshape tag list -a acr.io/myrepo/myimage --all --json -o tags.json
```

#### Output Format

**Default (one tag per line):**

```
latest
v1.0
v1.1
v2.0
```

**`--json`:**

```json
{
  "name": "myrepo/myimage",
  "tags": ["latest", "v1.0", "v1.1", "v2.0"]
}
```

#### Error Messages

| Scenario | Message |
|---|---|
| Repository not found | `Error [acr.io/myrepo/myimage]: Registry error: repository not found` |
| Auth failure | `Error [acr.io/myrepo/myimage]: Authentication failed for acr.io` |
| Connection error | `Error [acr.io/myrepo/myimage]: <transport error>` |
| Invalid all-pages size | Usage error: `--n` must be positive with `--all` |
| Unsafe next link | `Error [<ref>]: Unsafe or invalid tag pagination URL: <detail>` |
| Repeated page/cursor | `Error [<ref>]: Tag pagination repeated a page/cursor for <registry>/<repo>` |
| Empty-page limit | `Error [<ref>]: Tag pagination returned 10 consecutive empty linked pages` |

---

### `tag delete`

Delete a tag from a repository.

> **Note:** The OCI Distribution Spec routes tag deletion through the manifest
> endpoint (`DELETE /v2/<name>/manifests/<tag>`). It defines only that the tag
> stops resolving. Whether the manifest stays addressable by digest, and whether
> tag deletion is supported at all, depends on the registry.

Without a tag, `latest` is deleted, and this warning is printed on stderr:

```text
Warning: no tag given; using 'latest'.
```

#### Options

| Option | Short | Type | Default | Description |
|---|---|---|---|---|
| `--artifact` | `-a` | string | required | Artifact reference with embedded registry and tag (e.g., `registry/repo:tag`). If the tag is omitted, `latest` is deleted, with a warning; legacy aliases documented above |
| `--help` | | flag | false | Show command help and exit |

#### Behavior

1. Parse `--artifact` (or a legacy alias) to extract registry, repository, and tag.
2. Reject digest references, including a tag combined with a digest, with exit
   code 2 — deleting by digest targets the manifest, not the tag.
3. Resolve credentials from the Docker credential store for the extracted
   registry.
4. Issue `DELETE /v2/<name>/manifests/<tag>`.
5. On `202 Accepted`, print a confirmation and exit 0.

#### Exit Codes

| Code | Meaning |
|---|---|
| 0 | Tag deleted |
| 1 | Local credential-construction failure, HTTP error, authentication failure, or transport error |
| 2 | Usage error, including a target containing a digest (use `manifest delete` to delete by digest) |

#### Examples

```bash
# Log in first
regshape auth login -r acr.io -u alice

# Delete a tag
regshape tag delete -a acr.io/myrepo/myimage:v1.0
```

#### Output Format

```
Deleted tag: acr.io/myrepo/myimage:v1.0
```

#### Error Messages

| Scenario | Message |
|---|---|
| Tag not found | `Error [acr.io/myrepo/myimage:v1.0]: Tag not found: ...` |
| Digest reference supplied | `Error [acr.io/myrepo/myimage@sha256:...]: tag delete requires a tag reference; use manifest delete for digest references` |
| Tag and digest supplied together | `Error [acr.io/myrepo/myimage:v1.0@sha256:...]: tag delete does not accept a tag and a digest together` |
| Auth failure | `Error [acr.io/myrepo/myimage:v1.0]: Authentication failed for acr.io` |
| Tag deletion disabled | `Error [acr.io/myrepo/myimage:v1.0]: Tag deletion is not supported by this registry` |

---

## OCI Spec References

- **List Tags** `GET /v2/<name>/tags/list` — end-8a / end-8b. Supports
  `?n=` and `?last=` query parameters for pagination. Response body MUST
  contain `"name"` and `"tags"` keys.
- **Delete Tag** `DELETE /v2/<name>/manifests/<tag>` — end-9. Returns
  `202 Accepted` on success. A registry MAY return `405 Method Not Allowed`
  or `400 Bad Request` if tag deletion is disabled.
