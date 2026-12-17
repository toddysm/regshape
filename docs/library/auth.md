# Registry authentication

<!-- doc-type: reference -->

Import `login` and `verify_credentials` from `regshape.libs.auth`. Both accept
explicit credentials and run without Click, a command context or interactive
prompts. Credential resolution and prompting remain separate concerns. Use
`validate_login_configuration` from the same package before collecting input.

These interfaces and Docker Hub behavior target unreleased 0.2 development
builds, not necessarily the published 0.1.1 package.

## Credential and token types

| Material | Purpose |
| --- | --- |
| Username/password pair | Ordinary password authentication. A provider may document a personal access token as the password; that does not make it an identity token. |
| Docker identity token | Opaque refresh credential from config `identitytoken`, a helper, or explicit Python `identity_token`. Exchanged at a Bearer token endpoint, never sent as a Basic password or directly as registry Authorization. |
| Returned access token | Short-lived Bearer authorization for registry requests. It is not the stored identity token; RegShape does not persist it or any replacement refresh token returned alongside it. |

RegShape does not inspect token contents or infer token type from an ordinary
password. Renew identity material with the trusted provider/Docker login tool
that obtained it; RegShape provides neither device-code login nor identity-token
storage or rotation. Ordinary operations read credentials without rewriting them.

## Docker Hub network identity

`RegistryClient` and the built-in pooled download transport distinguish a
network authority from a credential key:

| Supplied registry | Network authority | Credential reads |
| --- | --- | --- |
| `docker.io`, `index.docker.io`, `registry-1.docker.io` | `registry-1.docker.io` | Fixed Hub keys below |
| ASCII case variants, such as `Docker.IO` | `registry-1.docker.io` | Exact case first, then fixed Hub keys |
| `docker.io:443`, `docker.io:5000` | Unchanged, including the port | Exact key only |
| Other authorities, including `docker.io.`, `docker.io.example`, `auth.docker.io` | Unchanged | Exact key only |
| `https://index.docker.io/v1/` | Not a valid transport registry | Historical credential key only |

Use a hostname without a URL scheme for `TransportConfig.registry`. Mapping
does not trim whitespace, paths or user information into accepted Hub aliases.
`client.config.registry` retains the supplied spelling; `client.base_url`
exposes the mapped HTTPS URL (HTTP only with `insecure=True`). Credential aliases
do not make redirected alias origins trusted for authentication challenges.

Choose the registry and repository explicitly; no Docker-style default
registry or automatic `library/` prefix is added:

```python
from regshape.libs.manifests import get_manifest
from regshape.libs.transport import RegistryClient, TransportConfig

client = RegistryClient(TransportConfig(registry="docker.io"))
body, media_type, digest = get_manifest(client, "library/ubuntu", "latest")
```

