#!/usr/bin/env python3

"""
:mod: `test_auth` - Test suite for regshape.libs.auth
=======================================================

    module:: test_auth
    :platform: Unix, Windows
    :synopsis: Unit tests for registryauth, dockerconfig, and dockercredstore.
    moduleauthor:: ToddySM <toddysm@gmail.com>

Tests for:
  - registryauth  (_parse_auth_header, _get_basic_auth, _get_auth_token, authenticate)
  - dockerconfig  (home_dir, config_path_from_env, get_config_file, load_config)
  - dockercredstore (list, get, erase, store, identity-token field validation)

Two tests are marked xfail because they document correct intended behaviour
for known bugs. They will transition to passing once those bugs are fixed:
  - TestAuthenticate.test_bearer_scheme_returns_token_string
  - TestCredstoreStore.test_sends_credentials_as_single_json_payload
"""

import base64
import json
import os
import pytest
import requests
from unittest.mock import MagicMock, patch

from regshape.libs.auth import dockerconfig, dockercredstore, registryauth
from regshape.libs.errors import AuthError, CredentialNotFoundError, IdentityTokenError
from regshape.libs.auth.download import negotiate_download_token
from regshape.tests.artifact_fixtures import StreamResponse


@pytest.mark.parametrize("exchange", ["password", "refresh", "identity"])
@pytest.mark.parametrize("error_type,classification", [
    (requests.exceptions.ConnectionError, "connection error"),
    (requests.exceptions.ConnectTimeout, "connection error"),
    (requests.exceptions.Timeout, "timeout"),
    (requests.exceptions.RequestException, "request error"),
])
def test_token_failures_have_no_raw_fields_or_chains(exchange, error_type, classification, caplog) -> None:
    """Every token entry point preserves classification without raw/encoded realm diagnostics."""
    realm = "https://auth.example/realm-path-canary?token=realm-value-canary&%72ealm-name-canary=value"
    raw = error_type("raw-message-canary " + realm, request=requests.Request("GET", realm).prepare())
    raw.__cause__ = ValueError("raw-cause-canary")
    target = "regshape.libs.auth._token.http_request" if exchange == "identity" else "regshape.libs.auth.registryauth.http_request"
    caplog.set_level("DEBUG", logger="regshape.libs.auth.registryauth")
    with patch(target, side_effect=raw), pytest.raises(AuthError) as caught:
        if exchange == "refresh":
            registryauth._try_refresh_token_exchange(realm, {"service": "registry.example"}, "password-canary")
        else:
            registryauth._get_auth_token(
                {"realm": realm, "service": "registry.example"},
                **({"identity_token": "identity-canary"} if exchange == "identity" else {}),
            )
    error = caught.value
    expected = f"Authentication token request failed: {classification}."
    assert str(error) == error.message == expected
    assert error.args == (expected,)
    assert error.__cause__ is error.__context__ is None
    assert "canary" not in repr(vars(error)) + caplog.text


def test_token_body_read_failure_is_classified_after_response_cleanup(caplog) -> None:
    """A token body read retains neither a raw realm nor its underlying Requests chain."""
    from unittest.mock import PropertyMock

    response = MagicMock(status_code=200)
    type(response).text = PropertyMock(side_effect=requests.Timeout("realm-canary?sig=value-canary"))
    with patch("regshape.libs.auth.registryauth.http_request", return_value=response):
        with pytest.raises(AuthError) as caught:
            registryauth._get_auth_token({"realm": "https://auth.example/realm-canary", "service": "registry.example"})
    assert str(caught.value) == "Authentication token request failed: timeout."
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert "canary" not in repr(vars(caught.value)) + caplog.text
    response.close.assert_called_once()


@pytest.mark.parametrize("exchange", ["password", "refresh", "fallback"])
def test_native_malformed_token_redirect_is_sanitized(exchange, caplog) -> None:
    """Native Requests URL parsing cannot expose a redirected authority or replace the original ACR 401."""
    location = "https://user:secret-canary@registry.example\uff0fignored"
    responses, methods = [], []

    def redirect(request, **kwargs):
        """Supply real redirect responses, preserving Requests' native header decoding and parser."""
        methods.append(request.method)
        original_rejection = exchange == "fallback" and len(methods) == 1
        response = StreamResponse(
            b"", status=401 if original_rejection else 302,
            headers={} if original_rejection else {
                "Location": location.encode("utf-8").decode("latin-1"),
            },
        )
        response.request, response.url = request, request.url
        responses.append(response)
        return response

    realm = "https://auth.example/token"
    with patch("requests.adapters.HTTPAdapter.send", side_effect=redirect), pytest.raises(AuthError) as caught:
        if exchange == "refresh":
            registryauth._try_refresh_token_exchange(realm, {"service": "registry.example"}, "refresh-canary")
        else:
            registryauth._get_auth_token(
                {"realm": realm, "service": "registry.example"},
                **(
                    {"username": registryauth._ACR_REFRESH_TOKEN_USERNAME, "password": "refresh-canary"}
                    if exchange == "fallback" else {}
                ),
            )
    expected = (
        "Token request failed : Status code: 401" if exchange == "fallback"
        else "Authentication token request failed: request error."
    )
    assert str(caught.value) == expected
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert "canary" not in repr(vars(caught.value)) + caplog.text
    assert methods == (["GET", "POST"] if exchange == "fallback" else ["POST"] if exchange == "refresh" else ["GET"])
    assert all(response.close_calls == 1 for response in responses)


