#!/usr/bin/env python3

"""
:mod: `credentials` - Credential management for OCI registries
==============================================================

    module:: credentials
    :platform: Unix, Windows
    :synopsis: Resolves, verifies, stores and removes registry credentials.
               Read-only resolution snapshots passwords and identity tokens
               separately using explicit arguments, Docker credential helpers,
               Docker config auths, then anonymous access. Hub reads probe bounded
               aliases unless disabled and propagate helper faults; login checks
               helper consistency before verification. Writes and removals use
               exact keys and non-Hub reads retain logged helper-error fallback.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import base64
import binascii
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Optional, Tuple

from regshape.libs._http import ClosingResponse
from regshape.libs._registry import _credential_keys
from regshape.libs.auth import dockerconfig, dockercredstore
from regshape.libs.decorators.timing import track_time
from regshape.libs.errors import (
    AuthError,
    CredentialNotFoundError,
    CredentialStoreError,
    IdentityTokenError,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RegistryCredentials:
    """Immutable material from one source/key, not an iterable password tuple.

    An identity token is independent of an optional complete password pair;
    anonymous snapshots have all fields ``None``. Credential fields are excluded
    from repr, but remain directly accessible to the caller and must be protected.
    This value performs no verification, refresh or storage.

    :param username: Real username from the selected source, or ``None``.
    :param password: Corresponding password, or ``None``.
    :param identity_token: Opaque identity token, or ``None``.
    """

    username: Optional[str] = field(default=None, repr=False)
    password: Optional[str] = field(default=None, repr=False)
    identity_token: Optional[str] = field(default=None, repr=False)


def resolve_credentials(
        registry: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        docker_config_path: Optional[str] = None,
        *,
        use_aliases: bool = True,
) -> Tuple[Optional[str], Optional[str]]:
    """
    Resolve credentials for *registry* using the following priority chain:

    1. Complete explicit *username* / *password* pair, bypassing all store access.
    2. Per-registry ``credHelpers`` override, then global ``credsStore``.
    3. Entry in the ``auths`` section of the Docker config file
       loaded by :mod:`dockerconfig`.
    4. Anonymous — returns ``(None, None)`` (lowest priority).

    Accepted bare Hub hosts probe the exact input, historical index URL, API host,
    docker.io and index.docker.io keys, deduplicated in that order. Configuration
    is loaded once; the first nonempty alias override selects one helper for all
    candidates before any auths lookup. Only typed misses or logged empty results
    permit fallback. Other registries retain exact-key lookup and logged fallback
    on helper AuthError. A partial explicit pair is ignored, not merged with storage.
    Resolution never stores, removes or refreshes credentials.
    With ``use_aliases=False``, Hub helper selection and lookup use only the
    supplied exact key, retaining Hub fault propagation rather than fallback.

    :param registry: The registry hostname (e.g., ``registry.example.com``).
    :type registry: str
    :param username: Explicit username, or ``None`` to use stored credentials.
    :type username: str, optional
    :param password: Explicit password, or ``None`` to use stored credentials.
    :type password: str, optional
    :param docker_config_path: Alternate path to the Docker config file.
    :type docker_config_path: str, optional
    :param use_aliases: Probe Hub aliases by default; disable for exact-key login
        lookup without copying credentials from another key. Non-Hub lookup is
        unchanged.
    :returns: A ``(username, password)`` tuple. Either value may be ``None``
              when using anonymous access.
    :rtype: tuple[str | None, str | None]
    :raises AuthError: If a Hub credential helper fails other than a genuine miss,
        identity material is invalid, or a selected snapshot bears an identity
        token. Use :func:`resolve_auth_credentials` for full material, or supply
        a complete explicit password pair for login.
    """
    credentials = resolve_auth_credentials(
        registry, username, password, docker_config_path, use_aliases=use_aliases,
    )
    if credentials.identity_token is not None:
        raise AuthError(
            "Stored credentials include an identity token; use resolve_auth_credentials, "
            "or supply explicit username/password for auth login",
        )
    return credentials.username, credentials.password


def resolve_auth_credentials(
        registry: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        docker_config_path: Optional[str] = None,
        *,
        use_aliases: bool = True,
        identity_token: Optional[str] = None,
) -> RegistryCredentials:
    """Resolve one read-only credential snapshot without merging sources/keys.

    Complete explicit pairs (including empty strings) or a nonempty explicit
    token bypass storage. Partial pairs are ignored. Otherwise select one helper,
    then auths, then anonymous material using the same source/key precedence as
    :func:`resolve_credentials`. One configuration snapshot is loaded per lookup.
    Helpers recognize explicit token fields and Docker's ``<token>`` sentinel;
    auths recognizes ``identitytoken`` before optional password decoding.
    Invalid identity material always propagates, even for non-Hub helpers.
    Ordinary helper faults retain Hub propagation and logged non-Hub fallback.
    Resolution never verifies, refreshes, stores or removes credentials.

    :param registry: Exact registry key; bare Hub hosts support bounded aliases.
    :param username: Explicit username; ignored unless password is also supplied.
    :param password: Explicit password; ignored unless username is also supplied.
    :param docker_config_path: Alternate Docker configuration file path.
    :param identity_token: Nonempty explicit token, mutually exclusive with either
        explicit username or password. ``None`` selects normal stored lookup.
    :param use_aliases: Disable Hub aliases for exact-key-only reads.
    :returns: Immutable snapshot; all fields are ``None`` for anonymous access.
    :raises IdentityTokenError: On invalid/conflicting stored identity material,
        invalid explicit tokens or mixed explicit token/password input.
    :raises AuthError: On a Hub helper fault other than a genuine miss.
    """
    if identity_token is not None:
        if not isinstance(identity_token, str) or not identity_token:
            raise IdentityTokenError("Explicit identity_token must be a nonempty string")
        if username is not None or password is not None:
            raise IdentityTokenError(
                "Explicit identity_token cannot be combined with username/password",
            )
        log.debug("Using explicit identity-token credentials for %s", registry)
        return RegistryCredentials(identity_token=identity_token)
    if username is not None and password is not None:
        log.debug("Using explicit credentials for %s", registry)
        return RegistryCredentials(username, password)

    keys = _credential_keys(registry)
    is_hub = len(keys) > 1
    if not use_aliases:
        keys = (registry,)
    config = dockerconfig.load_config(docker_config_path)
    if config:
        cred_helper = _select_cred_helper(keys, config)
        if cred_helper:
            log.debug("Using credential helper '%s' for %s", cred_helper, registry)
            for key in keys:
                try:
                    creds = dockercredstore.get(store=cred_helper, registry=key)
                except IdentityTokenError:
                    raise
                except CredentialNotFoundError:
                    log.debug("No helper credentials found for %s", key)
                    continue
                except AuthError as error:
                    if is_hub:
                        raise
                    log.debug("Credential helper lookup failed for %s: %s", key, error)
                    continue
                stored = _get_credentials_from_helper(creds)
                if stored is not None:
                    return stored
                log.debug("Credential helper returned empty credentials for %s", key)
        for key in keys:
            stored = _get_credentials_from_config(key, config)
            if stored is not None:
                log.debug("Using docker config auths entry for %s", key)
                return stored

    log.debug("No credentials found for %s; using anonymous access", registry)
    return RegistryCredentials()


@track_time
def _verify_credentials(
        registry: str,
        username: str,
        password: str,
        *,
        insecure: bool = False,
        timeout: int = 10,
) -> None:
    """Verify credentials with ``GET /v2/`` without persisting them.

    The registry transport handles authentication challenges and retries.
    A final HTTP 200 response indicates success; other statuses are rejected.
    The response is closed before returning or raising.

    :param registry: Registry hostname, optionally with a port, without a scheme.
    :param username: Explicit username to verify.
    :param password: Password or access token to verify.
    :param insecure: Use HTTP instead of HTTPS when ``True``.
    :param timeout: Registry request timeout in seconds; defaults to 10.
    :raises AuthError: If either credential is ``None``, authentication fails
        or the final status is not 200.
    :raises requests.exceptions.RequestException: On transport errors.
    :raises ValueError: If the registry is empty or includes a scheme.
    """
    if username is None or password is None:
        raise AuthError("Login failed", "username and password must not be None")

    # The transport imports credential resolution during its initialization.
    from regshape.libs.transport.client import RegistryClient, TransportConfig

    config = TransportConfig(
        registry=registry,
        insecure=insecure,
        username=username,
        password=password,
        timeout=timeout,
    )
    client = RegistryClient(config)
    with ClosingResponse(client.get("/v2/")) as response:
        if response.status_code != 200:
            raise AuthError(
                "Login failed",
                f"authentication rejected (status {response.status_code})",
            )


# Preserve the existing CLI method-timing label while exposing a public SDK API.
verify_credentials = _verify_credentials


def validate_login_configuration(
        registry: str,
        *,
        docker_config_path: str | None = None,
) -> None:
    """Reject conflicting Hub read/write helpers before collecting credentials.

    Compare configured helper suffixes only, without invoking helpers, resolving
    credentials, verifying against a registry or writing configuration. Non-Hub
    authorities require no configuration lookup. Passing this check does not
    establish that a helper works or credentials are valid. Configuration must
    remain stable; :func:`login` repeats the check before verification/storage.

    :param registry: Caller-supplied registry key, preserving spelling and case.
    :param docker_config_path: Alternate Docker config file used for login.
    :returns: ``None`` when read and storage helpers match or the host is not Hub.
    :raises AuthError: If bare Hub read and exact-key storage helpers differ.
        The diagnostic names the requested key and recovery steps, not helpers
        or credential values.
    """
    keys = _credential_keys(registry)
    if len(keys) > 1:
        config = dockerconfig.load_config(docker_config_path) or {}
        if _select_cred_helper(keys, config) != _select_cred_helper((registry,), config):
            raise AuthError(
                "Login failed",
                "Docker Hub reads and login storage select different credential "
                f"helpers; add a credHelpers entry for {registry!r} matching the "
                "Docker Hub helper, or remove the alias override in the selected "
                "Docker configuration",
            )


def login(
        registry: str,
        username: str,
        password: str,
        *,
        insecure: bool = False,
        docker_config_path: str | None = None,
        timeout: int = 10,
) -> None:
    """Verify explicit credentials, then persist them using Docker configuration.

    Credentials are stored only after successful verification. This operation
    does not resolve missing credentials, prompt or print a success message.
    For bare Hub hosts, configured read and exact-key storage helpers must match
    before verification or storage, even with explicit credentials. Configuration
    must remain stable during login; this operation does not lock or rewrite it.

    :param registry: Registry hostname, optionally with a port, without a scheme.
    :param username: Explicit username to verify and store.
    :param password: Password or access token to verify and store.
    :param insecure: Use HTTP instead of HTTPS when ``True``.
    :param docker_config_path: Alternate Docker config file used for storage.
    :param timeout: Registry request timeout in seconds; defaults to 10.
    :raises AuthError: If either credential is ``None``, Hub read/storage helper
        selection conflicts, or verification fails.
    :raises CredentialStoreError: If storage raises an ``AuthError``.
    :raises requests.exceptions.RequestException: On verification transport errors.
    :raises ValueError: If the registry is empty or includes a scheme.
    """
    if username is None or password is None:
        raise AuthError("Login failed", "username and password must not be None")
    validate_login_configuration(registry, docker_config_path=docker_config_path)
    verify_credentials(
        registry, username, password, insecure=insecure, timeout=timeout,
    )
    try:
        store_credentials(
            registry, username, password, docker_config_path=docker_config_path,
        )
    except AuthError as error:
        raise CredentialStoreError(error) from error


def store_credentials(
        registry: str,
        username: str,
        password: str,
        docker_config_path: Optional[str] = None,
) -> None:
    """
    Persist *username* and *password* for *registry*.

    If the Docker config file has a ``credHelpers`` entry for the registry, the
    credentials are stored via the named credential helper. Otherwise they are
    written as a Base64-encoded entry in the ``auths`` section of
    ``~/.docker/config.json`` (or the path given by *docker_config_path*).

    :param registry: The registry hostname.
    :type registry: str
    :param username: Username to store.
    :type username: str
    :param password: Password (or access token) to store.
    :type password: str
    :param docker_config_path: Alternate path to the Docker config file.
    :type docker_config_path: str, optional
    :raises AuthError: If storing credentials fails.
    """
    cred_helper = _get_cred_helper(registry, docker_config_path)
    if cred_helper:
        log.debug("Storing credentials via helper '%s' for %s", cred_helper, registry)
        dockercredstore.store(
            store=cred_helper,
            registry=registry,
            credentials={'Username': username, 'Secret': password},
        )
        return

    # Fall back to docker config auths
    config_file = dockerconfig.get_config_file(docker_config_path)
    if config_file is None:
        # Create a minimal config file at the default location
        config_file = os.path.join(dockerconfig.home_dir(),
                                   dockerconfig.DOCKER_CONFIG_FILENAME)
        os.makedirs(os.path.dirname(config_file), exist_ok=True)
        config = {}
    else:
        config = dockerconfig.load_config(docker_config_path) or {}

    auth_token = base64.b64encode(
        f"{username}:{password}".encode("utf-8")
    ).decode("utf-8")

    config.setdefault("auths", {})[registry] = {"auth": auth_token}

    try:
        with open(config_file, "w") as f:
            json.dump(config, f, indent=2)
        os.chmod(config_file, 0o600)
        log.debug("Stored credentials for %s in %s", registry, config_file)
    except OSError as e:
        log.error("Failed to write docker config: %s", e)
        raise AuthError("Could not store credentials", str(e))


def erase_credentials(
        registry: str,
        docker_config_path: Optional[str] = None,
) -> bool:
    """
    Remove stored credentials for *registry*.

    :param registry: The registry hostname.
    :type registry: str
    :param docker_config_path: Alternate path to the Docker config file.
    :type docker_config_path: str, optional
    :returns: ``True`` if credentials were found and removed, ``False`` if no
              credentials were stored for the registry.
    :rtype: bool
    :raises AuthError: If erasing credentials fails.
    """
    cred_helper = _get_cred_helper(registry, docker_config_path)
    if cred_helper:
        log.debug("Erasing credentials via helper '%s' for %s", cred_helper, registry)
        try:
            dockercredstore.erase(store=cred_helper, registry=registry)
            return True
        except AuthError as e:
            log.debug("Credential helper erase failed for %s: %s", registry, e)
            raise

    # Fall back to docker config auths
    config_file = dockerconfig.get_config_file(docker_config_path)
    if config_file is None:
        return False

    config = dockerconfig.load_config(docker_config_path) or {}
    auths = config.get("auths", {})
    if registry not in auths:
        return False

    del auths[registry]
    config["auths"] = auths

    try:
        with open(config_file, "w") as f:
            json.dump(config, f, indent=2)
        log.debug("Erased credentials for %s from %s", registry, config_file)
    except OSError as e:
        log.error("Failed to write docker config: %s", e)
        raise AuthError("Could not erase credentials", str(e))

    return True


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_credentials_from_helper(credentials: dict) -> Optional[RegistryCredentials]:
    """Validate one helper identity, retaining only its real complete password pair.

    The sentinel username is never a password identity. Token validation is
    outside helper-I/O fallback so mocked/custom results cannot hide bad tokens.

    :param credentials: Parsed helper object already checked for ordinary types.
    :returns: Snapshot, or ``None`` for an empty/incomplete result without a token.
    :raises IdentityTokenError: On malformed/conflicting token representations.
    """
    token = dockercredstore._validate_identity_token_fields(credentials)
    username, password = credentials.get('Username'), credentials.get('Secret')
    if username == '<token>' or not (username and password):
        username, password = None, None
    if token is not None or username is not None:
        return RegistryCredentials(username, password, token)
    return None


def _get_credentials_from_config(
        registry: str,
        config: dict,
) -> Optional[RegistryCredentials]:
    """Select tokens before optional password decoding from one exact auths entry.

    An absent/unusable pair does not discard a valid token; no other key supplies
    missing fields. Only config ``identitytoken`` is a recognized token field.

    :param registry: Exact auths key within the selected configuration snapshot.
    :param config: Parsed Docker configuration, never modified.
    :returns: Usable snapshot, or ``None`` if this key has no usable material.
    :raises IdentityTokenError: If a declared config token is not a string.
    """
    entry = config.get('auths', {}).get(registry)
    if not entry:
        return None
    token = dockercredstore._validate_identity_token_fields(entry, include_helper_fields=False)
    pair = _get_auth_from_config(registry, config)
    if token is not None or pair is not None:
        username, password = pair if pair is not None else (None, None)
        return RegistryCredentials(username, password, token)
    return None


def _select_cred_helper(keys: tuple[str, ...], config: dict) -> Optional[str]:
    """Select one configured helper for ordered keys, without invoking it.

    The first nonempty per-key override wins over the global store; ``None``
    denotes direct auths storage/lookup. Passing one key preserves exact-key
    writer semantics; multiple keys implement Hub reader precedence.
    """
    helpers = config.get("credHelpers", {})
    return next(
        (helpers[key] for key in keys if helpers.get(key)), None,
    ) or config.get("credsStore") or None


def _get_cred_helper(
        registry: str,
        docker_config_path: Optional[str] = None,
) -> Optional[str]:
    """
    Return the helper for the exact registry key, including writes and removals.

    No Hub alias probing occurs here; global credsStore remains the fallback.

    Resolution order:

    1. Per-registry ``credHelpers`` entry (e.g. ``"cgr.dev": "cgr"``).
    2. Global ``credsStore`` default (e.g. ``"credsStore": "desktop"``).
    3. ``None`` — no helper configured.

    :param registry: The registry hostname.
    :type registry: str
    :param docker_config_path: Alternate Docker config path.
    :type docker_config_path: str, optional
    :returns: Helper name (e.g., ``"desktop"``) or ``None``.
    :rtype: str | None
    """
    config = dockerconfig.load_config(docker_config_path)
    if not config:
        return None
    return _select_cred_helper((registry,), config)


def _get_auth_from_config(
        registry: str,
        config: dict,
) -> Optional[Tuple[str, str]]:
    """
    Extract and decode Base64 credentials from the ``auths`` section of a
    Docker config dict.

    Identity-token validation belongs to :func:`_get_credentials_from_config`.
    Unusable password encodings are logged without decoder details/values.

    :param registry: The registry hostname.
    :type registry: str
    :param config: Parsed Docker config dictionary.
    :type config: dict
    :returns: Complete ``(username, password)`` tuple or ``None``.
    :rtype: tuple[str, str] | None
    """
    auths = config.get("auths", {})
    entry = auths.get(registry)
    if not entry:
        return None

    auth_b64 = entry.get("auth")
    if not auth_b64:
        # Some entries store username/password directly
        username = entry.get("username") or entry.get("Username")
        password = entry.get("password") or entry.get("Secret")
        if isinstance(username, str) and isinstance(password, str) and username and password:
            return username, password
        return None

    try:
        decoded = base64.b64decode(auth_b64).decode("utf-8")
        username, _, password = decoded.partition(":")
        if username and password:
            return username, password
    except (UnicodeDecodeError, binascii.Error, TypeError, ValueError):
        log.debug("Failed to decode auth entry for %s", registry)

    return None
