# CLI: `auth`

<!-- doc-type: reference -->

## Overview

The authentication command-line interface (CLI) manages credentials for
Open Container Initiative (OCI) registries. `login` verifies credentials before
persisting them; `logout` removes the requested exact key without contacting
the registry. The library owns credential selection, verification and storage;
the CLI handles input and presentation.

This reference describes unreleased 0.2 development behavior. Check installed
command help before using these examples with an older release.

Registry authentication does not require Docker Desktop or a Docker daemon.
Docker-compatible configuration, standalone credential helpers and the engine
are separate components. For isolated configuration, macOS Keychain, Podman
sharing, migration and stale Desktop-helper recovery, follow
[Docker-free credential setup](../../docs/guides/credential-setup.md).

Registry commands resolve credentials automatically using the
[credential resolution chain](#credential-resolution). There are no global
`--username` / `--password` options, and non-auth commands do not accept them.
Both auth subcommands emit plain text; they have no `--json` option.

## Usage

```
regshape auth login  [OPTIONS] --registry <registry>
regshape auth logout [OPTIONS] --registry <registry>
```

## Subcommands

| Subcommand | Description |
|------------|-------------|
| `login`    | Authenticate against a registry and persist credentials |
| `logout`   | Remove persisted credentials for a registry |

---

## `auth login`

### Options

| Option              | Short | Type   | Default        | Description |
|---------------------|-------|--------|----------------|-------------|
| `--registry`        | `-r`  | string | required       | Registry hostname (e.g., `registry.example.com`) |
| `--username`        | `-u`  | string | none           | Explicit username; provide a complete pair to bypass stored lookup |
| `--password`        | `-p`  | string | none           | Explicit password or token; prefer stdin or hidden prompting |
| `--password-stdin`  |       | flag   | false          | Read password from stdin instead of prompting |
| `--docker-config`   |       | path   | none           | Alternate Docker config file path |
| `--time-methods`    |       | flag   | false          | Print execution time for individual method calls |
| `--time-scenarios`  |       | flag   | false          | Print execution time for multi-step workflows |
| `--debug-calls`     |       | flag   | false          | Print request/response headers for each HTTP call |
| `--telemetry-verbosity` | `-tv` | integer 0–2 | 1 | Telemetry verbosity; 0 disables telemetry |
| `--telemetry-format` | | choice | text | Telemetry format: `text` or `json`; does not change auth result output |
| `--metrics` | | flag | false | Display aggregate performance metrics |

### Behavior

1. Reject simultaneous `--password` and `--password-stdin` with usage exit 2.
2. Call library configuration preflight **before** prompts, stdin reads or
   credential lookup. For bare Hub hosts, default read and exact-write helpers
   must match; otherwise exit 1 with [recovery guidance](#helper-faults-and-recovery).
3. Read `--password-stdin` if requested, trimming surrounding whitespace.
   Resolve a complete explicit pair or credentials for the **exact supplied
   registry key**, with alias lookup disabled. For a partial explicit pair,
   the supplied value is ignored: a complete stored pair for the exact key
   wins. Otherwise the CLI attempts to prompt for both username and password;
   this requires interactive input still to be available. For example,
   `-u alice` alone uses a stored pair for `bob` if present; without a stored
   pair, the CLI prompts for the username again. Password prompts are hidden.
   With `--password-stdin` but no `-u`, the piped password is ignored as a
   partial pair. A complete stored exact-key pair is used if available;
   otherwise stdin has already been consumed and the username prompt hits
   end-of-file, printing `Username for <registry>:Aborted!` and exiting 1
   instead of collecting credentials. Supply `-u` with `--password-stdin`
   for a complete explicit pair in unattended login. If exact-key lookup
   selects identity material (alone or alongside a pair), exit 1 **before
   prompting, verification or storage** instead of discarding it. A partial
   pair does not bypass this error; see [identity-token recovery](#identity-tokens-and-recovery).
4. Delegate verification and persistence to
   [`regshape.libs.auth.login`](../../docs/library/auth.md#login).
   The library repeats preflight, then uses `RegistryClient` for `GET /v2/`,
   including the full authentication challenge/retry cycle. Only a final `200`
   succeeds.
5. After successful verification, store only the exact requested key using its
   `credHelpers` entry, global `credsStore`, or Docker config `auths` fallback.
   Failed preflight or verification never attempts storage. Base64 `auths`
   encoding is not encryption. Complete explicit credentials do not bypass
   the configured persistence helper; if that executable is unavailable,
   storage fails without falling back to file storage.
6. Print `Login succeeded.`. The CLI retains responsibility for input and
   error rendering; it makes no HTTP requests itself.

If only `https://index.docker.io/v1/` has credentials, `auth login -r docker.io`
does not reuse or copy them and may prompt. Normal read commands do reuse them.
Complete explicit credentials skip resolution, **not** login's configuration
preflight. Keep the configuration stable during login; no cross-process locking
is provided. A final `/v2/` success does not prove repository pull/push scope.

The helper `store` wrapper does **not check its exit status**. If the helper
launches and communication completes without an exception, login can print
`Login succeeded.` even when the helper rejected the write. Confirm the intended
native-store entry without revealing its secret and verify a later authenticated
repository operation; do not treat this message alone as proof of persistence.
File-backed writes apply mode `0600` after writing on macOS/Linux, but Base64
and permissions are not equivalent to native encrypted storage. Changing a
helper setting does not migrate or remove old `auths` entries; follow
[verification and cleanup](../../docs/guides/credential-setup.md#5-migrate-and-clean-up-deliberately).

### Exit Codes

| Code | Meaning |
|------|---------|
| 0    | Verification and storage invocation completed; helper write exit status unchecked |
| 1    | Preflight, resolution, verification, connection or storage failed, or input aborted (including exhausted stdin) |
| 2    | Invalid command usage |

### Examples

```bash
# Interactive login; the password is hidden
regshape auth login -r docker.io

# Read an already-provided token from stdin; do not put it in command arguments
echo "$MY_TOKEN" | regshape auth login -r registry.example.com -u alice --password-stdin

# Select an existing alternate configuration file
regshape auth login -r docker.io --docker-config /path/to/config.json
```

Replace the example registry, username and existing config path as needed;
obtain `MY_TOKEN` from your trusted secret-input mechanism, without shell tracing.
Do not post tokens or helper output in logs or bug reports.

### Output Format

#### Plain text (default)

```
Login succeeded.
```

#### Error (plain text)

```
Error [registry.example.com]: Login failed : authentication rejected (status 403)
```

Errors go to stderr with exit 1 and no success message. Usage errors follow
Click's usage format and exit 2.

---

## `auth logout`

### Options

| Option            | Short | Type   | Default  | Description |
|-------------------|-------|--------|----------|-------------|
| `--registry`      | `-r`  | string | required | Registry hostname |
| `--docker-config` |       | path   | none     | Alternate Docker config file path |
| `--time-methods`  |       | flag   | false    | Print execution time for individual method calls |
| `--time-scenarios`|       | flag   | false    | Print execution time for multi-step workflows |
| `--debug-calls`   |       | flag   | false    | Print request/response headers for each HTTP call |
| `--telemetry-verbosity` | `-tv` | integer 0–2 | 1 | Telemetry verbosity; 0 disables telemetry |
| `--telemetry-format` | | choice | text | Telemetry format: `text` or `json`; does not change auth result output |
| `--metrics` | | flag | false | Display aggregate performance metrics |

### Behavior

1. Select the exact supplied registry's `credHelpers` entry, otherwise global
   `credsStore`, in the selected Docker config. With a helper, call its `erase`
   operation for that exact key.
2. Without a helper, remove only that exact entry from `auths`. An absent
   exact `auths` entry returns the informational "Not logged in" message.
3. Do not probe or delete other Hub aliases. `auth logout -r docker.io` does
   **not** remove Docker's historical `https://index.docker.io/v1/` key or
   `   Docker.IO`. Later reads can still authenticate using those entries.

The helper's **exit status is not checked**. If invocation/communication raises
no exception, logout prints `Removing login credentials for <registry>.` and
exits 0 even if the helper exits nonzero, for example for a locked store or an
unknown key. This means only that the helper ran, not that removal succeeded;
once a helper is actually selected, that erase path never prints `Not logged in`.
If configuration cannot be read or contains invalid JSON, no helper is selected:
logout can instead print `Not logged in to <registry>.` and exit 0 without
invoking the intended helper or removing its credentials. Validate configuration
before interpreting this message; see [configuration selection](#credential-resolution).
There is no alias-wide logout or automatic migration. Manage other keys
deliberately using the store's own tools. Exact-key removal also applies to
identity-token entries. Logout does not revoke tokens at the provider or clear
an existing Python client's in-memory snapshot.

### Exit Codes

| Code | Meaning |
|------|---------|
| 0    | Direct `auths` removal/no entry (including config load treated as empty), or helper invocation completed (helper exit status unchecked) |
| 1    | A removal exception was reported; a nonzero helper exit alone is not detected |

### Examples

```bash
regshape auth logout -r registry.example.com
regshape auth logout -r docker.io
```

### Output Format

#### Plain text (default)

```
Removing login credentials for registry.example.com.
```

or, when no helper is selected and no exact `auths` entry can be read,
including an unreadable or invalid-JSON selected config:

```
Not logged in to registry.example.com.
```

---

## Credential Resolution

Registry commands delegate to the library resolver. Login intentionally uses
exact-key-only lookup; logout does not resolve credentials.

| Priority | Source | Notes |
|----------|--------|-------|
| 1 | Explicit material | Complete username/password pair through Python software development kit (SDK) arguments or auth-login input; separate Python `identity_token` cannot be combined with either explicit pair field |
| 2 | One configured helper | First nonempty `credHelpers` in candidate-key order, otherwise global `credsStore` |
| 3 | Docker config `auths` | Candidate-key order; for Hub, after helper misses or logged empty/incomplete successful results; other registries also fall back after logged ordinary helper `AuthError`, never an identity-material error |
| 4 | Anonymous | Empty credential snapshot only when no supported material is found without a Hub helper fault or an identity-material error |

Non-auth commands use the library's full `RegistryCredentials` snapshot;
`auth login` uses the legacy pair projection, which rejects identity material.
This adds no CLI flags or global authentication options. Partial explicit pairs
are ignored rather than merged with stored material; source/key precedence is
the same for passwords and identity tokens.

For **bare** `docker.io`, `index.docker.io` and `registry-1.docker.io`
(ASCII case-insensitive), both ordinary and pooled transports contact
`registry-1.docker.io`, while preserving the original configured registry.
Read credentials from these fixed keys, deduplicated in order:

1. Exact supplied string, preserving case.
2. `https://index.docker.io/v1/`.
3. `registry-1.docker.io`.
4. `docker.io`.
5. `index.docker.io`.

The historical URL is a credential key, never a registry endpoint. Host
recognition is case-insensitive, but credential keys are not: `Docker.IO`
checks that spelling first and does not discover arbitrary mixed-case entries.
The first matching override selects **one helper for every candidate**; misses
do not switch to a different alias helper or global store. An exact `auths`
entry does not outrank an aliased helper.

Explicit ports (`docker.io:443`, `docker.io:5000`), trailing dots, whitespace,
paths, user information and lookalike hosts are not normalized into Hub aliases.
Other authorities retain exact-key reads and existing logged ordinary helper-error
fallback. Invalid identity material always propagates, including on non-Hub
hosts. Credential aliases do not expand trusted authentication origins.

The first existing configuration file wins: the auth command's `--docker-config`
file, then `$DOCKER_CONFIG/config.json`, then `~/.docker/config.json`.
A missing override can fall through; it is not an isolated config namespace.
Other registry commands use the environment/default selection, not an auth
command's prior `--docker-config` flag.

`DOCKER_CONFIG` names a directory; `--docker-config` names a file and exists
only on the auth commands. Create the intended configuration file without
overwriting any existing content before relying on isolation, then keep
`DOCKER_CONFIG` exported for later operations and future shells. If none of
the candidates exists, file-backed storage creates the default
`~/.docker/config.json`, even when an absent override was requested. RegShape
does not automatically discover Podman's `auth.json` or honor
`REGISTRY_AUTH_FILE`; use the
[explicit shared-file workflow](../../docs/guides/credential-setup.md#4-optionally-share-credentials-with-podman).

If the selected file cannot be read or contains invalid JSON, the loader logs
at debug level and treats it as no configuration; it does **not** retry the
next file. Without explicit material, resolution returns an anonymous snapshot
(`(None, None)` through the login resolver) and can proceed anonymously without
a configuration error. No helper is
selected, so the Hub helper-fault checks do not run. Logout also treats the
failed load as empty configuration, returns `False` from `erase_credentials`,
and prints `Not logged in to <registry>.` with exit 0 without invoking the
intended helper. Its stored credentials can remain. Validate the selected
file's JSON and readability privately before concluding that credentials are
absent or removed.

### Reuse existing Docker credentials

If Docker login has already populated the selected store, no RegShape login
or credential migration is required for reads:

```bash
regshape manifest get --artifact docker.io/library/ubuntu:latest --no-progress
```

This explicitly selects registry `docker.io` and repository `library/ubuntu`.
There is no implicit Docker Hub registry or automatic `library/` prefix;
do not shorten the reference to `ubuntu:latest`. The command prints manifest
JSON, not credentials. It may also work anonymously for public content after
genuine misses; repository permissions, service availability and rate limits
still apply.

## Identity tokens and recovery

Ordinary commands also reuse an existing Docker/provider identity-token login
without calling `regshape auth login` first. The selected config may contain
`auths[registry].identitytoken`; helpers may return the standard
`Username: "<token>"` plus `Secret`, or explicit `IdentityToken`/`identitytoken`
fields. These are refresh credentials, **not** ordinary passwords or the access
tokens returned by a registry. A helper's `<token>` marker is not a username
to enter at a password prompt. See the library's
[field validation and precedence](../../docs/library/auth.md#resolve_auth_credentials)
for empty, malformed and conflicting declarations; helpers still outrank
`auths`, and fields are never combined across keys or sources.

The library handles Bearer challenges using a direct refresh-token POST and
uses only the returned access token for registry requests. Ordinary requests
(with or without middleware) and pooled downloads use the same selected
identity; workers do not reread helpers. Non-auth commands never rewrite the
store. Expiring access tokens can be renegotiated in the pooled path, but
replacement refresh tokens are not stored. Without identity material, ordinary
password authentication and the Azure Container Registry (ACR) all-zero-username
refresh fallback remain unchanged.

A rejected or invalid identity token fails rather than falling back to a
stored password or anonymous access, even for public content. Identity-only
credentials cannot satisfy Basic authentication; a real pair from the same
selected snapshot can satisfy Basic, but is never a fallback after a rejected
Bearer identity exchange. Renew credentials with the original trusted
provider/Docker tool using the intended config/helper, then retry in a fresh
command. Python callers must construct a new client after renewal. Check
endpoint, permissions, configuration and helper health before assuming expiry.
Do not weaken HTTPS or copy the identity token into `--password`.

`auth login` intentionally verifies and persists a **username/password pair**,
not an identity token. With token-bearing exact-key credentials and no complete
explicit pair, it reports this error on stderr and exits 1 with no prompt,
verification, write or success message:

```text
Error [registry.example.com]: Stored credentials include an identity token; use resolve_auth_credentials, or supply explicit username/password for auth login
```

For a read, use the normal registry command or the identity-aware Python API.
For deliberate password re-login, supply a complete real pair with
`--username` and `--password-stdin`, following the
[hidden-input workflow](../../docs/guides/credential-setup.md#3-log-in-and-verify).
A provider-documented personal access token may be a password; a Docker identity
token is not. A lone `--username` or stdin without `--username` does not bypass
stored-token lookup. Configuration preflight and persistence-helper checks still
apply to a complete pair. Successful explicit login can replace the exact
stored identity entry; that is a chosen write, not automatic migration.

There is no device-code login, identity-token persistence/rotation or
alias-wide logout. Follow [safe recovery](../../docs/guides/credential-setup.md#identity-token-recovery)
for configuration selection, rejected grants and redacted diagnostics.

## Helper faults and recovery

For Hub, only a nonzero helper response consisting of
`credentials not found in native keychain` after whitespace trimming is a
genuine miss. Empty/incomplete successful objects remain logged fallback
results. A missing executable, invalid helper name, other nonzero response,
malformed/non-object JSON or non-string credential fields is a fault: exit 1,
not anonymous access or `auths` fallback, even for public repositories. A
successful secret containing the miss text is not a miss.

Example helper-read error on stderr, without raw helper output:

```text
Error [docker.io]: Error while getting credentials : credential helper cannot be found
```

Restore the selected helper executable on `PATH` and unlock its store if needed.
Verify that it implements the Docker credential-helper protocol. Inspect
`credHelpers` and `credsStore` privately in the selected config, and validate
its JSON and readability: an unreadable or invalid-JSON file is treated as no
config rather than a helper fault, with no retry of later files. Do not dump
the whole file or run a helper `get` command into a shared log.

Login also rejects configurations where alias reads and exact-key storage
would select different helpers. For example, these **illustrative config
fields**, not a replacement for the whole file, conflict for `docker.io`:

```json
{
  "credsStore": "desktop",
  "credHelpers": {"registry-1.docker.io": "osxkeychain"}
}
```

`regshape auth login -r docker.io` fails before prompting, reading stdin,
resolving credentials, contacting the registry or writing:

```text
Error [docker.io]: Login failed : Docker Hub reads and login storage select different credential helpers; add a credHelpers entry for 'docker.io' matching the Docker Hub helper, or remove the alias override in the selected Docker configuration
```

Choose a helper that is installed and working on your platform. If the alias
reader is the intended helper, deliberately add the matching exact-key override,
preserving all other configuration:

```json
{
  "credsStore": "desktop",
  "credHelpers": {
    "registry-1.docker.io": "osxkeychain",
    "docker.io": "osxkeychain"
  }
}
```

Alternatively, deliberately remove the shadowing alias override so reads and
writes select the intended global helper (or both use `auths`). For
`Docker.IO`, the exact override must use `Docker.IO`, not `docker.io`.
RegShape does not modify these settings automatically; explicit credentials
do not bypass this guard. Fix the selected configuration, then retry the same
operation. Do not delete the whole Docker config or unrelated credentials as
a workaround.

The new helper-read/preflight and identity-token errors omit credential values
and raw helper/token-response bodies; helper-read/preflight messages also omit
helper suffixes. HTTP call diagnostics redact Authorization headers, and request
reports contain authentication metadata rather than token payloads. Do not
assume legacy storage errors or all debug logs are safe to share. Never post
complete configs, helper `get` output, token POST bodies or unreviewed logs.

## Related documentation

- [Docker-free setup, macOS Keychain, Podman and migration](../../docs/guides/credential-setup.md)
- [SDK authentication, signatures and lifecycle](../../docs/library/auth.md)
- [SDK client setup](../../docs/library/README.md#client-setup)
- [Manifest command and explicit artifact references](manifest.md#artifact-reference-format)
- [Approved Docker Hub identity design](../auth/docker-hub-identity.md)
