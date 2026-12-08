"""Bounded, instrumented token negotiation for an operation-owned download.

Tokens retain expiry metadata and use the worker's owned session with finite
timeouts and no token-endpoint redirects.
"""

import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import datetime

import requests

from regshape.libs._http import ClosingResponse
from regshape.libs.auth._token import (
    _TOKEN_CLIENT_ID, _access_token, _exchange_identity_token, _reject_token_redirect, _token_payload,
    _validate_identity_token, _validate_token_realm,
)
from regshape.libs.auth.registryauth import (
    _ACR_REFRESH_TOKEN_USERNAME,
    _get_basic_auth,
    _parse_auth_header,
)
from regshape.libs.decorators.call_details import http_request
from regshape.libs.errors import AuthError
from regshape.libs.transport.observation import (
    authentication_url_context, observe_authentication, observe_registry_dispatch,
)


@dataclass(frozen=True)
class DownloadToken:
    """An origin/scope-bound Authorization value with optional monotonic expiry.

    :param authorization: Negotiated Basic/Bearer header, excluded from repr.
    :param expires_at: Monotonic deadline, or None if no expiry was supplied.
    :param realm: Validated token endpoint, empty for Basic.
    :param service: Registry-issued service audience, empty for Basic.
    :param scope: Repository action scope used for this negotiation.
    """

    authorization: str = field(repr=False)
    expires_at: float | None
    realm: str = field(repr=False)
    service: str
    scope: str


