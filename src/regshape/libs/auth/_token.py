"""Shared bounded token decoding, identity grants and per-request credential isolation."""

import copy
import json
import math
from types import MethodType

import requests

from regshape.libs._http import ClosingResponse, close_response
from regshape.libs.decorators.call_details import http_request
from regshape.libs.errors import AuthError, IdentityTokenError, ManifestError, safe_error_message

_TOKEN_CLIENT_ID = "regshape"


class _IdentityAuth(requests.auth.AuthBase):
    """Disable Session.auth/netrc and retain only explicit per-request Authorization."""

    def __init__(self, headers: dict[str, str]) -> None:
        """Snapshot an explicitly supplied header without retaining inherited credentials."""
        self.authorization = requests.structures.CaseInsensitiveDict(headers).get(
            "Authorization"
        )

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        """Remove merged session Authorization before optionally restoring the request header."""
        request.headers.pop("Authorization", None)
        if self.authorization is not None:
            request.headers["Authorization"] = self.authorization
        return request


def _rebuild_identity_auth(
    session: requests.Session,
    request: requests.PreparedRequest,
    response: requests.Response,
) -> None:
    """Keep Requests' redirect stripping but never reinstall netrc credentials."""
    if session.should_strip_auth(response.request.url, request.url):
        request.headers.pop("Authorization", None)


def _identity_session(session: requests.Session) -> requests.Session:
    """Borrow session state/adapters for one request without mutating its auth policy.

    Requests has no per-request switch for netrc during redirects. A shallow
    view retains the session's send implementation, pool, cookies, proxies and
    environment handling, while overriding only this chain's auth rebuilding.
    The view must not be closed: the original owner owns its adapters.
    """
    view = copy.copy(session)
    # Session.__getstate__ omits subclass state such as pooled slot accounting.
    vars(view).update(vars(session))
    view.rebuild_auth = MethodType(_rebuild_identity_auth, view)  # type: ignore[method-assign]
    return view


def _validate_identity_token(identity_token: str | None) -> None:
    """Reject an explicitly supplied empty/non-string token before network dispatch."""
    if identity_token is not None and (
        not isinstance(identity_token, str) or not identity_token
    ):
        raise IdentityTokenError("Identity token must be a nonempty string")


def _validate_token_realm(realm: str, base_url: str | None) -> None:
    """Require credential-free HTTP(S), detaching parser failures from the realm rejection.

    HTTPS is required absent an explicitly trusted HTTP origin. Unsafe realms
    never appear in the error message or its exception chain.
    """
    from regshape.libs.transport.urls import _url_origin

    invalid = False
    try:
        origin = _url_origin(realm)
        if (
            "\\" in realm
            or "#" in realm
            or any(
                char.isspace() or ord(char) < 32 or ord(char) == 127 for char in realm
            )
            or (
                (base_url is None or _url_origin(base_url)[0] == "https")
                and origin[0] != "https"
            )
        ):
            raise ValueError("Unsafe token realm")
    except ValueError:
        invalid = True
    if invalid:
        raise AuthError("Invalid authentication realm")


def _token_payload(response: requests.Response) -> dict:
    """Decode at most 1 MiB of token JSON; callers own/close responses, errors omit payloads."""
    from regshape.libs.manifests._stream import entity_chunks

    if response.status_code != 200:
        raise AuthError("Token request failed", f"Status code: {response.status_code}")
    payload = bytearray()
    invalid_encoding = False
    try:
        for chunk in entity_chunks(response, 65_536):
            if len(payload) + len(chunk) > 1_048_576:
                raise AuthError("Token response exceeds the authentication byte limit")
            payload.extend(chunk)
    except ManifestError:
        invalid_encoding = True
    if invalid_encoding:
        raise AuthError("Invalid token response encoding")
    invalid = False
    try:
        value = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        invalid = True
    if invalid:
        raise AuthError("Invalid token response JSON")
    if not isinstance(value, dict):
        raise AuthError("Token response must be a JSON object")
    return value


def _access_token(payload: dict) -> str:
    """Select access_token before token and require an ASCII, header-safe nonempty value."""
    token = payload.get("access_token") or payload.get("token")
    if (
        not isinstance(token, str)
        or not token
        or not token.isascii()
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in token)
    ):
        raise AuthError("Token response missing a valid token")
    return token


def _reject_token_redirect(
    response: requests.Response, **kwargs: object
) -> requests.Response:
    """Close/reject token redirects in the response hook before Requests buffers their bodies."""
    from regshape.libs.transport.urls import REDIRECT_STATUSES

    if response.status_code in REDIRECT_STATUSES:
        error = AuthError("Token endpoint redirects are not allowed")
        close_response(response, primary_error=error)
        raise error
    return response


def _exchange_identity_token(
    realm: str,
    params: dict[str, str],
    identity_token: str,
    *,
    base_url: str | None,
    timeout: float | tuple[float, float],
    session: requests.Session | None = None,
) -> dict:
    """POST a direct refresh grant with bounded lifetime/body and no inherited credentials.

    The enclosing caller supplies the authentication observation context,
    lent only to the actual HTTP exchange, not diagnostic callbacks.
    Redirects are rejected before buffering; all acquired responses are closed.
    Timeout is positive finite seconds, or a positive finite (connect, read) pair.
    Transport/decoding failures are sanitized and never trigger password fallback.
    """
    from regshape.libs.transport.observation import observe_registry_dispatch

    _validate_identity_token(identity_token)
    _validate_token_realm(realm, base_url)
    timeouts = timeout if isinstance(timeout, tuple) else (timeout,)
    try:
        valid_timeout = (not isinstance(timeout, tuple) or len(timeout) == 2) and all(
            type(value) in (int, float) and value > 0 and math.isfinite(value)
            for value in timeouts
        )
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise AuthError(
            "Identity-token authentication requires a positive finite timeout"
        )
    send = observe_registry_dispatch(http_request)
    failure = None
    try:
        with ClosingResponse(
            send(
                realm,
                method="POST",
                session=session,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": identity_token,
                    "client_id": _TOKEN_CLIENT_ID,
                    **params,
                },
                headers={"Accept-Encoding": "identity"},
                suppress_implicit_auth=True,
                timeout=timeout,
                stream=True,
                allow_redirects=False,
                hooks={"response": _reject_token_redirect},
            )
        ) as response:
            payload = _token_payload(response)
            _access_token(payload)
            return payload
    except requests.exceptions.RequestException as error:
        failure = safe_error_message(error, operation="Authentication token request")
    except ValueError:
        failure = "Identity-token refresh failed"
    raise AuthError(failure)
