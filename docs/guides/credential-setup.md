# Set up registry credentials without Docker Desktop

<!-- doc-type: how-to -->

Use this guide to select an isolated RegShape configuration, store credentials
in macOS Keychain, share a deliberately chosen file with Podman, or recover
after removing Docker Desktop.

Ordinary registry authentication, manifest/blob operations and pushes from an
existing Open Container Initiative (OCI) layout do **not** require Docker
Desktop or a Docker daemon. The `regshape docker` group is different: listing,
exporting and pushing local Docker images requires a reachable Docker
daemon/API (Application Programming Interface). See
[Docker integration](docker-desktop-integration.md).

Three separate things are involved:

- **Docker-compatible configuration:** a JSON (JavaScript Object Notation)
  file that selects credential storage or contains file-backed credentials.
- **Credential helper:** a separate `docker-credential-<suffix>` executable
  that talks to a native store such as Keychain.
- **Docker engine:** the daemon managing Docker images and containers.

Keeping a Docker-compatible config does not require running the engine.
Installing Podman alone does not supply `docker-credential-desktop`.

## Before you start

- Install RegShape and use `regshape auth login --help`,
  `regshape auth logout --help` and `regshape tag list --help` to check your
  installed options. These instructions describe development behavior targeting
  0.2, not a release announcement.
- Use Python 3 and a Bash-compatible shell for the shell/Python snippets.
  On macOS, run `bash` if your usual shell is Zsh.
- Replace `registry.example.com`, `example-user` and `team/example` with a
  registry, identity and private repository you are authorized to access.
  Examples are synthetic; no account exists at the shown registry.
- For Keychain, use macOS and an existing Homebrew installation. For Podman,
  use an installed version whose local login help supports the options below.
- Do not enable shell tracing, credential-returning helper commands, verbose
  request logs or `--debug-calls` while handling secrets. Do not paste passwords,
  tokens, complete auth files or helper output into issue reports or commits.

Choose native Keychain storage on macOS when possible. File-backed storage is
an explicit alternative, not equivalent protection.

## 1. Select and create the intended configuration

RegShape selects the **first existing file**, in this order:

| Priority | Candidate | Where it applies |
| --- | --- | --- |
| 1 | Auth-command `--docker-config /path/to/config.json` | That `auth login` or `auth logout` invocation only |
| 2 | `$DOCKER_CONFIG/config.json` | Auth and ordinary registry commands |
| 3 | `~/.docker/config.json` | Default fallback |

`DOCKER_CONFIG` names a **directory**; `--docker-config` names a **file**.
The latter is not a global flag and is not accepted by ordinary registry
commands. RegShape does not combine the files.

**Missing-file caveat:** an absent requested file does not isolate you from the
default file. Discovery can fall through to an old config still selecting
`desktop`. If no candidate exists, file-backed persistence creates
`~/.docker/config.json`, not the missing requested path. Create your intended
file **before** logging in.

For a separate RegShape configuration, run:

```bash
export DOCKER_CONFIG="$HOME/.config/regshape"
(
  umask 077
  mkdir -p "$DOCKER_CONFIG"
  python3 - <<'PY'
import os
from pathlib import Path

config = Path(os.environ["DOCKER_CONFIG"]) / "config.json"
try:
    with config.open("x", encoding="utf-8") as stream:
        stream.write("{}\n")
except FileExistsError:
    print("Existing configuration retained; merge changes rather than replace it.")
else:
    print("Created an empty RegShape configuration.")
PY
)
```

Exclusive creation (`"x"`) avoids overwriting an existing file, including one
created concurrently. Stop if directory creation or file creation reports an
error. If the file already exists, validate it and preserve unrelated settings
and credentials before editing. A new directory/file receives restrictive
permissions from `umask`; this does not tighten an existing directory/file.

Keep `DOCKER_CONFIG` exported for **all subsequent RegShape commands**.
If you want this choice in future shells, deliberately add the export to your
shell's startup configuration and confirm it in each new shell. Applications
started from other environments, such as an editor, may need their own setting.
The auth-command file flag does not persist the choice for later commands.

### Check discovery without printing credentials

Run this in the same environment as RegShape. To diagnose an auth-command file
override, replace `None` below with its exact file path. This check uses only
Python's standard library and follows RegShape's existing-file selection on
macOS/Linux. It works with Homebrew and pipx installations without importing
`regshape` or locating their isolated Python environments.