# ---------------------------------------------------------------------------
# Shared test helpers
# ---------------------------------------------------------------------------

def _bearer_header(realm='https://auth.example.com/token',
                   service='registry.example.com',
                   scope=None):
    """Build a Bearer WWW-Authenticate header string."""
    header = f'Bearer realm="{realm}",service="{service}"'
    if scope:
        header += f',scope="{scope}"'
    return header


def _token_response(token='test-token'):
    """Return a mock requests.Response for a token endpoint."""
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.text = json.dumps({'token': token, 'access_token': token})
    return mock_resp


def _popen_mock(stdout: bytes, returncode: int = 0):
    """Return a Popen mock whose communicate() yields (stdout, b'')."""
    proc = MagicMock()
    proc.communicate.return_value = (stdout, b'')
    proc.returncode = returncode
    return proc


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("with_pair", [False, True])
@pytest.mark.parametrize("timeout", [13, 1.5, (1, 5)])
def test_identity_grant_direct_post_precedes_password(
    pooled: bool, with_pair: bool, timeout: float | tuple[float, float],
) -> None:
    """All token entry points send only one bounded direct grant, preferring returned access_token."""
    response = StreamResponse(b'{"token":"other-access","access_token":"selected-access"}')
    username, password = ("user", "password-canary") if with_pair else (None, None)
    challenge = _bearer_header(scope="repository:repo:pull")
    with (
        requests.Session() as session,
        patch("regshape.libs.auth._token.http_request", return_value=response) as send,
    ):
        if pooled:
            result = negotiate_download_token(
                challenge, username, password, identity_token="identity-canary",
                base_url="https://registry.example", scope="repository:repo:pull",
                session=session, timeout=timeout,
            ).authorization
            assert result == "Bearer selected-access"
        else:
            assert registryauth.authenticate(
                challenge, username, password, identity_token="identity-canary", timeout=timeout,
            ) == "selected-access"
    send.assert_called_once()
    options = send.call_args.kwargs
    assert options["method"] == "POST"
    assert options["data"] == {
        "grant_type": "refresh_token", "refresh_token": "identity-canary",
        "client_id": "regshape", "service": "registry.example.com",
        "scope": "repository:repo:pull",
    }
    assert options["headers"] == {"Accept-Encoding": "identity"}
    assert options["suppress_implicit_auth"] is True
    assert options["stream"] is True and options["allow_redirects"] is False
    assert options["timeout"] == timeout and response.close_calls == 1


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("body,status", [
    (b'{"access_token":"access-canary"}', 401),
    (b"secret-body-canary", 200), (b"[]", 200),
    (b'{"token":"bad token"}', 200), (b'{"token":42}', 200),
    (b'{"token":"\\u00ff"}', 200), (b'{"token":"\\u0000"}', 200),
    (b'{"token":""}', 200), (b'{"token":"' + b"x" * 1_048_576 + b'"}', 200),
    (b"[" * 1500, 200),
])
def test_identity_response_failures_close_without_fallback(
    pooled: bool, body: bytes, status: int, caplog: pytest.LogCaptureFixture,
) -> None:
    """Bad grants fail sanitized with one exchange, including a password pair that must not downgrade."""
    response = StreamResponse(body, status=status)
    with (
        requests.Session() as session,
        patch("regshape.libs.auth._token.http_request", return_value=response) as send,
        pytest.raises(AuthError) as caught,
    ):
        if pooled:
            negotiate_download_token(
                _bearer_header(), "user", "password-canary", identity_token="identity-canary",
                base_url="https://registry.example", scope="", session=session, timeout=12,
            )
        else:
            registryauth.authenticate(
                _bearer_header(), "user", "password-canary", identity_token="identity-canary",
            )
    assert send.call_count == response.close_calls == 1
    assert all(value not in str(caught.value) + caplog.text for value in (
        "identity-canary", "password-canary", "secret-body-canary", "access-canary",
    ))