@observe_authentication
def negotiate_download_token(
    challenge: str,
    username: str | None,
    password: str | None,
    *,
    base_url: str,
    scope: str,
    session: requests.Session,
    timeout: float | tuple[float, float],
    identity_token: str | None = None,
) -> DownloadToken:
    """Negotiate Basic or Bearer auth from an already origin-validated challenge.

    Bearer realms may be external but must be credential-free HTTP(S) URLs,
    with no TLS downgrade. Missing scope is bound to the requested repository.
    Challenged scopes must cover pull on the same repository; token requests
    still ask only for the expected scope. The service audience is optional.
    Only the ACR sentinel username with a nonempty password enables the
    refresh-token POST fallback; failures retain the original GET 401.
    Both exchanges request identity encoding and reject redirects in a response
    hook before redirect-body buffering; token JSON remains bounded to 1 MiB.
    Validated scope and service supply request-local report URL evidence without
    retaining token values or authorizing other origins. Realm/issuance parser
    failures are detached before rejection, so their raw values are not chained.

    :param challenge: Registry-issued WWW-Authenticate value.
    :param username: Resolved credential snapshot, possibly anonymous.
    :param password: Resolved password/refresh token, possibly absent.
    :param base_url: Trusted configured registry origin.
    :param scope: Expected repository pull scope, or empty for a base probe.
    :param session: Worker-local session on the operation-owned pool.
    :param timeout: Finite positive seconds or a positive (connect, read) timeout pair.
    :param identity_token: Separate snapshot material; direct refresh POST takes Bearer precedence.
    :returns: Immutable header and expiry metadata.
    :raises AuthError: On unsafe challenge, invalid metadata, or exchange failure.
    :raises requests.exceptions.RequestException: On retryable GET transport
        failures, preserving their exception type with a sanitized message.
    """
    _validate_identity_token(identity_token)
    parsed = _parse_auth_header(challenge)
    scheme = parsed["scheme"].lower()
    if scheme == "basic":
        if username is None or password is None:
            raise AuthError("Basic authentication requires stored credentials")
        return DownloadToken("Basic " + _get_basic_auth(username, password), None, "", "", scope)
    if scheme != "bearer":
        raise AuthError("Unsupported download authentication scheme")
    realm = parsed.get("realm", "")
    service = parsed.get("service", "")
    challenged_scope = parsed.get("scope", scope)
    invalid_realm = False
    try:
        _validate_token_realm(realm, base_url)
    except AuthError:
        invalid_realm = True
    if invalid_realm:
        raise AuthError("Invalid download authentication realm")
    if challenged_scope != scope:
        repository, _, actions = challenged_scope.rpartition(":")
        expected_repository, _, expected_actions = scope.rpartition(":")
        if (
            not scope or repository != expected_repository
            or not set(expected_actions.split(",")).issubset(actions.split(","))
        ):
            raise AuthError("Invalid download authentication repository scope")
    params = {"service": service} if service else {}
    if scope:
        params["scope"] = scope
    authentication_url_context(realm, service, scope)
    credentials = (username, password) if username is not None and password is not None else None
    if identity_token is not None:
        payload = _exchange_identity_token(
            realm, params, identity_token, base_url=base_url, timeout=timeout, session=session,
        )
    else:
        payload = _password_token_payload(realm, params, credentials, username, password, session, timeout)
    token = _access_token(payload)
    expires_at = None
    if "expires_in" in payload:
        lifetime = payload["expires_in"]
        if type(lifetime) not in (int, float) or not 0 <= lifetime <= 2**31 or not math.isfinite(lifetime):
            raise AuthError("Invalid token expiry metadata")
        remaining = lifetime
        if "issued_at" in payload:
            issued = payload["issued_at"]
            invalid_issuance = False
            try:
                if not isinstance(issued, str):
                    raise TypeError("Invalid issuance time")
                # Python 3.10 accepts only millisecond/microsecond ISO fractions.
                issued = re.sub(
                    r"\.([0-9]+)(?=Z$|[+-][0-9]{2}:[0-9]{2}$)",
                    lambda match: "." + match[1][:6].ljust(6, "0"), issued,
                )
                timestamp = datetime.fromisoformat(issued.replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    raise ValueError("Issuance time requires a timezone")
                remaining = max(0.0, min(lifetime, timestamp.timestamp() + lifetime - time.time()))
            except (TypeError, ValueError, OverflowError):
                invalid_issuance = True
            if invalid_issuance:
                raise AuthError("Invalid token issuance metadata")
        expires_at = time.monotonic() + remaining
    return DownloadToken("Bearer " + token, expires_at, realm, service, scope)


def _password_token_payload(
    realm: str, params: dict[str, str], credentials: tuple[str, str] | None,
    username: str | None, password: str | None, session: requests.Session,
    timeout: float | tuple[float, float],
) -> dict:
    """Keep bounded GET/ACR fallback semantics, lending report evidence only to each exchange."""
    send = observe_registry_dispatch(http_request)
    try:
        with ClosingResponse(send(
            realm, "GET", session=session, params=params, auth=credentials,
            headers={"Accept-Encoding": "identity"},
            timeout=timeout, stream=True, allow_redirects=False,
            hooks={"response": _reject_token_redirect},
        )) as response:
            refresh = (
                response.status_code == 401
                and username == _ACR_REFRESH_TOKEN_USERNAME and bool(password)
            )
            if not refresh:
                payload = _token_payload(response)
        if refresh:
            try:
                with ClosingResponse(send(
                    realm, "POST", session=session,
                    headers={"Accept-Encoding": "identity"},
                    data={
                        "grant_type": "refresh_token", "refresh_token": password,
                        "client_id": _TOKEN_CLIENT_ID, **params,
                    },
                    timeout=timeout, stream=True, allow_redirects=False,
                    hooks={"response": _reject_token_redirect},
                )) as response:
                    payload = _token_payload(response)
            except (AuthError, requests.exceptions.RequestException):
                rejected = True
            else:
                rejected = False
            if rejected:
                from regshape.libs._logging import emit_log

                emit_log(logging.getLogger(__name__), logging.WARNING,
                    "ACR refresh-token exchange failed; retaining original token rejection",
                    method="warning",
                )
                raise AuthError("Token request failed", "Status code: 401")
    except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as error:
        failure = type(error)("Download token transport failed")
    except requests.exceptions.RequestException:
        failure = AuthError("Authentication token request failed: request error.")
    else:
        return payload
    raise failure
