#!/usr/bin/env python3

"""
:mod: `dockercredstore` - Module for working with Docker credential store
=========================================================================

    module:: dockercredstore
    :platform: Unix, Windows
    :synopsis: Module for working with Docker credential store. Allows for 
                listing, storing, retrieving, and erasing credentials. Retrieval
                distinguishes protocol misses from sanitized helper faults and
                validates identity-token representations without storing them.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import json
import logging

from subprocess import PIPE, STDOUT, Popen

from regshape.libs.errors import AuthError, CredentialNotFoundError, IdentityTokenError

log = logging.getLogger(__name__)


def _validate_identity_token_fields(
        credentials: dict,
        *,
        include_helper_fields: bool = True,
) -> str | None:
    """Return one opaque token, rejecting malformed or conflicting declarations.

    Absent/empty string fields mean no token; present non-string fields (including
    null) fail. Helper output recognizes both explicit spellings and the exact
    ``<token>`` Username/Secret representation. Config entries recognize only
    ``identitytoken``. Equal nonempty representations agree. This function
    neither mutates the object nor logs/retains credential values in errors.

    :param credentials: One parsed configuration entry or helper object.
    :param include_helper_fields: Include helper-only spellings and sentinel.
    :returns: Selected nonempty token, or ``None`` for absent/empty material.
    :raises IdentityTokenError: On non-string or conflicting declared tokens.
    """
    fields: tuple[str, ...] = (
        ('IdentityToken', 'identitytoken') if include_helper_fields else ('identitytoken',)
    )
    if include_helper_fields and credentials.get('Username') == '<token>':
        fields += ('Secret',)
    token = None
    for key in fields:
        if key not in credentials:
            continue
        value = credentials[key]
        if not isinstance(value, str):
            raise IdentityTokenError("Invalid identity-token credential field type")
        if value:
            if token is not None and value != token:
                raise IdentityTokenError("Conflicting identity-token credential fields")
            token = value
    return token


def list(store='desktop'):
    """
    Lists the credentials stored in the credential store.
    :param store: The type of the credential store. 
        (default is ``desktop``, the default wrapper)
    :type store: str
    :returns: The list of credentials
    :rtype: dict
    :raises AuthError: If Docker credential helpers are not configured
    """
    credstore_cmd = [f"docker-credential-{store}", "list"]
    try:
        p = Popen(credstore_cmd, stdout=PIPE, stdin=PIPE, stderr=STDOUT)
        credentials_json, _ = p.communicate()
        credential_list = json.loads(credentials_json.decode('utf-8'))
    except FileNotFoundError as e:
        log.error(e)
        raise AuthError("Error while listing credentials", f"docker-credential-{store} cannot be found")
    except json.JSONDecodeError as e:
        log.error(e)
        raise AuthError("Error while listing credentials", f"docker-credential-{store} returned invalid JSON")
    except Exception as e:
        log.error(e)
        raise AuthError("Error while listing credentials", f"docker-credential-{store} returned an unknown error")
    return credential_list

def get(store: str = 'desktop', registry: str | None = None) -> dict:
    """Retrieve credentials for the exact server address via one helper process.

    Nonzero status is checked before JSON decoding. Only Docker's standardized
    missing-credential response, trimmed of surrounding whitespace, is a miss.
    Successful objects may be empty or incomplete for compatibility; any present
    ``Username`` or ``Secret`` must be a string. Identity-token declarations are
    validated first and preserved for the resolver, including token-only objects.
    A selected token also makes malformed ordinary fields an identity error,
    preventing non-Hub fallback. Raw helper output is never logged or included
    in errors.

    :param store: Helper suffix, defaulting to ``desktop``.
    :param registry: Exact server-address string sent to the helper on stdin.
    :returns: Parsed credential object, possibly empty or incomplete.
    :raises CredentialNotFoundError: On the standardized nonzero helper miss.
    :raises AuthError: If registry is absent, process execution fails (including
        an invalid helper name), status is
        otherwise nonzero, JSON is invalid/non-object, or credential types are invalid.
    :raises IdentityTokenError: If declared identity material is invalid/conflicting,
        or a token-bearing object has malformed ordinary credential fields.
    """
    if registry is None:
        raise AuthError("Registry must be specified", "registry parameter is required")
    credstore_cmd = [f"docker-credential-{store}", "get"]
    try:
        p = Popen(credstore_cmd, stdout=PIPE, stdin=PIPE, stderr=STDOUT)
        credentials_json, _ = p.communicate(input=registry.encode('utf-8'))
    except FileNotFoundError:
        log.error("Credential helper executable cannot be found")
        raise AuthError("Error while getting credentials", "credential helper cannot be found") from None
    except (OSError, ValueError):
        log.error("Credential helper execution failed")
        raise AuthError("Error while getting credentials", "credential helper execution failed") from None

    if p.returncode != 0:
        if credentials_json.strip() == b'credentials not found in native keychain':
            raise CredentialNotFoundError("Error while getting credentials", "credentials not found")
        log.error("Credential helper returned a nonzero status")
        raise AuthError("Error while getting credentials", "credential helper returned a nonzero status")

    try:
        credentials = json.loads(credentials_json.decode('utf-8'))
    except (ValueError, RecursionError):
        log.error("Credential helper returned invalid JSON")
        raise AuthError("Error while getting credentials", "credential helper returned invalid JSON") from None
    if not isinstance(credentials, dict):
        log.error("Credential helper returned a non-object JSON result")
        raise AuthError("Error while getting credentials", "credential helper returned a non-object JSON result")
    identity_token = _validate_identity_token_fields(credentials)
    if any(
        key in credentials and not isinstance(credentials[key], str)
        for key in ('Username', 'Secret')
    ):
        log.error("Credential helper returned invalid credential field types")
        if identity_token is not None:
            raise IdentityTokenError(
                "Error while getting credentials", "credential helper returned invalid credential field types",
            )
        raise AuthError("Error while getting credentials", "credential helper returned invalid credential field types")
    return credentials

def erase(store='desktop', registry=None):
    """
    Erases the credentials stored in the credential store.
    :param store: The type of the credential store.
        (default is ``desktop``, the default wrapper)
    :type store: str
    :param registry: The registry for which to obtain the credentials. Must be
        the full DNS name. (default is ``None``)
    :type store: str
    :raises AuthError: If Docker credential helpers are not configured
    """
    if registry is None:
        raise AuthError("Registry must be specified", "registry parameter is required")
    credstore_cmd = [f"docker-credential-{store}", "erase"]
    try:
        p = Popen(credstore_cmd, stdout=PIPE, stdin=PIPE, stderr=STDOUT)
        p.communicate(input=registry.encode('utf-8'))
    except FileNotFoundError as e:
        log.error(e)
        raise AuthError("Error while erasing credentials", f"docker-credential-{store} cannot be found")
    except Exception as e:
        log.error(e)
        raise AuthError("Error while erasing credentials", f"docker-credential-{store} returned an unknown error")

def store(store='desktop', registry=None, credentials=None):
    """
    stores the credentials in the credential store.
    :param store: The type of the credential store.
        (default is ``desktop``, the default wrapper)
    :type store: str
    :param registry: The registry for which to obtain the credentials. Must be
        the full DNS name. (default is ``None``)
    :type store: str
    :param credentials: The credentials to store. Uses ``Username`` and ``Secret``
        as keys.
    :type credentials: dict
    :raises AuthError: If Docker credential helpers are not configured
    """
    if registry is None:
        raise AuthError("Registry must be specified", "registry parameter is required")
    if credentials is None:
        raise AuthError("Credentials must be specified", "credentials parameter is required")
    credstore_cmd = [f"docker-credential-{store}", "store"]
    try:
        payload = json.dumps({'ServerURL': registry, **credentials})
        p = Popen(credstore_cmd, stdout=PIPE, stdin=PIPE, stderr=STDOUT)
        p.communicate(input=payload.encode('utf-8'))
    except FileNotFoundError as e:
        log.error(e)
        raise AuthError("Error while storing credentials", f"docker-credential-{store} cannot be found")
    except Exception as e:
        log.error(e)
        raise AuthError("Error while storing credentials", f"docker-credential-{store} returned an unknown error")