This network example reuses credentials from an existing Docker login,
including the historical Docker Hub key, without copying them or calling
RegShape `login`. The caller owns the client. A public repository may work
anonymously only after credential sources are exhausted without a helper
fault; private access and rate limits still depend on registry policy.
`get_manifest` returns manifest text, media type and reported digest, not
credentials. See the [manifest reference](manifests.md#protocol-defaults).

## Docker configuration selection

The existing lookup selects the **first existing file** among
`docker_config_path`, `$DOCKER_CONFIG/config.json`, and
`~/.docker/config.json` (the user's home directory on Windows as well).
The argument names a file; `DOCKER_CONFIG` names a directory. A missing
override can therefore fall through to another file; it is not configuration
isolation. Inspect the selected file privately when diagnosing precedence.

If that selected file cannot be read or contains invalid JSON,
`dockerconfig.load_config()` logs at debug level and returns `None`; it does
**not** try the next file. Without a complete explicit pair, resolution then
returns an anonymous `RegistryCredentials()` (or `(None, None)` through the
legacy resolver) rather than reporting a configuration error. No helper
is selected, so Hub helper-fault checks are never reached and anonymous
negotiation can proceed. Validate the selected file's JSON and readability
privately before treating anonymous resolution as evidence of absent credentials.
The same failed load makes `erase_credentials` select no helper and treat
`auths` as empty, returning `False` without invoking the intended helper.
`regshape auth logout` then prints `Not logged in to <registry>.` and exits 0;
credentials in the intended helper can remain untouched.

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

This remains a two-value password/anonymous API. If the selected stored snapshot
includes an identity token, even alongside a password pair, it raises a sanitized
`AuthError` instead of treating the token as a password or returning anonymous
material. Use [`resolve_auth_credentials`](#resolve_auth_credentials) to read
separate identity material. For password-based `auth login`, supply a complete
explicit username/password pair (prefer `--password-stdin`); a partial pair does
not bypass stored-token lookup. Token-bearing login fails before prompting,
verification or storage.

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

Keys are case-sensitive even though bare-host recognition is not. For
`docker.io`, deduplication produces `docker.io`,
`https://index.docker.io/v1/`, `registry-1.docker.io`, `index.docker.io`.
For `Docker.IO`, all five keys remain; an unrelated mixed-case stored key is
not discovered unless supplied exactly.

The first nonempty `credHelpers` entry in this order selects **one** helper;
otherwise use global `credsStore`. Query that helper with the candidate server
addresses in order, before decoding any `auths` entries. After genuine misses
or logged empty results, search `auths` in the same order. An exact `auths`
entry does not outrank an aliased helper. Unusable password encodings are logged
without decoder details or credential values. No supported credentials yields
`(None, None)`.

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
Docker-looking URLs, remain exact-key-only and retain logged ordinary helper-error
fallback. Identity-material failures always propagate, including on non-Hub hosts.
All registries use one loaded configuration snapshot per resolution.
Resolution is read-only: it never migrates, duplicates, deletes or refreshes
credentials. `store_credentials` and `erase_credentials` still select helpers and
mutate entries by the exact supplied registry key; aliases do not expand writes
or logout. Download workers reuse the client's resolved credential snapshot
without additional configuration or helper lookups. Credential-key aliases do
not expand trusted authentication-challenge origins.

## `RegistryCredentials`

```python
RegistryCredentials(
    username: str | None = None,
    password: str | None = None,
    identity_token: str | None = None,
)
```

Import from `regshape.libs.auth`. This frozen, non-iterable data class carries
material from one selected source/key; it does not resolve or validate inputs
itself. Use the resolver below to select and validate credentials. All fields
are excluded from repr, including when a real pair and an identity token coexist.
Direct attributes and serialization still expose secrets: never log them.

## `resolve_auth_credentials`

Import `RegistryCredentials` and `resolve_auth_credentials` from
`regshape.libs.auth`:

```python
resolve_auth_credentials(
    registry: str,
    username: str | None = None,
    password: str | None = None,
    docker_config_path: str | None = None,
    *,
    use_aliases: bool = True,
    identity_token: str | None = None,
) -> RegistryCredentials
```

The frozen snapshot has optional `username`, `password` and `identity_token`
fields, each defaulting to `None` and excluded from repr:

```python
from regshape.libs.auth import resolve_auth_credentials

credentials = resolve_auth_credentials(
    "registry.example.com", identity_token="synthetic-identity"
)
assert credentials.username is None
assert credentials.password is None
assert credentials.identity_token == "synthetic-identity"
assert repr(credentials) == "RegistryCredentials()"
```

The snapshot is not iterable or a drop-in tuple. Repr exclusion does not protect
direct attribute access or serialization; never log credential values.
Anonymous snapshots have all fields `None`. This resolver only reads material:
it does not authenticate, verify, refresh, store, migrate or remove credentials.
`RegistryClient` resolves the full snapshot once at construction. Ordinary
middleware, non-middleware and pooled download requests use that same identity
material; worker forks never reread configuration or helpers.

Complete explicit username/password pairs retain precedence, including empty
strings. Partial pairs are ignored, never merged with stored material. A nonempty
explicit `identity_token` bypasses all configuration/helper access. Combining it
with either explicit username or password, or supplying an empty/non-string
explicit token, raises `IdentityTokenError` before I/O. `None` means no explicit
token and permits ordinary stored lookup.

Stored source/key order and `use_aliases` behavior match the legacy resolver.
One helper is selected before searching `auths`; the first usable key wins.
A later alias's token does not override an earlier complete password pair, and
missing fields never come from another source/key.

| Source | Identity-token representation |
| --- | --- |
| Docker config `auths` entry | Nonempty `identitytoken` string, with or without `auth` |
| Standard Docker helper | Exact `Username: "<token>"` sentinel with nonempty string `Secret` |
| Extended helper | Nonempty string `IdentityToken` or `identitytoken`, without requiring a pair |

A config token is validated before optional password decoding. An unusable
`auth` does not discard a valid token. A usable real password pair from the same
entry/helper is retained alongside a token; the helper sentinel is never retained
as a password pair. Equal nonempty helper token representations agree; conflicting
representations fail. Config recognizes only `identitytoken`, not helper-only
spellings or the helper sentinel.

Absent/empty string stored token fields mean no token. Missing/empty string
sentinel `Secret` is a logged empty helper result unless another valid explicit
token field exists. Present non-string token declarations, including JSON `null`,
raise sanitized `IdentityTokenError` (an `AuthError` subtype). Retrieval validates
declared tokens before ordinary helper fields; malformed ordinary fields in a
token-bearing object also raise that subtype. Resolution propagates it before
ordinary helper-I/O fallback, so invalid identity material cannot silently select
another password or become anonymous. Ordinary misses/faults retain the
Hub/non-Hub policies above.

## Identity-token authentication

For automatic stored-credential negotiation, construct `RegistryClient` with
only the registry, as in the [Docker Hub example](#docker-hub-network-identity).
It selects the full credential snapshot; applications do not need to call the
resolver or token endpoint themselves.

Python callers may instead supply a separate keyword-only token in memory,
without reading or writing a credential store:

```python
from getpass import getpass

from regshape.libs.errors import AuthError
from regshape.libs.manifests import get_manifest
from regshape.libs.transport import RegistryClient, TransportConfig

config = TransportConfig(
    registry="registry.example.com",
    identity_token=getpass("Provider identity token: "),
    timeout=30,
)
try:
    client = RegistryClient(config)
    body, media_type, digest = get_manifest(client, "team/example", "latest")
except AuthError as error:
    raise SystemExit(f"Authentication failed: {error}") from None
print("Manifest received.")
```

Replace the registry/repository with a private resource you may access and
supply an identity token obtained through a trusted provider flow, not an
ordinary password or returned access token. A successful read prints
`Manifest received.`; failures exit without that message. No token is printed
or persisted. Renew rejected stored material and construct a **new client**;
changing `config.identity_token` after construction does not reload credentials.

Non-authentication CLI commands use stored material through the same client;
there is no new CLI identity-token flag. A Bearer challenge with identity
material sends one direct form POST containing `grant_type=refresh_token`,
`refresh_token`, `client_id=regshape`, service and applicable scope. There is no
preliminary token GET, username/password form field, or password/anonymous
fallback after rejection. Only the returned access token authorizes registry
requests. A real pair from the same selected source can serve Basic challenges;
an identity token alone cannot.

For integrations handling a challenge directly, import from
`regshape.libs.auth.registryauth`:

```python
authenticate(
    auth_header: str,
    username: str | None = None,
    password: str | None = None,
    *,
    identity_token: str | None = None,
    base_url: str | None = None,
    timeout: float | tuple[float, float] = 30,
) -> str
```

For Bearer challenges this returns the access token **without** the `Bearer `
prefix; for Basic it returns the encoded pair without the `Basic ` prefix.
Do not print either result. Unlike explicit resolver/transport configuration,
this low-level function can receive a real pair and identity token together:
Bearer uses the identity token, while Basic requires the real pair.
`AuthMiddleware` and pooled negotiation also accept keyword-only `identity_token`.

Identity realms must be credential-free HTTP(S) without fragments,
backslashes, whitespace or control characters. HTTPS is required unless the
caller explicitly supplies a trusted HTTP base origin; an HTTPS registry cannot
downgrade. Redirects fail before their bodies are buffered. Exchanges use a
positive finite timeout (scalar seconds or a `(connect, read)` pair), bound decoded
JSON to 1 MiB, close responses and report
sanitized `AuthError`. `access_token` is preferred over `token`; the selected
value must be nonempty ASCII without whitespace/control characters.
In non-middleware clients, an explicit `timeout=None` on a resource request
leaves that request unbounded but uses `TransportConfig.timeout` for the
identity-token exchange.

Identity-aware resource requests, probes, retries, redirects and token POSTs
suppress implicit Session authentication, netrc credentials and inherited
Authorization headers without disabling proxies/environment handling or
mutating a caller's session policy. Explicit negotiated same-origin headers
remain usable; foreign redirects strip them.

Pooled downloads retain per-scope single-flight negotiation, expiry validation
and generation handling. Failed refreshes do not publish partial tokens or cache
exceptions. Construct a new client to reload changed stored credentials; refresh
tokens returned by a token endpoint are not persisted.

Without identity material, ordinary password/anonymous Bearer GET behavior is
unchanged. Only a GET 401 with the Azure Container Registry (ACR) all-zero username
and a nonempty password enables the existing refresh fallback; failed fallback
retains the original rejection. The new bounded/sanitized identity policy does
not claim to harden unrelated ordinary legacy GET behavior.

### Identity-token failures and recovery

| Failure | Result and recovery |
| --- | --- |
| Invalid/conflicting identity fields or mixed explicit token/pair | `IdentityTokenError`, an `AuthError` subtype, before fallback or token dispatch. Fix the selected entry/helper output privately; use either explicit token or explicit pair in the resolver/configuration. |
| Identity-only credentials with a Basic challenge | `AuthError`; no token-as-password conversion. Obtain a real pair accepted by that registry, or use its supported Bearer endpoint. |
| Rejected grant, unsafe/redirected realm, timeout or malformed/oversized token response | Sanitized `AuthError`; no password/anonymous retry, even if the snapshot also has a pair. Confirm the selected configuration and provider/endpoint, renew credentials with their original tool, then start a new client/operation. Do not disable HTTPS to work around rejection. |
| Legacy tuple resolver selects identity material | `AuthError` with migration guidance, even when a real pair coexists. Use `resolve_auth_credentials` for reads or a complete explicit pair for password-based login. |

These are not all proof of expiry: distinguish credential rejection from a
configuration, helper, network or protocol problem. New identity exchange
errors omit credential values, raw helper output and response bodies.
Authorization headers are redacted in HTTP call diagnostics; request-report
authentication events describe metadata, not token payloads. This does not make
arbitrary application logs, serialized snapshots or legacy storage errors safe.
Review diagnostics before sharing; never attach config files, helper output,
token POST bodies or unreviewed debug logs. See the
[credential recovery workflow](../guides/credential-setup.md#identity-token-recovery).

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

Explicit credentials do not bypass the persistence helper. A missing selected
helper raises a storage error rather than silently writing `auths`. The current
helper `store` wrapper does not check helper exit status, however: if invocation
and communication complete without an exception, `login` can return `None`
even when the native store rejected the write. Verify the intended native-store
entry without revealing its secret and a later authenticated operation.
Configuring a helper does not migrate/remove existing file-backed entries.
See [Docker-free setup and cautious migration](../guides/credential-setup.md).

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

The [CLI authentication reference](../../specs/cli/auth.md) uses this library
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

## Exact-key storage and logout

`store_credentials(registry, username, password, docker_config_path=None)` and
`erase_credentials(registry, docker_config_path=None)` are low-level primitives
in `regshape.libs.auth.credentials`. Each selects only the exact registry's
`credHelpers` entry, then global `credsStore`, then direct `auths` storage.
Neither applies alias lookup, network normalization or the high-level login
preflight. `store_credentials` returns `None`; `erase_credentials` returns a
boolean: direct `auths` removal returns `True`, and an absent exact entry returns
`False`. With a helper, `dockercredstore.erase()` does **not check the helper's
exit status**. If invocation/communication raises no exception,
`erase_credentials` returns `True` even when the helper exits nonzero, for
example because its store is locked or the key is unknown. This means only
that the helper ran, not that it removed credentials. The CLI then prints
`Removing login credentials for <registry>.` and exits 0; once a helper is
actually selected, that erase path never reports `Not logged in`. An unreadable
or invalid-JSON config can prevent helper selection and produce `False` and
the CLI's `Not logged in` message instead, without erasing helper credentials;
see [configuration selection](#docker-configuration-selection).
These primitives do not verify credentials.

`login("docker.io", ...)` writes the exact `docker.io` key after preflight and
verification. Erasing that key, including via `regshape auth logout -r docker.io`,
does **not** remove `https://index.docker.io/v1/`, other Hub aliases or
case-variant keys. Later reads can still find those credentials. RegShape does
not migrate keys or perform alias-wide logout; manage other entries deliberately
with the credential store's own tools. Identity-token refresh remains separate
from password storage: an `identitytoken`-only entry is supported by
[`resolve_auth_credentials`](#resolve_auth_credentials), not as a password
pair for `login` or `store_credentials`. Explicit password login can replace the
exact entry, including its identity material; it is a deliberate write, never
automatic token migration. Logout removes the selected exact entry regardless
of whether it contains a pair or identity token, subject to the helper caveats
above. It does not revoke a token at its provider or invalidate an existing
client's in-memory snapshot.

## Helper faults and safe recovery

No supported stored material means an anonymous snapshot (`(None, None)` through
the legacy resolver) and permits anonymous negotiation; it does not establish
access to a private repository. Invalid identity material instead fails for
**all** registries; see [identity recovery](#identity-token-failures-and-recovery).
A configured Hub helper
fault is different: `resolve_credentials` raises `AuthError` immediately rather
than switching helpers, decoding `auths` or trying anonymously, even for public
content. This applies to `use_aliases=False` as well. A helper's nonstandard
nonzero missing-credential message is a fault, not the typed miss described
above. Existing non-Hub logged fallback for ordinary helper faults is unchanged;
it never swallows `IdentityTokenError`.

1. Locate the selected configuration using the file search order above.
   Validate its JSON and readability privately: an unreadable or invalid-JSON
   file is treated as no configuration, not a helper fault, with no retry of
   later files. Review only the needed `credHelpers`/`credsStore` settings; do
   not publish the configuration or Base64 `auths` values.
2. For execution/protocol faults, restore the intended
   `docker-credential-<suffix>` executable on `PATH`, unlock its store if
   required, and check its Docker-helper compatibility. Do not paste raw
   helper `get` output: it can contain a password or token.
3. For login's read/write-helper mismatch, add an exact, case-preserving
   `credHelpers` override matching the intended Hub reader, or deliberately
   remove the shadowing alias override. Keep unrelated configuration entries;
   RegShape does not edit these settings for you. See the
   [CLI conflict example](../../specs/cli/auth.md#helper-faults-and-recovery).
4. Retry the same explicit registry/repository operation. If credentials are
   absent or expired, renew them deliberately after fixing helper selection.
   For identity material use the original provider/Docker tool, not a password
   prompt; alternatively choose a complete explicit real pair for `auth login`.
   `regshape auth login` may prompt when only alias-key credentials exist: the
   CLI resolves the exact key only and never copies a pair from another key.
   SDK `login()` accepts explicit credentials and never resolves or prompts.

The new Hub helper-read and preflight diagnostics omit raw helper output,
helper suffixes and credential values. This is not a general guarantee that
all legacy storage errors or debugging logs are safe to share.

## Delegated upload hosts

Registries can delegate a blob upload session to another host by returning an
absolute `Location`. RegShape follows it only over HTTPS (HTTP only for an
insecure registry) and never to a third host on a later rotation. A `401` from
the delegated host is answered with **the registry's credentials**, so a
delegated host is trusted with them. For a `Bearer` challenge, the password,
identity token or Azure Container Registry (ACR) refresh token is sent only
when the token realm is credential-free and on the registry, the upload host,
or the realm the registry's own `GET /v2/` challenge names. This check limits
which *other* hosts can receive credentials; it does not protect them from the
upload host. A `Basic` challenge from the upload host receives the registry
username and password directly, and because the upload host is itself an
allowed realm it can name itself and receive the password or token. A
disallowed realm fails the upload with
`AuthError("Upload origin requested an untrusted token realm")`, which never
names the realm. These token exchanges do not follow redirects, so a
redirecting realm fails authentication instead of forwarding credentials.
Delegation needs the default middleware transport: a library client with
`enable_middleware=False`, or a custom client, fails before dispatch with
`Cross-origin upload Location requires the middleware transport`.

## Related documentation

- [Docker-free credentials, macOS Keychain and Podman sharing](../guides/credential-setup.md)
- [CLI authentication, output and recovery](../../specs/cli/auth.md)
- [SDK client setup](README.md#client-setup)
- [Approved Docker Hub identity design](../../specs/auth/docker-hub-identity.md)