```bash
python3 - <<'PY'
import json
import os

requested_file = None
config_dir = os.environ.get("DOCKER_CONFIG")
candidates = [
    requested_file,
    os.path.join(config_dir, "config.json") if config_dir else None,
    os.path.join(os.path.expanduser("~"), ".docker", "config.json"),
]
path = next(
    (candidate for candidate in candidates if candidate and os.path.exists(candidate)),
    None,
)
if path is None:
    raise SystemExit("No configuration file found; create the intended file first.")
print("Selected configuration:", path)
try:
    with open(path, encoding="utf-8") as stream:
        config = json.load(stream)
except OSError:
    raise SystemExit("Selected file is unreadable; check its path and permissions.")
except ValueError:
    raise SystemExit("Selected file is invalid JSON; repair it privately before login.")
if not isinstance(config, dict):
    raise SystemExit("Configuration must be a JSON object.")
helpers = config.get("credHelpers", {})
if not isinstance(helpers, dict):
    raise SystemExit("credHelpers must be a JSON object.")
override = helpers.get("registry.example.com")
helper = override or config.get("credsStore")
print("Registry-specific helper selected:", bool(override))
print("Any persistence helper selected:", bool(helper))
print("Desktop helper selected:", helper == "desktop")
print("Keychain helper selected:", helper == "osxkeychain")
PY
```

This prints only the selected path and selection booleans, not `auths`, usernames
or secrets. Inspect any other helper setting privately. If the first existing
file is unreadable or invalid JSON, the current loader logs at debug level and
treats it as no configuration; it does **not** try the next file. Login can
then write file-backed credentials, replacing invalid content. Do not proceed
until the intended config is readable, valid and correctly selected.

## 2. Configure storage

