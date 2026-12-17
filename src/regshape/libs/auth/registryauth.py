#!/usr/bin/env python3

"""
:mod: `registryauth` - Module for sign into OCI registries
===========================================================

    module:: registryauth
    :platform: Unix, Windows
    :synopsis: Module to retrieve authentication information for an OCI registry.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import base64
import json
import logging
import requests

from regshape.libs.decorators.call_details import http_request
from regshape.libs._http import ClosingResponse
from regshape.libs.auth._token import (
    _TOKEN_CLIENT_ID, _access_token, _exchange_identity_token, _validate_identity_token,
)
from regshape.libs.errors import AuthError, safe_error_message
from regshape.libs.transport.observation import (
    authentication_url_context, observe_authentication, observe_registry_dispatch,
)
from typing import Optional

log = logging.getLogger(__name__)

_ACR_REFRESH_TOKEN_USERNAME = "00000000-0000-0000-0000-000000000000"

def _parse_auth_header(auth_header: str) -> dict:
    """
    Parses the authentication header and returns a dictionary of the parameters.
    It can parse any authentication header used in `www-authenticate` headers.
    See https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/WWW-Authenticate 
    for more.
    
    :param auth_header: The authentication header
    :type auth_header: str
    :return: The authentication header as a dictionary
    :rtype: dict
    """
    scheme = auth_header.split(" ")[0]
    params_str = auth_header[len(scheme):].strip()

    # Split on commas that are outside quoted strings so that values
    # containing commas (e.g. scope="repository:repo:pull,push") are
    # kept intact.
    params = _split_auth_params(params_str)
    result = {}
    for param in params:
        param = param.strip()
        if '=' not in param:
            continue
        key, value = param.split('=', 1)
        result[key.strip()] = value.strip().strip('"')
    result['scheme'] = scheme

    return result


def _split_auth_params(params_str: str) -> list:
    """Split a WWW-Authenticate parameter string on commas outside quotes."""
    parts = []
    current = []
    in_quotes = False
    for ch in params_str:
        if ch == '"':
            in_quotes = not in_quotes
            current.append(ch)
        elif ch == ',' and not in_quotes:
            parts.append(''.join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append(''.join(current))
    return parts

def _get_basic_auth(username: str | None, password: str | None) -> str:
    """
    Returns the basic authentication credentials as Base64 string.
    :param username: The username to use for authentication
    :type username: str
    :param password: The password to use for authentication
    :type password: str
    :return: The basic authentication credentials as Base64 string
    :rtype: str
    """
    auth_string = f"{username}:{password}"
    return base64.b64encode(auth_string.encode("utf-8")).decode("utf-8")

@observe_authentication
def _get_auth_token(
        auth_header: dict[str, str],
        username: Optional[str] = None, 
        password: Optional[str] = None,
        *,
        identity_token: str | None = None,
        base_url: str | None = None,
        timeout: float | tuple[float, float] = 30,
        restrict_redirects: bool = False,
        ) -> str:
    """
    Signs into an OCI registry using the token authentication method. See
    https://distribution.github.io/distribution/spec/auth/token/ for more.

    :param auth_header: The parsed authentication header dictionary
    :type auth_header: dict
    :param username: The username to use for authentication
    :type username: str
    :param password: The password to use for authentication
    :type password: str
    :param identity_token: Separate Docker identity token; takes Bearer precedence.
    :param base_url: Trusted registry origin; absent it, identity realms must use HTTPS.
    :param timeout: Positive finite seconds or a (connect, read) timeout pair.
    :param restrict_redirects: Disable automatic redirects on the password GET
        and ACR refresh POST, so a redirect fails the exchange instead of
        forwarding credentials to another origin (used for realms vouched for
        by a delegated upload origin). Identity exchanges never redirect.
    :return: The bearer token string
    :rtype: str

    Identity material uses a direct bounded refresh POST, without GET or Basic.
    Otherwise only the ACR sentinel username with a nonempty password enables the
    refresh-token POST fallback. A failed fallback retains the GET rejection.
    Both exchanges use the shared HTTP path; report grouping is explicit and
    does not change ordinary Requests redirect or credential negotiation policy.
    Parsed service/repository scope supplies only this authentication call's
    URL disclosure evidence, lent only to actual exchanges; diagnostic reentry
    cannot borrow it. The realm and credentials are not retained there.
    Transport/request-parser failures expose fixed classifications without raw messages,
    realms, Requests fields or chained exceptions.
    """

    _validate_identity_token(identity_token)

    # Ensure realm is present
    try:
        if not auth_header['realm']:
            log.error("Missing authentication realm")
            raise AuthError("Missing authentication realm")
        else:
            realm = auth_header['realm']
    except KeyError:
        log.error("Missing authentication realm")
        raise AuthError("Missing authentication realm")

    # Ensure service is present
    param_keys = []

    try:
        if auth_header['service']:
            param_keys.append('service')
        else:
            log.error("Missing authentication header parameter: `service`")
            raise AuthError("Missing authentication header parameter: `service`")        
    except KeyError:
        log.error("Missing authentication header parameter: `service`")
        raise AuthError("Missing authentication header parameter: `service``")

    # Check scope is present (optional)
    try:
        if auth_header['scope']:
            param_keys.append('scope')
    except KeyError:
        log.debug("Missing authentication header parameter: `scope`")
        pass

    # Get the parameters from the authentication request
    query_params = {key: auth_header[key] for key in param_keys}
    authentication_url_context(realm, auth_header["service"], auth_header.get("scope", ""))

    if identity_token is not None:
        return _access_token(_exchange_identity_token(
            realm, query_params, identity_token, base_url=base_url, timeout=timeout,
        ))

    # Make a request to the `realm` with `service` and `scope` endpoint to get the token
    redirect_policy = {"allow_redirects": False} if restrict_redirects else {}
    response = _token_request(
        realm, params=query_params,
        **({"auth": (username, password)} if username and password else {}),
        **redirect_policy,
    )

    if response.status_code == 401 and username == _ACR_REFRESH_TOKEN_USERNAME and password:
        try:
            refreshed = _try_refresh_token_exchange(
                realm, query_params, password, **redirect_policy,
            )
        except AuthError:
            log.warning("ACR refresh-token exchange failed; retaining original token rejection")
        else:
            if refreshed.status_code == 200:
                response.close()
                response = refreshed
            else:
                refreshed.close()
                log.warning("ACR refresh-token exchange failed; retaining original token rejection")

    # Parse the response
    if response.status_code != 200:
        log.error(f"Token request failed with status {response.status_code}")
        response.close()
        raise AuthError("Token request failed", f"Status code: {response.status_code}")

    failure = None
    try:
        with ClosingResponse(response):
            token_response = json.loads(response.text)
    except requests.exceptions.RequestException as error:
        failure = safe_error_message(error, operation="Authentication token request")
    except (ValueError, UnicodeError, RecursionError):
        failure = "Invalid token response JSON"
    if failure is not None:
        log.error(failure)
        raise AuthError(failure)
    if not isinstance(token_response, dict):
        raise AuthError("Invalid token response JSON")

    # OCI spec allows either 'token' or 'access_token'; prefer 'access_token'
    token = token_response.get('access_token') or token_response.get('token')
    if not token:
        log.error("Token response missing both 'access_token' and 'token' fields")
        raise AuthError("Token response missing token field")

    return token


def _try_refresh_token_exchange(
        realm: str,
        query_params: dict,
        refresh_token: str,
        **kwargs: object,
) -> requests.Response:
    """Attempt an OAuth2 ``refresh_token`` grant against *realm*.

    Registries like Azure Container Registry store a refresh token (JWT) in
    the Docker credential store (via ``az acr login``).  These tokens cannot
    be exchanged with a standard GET + Basic-Auth request; instead the token
    endpoint expects a POST with ``grant_type=refresh_token`` and the
    ``regshape`` client identifier. The caller must enforce the ACR sentinel
    username and retain its original GET rejection if this exchange fails.

    :param realm: Token endpoint URL from the ``WWW-Authenticate`` header.
    :param query_params: ``service`` and optional ``scope`` parameters.
    :param refresh_token: The refresh token (password value from the
        credential store).
    :param kwargs: Extra request options, e.g. ``allow_redirects=False``.
    :returns: The :class:`requests.Response` from the POST.
        The shared HTTP wrapper observes the exchange in the enclosing
        Authentication context only for this dispatch, without changing redirect policy.
    :raises AuthError: On connection, transport or redirect-parser errors.
    """
    post_data = {
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
        'client_id': _TOKEN_CLIENT_ID,
    }
    post_data.update(query_params)

    log.debug("Attempting OAuth2 refresh-token exchange")
    return _token_request(realm, method="POST", data=post_data, **kwargs)


def _token_request(realm: str, **kwargs: object) -> requests.Response:
    """Translate GET/ACR transport and request-parser failures after their handler has exited.

    Failure logging and AuthError use the exact same fixed classification.
    Raw realm/Requests messages, fields and chains never reach either sink.
    Malformed automatic redirects use request-error classification without
    changing the shared HTTP wrapper's general ValueError behavior.
    """
    failure = None
    try:
        return observe_registry_dispatch(http_request)(realm, **kwargs)
    except requests.exceptions.RequestException as error:
        failure = safe_error_message(error, operation="Authentication token request")
    except ValueError:
        failure = "Authentication token request failed: request error."
    log.error(failure)
    raise AuthError(failure)

def authenticate(
        auth_header: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        *,
        identity_token: str | None = None,
        base_url: str | None = None,
        timeout: float | tuple[float, float] = 30,
        restrict_redirects: bool = False,
        ) -> str:
    """
    Return Basic credentials or a Bearer access token from a registry challenge.

    Identity tokens take Bearer precedence; Basic still requires a real pair.
    Without identity material, password/anonymous and gated ACR behavior is unchanged.

    :param auth_header: The authentication header
    :type auth_header: str
    :param username: Optional real username.
    :param password: Optional real password.
    :param identity_token: Separate identity material, never sent as Basic.
    :param base_url: Trusted origin for identity realm TLS policy; HTTPS required if absent.
    :param timeout: Positive finite seconds or a (connect, read) timeout pair.
    :param restrict_redirects: Refuse token-endpoint redirects (see
        :func:`_get_auth_token`); off by default so registry-origin
        authentication keeps its existing redirect behavior.
    :return: The authentication string to use in the request
    :rtype: str
    """
    _validate_identity_token(identity_token)
    parsed = _parse_auth_header(auth_header)
    scheme = parsed['scheme'].lower()
    if scheme == 'basic':
        if identity_token is not None and (username is None or password is None):
            raise AuthError("Basic authentication requires real username/password credentials")
        return _get_basic_auth(username, password)
    elif scheme == 'bearer':
        if identity_token is not None:
            return _get_auth_token(
                parsed, username, password,
                identity_token=identity_token, base_url=base_url, timeout=timeout,
            )
        if restrict_redirects:
            return _get_auth_token(parsed, username, password, restrict_redirects=True)
        return _get_auth_token(parsed, username, password)
    else:
        log.error("Unknown authentication method")
        raise AuthError("Unknown authentication method")