@pytest.mark.parametrize("pooled", [False, True])
@pytest.mark.parametrize("realm,base_url", [
    ("http://tokens.example/token", None),
    ("http://tokens.example/token", "https://registry.example"),
    ("https://user:password-canary@tokens.example/token", "https://registry.example"),
    ("https://user:secret-canary@tokens.example\uff0fignored", "https://registry.example"),
    ("https://tokens.example/token#fragment", "https://registry.example"),
    ("https://tokens.example/token#", "https://registry.example"),
    ("https://tokens.example/token\\path", "https://registry.example"),
    ("https://tokens.example/token path", "https://registry.example"),
    ("file:///token", "https://registry.example"),
])
def test_identity_unsafe_realms_never_dispatch(
    pooled: bool, realm: str, base_url: str | None,
) -> None:
    """Identity credentials cannot reach unsafe realms or an implicit HTTP origin."""
    with (
        requests.Session() as session,
        patch("regshape.libs.auth._token.http_request") as send,
        pytest.raises(AuthError, match="realm") as caught,
    ):
        if pooled:
            negotiate_download_token(
                _bearer_header(realm=realm), None, None, identity_token="identity-canary",
                base_url=base_url or "https://registry.example",
                scope="", session=session, timeout=12,
            )
        else:
            registryauth.authenticate(
                _bearer_header(realm=realm), identity_token="identity-canary", base_url=base_url,
            )
    send.assert_not_called()
    assert caught.value.__cause__ is caught.value.__context__ is None


@pytest.mark.parametrize("timeout", [
    0, -1, float("inf"), float("nan"), True, 10**400,
    (1, 0), (None, 5), (1, float("inf")), (1,), (),
])
def test_identity_timeout_must_be_positive_finite(timeout: int) -> None:
    """Invalid caller timeouts fail before any identity exchange."""
    with patch("regshape.libs.auth._token.http_request") as send, pytest.raises(AuthError, match="timeout"):
        registryauth.authenticate(_bearer_header(), identity_token="identity-canary", timeout=timeout)
    send.assert_not_called()


@pytest.mark.parametrize("error", [
    requests.exceptions.Timeout("secret-endpoint-canary"),
    requests.exceptions.ConnectionError("secret-endpoint-canary"),
    requests.exceptions.ContentDecodingError("secret-endpoint-canary"),
])
def test_identity_transport_errors_are_sanitized(error: requests.exceptions.RequestException) -> None:
    """Requests failures expose neither endpoint nor identity values and never fall back."""
    with (
        patch("regshape.libs.auth._token.http_request", side_effect=error) as send,
        pytest.raises(AuthError) as caught,
    ):
        registryauth.authenticate(_bearer_header(), identity_token="identity-canary")
    assert send.call_count == 1
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert "canary" not in str(caught.value)


@pytest.mark.parametrize("extra_byte", [False, True])
def test_identity_decoded_json_exact_byte_limit(extra_byte: bool) -> None:
    """Exactly 1 MiB is accepted; the next decoded byte fails and closes the response."""
    payload = b'{"token":"access"}'
    response = StreamResponse(payload + b" " * (1_048_576 - len(payload) + extra_byte))
    with patch("regshape.libs.auth._token.http_request", return_value=response):
        if extra_byte:
            with pytest.raises(AuthError, match="byte limit"):
                registryauth.authenticate(_bearer_header(), identity_token="identity-canary")
        else:
            assert registryauth.authenticate(_bearer_header(), identity_token="identity-canary") == "access"
    assert response.close_calls == 1


@pytest.mark.parametrize("pooled", [False, True])
def test_identity_only_basic_fails_but_real_pair_is_usable(pooled: bool) -> None:
    """Separate identity material can never be encoded into Basic credentials."""
    with requests.Session() as session:
        for username, password in ((None, None), ("real-user", "real-password")):
            def authenticate() -> str:
                """Exercise the selected entry point with the same separate identity snapshot."""
                if pooled:
                    return negotiate_download_token(
                        'Basic realm="registry"', username, password, identity_token="identity-canary",
                        base_url="https://registry.example", scope="", session=session, timeout=12,
                    ).authorization
                return "Basic " + registryauth.authenticate(
                    'Basic realm="registry"', username, password, identity_token="identity-canary",
                )
            if username is None:
                with pytest.raises(AuthError, match="Basic"):
                    authenticate()
            else:
                assert authenticate() == "Basic " + base64.b64encode(b"real-user:real-password").decode()


# ===========================================================================
# registryauth._parse_auth_header
# ===========================================================================

class TestParseAuthHeader:

    def test_basic_scheme(self):
        header = 'Basic realm="https://registry.example.com"'
        result = registryauth._parse_auth_header(header)
        assert result['scheme'] == 'Basic'
        assert result['realm'] == 'https://registry.example.com'

    def test_bearer_scheme_with_realm_service_scope(self):
        header = _bearer_header(scope='repository:library/ubuntu:pull')
        result = registryauth._parse_auth_header(header)
        assert result['scheme'] == 'Bearer'
        assert result['realm'] == 'https://auth.example.com/token'
        assert result['service'] == 'registry.example.com'
        assert result['scope'] == 'repository:library/ubuntu:pull'

    def test_bearer_scheme_without_scope(self):
        header = _bearer_header()
        result = registryauth._parse_auth_header(header)
        assert result['scheme'] == 'Bearer'
        assert 'scope' not in result

    def test_scheme_is_first_whitespace_token(self):
        header = 'Bearer realm="https://auth.example.com/token"'
        result = registryauth._parse_auth_header(header)
        assert result['scheme'] == 'Bearer'

    def test_realm_url_with_query_param_containing_equals(self):
        """A realm URL with ?key=value must not be split on the inner '='."""
        header = (
            'Bearer realm="https://auth.example.com/token?service=reg",'
            'service="registry.example.com"'
        )
        result = registryauth._parse_auth_header(header)
        assert result['realm'] == 'https://auth.example.com/token?service=reg'
        assert result['service'] == 'registry.example.com'

    def test_scope_with_comma_in_value(self):
        """Commas inside quoted scope values (pull,push) must be preserved."""
        header = (
            'Bearer realm="https://auth.example.com/token",'
            'service="registry.example.com",'
            'scope="repository:test/myartifact:pull,push"'
        )
        result = registryauth._parse_auth_header(header)
        assert result['scope'] == 'repository:test/myartifact:pull,push'
        assert result['service'] == 'registry.example.com'
        assert result['realm'] == 'https://auth.example.com/token'