Persistence selects the exact registry's nonempty `credHelpers` override,
then global `credsStore`, then file-backed `auths` **when no helper is selected**.
A selected unavailable helper causes storage failure; it does not silently
become file storage. Complete explicit login credentials bypass credential
lookup, **not** the configured persistence helper or login's configuration
preflight. Reads have different fallback rules, including Docker Hub aliases;
see the [authentication reference](../../specs/cli/auth.md#credential-resolution).

### macOS: use Keychain without Docker Desktop

Install the standalone helper:

```bash
brew install docker-credential-helper
command -v docker-credential-osxkeychain
```

The Homebrew formula installs `docker-credential-osxkeychain` on macOS.
Docker Desktop is not required. Run the executable check from the same
shell/environment that launches RegShape; a terminal finding it does not prove
that an editor or scheduled process can find it. Use your Homebrew installation's
shell-environment instructions if necessary; do not assume `/opt/homebrew` or
`/usr/local`, disable macOS protections, or use `sudo` to bypass access prompts.

Privately edit the selected config and **merge** this per-registry entry into
the existing `credHelpers` object:

```json
{
  "credHelpers": {
    "registry.example.com": "osxkeychain"
  }
}
```

This is a configuration fragment, **not** a replacement for the entire file.
The value is the suffix `osxkeychain`, not `docker-credential-osxkeychain`.
Keep other helpers, `auths` entries and unrelated settings.

For an isolated RegShape configuration where you want Keychain for all
registries, merge or deliberately update the global setting instead:

```json
{
  "credsStore": "osxkeychain"
}
```

Registry-specific overrides still win. Changing the global store does not
repair a per-registry `"desktop"` override. Conversely, fixing one registry's
override does not fix other registries still using global `"credsStore":
"desktop"`. Review each affected selection. For Docker Hub, keep the exact
login key and alias-selected read helper consistent; follow the
[Hub preflight recovery](../../specs/cli/auth.md#helper-faults-and-recovery).

macOS may prompt for Keychain access. Confirm the expected executable and
grant only the access you intend; unlock your own Keychain if needed. A denied
prompt or locked store is not a registry credential rejection.

### Alternative: file-backed storage

In the selected isolated config, deliberately remove the registry's helper
override **and** any global helper that would apply. Do not erase unrelated
overrides or the whole config. Without a selected helper, login writes an
`auths` entry containing Base64-encoded `username:password`.

Base64 is reversible encoding, **not encryption**. RegShape applies owner-only
file mode `0600` after a successful file-backed write on macOS/Linux; this does
not protect against processes running as you, privileged access, unsafe backups,
or already copied files, and it is not Keychain storage. Keep the directory
private, avoid shared/synchronized locations, and never commit this file.

## 3. Log in and verify

### Reuse an existing identity-token login

If your trusted Docker/provider login tool has already populated the selected
configuration/helper, try a normal private-repository operation first; no
RegShape login or credential copy is required:

```bash
regshape tag list --artifact registry.example.com/team/example --n 1
```

Keep the intended `DOCKER_CONFIG` exported. The auth command's `--docker-config`
file flag does not select configuration for this command. A successful exit
and expected tags (or an authorized empty list) verify the read, not push
permission; a public repository does not prove credentials were used.

The library recognizes config `identitytoken`, standard helper
`Username: "<token>"`/`Secret` and explicit helper `IdentityToken`/`identitytoken`.
An identity token is an opaque **refresh credential**: the library exchanges it
for an access token after a Bearer challenge. It is not a password, not a
username to type at login, and not the resulting access token. Do not paste it
into `--password` or manually copy helper output. Source/key precedence,
validation and the distinction from a provider's password-style personal access
token are documented in the
[library reference](../library/auth.md#credential-and-token-types).

Ordinary and pooled operations negotiate automatically without changing the
stored credentials or persisting replacement refresh tokens. If identity
authentication is rejected, they do not retry another password or anonymous
access. For renewal and Basic-only registries, follow
[identity-token recovery](#identity-token-recovery).

### Choose password-based login deliberately

For a first login without stored credentials:

```bash
regshape auth login --registry registry.example.com
```

The command prompts for a username and hides password input. If a stored pair
exists, it can reuse it instead. A lone `--username` does **not** force a new
identity: partial explicit pairs are ignored in favor of a complete stored
pair, or both fields are prompted again. A selected identity token (even with a
stored pair) instead causes a sanitized error before prompting, verification or
storage. It is not silently discarded to show a password prompt.

To deliberately re-login with a new pair, use hidden Bash input and stdin,
not a password literal in command arguments/history:

```bash
(
  set +x
  set -o pipefail
  unset REGSHAPE_SECRET
  IFS= read -r -s -p 'Registry password or token: ' REGSHAPE_SECRET || exit 1
  printf '\n'
  printf '%s' "$REGSHAPE_SECRET" |
    regshape auth login --registry registry.example.com \
      --username example-user --password-stdin
)
```

The subshell discards the unexported secret variable on exit and retains the
pipeline's failure status. Do not enable tracing in the parent shell either.
RegShape trims surrounding whitespace from password-stdin input.
Supply a real registry password or a provider-documented password-style token,
**not** an identity/refresh token. The complete pair bypasses stored credential
lookup, but not configuration preflight or persistence-helper selection.
After verification it can replace the exact stored identity entry. Use this
only when you intend that change; it is not identity-token renewal or migration.

Illustrative success output:

```text
Login succeeded.
```

Verification uses the registry transport's `GET /v2/` authentication
challenge/retry cycle; only a final HTTP (Hypertext Transfer Protocol) `200`
permits persistence. This does **not** establish repository pull/push scope or
that a public endpoint required the supplied credentials. The current helper
`store` and `erase` wrappers do not check helper exit status. Therefore
`Login succeeded.` alone is not proof that a native helper retained credentials.

For Keychain, confirm the intended registry entry using Keychain Access without
revealing its password. Then, in a separate invocation with the same exported
`DOCKER_CONFIG`, check a repository you know requires authentication:

```bash
regshape tag list --artifact registry.example.com/team/example --n 1
```

A successful exit and expected repository tags (or an authorized empty list)
verify this read operation, not push permission. A public repository is not an
authentication test. Non-Hub reads can fall back to old `auths` after a helper
error, so verify the intended store and perform the obsolete-entry cleanup
below before attributing a successful read solely to Keychain.

## 4. Optionally share credentials with Podman

Podman supports optional Docker-protocol credential helpers but normally writes
Base64 credentials to its own authentication file unless configured otherwise.

| Platform | Podman's primary auth-file default |
| --- | --- |
| Linux | `$XDG_RUNTIME_DIR/containers/auth.json` (normally ephemeral across reboot) |
| macOS / Windows | `$HOME/.config/containers/auth.json` |

Podman's `--authfile` and `REGISTRY_AUTH_FILE` select a **file**, not RegShape's
configuration directory. Podman can also search other files for existing
credentials. **RegShape currently neither discovers Podman's auth file
automatically nor honors `REGISTRY_AUTH_FILE`.** Installing Podman or logging
in to its default auth file does not automatically create a shared setup.

### Share an explicitly chosen Docker-compatible file

First check your installed version and options:

```bash
podman --version
podman login --help
```

Continue only if help lists `--compat-auth-file`. Create the isolated
`$DOCKER_CONFIG/config.json` in step 1. For shared helper storage, merge a
**nonempty per-registry `credHelpers`** entry into that file, as shown in step 2.
Do not rely on global `credsStore` for Podman, even in a shared Docker-compatible
file: its authentication-file implementation selects per-registry helpers and
can otherwise write Base64 `auths` while RegShape selects the global helper.
If you deliberately want shared file-backed storage instead, remove all helper
settings that would apply in either tool. Then use Podman's supported
compatibility writer:

```bash
podman login --compat-auth-file "$DOCKER_CONFIG/config.json" \
  --username example-user registry.example.com
regshape tag list --artifact registry.example.com/team/example --n 1
```

Podman prompts for the password; do not add `--password` with a literal secret.
Keep `DOCKER_CONFIG` exported for RegShape. The compatibility flag selects the
file Podman updates for that invocation; it does not globally select it for
future Podman commands. Check the installed tool's `--authfile` support when
selecting that same file for subsequent Podman operations. Do not assume
`--authfile` alone writes Docker-compatible format, or silently substitute it
when `--compat-auth-file` is unavailable.

For native helper interoperability, use the same per-registry `credHelpers`
fragment shown in step 2 in the selected shared file, with the executable
available to **both** tools. Alternatively, merge that fragment into Podman's
separately selected `auth.json` and RegShape's separately selected `config.json`.
Their default files remain distinct even when both reference the same native
store and exact registry key.

The containers authentication format documents `credHelpers`; do **not**
assume RegShape's global `credsStore` semantics apply to Podman's native
`auth.json`. Podman also supports repository/namespace credential keys, whereas
RegShape uses registry keys (with bounded Hub read aliases). Not all lookup,
fallback and storage semantics are interchangeable. Verify with each installed
tool and do not overwrite either file to copy an illustrative fragment.

## 5. Migrate and clean up deliberately

Installing a helper or changing helper settings does not migrate existing
file-backed credentials or remove their Base64 copies.

1. Make a private, access-restricted backup of the selected config before
   editing. It may contain secrets; do not put it in a repository, shared
   directory or issue attachment.
2. Confirm discovery and helper availability. Merge the intended settings,
   re-login with a complete pair as above, and verify the intended Keychain
   entry without revealing the secret.
3. Privately remove only obsolete sensitive entries for the intended registry
   from `auths`, preserving other accounts/settings and helper mappings.
   `auth logout` with a helper configured targets the helper, **not** obsolete
   file-backed entries, and its helper exit status is unchecked. Do not use
   that message as proof of migration or cleanup.
4. Verify an authenticated read again in a fresh invocation using the same
   configuration. Handle Hub alias entries deliberately; removing one exact
   key does not remove other aliases.
5. Securely dispose of obsolete backups according to your storage policy
   once recovery is no longer needed. If credentials were exposed, revoke
   or rotate them at the registry; deleting a local copy does not revoke them.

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

## Troubleshooting

An illustrative missing-Desktop-helper persistence error is:

```text
Error [registry.example.com]: Could not store credentials: Error while storing credentials : docker-credential-desktop cannot be found
```

This occurs after registry verification, unlike a registry authentication
rejection or a helper-read failure before verification.

| Symptom | Safe check and recovery |
| --- | --- |
| `Could not store credentials` and `docker-credential-desktop cannot be found` after Desktop removal | Registry verification completed before persistence failed. Run the discovery check; inspect only relevant helper settings privately. Install/configure an available helper, or deliberately choose file storage. Podman installation does not repair `desktop`. Retry login after fixing the selection. |
| Missing helper error before login prompts or on a Hub read | This is helper lookup/preflight, not proof of registry rejection. Check the executable in the invoking environment and the Hub exact-key/alias helper configuration. |
| Config points at an unexpected/default file | Check directory versus file semantics and create the intended absent file without overwriting existing content. Export `DOCKER_CONFIG` again in this shell and later shells. |
| Invalid/unreadable selected config, anonymous read, or misleading `Not logged in` | Validate the selected file privately; current loading treats a failed parse/read as empty rather than trying another candidate. Do not login or infer removal until repaired. |
| Keychain access denied/locked, or success without a retained entry | Respect macOS prompts and unlock your own store. Check the intended entry without showing its secret and repeat verification. Unchecked helper write/erase status can produce a success message despite native-store failure. |
| Registry/authentication `401`/`403` or token-endpoint error | Check credential validity, endpoint and repository permissions. These are distinct from missing-helper persistence errors; status alone does not prove expiry. `/v2/` success does not guarantee repository access. |
| `Stored credentials include an identity token` before login prompts | Use the existing identity for normal operations, renew it with the original tool, or deliberately supply a complete real username/password pair. See identity-token recovery below; a lone username is insufficient. |
| Identity-token rejection, invalid/conflicting identity fields, or Basic-only challenge | Do not copy tokens to password flags or remove them to force anonymous fallback. Check the selected source and follow identity-token recovery below. |
| Podman login works but RegShape cannot authenticate | Check whether Podman wrote its native auth file rather than the selected Docker-compatible file, and whether `DOCKER_CONFIG` is still exported. `REGISTRY_AUTH_FILE` does not select RegShape's config. |

### Identity-token recovery

1. Run the [discovery check](#check-discovery-without-printing-credentials) in
   the environment invoking RegShape. Validate the first existing file privately;
   unreadable/invalid JSON can look like absent credentials without trying the
   next candidate. Check the intended helper's availability and access.
2. Distinguish invalid stored fields from provider rejection. Non-string token
   fields (including JSON `null`) or conflicting helper token representations
   fail on **every** registry; a valid stored identity outranks a password in
   the same entry for Bearer authentication. Do not delete it merely to try the
   password. Consult the [field rules](../library/auth.md#resolve_auth_credentials)
   without printing values or changing unrelated entries.
3. If identity material was revoked, expired or rejected, use the trusted
   provider/Docker tool that obtained it to renew the intended config/helper
   entry, then rerun the normal private read in a fresh command. An existing
   Python client keeps its original snapshot, so construct a new one. Network,
   unsafe/redirected endpoint and malformed-response errors also fail without
   password/anonymous fallback; fix their cause rather than disabling HTTPS.
4. For a Basic-only registry, obtain a real username/password pair supported
   by that registry. Identity-only credentials cannot authenticate with Basic.
   If deliberately replacing stored identity material with a pair, use the
   complete hidden-input/stdin login in [step 3](#3-log-in-and-verify).
   `auth login` offers no identity-token/device-code flow and does not persist
   identity or replacement refresh tokens.
5. To remove an entry deliberately, use `auth logout` with the exact key and
   selected config. This neither removes other Hub aliases nor revokes provider
   tokens or clears an existing client's snapshot. Account for unchecked helper
   erase status and obsolete file entries as in
   [migration and cleanup](#5-migrate-and-clean-up-deliberately).

Share only sanitized error categories, command/help versions, and whether the
expected config/helper was selected. Paths and registry/repository names may
also be private. Never attach complete config files, secrets, helper `get`
results, token POST bodies or unreviewed debug logs. New identity-token failures
omit raw token responses and credential values; HTTP diagnostics redact
Authorization headers and request reports retain authentication metadata, not
token payloads. These protections do not sanitize your own prints or serialized
credential objects. For explicit in-memory Python token configuration, use the
[library example](../library/auth.md#identity-token-authentication), not CLI flags.

## Applicability and related references

Source/help checks on **2026-12-07 (UTC)** used RegShape development source,
installed **Podman 6.2.1** login help and the Homebrew **docker-credential-helper
0.9.13** formula. Options/formula versions can change; check local help before
use. Synthetic/mocked checks are not live Keychain, Podman login or registry
certification.

- [Authentication command reference and Hub aliases](../../specs/cli/auth.md)
- [Python authentication and storage contracts](../library/auth.md)
- [Configuration discovery source](../../src/regshape/libs/auth/dockerconfig.py)
- [Credential resolution/persistence source](../../src/regshape/libs/auth/credentials.py)
- [Helper invocation source](../../src/regshape/libs/auth/dockercredstore.py)
- [Homebrew helper formula](https://formulae.brew.sh/formula/docker-credential-helper)
- [Docker credential-helper protocol](https://github.com/docker/docker-credential-helpers)
- [Podman login reference](https://docs.podman.io/en/latest/markdown/podman-login.1.html)
- [Containers authentication-file format](https://github.com/containers/image/blob/main/docs/containers-auth.json.5.md)
- [Monitor transfers after authentication](live-transfer-progress.md)
