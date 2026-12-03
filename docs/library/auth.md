# Registry authentication

<!-- doc-type: reference -->

Import `login` and `verify_credentials` from `regshape.libs.auth`. Both accept
explicit credentials and run without Click, a command context or interactive
prompts. Credential resolution and prompting remain separate concerns. Use
`validate_login_configuration` from the same package before collecting input.

## `resolve_credentials`

Import `resolve_credentials` from `regshape.libs.auth.credentials`:

```python
resolve_credentials(
    registry: str,
    username: str | None = None,
    password: str | None = None,
    docker_config_path: str | None = None,
    *,
    use_aliases: bool = True,
) -> tuple[str | None, str | None]
```

A complete explicit pair returns immediately without configuration or helper
access, including empty strings. Partial explicit input retains the existing
behavior: look up a complete stored pair or return `(None, None)`; do not merge
an explicit value with a different stored identity.

Set `use_aliases=False` for exact-key-only helper selection, helper lookup and
`auths` lookup, as used by `auth login` before prompting. Hub helper faults still
propagate in this mode; non-Hub behavior and existing positional calls are
unchanged.

For bare `docker.io`, `index.docker.io` and `registry-1.docker.io` (ASCII
case-insensitive), read the Docker configuration once and search these keys,
deduplicated in order:

1. Exact supplied registry string, preserving case.
2. `https://index.docker.io/v1/`.
3. `registry-1.docker.io`.
4. `docker.io`.
5. `index.docker.io`.

The first nonempty `credHelpers` entry in this order selects **one** helper;
otherwise use global `credsStore`. Query that helper with the candidate server
addresses in order, before decoding any `auths` entries. After genuine misses
or logged empty results, search `auths` in the same order. An exact `auths`
entry does not outrank an aliased helper. Existing auths decoding and diagnostic
policy is unchanged. No supported credentials yields `(None, None)`.

`dockercredstore.get` checks nonzero process status before JSON decoding. Only
the whitespace-trimmed response `credentials not found in native keychain`
raises `CredentialNotFoundError`, a subclass of `AuthError` that permits continued
Hub probing. Missing executables, invalid helper names, other nonzero responses, malformed or non-object
JSON and non-string `Username`/`Secret` fields raise sanitized `AuthError` without
raw helper output. A successful secret containing the miss text is not a miss.
Empty or incomplete successful credential objects remain logged fallback results.
Hub faults propagate instead of silently trying auths or anonymous access;
`auth login` renders resolution faults as authentication errors with exit code 1,
before prompting or reporting success.

Other registry strings, including explicit ports, trailing dots and arbitrary
Docker-looking URLs, remain exact-key-only and retain logged helper-error fallback.
Resolution is read-only: it never migrates, duplicates, deletes or refreshes
credentials. `store_credentials` and `erase_credentials` still select helpers and
mutate entries by the exact supplied registry key; aliases do not expand writes
or logout. Download workers reuse the client's resolved credential snapshot
without additional configuration or helper lookups. Credential-key aliases do
not expand trusted authentication-challenge origins.

## `verify_credentials`

```python
verify_credentials(
    registry: str,
    username: str,
    password: str,
    *,
    insecure: bool = False,
    timeout: int = 10,
) -> None
```

Issue `GET /v2/` using `RegistryClient`, including its authentication challenge
and retry handling. Only a final HTTP `200` succeeds. The response is closed
before returning or raising; no credentials are stored.

| Parameter | Meaning |
| --- | --- |
| `registry` | Hostname, optionally with a port, without a URL scheme |
| `username` | Explicit username |
| `password` | Password or access token |
| `insecure` | Use HTTP instead of HTTPS; default `False` |
| `timeout` | Registry request timeout in seconds; default `10` |

Returns `None` on success. Raises `AuthError` on authentication failure or a
non-200 final response. Requests transport exceptions propagate unchanged.
An empty registry or one containing a URL scheme raises `ValueError`.
If either credential is `None`, raises `AuthError` before constructing the
transport or looking up stored credentials. Login requires explicit values;
it never substitutes stored or anonymous credentials for missing arguments.

A registry that allows anonymous access to `/v2/` may return `200` without
challenging the supplied credentials. Success does not establish repository
pull/push permissions or token scope.

Verification retains `@track_time`. Its method-timing label remains
`_verify_credentials` for compatibility with existing CLI telemetry. The public
function is an alias, so introspection (`__name__` and `help()`) and tracebacks
also retain that private implementation name. Use a
[library telemetry session](telemetry.md) to collect SDK timing or HTTP diagnostics.

## `login`

```python
login(
    registry: str,
    username: str,
    password: str,
    *,
    insecure: bool = False,
    docker_config_path: str | None = None,
    timeout: int = 10,
) -> None
```

Verify the explicit credentials, then call `store_credentials`. Verification
failure never attempts storage. Connection parameters have the same meaning
as in `verify_credentials`. `docker_config_path` selects an alternate Docker
configuration file according to the existing credential-storage lookup rules.
Without an override, storage uses the usual Docker configuration.

For bare Hub hosts, login first compares the default alias-enabled reader's
configured helper with the exact-key writer's helper (`None` means direct
`auths`). A mismatch raises sanitized `AuthError` before verification or storage,
even for explicit credentials. Add a `credHelpers` entry for the exact requested
registry key matching the Docker Hub helper, or remove the alias override in
the selected Docker configuration; login does not rewrite it. This assumes the
configuration remains stable during login and adds no cross-process locking.

Storage uses the configured registry credential helper or global `credsStore`.
Without a helper, it writes a Base64-encoded `auths` entry in the Docker config.
Base64 is not encryption; use a credential helper when available.

Returns `None` without printing a success message. Verification errors propagate
as described above. A storage-layer `AuthError` becomes
`regshape.libs.errors.CredentialStoreError`, an `AuthError` subclass. Its `error`
attribute and chained cause retain the original storage error. Other storage
exceptions propagate unchanged.

```python
from getpass import getpass

from regshape.libs.auth import login

username = input("Registry username: ")
password = getpass("Registry password or token: ")
login("registry.example.com", username, password)
```

The application owns credential input and success/error presentation.
To verify without persisting, call `verify_credentials` instead.

The [CLI authentication command](../../specs/cli/auth.md) uses this library
operation after resolving flags, stored credentials or interactive input.

## `validate_login_configuration`

```python
validate_login_configuration(
    registry: str,
    *,
    docker_config_path: str | None = None,
) -> None
```

Check that bare Hub read and exact-key storage helpers match before collecting
credentials. This library preflight reads configuration only: it invokes no
helper, does not resolve or decode stored credentials, makes no registry request
and performs no write. It returns `None` for matching helpers (including no helpers) and for
non-Hub authorities, which require no configuration read.

A mismatch raises sanitized `AuthError` naming the exact requested registry key
and configuration recovery steps, never helper suffixes or secrets. Passing
preflight does not prove a helper is available or credentials are valid. The
configuration must remain stable; `login` repeats the check before verification
and storage. The CLI calls this function before prompts or `--password-stdin`
reads. Other SDK callers can use it before their own input flow.