# ===========================================================================
# registryauth._get_basic_auth
# ===========================================================================

class TestGetBasicAuth:

    def test_encodes_username_and_password(self):
        result = registryauth._get_basic_auth('alice', 's3cr3t')
        expected = base64.b64encode(b'alice:s3cr3t').decode('utf-8')
        assert result == expected

    def test_returns_string(self):
        assert isinstance(registryauth._get_basic_auth('user', 'pass'), str)

    def test_colon_in_password_is_preserved(self):
        """Only the first colon separates user from password."""
        result = registryauth._get_basic_auth('user', 'p:a:s:s')
        expected = base64.b64encode(b'user:p:a:s:s').decode('utf-8')
        assert result == expected

    def test_special_characters_in_credentials(self):
        result = registryauth._get_basic_auth('user@domain.com', 'p@$$w0rd!')
        expected = base64.b64encode(b'user@domain.com:p@$$w0rd!').decode('utf-8')
        assert result == expected


# ===========================================================================
# registryauth._get_auth_token
# ===========================================================================

class TestGetAuthToken:

    def _header(self, realm='https://auth.example.com/token',
                service='registry.example.com', scope=None):
        h = {'scheme': 'Bearer', 'realm': realm, 'service': service}
        if scope:
            h['scope'] = scope
        return h

    def test_makes_authenticated_request_when_credentials_supplied(self):
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response('tok')
            registryauth._get_auth_token(
                self._header(scope='repository:myrepo:pull'), 'user', 'pass'
            )
        _, kwargs = mock_get.call_args
        assert kwargs['auth'] == ('user', 'pass')

    def test_makes_anonymous_request_without_credentials(self):
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response('tok')
            registryauth._get_auth_token(self._header())
        _, kwargs = mock_get.call_args
        assert 'auth' not in kwargs

    def test_realm_used_as_request_url(self):
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response()
            registryauth._get_auth_token(
                self._header(realm='https://auth.custom.io/token'), 'u', 'p'
            )
        url = mock_get.call_args[0][0]
        assert url == 'https://auth.custom.io/token'

    def test_service_and_scope_sent_as_query_params(self):
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response()
            registryauth._get_auth_token(
                self._header(scope='repository:myrepo:pull,push'), 'u', 'p'
            )
        params = mock_get.call_args[1]['params']
        assert params['service'] == 'registry.example.com'
        assert params['scope'] == 'repository:myrepo:pull,push'

    def test_scope_omitted_from_params_when_absent(self):
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response()
            registryauth._get_auth_token(self._header(), 'u', 'p')
        params = mock_get.call_args[1]['params']
        assert 'scope' not in params

    def test_raises_auth_error_when_realm_missing(self):
        header = {'scheme': 'Bearer', 'service': 'registry.example.com'}
        with pytest.raises(AuthError):
            registryauth._get_auth_token(header)

    def test_raises_auth_error_when_service_missing(self):
        header = {'scheme': 'Bearer', 'realm': 'https://auth.example.com/token'}
        with pytest.raises(AuthError):
            registryauth._get_auth_token(header)

    def test_raises_auth_error_on_non_200_status(self):
        """A rejected ordinary token GET never starts a refresh grant."""
        header = self._header()
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = MagicMock(status_code=401, text='{"errors":[]}')
            with pytest.raises(AuthError):
                registryauth._get_auth_token(header, 'user', 'wrongpass')
        assert mock_get.call_count == 1

    def test_falls_back_to_refresh_token_post_on_401(self):
        """Only ACR sentinel credentials enable an identified refresh-token grant."""
        header = self._header(scope='repository:myrepo:pull')
        original = MagicMock(status_code=401, text='{}')
        with patch('regshape.libs.auth.registryauth.http_request') as mock_http:
            mock_http.side_effect = [original, _token_response('refreshed-tok')]
            token = registryauth._get_auth_token(
                header, '00000000-0000-0000-0000-000000000000', 'eyJhbGci...',
            )
        assert token == 'refreshed-tok'
        assert mock_http.call_count == 2
        assert mock_http.call_args[1]['method'] == "POST"
        post_data = mock_http.call_args[1]['data']
        assert post_data['grant_type'] == 'refresh_token'
        assert post_data['refresh_token'] == 'eyJhbGci...'
        assert post_data['service'] == 'registry.example.com'
        assert post_data['scope'] == 'repository:myrepo:pull'
        assert post_data['client_id'] == 'regshape'
        original.close.assert_called_once()

    @pytest.mark.parametrize("username,password", [
        (None, None), ("test-user", "wrong-password"),
        ("00000000-0000-0000-0000-000000000000", ""),
        ("00000000-0000-0000-0000-000000000000", None),
    ])
    def test_no_refresh_fallback_without_acr_credentials(self, username, password):
        """Missing, ordinary or empty credentials retain the GET 401 without a refresh POST."""
        header = self._header()
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = MagicMock(status_code=401, text='{}')
            with pytest.raises(AuthError):
                registryauth._get_auth_token(header, username, password)
        assert mock_get.call_count == 1

    @pytest.mark.parametrize("failure", [401, 403, 503, requests.exceptions.Timeout()])
    def test_failed_refresh_retains_original_get_rejection(self, failure, caplog):
        """Refresh HTTP/transport failures preserve the original rejection and close responses."""
        original = MagicMock(status_code=401, text='{}')
        refreshed = MagicMock(status_code=failure, text='{}')
        with (
            patch('regshape.libs.auth.registryauth.http_request') as http,
            pytest.raises(AuthError, match="Status code: 401"),
        ):
            if isinstance(failure, Exception):
                http.side_effect = [original, failure]
            else:
                http.side_effect = [original, refreshed]
            registryauth._get_auth_token(
                self._header(), '00000000-0000-0000-0000-000000000000', 'synthetic-refresh',
            )
        original.close.assert_called_once()
        if not isinstance(failure, Exception):
            refreshed.close.assert_called_once()
        assert "retaining original token rejection" in caplog.text

    def test_raises_auth_error_on_connection_error(self):
        header = self._header()
        with patch('regshape.libs.auth.registryauth.http_request',
                   side_effect=requests.exceptions.ConnectionError):
            with pytest.raises(AuthError):
                registryauth._get_auth_token(header)

    def test_raises_auth_error_on_timeout(self):
        header = self._header()
        with patch('regshape.libs.auth.registryauth.http_request',
                   side_effect=requests.exceptions.Timeout):
            with pytest.raises(AuthError):
                registryauth._get_auth_token(header)

    def test_raises_auth_error_on_generic_request_exception(self):
        header = self._header()
        with patch('regshape.libs.auth.registryauth.http_request',
                   side_effect=requests.exceptions.RequestException):
            with pytest.raises(AuthError):
                registryauth._get_auth_token(header)


# ===========================================================================
# registryauth.authenticate
# ===========================================================================

class TestAuthenticate:

    def test_basic_scheme_returns_base64_string(self):
        header = 'Basic realm="https://registry.example.com"'
        result = registryauth.authenticate(header, 'alice', 's3cr3t')
        assert result == base64.b64encode(b'alice:s3cr3t').decode('utf-8')

    def test_bearer_scheme_returns_token_string(self):
        header = _bearer_header(scope='repository:library/ubuntu:pull')
        with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
            mock_get.return_value = _token_response('bearer-token')
            result = registryauth.authenticate(header, 'user', 'pass')

        assert isinstance(result, str)
        assert result == 'bearer-token'

    def test_unknown_scheme_raises_auth_error(self):
        header = 'Digest realm="example.com",nonce="abc123"'
        with pytest.raises(AuthError):
            registryauth.authenticate(header)

    def test_bearer_scheme_case_insensitive(self):
        """Scheme comparison is case-insensitive per RFC 7235."""
        for scheme in ('bearer', 'BEARER', 'Bearer', 'bEaReR'):
            header = f'{scheme} realm="https://auth.example.com/token",service="registry.example.com"'
            with patch('regshape.libs.auth.registryauth.http_request') as mock_get:
                mock_get.return_value = _token_response('tok')
                result = registryauth.authenticate(header, 'u', 'p')
            assert result == 'tok', f"Failed for scheme: {scheme}"

    def test_basic_scheme_case_insensitive(self):
        """Basic scheme comparison is case-insensitive per RFC 7235."""
        for scheme in ('basic', 'BASIC', 'Basic'):
            header = f'{scheme} realm="https://registry.example.com"'
            result = registryauth.authenticate(header, 'alice', 'secret')
            expected = base64.b64encode(b'alice:secret').decode('utf-8')
            assert result == expected, f"Failed for scheme: {scheme}"


# ===========================================================================
# dockerconfig
# ===========================================================================

class TestHomeDir:

    def test_posix_returns_home_directory(self):
        with patch('regshape.libs.auth.dockerconfig.IS_WINDOWS_PLATFORM', False):
            result = dockerconfig.home_dir()
        assert result == os.path.expanduser('~')

    def test_windows_returns_userprofile_env_var(self, monkeypatch):
        monkeypatch.setenv('USERPROFILE', r'C:\Users\testuser')
        with patch('regshape.libs.auth.dockerconfig.IS_WINDOWS_PLATFORM', True):
            result = dockerconfig.home_dir()
        assert result == r'C:\Users\testuser'


class TestConfigPathFromEnv:

    def test_returns_path_when_docker_config_is_set(self, monkeypatch):
        monkeypatch.setenv('DOCKER_CONFIG', '/custom/docker')
        assert dockerconfig.config_path_from_env() == '/custom/docker/config.json'

    def test_returns_none_when_env_var_not_set(self, monkeypatch):
        monkeypatch.delenv('DOCKER_CONFIG', raising=False)
        assert dockerconfig.config_path_from_env() is None


class TestGetConfigFile:

    def test_returns_explicit_path_when_it_exists(self, tmp_path):
        config = tmp_path / 'config.json'
        config.write_text('{}')
        assert dockerconfig.get_config_file(str(config)) == str(config)

    def test_falls_through_explicit_path_to_env_when_explicit_missing(
        self, tmp_path, monkeypatch
    ):
        env_dir = tmp_path / 'env_docker'
        env_dir.mkdir()
        (env_dir / 'config.json').write_text('{}')
        monkeypatch.setenv('DOCKER_CONFIG', str(env_dir))
        result = dockerconfig.get_config_file('/does/not/exist/config.json')
        assert result == str(env_dir / 'config.json')

    def test_returns_default_location_when_it_exists(self, tmp_path, monkeypatch):
        monkeypatch.delenv('DOCKER_CONFIG', raising=False)
        docker_dir = tmp_path / '.docker'
        docker_dir.mkdir()
        (docker_dir / 'config.json').write_text('{}')
        with patch('regshape.libs.auth.dockerconfig.home_dir', return_value=str(tmp_path)):
            result = dockerconfig.get_config_file()
        assert result == str(docker_dir / 'config.json')

    def test_returns_none_when_no_config_exists_anywhere(self, tmp_path, monkeypatch):
        monkeypatch.delenv('DOCKER_CONFIG', raising=False)
        with patch('regshape.libs.auth.dockerconfig.home_dir', return_value=str(tmp_path)):
            result = dockerconfig.get_config_file()
        assert result is None


class TestLoadConfig:

    def test_returns_parsed_dict_for_valid_file(self, tmp_path):
        data = {'auths': {'registry.example.com': {'auth': 'dXNlcjpwYXNz'}}}
        config = tmp_path / 'config.json'
        config.write_text(json.dumps(data))
        assert dockerconfig.load_config(str(config)) == data

    def test_returns_none_when_no_config_file_found(self, tmp_path, monkeypatch):
        monkeypatch.delenv('DOCKER_CONFIG', raising=False)
        with patch('regshape.libs.auth.dockerconfig.home_dir', return_value=str(tmp_path)):
            result = dockerconfig.load_config()
        assert result is None

    def test_returns_none_for_malformed_json(self, tmp_path):
        config = tmp_path / 'config.json'
        config.write_text('{ not valid json }}}')
        assert dockerconfig.load_config(str(config)) is None

    def test_returns_none_on_os_error(self, tmp_path):
        config = tmp_path / 'config.json'
        config.write_text('{}')
        with patch('builtins.open', side_effect=OSError('permission denied')):
            result = dockerconfig.load_config(str(config))
        assert result is None


# ===========================================================================
# dockercredstore
# ===========================================================================

class TestCredstoreList:

    def test_returns_credential_dict(self):
        creds = {'https://registry.example.com': 'alice'}
        proc = _popen_mock(json.dumps(creds).encode())
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            result = dockercredstore.list()
        assert result == creds

    def test_uses_specified_store_in_command(self):
        proc = _popen_mock(json.dumps({}).encode())
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc) as mock_popen:
            dockercredstore.list(store='pass')
        assert mock_popen.call_args[0][0] == ['docker-credential-pass', 'list']

    def test_raises_auth_error_when_helper_not_found(self):
        with patch('regshape.libs.auth.dockercredstore.Popen', side_effect=FileNotFoundError):
            with pytest.raises(AuthError):
                dockercredstore.list()

    def test_raises_auth_error_on_invalid_json(self):
        proc = _popen_mock(b'not valid json')
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            with pytest.raises(AuthError):
                dockercredstore.list()


class TestCredstoreGet:
    """Exercise exact helper retrieval using synthetic process statuses and bytes."""

    def test_returns_credentials_for_registry(self):
        creds = {'ServerURL': 'https://registry.example.com',
                 'Username': 'alice', 'Secret': 's3cr3t'}
        proc = _popen_mock(json.dumps(creds).encode())
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            result = dockercredstore.get(registry='https://registry.example.com')
        assert result == creds

    def test_sends_registry_as_stdin(self):
        creds = {'ServerURL': 'https://registry.example.com',
                 'Username': 'alice', 'Secret': 's3cr3t'}
        proc = _popen_mock(json.dumps(creds).encode())
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            dockercredstore.get(registry='https://registry.example.com')
        proc.communicate.assert_called_once_with(input=b'https://registry.example.com')

    def test_raises_auth_error_when_helper_not_found(self):
        with patch('regshape.libs.auth.dockercredstore.Popen', side_effect=FileNotFoundError):
            with pytest.raises(AuthError):
                dockercredstore.get(registry='https://registry.example.com')

    def test_raises_auth_error_on_invalid_json(self):
        proc = _popen_mock(b'not valid json')
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            with pytest.raises(AuthError):
                dockercredstore.get(registry='https://registry.example.com')

    def test_raises_auth_error_when_registry_is_none(self):
        with pytest.raises(AuthError):
            dockercredstore.get(registry=None)


    @pytest.mark.parametrize("status", [1, 7])
    @pytest.mark.parametrize("output", [
        b"credentials not found in native keychain",
        b" \ncredentials not found in native keychain\r\n\t",
    ])
    def test_standardized_nonzero_miss_is_typed(self, status, output):
        """Only the trimmed standardized nonzero response permits alias fallback."""
        with (
            patch('regshape.libs.auth.dockercredstore.Popen', return_value=_popen_mock(output, status)),
            pytest.raises(CredentialNotFoundError) as caught,
        ):
            dockercredstore.get(registry='docker.io')
        assert isinstance(caught.value, AuthError)

    @pytest.mark.parametrize("status,output", [
        (1, b"prefix: credentials not found in native keychain"),
        (1, b"Credentials not found in native keychain"),
        (1, b'"credentials not found in native keychain"'),
        (1, b'{"Username":"helper-sensitive-fixture","Secret":"credentials not found in native keychain"}'),
        (2, b'helper-sensitive-fixture'),
        (2, b'{"Username":"alice","Secret":"helper-sensitive-fixture"}'),
        (0, b"credentials not found in native keychain"),
        (0, b'{"Secret":"helper-sensitive-fixture"'),
        (0, b'\xffhelper-sensitive-fixture'),
        (0, b'[]'), (0, b'null'), (0, b'42'),
        (0, b'[' * 1100 + b'0' + b']' * 1100),
        (0, b'9' * 5000),
    ])
    def test_faults_are_sanitized_not_misses(self, status, output, caplog):
        """Status precedes JSON and errors/logs never reproduce helper payloads."""
        with (
            patch('regshape.libs.auth.dockercredstore.Popen', return_value=_popen_mock(output, status)),
            pytest.raises(AuthError) as caught,
        ):
            dockercredstore.get(registry='docker.io')
        assert type(caught.value) is AuthError
        assert 'helper-sensitive-fixture' not in str(caught.value) + caplog.text
        assert caught.value.__suppress_context__ or caught.value.__context__ is None
        if status != 0:
            assert 'nonzero status' in str(caught.value)
        assert caplog.records

    @pytest.mark.parametrize("field", ['Username', 'Secret'])
    @pytest.mark.parametrize("value", [None, 1, False, [], {"value": "helper-sensitive-fixture"}])
    def test_invalid_field_types_are_rejected(self, field, value, caplog):
        """Present credential fields must be strings, including null and false values."""
        credentials = {'Username': 'alice', 'Secret': 'helper-sensitive-fixture'}
        credentials[field] = value
        with (
            patch('regshape.libs.auth.dockercredstore.Popen', return_value=_popen_mock(json.dumps(credentials).encode())),
            pytest.raises(AuthError, match='invalid credential field types'),
        ):
            dockercredstore.get(registry='docker.io')
        assert 'helper-sensitive-fixture' not in caplog.text

    @pytest.mark.parametrize("error", [
        FileNotFoundError('helper-sensitive-fixture'),
        PermissionError('helper-sensitive-fixture'),
        ValueError('helper-sensitive-fixture'),
    ])
    def test_execution_errors_do_not_echo_os_details(self, error, caplog):
        """Unavailable helpers fail explicitly without exposing OS exception contents."""
        with (
            patch('regshape.libs.auth.dockercredstore.Popen', side_effect=error),
            pytest.raises(AuthError) as caught,
        ):
            dockercredstore.get(registry='docker.io')
        assert 'helper-sensitive-fixture' not in str(caught.value) + caplog.text
        assert caught.value.__suppress_context__

    @pytest.mark.parametrize("credentials", [
        {}, {'Username': 'alice'}, {'Username': '', 'Secret': ''},
        {'Username': 'alice', 'Secret': 'prefix credentials not found in native keychain suffix'},
        {'Username': 'alice', 'Secret': 'credentials not found in native keychain'},
    ])
    def test_successful_objects_are_not_classified_by_secret_text(self, credentials):
        """Empty compatibility objects and miss-like successful secrets remain JSON results."""
        with patch('regshape.libs.auth.dockercredstore.Popen',
                   return_value=_popen_mock(json.dumps(credentials).encode())):
            assert dockercredstore.get(registry='docker.io') == credentials


    @pytest.mark.parametrize("credentials", [
        {"Username": "<token>", "Secret": "synthetic-identity"},
        {"IdentityToken": "synthetic-identity"},
        {"identitytoken": "synthetic-identity"},
        {"Username": "user", "Secret": "password", "IdentityToken": "synthetic-identity"},
        {"Username": "<token>", "Secret": "", "IdentityToken": "synthetic-identity"},
        {"Username": "<token>"},
        {"Username": "<token>", "Secret": ""},
    ])
    def test_identity_representations_preserved(self, credentials):
        """The real helper boundary preserves token-only and empty-sentinel objects."""
        with patch('regshape.libs.auth.dockercredstore.Popen',
                   return_value=_popen_mock(json.dumps(credentials).encode())):
            assert dockercredstore.get(registry='docker.io') == credentials

    @pytest.mark.parametrize("field", ["IdentityToken", "identitytoken", "Secret"])
    @pytest.mark.parametrize("value", [None, 7, False, [], {"private": "helper-sensitive-fixture"}])
    def test_invalid_identity_types_are_not_ordinary_faults(self, field, value, caplog):
        """Every declared token is validated, even alongside another valid token."""
        credentials = {
            "Username": "<token>", "Secret": "helper-sensitive-fixture",
            "IdentityToken": "helper-sensitive-fixture", "identitytoken": "helper-sensitive-fixture",
        }
        credentials[field] = value
        with (
            patch('regshape.libs.auth.dockercredstore.Popen',
                  return_value=_popen_mock(json.dumps(credentials).encode())),
            pytest.raises(IdentityTokenError, match="field type") as caught,
        ):
            dockercredstore.get(registry='docker.io')
        assert "helper-sensitive-fixture" not in str(caught.value) + caplog.text

    @pytest.mark.parametrize("credentials", [
        {"Username": None, "IdentityToken": None},
        {"Secret": [], "identitytoken": False},
        {"Username": None, "IdentityToken": "helper-sensitive-fixture"},
        {"Secret": None, "identitytoken": "helper-sensitive-fixture"},
        {"IdentityToken": "helper-sensitive-fixture", "identitytoken": "other-sensitive-fixture"},
        {"Username": "<token>", "Secret": "helper-sensitive-fixture", "IdentityToken": "other-sensitive-fixture"},
    ])
    def test_identity_fault_precedes_ordinary_checks(self, credentials, caplog):
        """Invalid tokens or token-bearing ordinary fields cannot downgrade to auths."""
        with (
            patch('regshape.libs.auth.dockercredstore.Popen',
                  return_value=_popen_mock(json.dumps(credentials).encode())),
            pytest.raises(IdentityTokenError) as caught,
        ):
            dockercredstore.get(registry='registry.example.com')
        assert all(value not in str(caught.value) + caplog.text for value in (
            "helper-sensitive-fixture", "other-sensitive-fixture",
        ))
        assert caught.value.__context__ is None


class TestCredstoreErase:

    def test_sends_registry_as_stdin(self):
        proc = _popen_mock(b'')
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            dockercredstore.erase(registry='https://registry.example.com')
        proc.communicate.assert_called_once_with(input=b'https://registry.example.com')

    def test_uses_specified_store_in_command(self):
        proc = _popen_mock(b'')
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc) as mock_popen:
            dockercredstore.erase(store='pass', registry='https://registry.example.com')
        assert mock_popen.call_args[0][0] == ['docker-credential-pass', 'erase']

    def test_raises_auth_error_when_helper_not_found(self):
        with patch('regshape.libs.auth.dockercredstore.Popen', side_effect=FileNotFoundError):
            with pytest.raises(AuthError):
                dockercredstore.erase(registry='https://registry.example.com')

    def test_raises_auth_error_when_registry_is_none(self):
        with pytest.raises(AuthError):
            dockercredstore.erase(registry=None)


class TestCredstoreStore:

    def test_sends_credentials_as_single_json_payload(self):
        """
        The docker-credential-* store protocol expects exactly one communicate()
        call with a JSON body containing ServerURL, Username, and Secret.
        """
        credentials = {'Username': 'alice', 'Secret': 's3cr3t'}
        expected_payload = {
            'ServerURL': 'https://registry.example.com',
            'Username': 'alice',
            'Secret': 's3cr3t',
        }
        proc = _popen_mock(b'')
        with patch('regshape.libs.auth.dockercredstore.Popen', return_value=proc):
            dockercredstore.store(
                registry='https://registry.example.com',
                credentials=credentials,
            )
        proc.communicate.assert_called_once_with(
            input=json.dumps(expected_payload).encode('utf-8')
        )

    def test_raises_auth_error_when_helper_not_found(self):
        with patch('regshape.libs.auth.dockercredstore.Popen', side_effect=FileNotFoundError):
            with pytest.raises(AuthError):
                dockercredstore.store(
                    registry='https://registry.example.com',
                    credentials={'Username': 'u', 'Secret': 'p'},
                )

    def test_raises_auth_error_when_registry_is_none(self):
        with pytest.raises(AuthError):
            dockercredstore.store(registry=None, credentials={'Username': 'u', 'Secret': 'p'})

    def test_raises_auth_error_when_credentials_is_none(self):
        with pytest.raises(AuthError):
            dockercredstore.store(registry='https://registry.example.com', credentials=None)
