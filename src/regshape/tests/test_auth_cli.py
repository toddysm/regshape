#!/usr/bin/env python3

"""
:mod: `test_auth_cli` - Test suite for CLI auth commands and credential helpers
================================================================================

    module:: test_auth_cli
    :platform: Unix, Windows
    :synopsis: Tests for ``regshape.libs.auth.credentials`` and the
               ``regshape auth login`` / ``regshape auth logout`` CLI commands,
               including read-only identity snapshots and tuple/login rejection.
    moduleauthor:: ToddySM <toddysm@gmail.com>

Test categories:
  - TestResolveCredentials  — unit tests for the credential resolution chain
  - TestStoreCredentials    — unit tests for store_credentials()
  - TestEraseCredentials    — unit tests for erase_credentials()
  - TestAuthLoginCommand    — CLI integration tests for ``auth login``
  - TestAuthLogoutCommand   — CLI integration tests for ``auth logout``
"""

import base64
import contextlib
import json
import os
import tempfile
from dataclasses import FrozenInstanceError
from urllib.parse import urlparse

import pytest
import requests
from click.testing import CliRunner
from unittest.mock import MagicMock, patch, call

from regshape.cli.main import regshape
from regshape.libs.auth import RegistryCredentials, resolve_auth_credentials
from regshape.libs.auth.credentials import (
    _get_auth_from_config,
    _get_cred_helper,
    erase_credentials,
    resolve_credentials,
    store_credentials,
)
from regshape.libs.errors import AuthError, CredentialNotFoundError, IdentityTokenError
from regshape.libs.decorators import TelemetryConfig, telemetry_session


# ---------------------------------------------------------------------------
# Shared fixtures and helpers
# ---------------------------------------------------------------------------

REGISTRY = "registry.example.com"


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize("error_type,classification", [
    (requests.exceptions.ConnectionError, "connection error"),
    (requests.exceptions.Timeout, "timeout"),
    (requests.exceptions.RequestException, "request error"),
    (ValueError, "request error"),
])
def test_failed_login_stderr_and_log_omit_realms(tmp_path, output_format, error_type, classification, caplog) -> None:
    """Actual login negotiation cannot echo raw/encoded challenge URLs on failure."""
    realm = "https://auth.example/realm-path-canary?token=realm-token-canary&realm-name-canary=realm-value-canary"
    response = _make_response(401, www_auth=_bearer_for_safety(realm))
    log = tmp_path / "login.log"
    with patch("requests.request", side_effect=[response, error_type(realm)]):
        runner = CliRunner()
        result = runner.invoke(regshape, [
            "--log-file", str(log), "auth", "login", "--registry", REGISTRY,
            "--username", "synthetic-user", "--password", "synthetic-password",
            "--debug-calls", "--telemetry-format", output_format,
        ])
    assert result.exit_code == 1
    expected = f"Authentication token request failed: {classification}."
    assert expected in result.output
    assert "canary" not in result.output + log.read_text() + caplog.text


def _bearer_for_safety(realm: str) -> str:
    """Build a challenge with additional syntactically valid secret attribute names."""
    return f'Bearer realm="{realm}", service="{REGISTRY}", secret-name-canary="secret-value-canary"'


@pytest.fixture(autouse=True)
def _isolated_telemetry():
    """Restore CLI telemetry per test so debug output never escapes into a closed runner stream."""
    with telemetry_session(TelemetryConfig()):
        yield


def _b64(username: str, password: str) -> str:
    """Encode a synthetic pair, preserving password colons for Docker auths fixtures."""
    return base64.b64encode(f"{username}:{password}".encode()).decode()


def _auth_config(registry: str, username: str, password: str) -> dict:
    """Return a minimal Docker config dict with an auths entry."""
    return {"auths": {registry: {"auth": _b64(username, password)}}}


def _cred_helper_config(registry: str, helper: str) -> dict:
    """Return a minimal Docker config dict with a credHelpers entry."""
    return {"credHelpers": {registry: helper}}


def _make_response(status_code: int, www_auth: str = None, text: str = "{}") -> MagicMock:
    """Build a synthetic registry-origin response so auth challenges carry actual issuer metadata."""
    resp = MagicMock(spec=requests.Response)
    resp.status_code = status_code
    resp.url = f"https://{REGISTRY}/v2/"
    resp.text = text
    resp.content = text.encode("utf-8")
    headers = {}
    if www_auth:
        headers["WWW-Authenticate"] = www_auth
    resp.headers = headers
    return resp


# ===========================================================================
# TestResolveCredentials
# ===========================================================================

class TestResolveCredentials:

    def test_explicit_credentials_take_priority(self):
        """Explicit username/password are returned immediately."""
        u, p = resolve_credentials(REGISTRY, username="alice", password="secret")
        assert u == "alice"
        assert p == "secret"

    def test_explicit_credentials_skip_config_lookup(self):
        """When explicit credentials are provided, no disk I/O occurs."""
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config") as mock_load:
            resolve_credentials(REGISTRY, username="alice", password="secret")
            mock_load.assert_not_called()

    def test_cred_helper_used_when_configured(self):
        config = _cred_helper_config(REGISTRY, "desktop")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockercredstore.get",
                   return_value={"Username": "bob", "Secret": "tok"}) as mock_get:
            u, p = resolve_credentials(REGISTRY)
            mock_get.assert_called_once_with(store="desktop", registry=REGISTRY)
            assert u == "bob"
            assert p == "tok"

    def test_cred_helper_failure_falls_through_to_auths(self):
        """If the cred helper raises AuthError, fall through to docker config auths."""
        config = {
            "credHelpers": {REGISTRY: "desktop"},
            "auths": {REGISTRY: {"auth": _b64("charlie", "pass")}},
        }
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockercredstore.get",
                   side_effect=AuthError("helper error", "not found")):
            u, p = resolve_credentials(REGISTRY)
            assert u == "charlie"
            assert p == "pass"

    def test_auths_section_decoded(self):
        """Credentials are decoded from the auths Base64 entry."""
        config = _auth_config(REGISTRY, "dave", "pw123")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockercredstore.get",
                   side_effect=AuthError("no helper", "")):
            u, p = resolve_credentials(REGISTRY)
            assert u == "dave"
            assert p == "pw123"

    def test_anonymous_when_no_credentials_found(self):
        """Returns (None, None) when no credentials are found."""
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None):
            u, p = resolve_credentials(REGISTRY)
            assert u is None
            assert p is None

    def test_partial_explicit_credentials_not_short_circuited(self):
        """If only username is given, resolution continues (not treated as explicit)."""
        config = _auth_config(REGISTRY, "eve", "stored")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config):
            # Only username provided → explicit condition (both) not met → falls
            # through to config lookup and returns stored credentials
            u, p = resolve_credentials(REGISTRY, username="eve")
            assert u == "eve"
            assert p == "stored"

    def test_docker_config_path_forwarded(self):
        """The docker_config_path kwarg is forwarded to dockerconfig.load_config."""
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None) as mock_load:
            resolve_credentials(REGISTRY, docker_config_path="/tmp/config.json")
            mock_load.assert_called_with("/tmp/config.json")


HUB_CASES = [
    ("docker.io", ("docker.io", "https://index.docker.io/v1/", "registry-1.docker.io", "index.docker.io")),
    ("index.docker.io", ("index.docker.io", "https://index.docker.io/v1/", "registry-1.docker.io", "docker.io")),
    ("registry-1.docker.io", ("registry-1.docker.io", "https://index.docker.io/v1/", "docker.io", "index.docker.io")),
    ("Docker.IO", ("Docker.IO", "https://index.docker.io/v1/", "registry-1.docker.io", "docker.io", "index.docker.io")),
    ("INDEX.Docker.IO", ("INDEX.Docker.IO", "https://index.docker.io/v1/", "registry-1.docker.io", "docker.io", "index.docker.io")),
    ("REGISTRY-1.DOCKER.IO", ("REGISTRY-1.DOCKER.IO", "https://index.docker.io/v1/", "registry-1.docker.io", "docker.io", "index.docker.io")),
]


class TestResolveIdentityCredentials:
    """Verify separate identity snapshots, compatibility and source/key isolation."""

    @pytest.mark.parametrize("auth", [None, "", "!!!not-valid-base64!!!", "/w==", "YWxpY2U=", 17, "private-\u2603", _b64("stored-user", "stored:password")])
    def test_config_token_precedes_optional_password_decoding(self, auth, caplog):
        """Unusable auth does not discard a valid token or expose decoder input."""
        entry = {"identitytoken": "synthetic-identity", "auth": auth}
        caplog.set_level("DEBUG", logger="regshape.libs.auth.credentials")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value={"auths": {REGISTRY: entry}}):
            result = resolve_auth_credentials(REGISTRY)
        assert isinstance(result, RegistryCredentials)
        assert result.identity_token == "synthetic-identity"
        expected = ("stored-user", "stored:password") if auth == _b64("stored-user", "stored:password") else (None, None)
        assert (result.username, result.password) == expected
        assert all(value not in caplog.text for value in ("synthetic-identity", "private-", "stored-user", "stored:password"))
        with pytest.raises(FrozenInstanceError):
            result.identity_token = "replacement"
        assert repr(result) == "RegistryCredentials()"

    @pytest.mark.parametrize("credentials,expected_pair", [
        ({"Username": "<token>", "Secret": "synthetic-identity"}, (None, None)),
        ({"IdentityToken": "synthetic-identity"}, (None, None)),
        ({"identitytoken": "synthetic-identity"}, (None, None)),
        ({"Username": "<token>", "Secret": "synthetic-identity", "IdentityToken": "synthetic-identity", "identitytoken": "synthetic-identity"}, (None, None)),
        ({"Username": "real-user", "Secret": "real-password", "IdentityToken": "synthetic-identity"}, ("real-user", "real-password")),
        ({"Username": "<token>", "Secret": "", "identitytoken": "synthetic-identity"}, (None, None)),
    ])
    def test_helper_tokens_outrank_config_without_password_substitution(self, credentials, expected_pair):
        """All supported helper forms select one identity ahead of exact auths."""
        config = _auth_config(REGISTRY, "config-user", "config-password")
        config["credsStore"] = "selected"
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=credentials) as get,
        ):
            result = resolve_auth_credentials(REGISTRY, docker_config_path="synthetic.json")
        assert result.identity_token == "synthetic-identity"
        assert (result.username, result.password) == expected_pair
        load.assert_called_once_with("synthetic.json")
        get.assert_called_once_with(store="selected", registry=REGISTRY)
        assert repr(result) == "RegistryCredentials()"

    @pytest.mark.parametrize("source", ["config", "helper"])
    @pytest.mark.parametrize("with_pair", [False, True])
    def test_legacy_projection_rejects_every_token_bearing_snapshot(self, source, with_pair, caplog):
        """Tuple consumers get migration guidance, never token-as-password or anonymity."""
        entry = {"identitytoken": "synthetic-identity"}
        helper = {"IdentityToken": "synthetic-identity"}
        if with_pair:
            entry["auth"] = _b64("private-user", "private-password")
            helper.update(Username="private-user", Secret="private-password")
        config = {"auths": {REGISTRY: entry}}
        if source == "helper":
            config["credsStore"] = "selected"
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=helper),
            pytest.raises(AuthError) as caught,
        ):
            resolve_credentials(REGISTRY)
        assert str(caught.value) == (
            "Stored credentials include an identity token; use resolve_auth_credentials, "
            "or supply explicit username/password for auth login"
        )
        assert all(value not in str(caught.value) + caplog.text for value in (
            "synthetic-identity", "private-user", "private-password",
        ))

    @pytest.mark.parametrize("registry", [REGISTRY, "docker.io"])
    @pytest.mark.parametrize("source", ["config", "helper"])
    @pytest.mark.parametrize("value", [None, 3, False, [], {"private": "synthetic-identity"}])
    def test_invalid_stored_tokens_never_fall_back(self, registry, source, value, caplog):
        """Null/non-string declarations fail before password decoding or alias fallback."""
        config = _auth_config(registry, "fallback-user", "fallback-password")
        helper = {"Username": "helper-user", "Secret": "helper-password", "IdentityToken": value}
        if source == "helper":
            config["credsStore"] = "selected"
        else:
            config["auths"][registry]["identitytoken"] = value
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=helper),
            patch("regshape.libs.auth.credentials._get_auth_from_config") as decode,
            pytest.raises(IdentityTokenError) as caught,
        ):
            resolve_auth_credentials(registry)
        decode.assert_not_called()
        assert all(value not in str(caught.value) + caplog.text for value in (
            "synthetic-identity", "fallback-user", "fallback-password", "helper-password",
        ))

    @pytest.mark.parametrize("registry", [REGISTRY, "docker.io"])
    @pytest.mark.parametrize("helper", [
        {"Username": None, "IdentityToken": None},
        {"Username": None, "IdentityToken": "synthetic-identity"},
        {"Username": "<token>", "Secret": None},
        {"IdentityToken": "synthetic-identity", "identitytoken": "conflicting-identity"},
    ])
    def test_actual_helper_identity_errors_escape_io_fallback(self, registry, helper):
        """The real helper boundary preserves the subtype before non-Hub fallback."""
        config = _auth_config(registry, "fallback", "password")
        config["credsStore"] = "selected"
        process = MagicMock(returncode=0)
        process.communicate.return_value = (json.dumps(helper).encode(), b"")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.dockercredstore.Popen", return_value=process),
            patch("regshape.libs.auth.credentials._get_auth_from_config") as decode,
            pytest.raises(IdentityTokenError),
        ):
            resolve_auth_credentials(registry)
        decode.assert_not_called()
        process.communicate.assert_called_once_with(input=registry.encode())

    @pytest.mark.parametrize("helper", [
        {"Username": "<token>"}, {"Username": "<token>", "Secret": ""},
        {"IdentityToken": ""}, {"identitytoken": ""},
    ])
    def test_empty_helper_tokens_are_logged_empty_results(self, helper, caplog):
        """Empty token forms permit ordinary config fallback, never a sentinel pair."""
        config = _auth_config(REGISTRY, "config-user", "config-password")
        config["credsStore"] = "selected"
        caplog.set_level("DEBUG", logger="regshape.libs.auth.credentials")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=helper),
        ):
            result = resolve_auth_credentials(REGISTRY)
        assert (result.username, result.password, result.identity_token) == ("config-user", "config-password", None)
        assert "returned empty credentials" in caplog.text

    def test_empty_config_token_and_real_helper_pair_keep_legacy_behavior(self):
        """Empty identity declarations remain absent, preserving password/anonymous tuples."""
        config = {"auths": {REGISTRY: {"identitytoken": "", "auth": _b64("user", "password")}}}
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config):
            assert resolve_credentials(REGISTRY) == ("user", "password")
            config["auths"][REGISTRY].pop("auth")
            assert resolve_credentials(REGISTRY) == (None, None)
            config["credsStore"] = "selected"
            with patch("regshape.libs.auth.credentials.dockercredstore.get",
                       return_value={"Username": "user", "Secret": "password", "IdentityToken": ""}):
                assert resolve_credentials(REGISTRY) == ("user", "password")

    @pytest.mark.parametrize("explicit", [("explicit-user", ""), ("", "explicit-password")])
    def test_complete_explicit_pair_bypasses_invalid_storage(self, explicit):
        """Existing empty-string pair semantics outrank even malformed stored identity."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            result = resolve_auth_credentials(REGISTRY, *explicit)
            assert (result.username, result.password, result.identity_token) == (*explicit, None)
            assert resolve_credentials(REGISTRY, *explicit) == explicit
        load.assert_not_called()
        get.assert_not_called()

    @pytest.mark.parametrize("explicit", [("explicit-user", None), (None, "explicit-password")])
    def test_partial_pair_does_not_merge_with_stored_token(self, explicit):
        """Partial explicit identity is discarded; only the stored token is selected."""
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value={"auths": {REGISTRY: {"identitytoken": "stored-identity"}}}):
            result = resolve_auth_credentials(REGISTRY, *explicit)
        assert (result.username, result.password, result.identity_token) == (None, None, "stored-identity")

    def test_explicit_identity_bypasses_storage(self):
        """An opaque explicit identity becomes the sole material without store I/O."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            result = resolve_auth_credentials(REGISTRY, identity_token="synthetic-identity")
        assert (result.username, result.password, result.identity_token) == (None, None, "synthetic-identity")
        load.assert_not_called()
        get.assert_not_called()

    @pytest.mark.parametrize("options", [
        {"identity_token": ""}, {"identity_token": False}, {"identity_token": 3},
        {"identity_token": []}, {"identity_token": {"private": "synthetic-identity"}},
        {"identity_token": "synthetic-identity", "username": ""},
        {"identity_token": "synthetic-identity", "password": ""},
        {"identity_token": "synthetic-identity", "username": "user", "password": "password"},
    ])
    def test_invalid_or_mixed_explicit_identity_rejected_before_io(self, options, caplog):
        """Invalid explicit tokens never silently fall through to storage."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
            pytest.raises(IdentityTokenError) as caught,
        ):
            resolve_auth_credentials(REGISTRY, **options)
        load.assert_not_called()
        get.assert_not_called()
        assert "synthetic-identity" not in str(caught.value) + caplog.text

    @pytest.mark.parametrize("registry,keys", HUB_CASES)
    @pytest.mark.parametrize("source", ["auths", "helper"])
    def test_hub_identity_alias_bounds_and_exact_only_mode(self, registry, keys, source):
        """A late token key is found without merging fields or expanding exact-only reads."""
        config = {"auths": {keys[-1]: {"identitytoken": "alias-identity"}}}
        if source == "helper":
            config["credHelpers"] = {keys[-1]: "selected"}
            config["auths"][registry] = {"auth": _b64("config-user", "config-password")}
        outcomes = [CredentialNotFoundError("missing")] * (len(keys) - 1) + [
            {"Username": "<token>", "Secret": "alias-identity"},
        ]
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=outcomes) as get,
        ):
            result = resolve_auth_credentials(registry, docker_config_path="synthetic.json")
        assert (result.username, result.password, result.identity_token) == (None, None, "alias-identity")
        load.assert_called_once_with("synthetic.json")
        assert get.call_args_list == ([call(store="selected", registry=key) for key in keys] if source == "helper" else [])
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config):
            result = resolve_auth_credentials(registry, use_aliases=False)
        assert result.identity_token is None

    @pytest.mark.parametrize("source", ["auths", "helper"])
    def test_earlier_password_pair_beats_later_alias_token(self, source):
        """Token preference is within a source/key, not across later identities."""
        config = _auth_config("docker.io", "first-user", "first-password")
        config["auths"]["index.docker.io"] = {"identitytoken": "later-identity"}
        if source == "helper":
            config["credsStore"] = "selected"
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=[
                {"Username": "first-user", "Secret": "first-password"},
                {"IdentityToken": "later-identity"},
            ]) as get,
        ):
            result = resolve_auth_credentials("docker.io")
        assert (result.username, result.password, result.identity_token) == ("first-user", "first-password", None)
        assert get.call_count == (1 if source == "helper" else 0)

    @pytest.mark.parametrize("registry", [REGISTRY, "docker.io:443", "docker.io.", "auth.docker.io"])
    def test_non_hub_token_lookup_is_exact(self, registry):
        """Docker-looking non-Hub keys never discover a different key's token."""
        config = {"auths": {"index.docker.io": {"identitytoken": "alias-identity"}}}
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config):
            result = resolve_auth_credentials(registry)
            assert (result.username, result.password, result.identity_token) == (None, None, None)
            config["auths"][registry] = {"identitytoken": "exact-identity"}
            assert resolve_auth_credentials(registry).identity_token == "exact-identity"

    @pytest.mark.parametrize("source", ["auths", "helper"])
    def test_resolution_is_read_only_and_snapshot_is_stable(self, source, tmp_path):
        """Real config resolution cannot verify/refresh/store or reread the returned snapshot."""
        config = {"auths": {REGISTRY: {"identitytoken": "stored-identity"}}}
        if source == "helper":
            config["credsStore"] = "selected"
        config_path = tmp_path / "config.json"
        original = json.dumps(config).encode()
        config_path.write_bytes(original)
        helper = {"IdentityToken": "stored-identity"}
        with (
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=helper),
            patch("regshape.libs.auth.credentials.store_credentials") as store,
            patch("regshape.libs.auth.credentials.erase_credentials") as erase,
            patch("regshape.libs.auth.credentials.verify_credentials") as verify,
            patch("requests.request") as request,
            patch("regshape.libs.auth.registryauth.http_request") as exchange,
        ):
            result = resolve_auth_credentials(REGISTRY, docker_config_path=str(config_path))
        helper["IdentityToken"] = "replacement"
        assert result.identity_token == "stored-identity"
        assert config_path.read_bytes() == original
        for operation in (store, erase, verify, request, exchange):
            operation.assert_not_called()


class TestResolveHubCredentials:
    """Verify bounded source/key lookup and faults without real config or helpers."""

    @pytest.mark.parametrize("registry,keys", HUB_CASES)
    @pytest.mark.parametrize("source", ["auths", "helper"])
    def test_exact_only_never_selects_an_alias(self, registry, keys, source):
        """Exact-only resolution ignores alias credentials and alias helper selection."""
        config = _auth_config(keys[1], "alias-user", "alias-password")
        if source == "helper":
            config["credHelpers"] = {keys[1]: "alias-helper"}
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            assert resolve_credentials(registry, None, None, "synthetic.json", use_aliases=False) == (None, None)
            config["auths"][registry] = {"auth": _b64("exact", "token")}
            assert resolve_credentials(registry, docker_config_path="synthetic.json", use_aliases=False) == ("exact", "token")
        assert load.call_args_list == [call("synthetic.json"), call("synthetic.json")]
        get.assert_not_called()

    @pytest.mark.parametrize("source", ["override", "global"])
    @pytest.mark.parametrize("outcome", ["found", "miss", "fault"])
    def test_exact_only_helper_keeps_hub_fault_policy(self, source, outcome):
        """One exact-key probe uses its own helper and only genuine misses permit auths."""
        config = _auth_config("docker.io", "auths", "token")
        config["credHelpers"] = {"index.docker.io": "alias-helper"}
        config.update({"credsStore": "exact-helper"} if source == "global" else
                      {"credHelpers": {"docker.io": "exact-helper", "index.docker.io": "alias-helper"}})
        error = AuthError("helper failed", "sanitized fault")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            if outcome == "found":
                get.return_value = {"Username": "helper", "Secret": "token"}
            else:
                get.side_effect = CredentialNotFoundError("missing") if outcome == "miss" else error
            if outcome == "fault":
                with pytest.raises(AuthError) as caught:
                    resolve_credentials("docker.io", use_aliases=False)
                assert caught.value is error
            else:
                assert resolve_credentials("docker.io", use_aliases=False) == (
                    "helper" if outcome == "found" else "auths", "token",
                )
        get.assert_called_once_with(store="exact-helper", registry="docker.io")

    @pytest.mark.parametrize("use_aliases", [False, True])
    @pytest.mark.parametrize("registry", ["docker.io", REGISTRY])
    def test_alias_mode_preserves_explicit_positional_bypass(self, use_aliases, registry):
        """Both modes accept all existing positional arguments and bypass config for a pair."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            assert resolve_credentials(registry, "entered", "", "synthetic.json", use_aliases=use_aliases) == ("entered", "")
        load.assert_not_called()
        get.assert_not_called()

    @pytest.mark.parametrize("registry,keys,stored_key", [
        (registry, keys, key) for registry, keys in HUB_CASES for key in keys
    ])
    @pytest.mark.parametrize("source", ["auths", "helper", "global"])
    def test_source_key_matrix(self, registry, keys, stored_key, source):
        """Every accepted input finds every supported key; helpers outrank exact auths."""
        config = _auth_config(stored_key, "stored-user", "stored:password")
        if source != "auths":
            config = _auth_config(registry, "auths-user", "auths-password")
            config.update(
                {"credHelpers": {keys[-1]: "selected"}} if source == "helper"
                else {"credsStore": "selected"}
            )

        def helper_lookup(*, store, registry):
            """Return a synthetic pair only at its key; all other probes are typed misses."""
            if registry == stored_key:
                return {"Username": "stored-user", "Secret": "stored:password"}
            raise CredentialNotFoundError("missing")

        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=helper_lookup) as get,
        ):
            assert resolve_credentials(registry, docker_config_path="synthetic.json") == ("stored-user", "stored:password")
        load.assert_called_once_with("synthetic.json")
        if source == "auths":
            get.assert_not_called()
        else:
            assert get.call_args_list == [
                call(store="selected", registry=key) for key in keys[:keys.index(stored_key) + 1]
            ]

    @pytest.mark.parametrize("registry,keys", HUB_CASES)
    @pytest.mark.parametrize("selected_index", [0, 1, 2])
    def test_one_override_helper_and_auths_order(self, registry, keys, selected_index):
        """First nonempty alias override wins globally; all misses then prefer exact auths."""
        helpers = {key: (f"helper-{index}" if index >= selected_index else "")
                   for index, key in enumerate(keys)}
        config = {"credHelpers": helpers, "credsStore": "global", "auths": {
            key: {"auth": _b64(key, "stored-password")} for key in keys
        }}
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get",
                  side_effect=CredentialNotFoundError("missing")) as get,
        ):
            assert resolve_credentials(registry) == (registry, "stored-password")
        assert get.call_args_list == [call(store=f"helper-{selected_index}", registry=key) for key in keys]
        load.assert_called_once_with(None)

    @pytest.mark.parametrize("credentials", [{}, {"Username": "alice"}, {"Username": "", "Secret": "token"}])
    def test_empty_helper_results_are_logged_then_fall_back(self, credentials, caplog):
        """Compatible empty pairs are observable and can fall through to aliased auths."""
        config = _auth_config("https://index.docker.io/v1/", "stored", "password")
        config["credsStore"] = "selected"
        caplog.set_level("DEBUG", logger="regshape.libs.auth.credentials")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", return_value=credentials) as get,
        ):
            assert resolve_credentials("docker.io") == ("stored", "password")
        assert get.call_count == 4
        assert "returned empty credentials" in caplog.text

    @pytest.mark.parametrize("prior_misses", [0, 2])
    def test_fault_does_not_switch_helper_or_decode_auths(self, prior_misses):
        """A Hub fault propagates immediately, even when another source has credentials."""
        config = _auth_config("docker.io", "stored", "password")
        config.update({"credHelpers": {"index.docker.io": "selected"}, "credsStore": "global"})
        error = AuthError("helper failed", "sanitized fault")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get",
                  side_effect=[CredentialNotFoundError("missing")] * prior_misses + [error]) as get,
            patch("regshape.libs.auth.credentials._get_auth_from_config") as decode,
            pytest.raises(AuthError) as caught,
        ):
            resolve_credentials("docker.io")
        assert caught.value is error
        assert get.call_args_list == [
            call(store="selected", registry=key) for key in HUB_CASES[0][1][:prior_misses + 1]
        ]
        decode.assert_not_called()

    @pytest.mark.parametrize("config", [None, {}, {"credsStore": "selected"}])
    def test_anonymous_after_exhausting_supported_sources(self, config):
        """Missing config or exhausted typed helper misses return anonymous after one config load."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get",
                  side_effect=CredentialNotFoundError("missing")) as get,
        ):
            assert resolve_credentials("docker.io") == (None, None)
        load.assert_called_once_with(None)
        assert get.call_count == (4 if config else 0)

    @pytest.mark.parametrize("registry", ["docker.io", REGISTRY])
    def test_invalid_helper_name_preserves_resolution_boundary(self, registry):
        """A NUL-bearing helper suffix fails sanitized; only non-Hub may use exact auths."""
        config = _auth_config(registry, "stored-user", "stored-password")
        config["credsStore"] = "desktop\x00"
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config):
            if registry == "docker.io":
                with pytest.raises(AuthError, match="credential helper execution failed"):
                    resolve_credentials(registry)
            else:
                assert resolve_credentials(registry) == ("stored-user", "stored-password")

    @pytest.mark.parametrize("registry,keys", HUB_CASES)
    def test_complete_explicit_pair_bypasses_all_store_access(self, registry, keys):
        """Explicit credentials, including empty strings, bypass configuration and helpers."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        ):
            assert resolve_credentials(registry, "explicit", "") == ("explicit", "")
        load.assert_not_called()
        get.assert_not_called()

    @pytest.mark.parametrize("explicit", [("explicit", None), (None, "explicit")])
    def test_partial_explicit_pair_is_not_merged(self, explicit):
        """Partial input retains stored-pair or anonymous semantics, never mixed identities."""
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=_auth_config("index.docker.io", "stored", "password")):
            assert resolve_credentials("docker.io", *explicit) == ("stored", "password")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=None) as load:
            assert resolve_credentials("docker.io", *explicit) == (None, None)
        load.assert_called_once_with(None)

    def test_invalid_auth_entry_retains_logged_decoder_fallback(self, caplog):
        """Existing invalid-Base64 diagnostics allow the next alias to supply direct fields."""
        config = {"auths": {
            "docker.io": {"auth": "!!!not-valid-base64!!!"},
            "https://index.docker.io/v1/": {"Username": "stored", "Secret": "password"},
        }}
        caplog.set_level("DEBUG", logger="regshape.libs.auth.credentials")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config):
            assert resolve_credentials("docker.io") == ("stored", "password")
        assert "Failed to decode auth entry" in caplog.text

    @pytest.mark.parametrize("use_aliases", [False, True])
    @pytest.mark.parametrize("registry", [
        REGISTRY, "docker.io:443", "index.docker.io:5000", "docker.io.", "docker.io.example",
        "auth.docker.io", " docker.io", "docker.io/", "user@docker.io", "doc\u212aer.io",
        "https://index.docker.io/v1/",
    ])
    def test_non_hub_exact_key_and_logged_fault_fallback(self, registry, caplog, use_aliases):
        """Both modes keep exact-only non-Hub lookup and the original logged fault policy."""
        config = _auth_config("index.docker.io", "alias-user", "alias-password")
        config["credHelpers"] = {"index.docker.io": "alias-helper", registry: "exact-helper"}
        config["auths"][registry] = {"auth": _b64("exact-user", "exact-password")}
        caplog.set_level("DEBUG", logger="regshape.libs.auth.credentials")
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=AuthError("sanitized fault")) as get,
        ):
            assert resolve_credentials(registry, use_aliases=use_aliases) == ("exact-user", "exact-password")
            del config["auths"][registry]
            assert resolve_credentials(registry, use_aliases=use_aliases) == (None, None)
        assert get.call_args_list == [call(store="exact-helper", registry=registry)] * 2
        assert "Credential helper lookup failed" in caplog.text


# ===========================================================================
# TestGetAuthFromConfig
# ===========================================================================

class TestGetAuthFromConfig:

    def test_returns_none_for_unknown_registry(self):
        config = _auth_config("other.registry.io", "u", "p")
        assert _get_auth_from_config(REGISTRY, config) is None

    def test_decodes_base64_auth(self):
        config = _auth_config(REGISTRY, "user", "pass")
        result = _get_auth_from_config(REGISTRY, config)
        assert result == ("user", "pass")

    def test_handles_direct_username_password_fields(self):
        config = {"auths": {REGISTRY: {"username": "u2", "password": "p2"}}}
        result = _get_auth_from_config(REGISTRY, config)
        assert result == ("u2", "p2")

    def test_returns_none_for_empty_entry(self):
        config = {"auths": {REGISTRY: {}}}
        assert _get_auth_from_config(REGISTRY, config) is None

    def test_returns_none_for_invalid_base64(self):
        config = {"auths": {REGISTRY: {"auth": "!!!not-valid-base64!!!"}}}
        assert _get_auth_from_config(REGISTRY, config) is None


# ===========================================================================
# TestGetCredHelper
# ===========================================================================

class TestGetCredHelper:

    def test_returns_helper_name(self):
        config = _cred_helper_config(REGISTRY, "ecr-login")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config):
            assert _get_cred_helper(REGISTRY) == "ecr-login"

    def test_returns_none_when_not_configured(self):
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value={}):
            assert _get_cred_helper(REGISTRY) is None

    def test_returns_none_when_config_missing(self):
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None):
            assert _get_cred_helper(REGISTRY) is None

    def test_falls_back_to_credsStore(self):
        """When credHelpers has no entry, credsStore is used as fallback."""
        config = {"credsStore": "desktop", "credHelpers": {"other.io": "ecr-login"}}
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config):
            assert _get_cred_helper(REGISTRY) == "desktop"

    def test_credHelpers_takes_priority_over_credsStore(self):
        """Per-registry credHelpers entry wins over global credsStore."""
        config = {"credsStore": "desktop", "credHelpers": {REGISTRY: "ecr-login"}}
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config):
            assert _get_cred_helper(REGISTRY) == "ecr-login"

    def test_credsStore_empty_string_returns_none(self):
        """An empty credsStore value should be treated as absent."""
        config = {"credsStore": ""}
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config):
            assert _get_cred_helper(REGISTRY) is None


# ===========================================================================
# TestStoreCredentials
# ===========================================================================

class TestStoreCredentials:

    def test_uses_cred_helper_when_configured(self):
        config = _cred_helper_config(REGISTRY, "desktop")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockercredstore.store") as mock_store:
            store_credentials(REGISTRY, "alice", "secret")
            mock_store.assert_called_once_with(
                store="desktop",
                registry=REGISTRY,
                credentials={"Username": "alice", "Secret": "secret"},
            )

    def test_writes_to_config_file_when_no_helper(self):
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump({}, f)
            config_path = f.name

        try:
            with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                       return_value={}), \
                 patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                       return_value=config_path):
                store_credentials(REGISTRY, "bob", "tok123",
                                  docker_config_path=config_path)

            with open(config_path) as f:
                stored = json.load(f)

            assert REGISTRY in stored.get("auths", {})
            auth_b64 = stored["auths"][REGISTRY]["auth"]
            decoded = base64.b64decode(auth_b64).decode()
            assert decoded == "bob:tok123"
        finally:
            os.unlink(config_path)

    def test_creates_config_file_if_not_exists(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            config_path = os.path.join(tmpdir, ".docker", "config.json")
            with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                       return_value=None), \
                 patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                       return_value=None), \
                 patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                       return_value=tmpdir), \
                 patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                       os.path.join(".docker", "config.json")):
                store_credentials(REGISTRY, "carol", "pw")

            assert os.path.exists(config_path)
            with open(config_path) as f:
                stored = json.load(f)
            assert REGISTRY in stored.get("auths", {})


# ===========================================================================
# TestEraseCredentials
# ===========================================================================

class TestEraseCredentials:

    def test_uses_cred_helper_when_configured(self):
        config = _cred_helper_config(REGISTRY, "desktop")
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockercredstore.erase") as mock_erase:
            result = erase_credentials(REGISTRY)
            mock_erase.assert_called_once_with(store="desktop", registry=REGISTRY)
            assert result is True

    def test_removes_entry_from_config_file(self):
        initial = _auth_config(REGISTRY, "dave", "pw")
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(initial, f)
            config_path = f.name

        try:
            with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                       return_value=initial), \
                 patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                       return_value=config_path):
                result = erase_credentials(REGISTRY, docker_config_path=config_path)

            assert result is True
            with open(config_path) as f:
                stored = json.load(f)
            assert REGISTRY not in stored.get("auths", {})
        finally:
            os.unlink(config_path)

    def test_returns_false_when_no_credentials_stored(self):
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value={}), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value="/some/path"):
            result = erase_credentials(REGISTRY)
            assert result is False

    def test_returns_false_when_config_not_found(self):
        with patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None):
            result = erase_credentials(REGISTRY)
            assert result is False


# ===========================================================================
# TestAuthLoginCommand
# ===========================================================================

BEARER_CHALLENGE = (
    'Bearer realm="https://auth.example.com/token",service="registry.example.com"'
)


class TestAuthLoginCommand:
    """CLI-level tests using click.testing.CliRunner."""

    def _runner(self):
        return CliRunner()

    def test_login_success_plain_text(self):
        """Successful login prints 'Login succeeded.' in plain mode."""
        ok_resp = _make_response(200)
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                   return_value="/tmp"), \
             patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                   os.path.join(".docker", "config.json")), \
             patch("requests.request", return_value=ok_resp), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "-p", "secret"],
            )
        assert result.exit_code == 0, result.output
        assert "Login succeeded." in result.output

    def test_login_bearer_challenge_cycle(self):
        """login completes successfully after a 401 Bearer challenge."""
        challenge_resp = _make_response(401, www_auth=BEARER_CHALLENGE)
        ok_after_token = _make_response(200)
        token_resp = MagicMock()
        token_resp.status_code = 200
        token_resp.text = json.dumps({"token": "abc123"})

        def fake_registry_request(method, url, **kwargs):
            if kwargs.get("headers", {}).get("Authorization"):
                return ok_after_token
            return challenge_resp

        def fake_token_get(url, **kwargs):
            return token_resp

        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                   return_value="/tmp"), \
             patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                   os.path.join(".docker", "config.json")), \
             patch("requests.request", side_effect=fake_registry_request), \
             patch("regshape.libs.auth.registryauth.http_request", side_effect=fake_token_get), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "-p", "secret"],
            )
        assert result.exit_code == 0, result.output
        assert "Login succeeded." in result.output

    def test_login_wrong_credentials(self):
        """Wrong credentials result in exit code 1 and an error message."""
        challenge_resp = _make_response(401, www_auth=BEARER_CHALLENGE)
        unauthorized_retry = _make_response(401)
        token_resp = MagicMock()
        token_resp.status_code = 200
        token_resp.text = json.dumps({"token": "bad-token"})

        def fake_registry_request(method, url, **kwargs):
            return challenge_resp if not kwargs.get("headers") else unauthorized_retry

        def fake_token_get(url, **kwargs):
            return token_resp

        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("requests.request", side_effect=fake_registry_request), \
             patch("regshape.libs.auth.registryauth.http_request", side_effect=fake_token_get):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "-p", "wrong"],
            )
        assert result.exit_code == 1

    def test_login_connection_error(self):
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("requests.request",
                   side_effect=requests.exceptions.ConnectionError("refused")):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "u", "-p", "p"],
            )
        assert result.exit_code == 1

    def test_login_password_stdin(self):
        """Password can be supplied via --password-stdin."""
        ok_resp = _make_response(200)
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                   return_value="/tmp"), \
             patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                   os.path.join(".docker", "config.json")), \
             patch("requests.request", return_value=ok_resp), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "--password-stdin"],
                input="secret\n",
            )
        assert result.exit_code == 0, result.output
        assert "Login succeeded." in result.output

    def test_login_password_and_stdin_mutually_exclusive(self):
        """Supplying both --password and --password-stdin is an error."""
        result = self._runner().invoke(
            regshape,
            ["auth", "login", "-r", REGISTRY, "-u", "alice",
             "-p", "secret", "--password-stdin"],
            input="token\n",
        )
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output

    def test_login_insecure_uses_http(self):
        """--insecure causes _verify_credentials to use http:// scheme."""
        ok_resp = _make_response(200)
        captured_urls = []

        def fake_request(method, url, **kwargs):
            captured_urls.append(url)
            return ok_resp

        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                   return_value="/tmp"), \
             patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                   os.path.join(".docker", "config.json")), \
             patch("requests.request", side_effect=fake_request), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["--insecure", "auth", "login", "-r", REGISTRY, "-u", "u", "-p", "p"],
            )
        assert result.exit_code == 0, result.output
        assert captured_urls[0].startswith("http://"), (
            f"Expected http:// scheme, got: {captured_urls[0]}"
        )

    def test_login_uses_stored_credentials(self):
        """login resolves stored credentials when flags are omitted."""
        config = _auth_config(REGISTRY, "stored_user", "stored_pass")
        ok_resp = _make_response(200)
        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=config), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value="/tmp/config.json"), \
             patch("requests.request", return_value=ok_resp), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY],
            )
        assert result.exit_code == 0, result.output
        assert "Login succeeded." in result.output

    @pytest.mark.parametrize("registry", [REGISTRY, "docker.io"])
    @pytest.mark.parametrize("source", ["auths", "helper"])
    @pytest.mark.parametrize("flags", [[], ["-u", "partial-user"]])
    def test_token_bearing_login_fails_before_prompts_or_writes(self, registry, source, flags):
        """Tuple-only login reports explicit recovery instead of discarding a token to prompt."""
        config = {"auths": {registry: {"identitytoken": "private-identity"}}}
        if source == "helper":
            config["credsStore"] = "selected"
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get",
                  return_value={"Username": "<token>", "Secret": "private-identity"}),
            patch("regshape.cli.auth.click.prompt") as prompt,
            patch("regshape.cli.auth.registry_login") as login,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
        ):
            result = self._runner().invoke(regshape, ["auth", "login", "-r", registry, *flags])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            f"Error [{registry}]: Stored credentials include an identity token; use resolve_auth_credentials, "
            "or supply explicit username/password for auth login\n"
        )
        assert "private-identity" not in result.output
        prompt.assert_not_called()
        login.assert_not_called()
        store.assert_not_called()

    def test_explicit_password_stdin_login_recovers_from_stored_token(self):
        """A complete explicit pair intentionally bypasses stored-token lookup and is persisted."""
        config = {"auths": {REGISTRY: {"identitytoken": "private-identity"}}}
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
            patch("regshape.libs.auth.credentials.verify_credentials") as verify,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
        ):
            result = self._runner().invoke(
                regshape, ["auth", "login", "-r", REGISTRY, "-u", "explicit-user", "--password-stdin"],
                input="explicit-password\n",
            )
        assert result.exit_code == 0, result.output
        get.assert_not_called()
        verify.assert_called_once_with(REGISTRY, "explicit-user", "explicit-password", insecure=False, timeout=10)
        store.assert_called_once_with(REGISTRY, "explicit-user", "explicit-password", docker_config_path=None)
        assert "private-identity" not in result.output

    @pytest.mark.parametrize("source", ["auths", "helper"])
    def test_hub_alias_only_login_prompts_without_copying(self, source):
        """Alias-only credentials never reach verification/storage when exact input is absent."""
        alias = "https://index.docker.io/v1/"
        config = _auth_config(alias, "historical-user", "historical-token")
        if source == "helper":
            config["credsStore"] = "selected"
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.dockercredstore.get",
                  side_effect=CredentialNotFoundError("missing")) as get,
            patch("regshape.cli.auth.registry_login") as login,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
        ):
            result = self._runner().invoke(regshape, ["auth", "login", "-r", "docker.io"], input="")
        assert result.exit_code == 1
        assert "Username for docker.io" in result.output
        assert "historical" not in result.output
        assert "Login succeeded" not in result.output
        if source == "helper":
            get.assert_called_once_with(store="selected", registry="docker.io")
        else:
            get.assert_not_called()
        login.assert_not_called()
        store.assert_not_called()

    @pytest.mark.parametrize("input_mode", ["explicit", "prompt", "stored"])
    def test_hub_login_intentionally_stores_only_exact_key_input(self, input_mode):
        """Entered or exact-key stored pairs, not historical aliases, reach library persistence."""
        config = _auth_config("https://index.docker.io/v1/", "historical", "historical-token")
        if input_mode == "stored":
            config["auths"]["docker.io"] = {"auth": _b64("selected", "selected-token")}
        flags = ["-u", "selected", "-p", "selected-token"] if input_mode == "explicit" else []
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.verify_credentials") as verify,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
        ):
            result = self._runner().invoke(
                regshape, ["auth", "login", "-r", "docker.io", *flags],
                input="selected\nselected-token\n" if input_mode == "prompt" else "",
            )
        assert result.exit_code == 0, result.output
        assert "historical" not in result.output and "selected-token" not in result.output
        verify.assert_called_once_with("docker.io", "selected", "selected-token", insecure=False, timeout=10)
        store.assert_called_once_with("docker.io", "selected", "selected-token", docker_config_path=None)

    def test_hub_login_explicit_input_cannot_bypass_helper_conflict(self):
        """Preflight conflicts render sanitized errors without verification or storage."""
        config = {"credHelpers": {"index.docker.io": "reader"}, "credsStore": "writer"}
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
            patch("regshape.libs.auth.credentials.verify_credentials") as verify,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
        ):
            result = self._runner().invoke(
                regshape, ["auth", "login", "-r", "docker.io", "-u", "entered", "-p", "private-token"],
            )
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr.startswith("Error [docker.io]: Login failed : Docker Hub reads and login storage")
        assert all(value not in result.output for value in ("entered", "private-token", "reader", "writer", "Login succeeded"))
        verify.assert_not_called()
        store.assert_not_called()

    @pytest.mark.parametrize("flags", [[], ["-u", "entered"], ["-u", "entered", "--password-stdin"]])
    def test_hub_helper_conflict_fails_before_credential_input(self, flags):
        """Interactive and stdin login reject conflicts before prompts, reads or lookup."""
        config = {"credHelpers": {"index.docker.io": "read-helper"}, "credsStore": "write-helper"}
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
            patch("regshape.cli.auth.click.prompt") as prompt,
            patch("regshape.cli.auth.click.get_text_stream") as stream,
            patch("regshape.cli.auth.resolve_credentials") as resolve,
            patch("regshape.cli.auth.registry_login") as login,
            patch("regshape.libs.auth.credentials.store_credentials") as store,
            patch("requests.request") as request,
        ):
            result = self._runner().invoke(
                regshape, ["auth", "login", "-r", "Docker.IO", "--docker-config", "synthetic.json", *flags],
            )
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            "Error [Docker.IO]: Login failed : Docker Hub reads and login storage select different credential "
            "helpers; add a credHelpers entry for 'Docker.IO' matching the Docker Hub helper, "
            "or remove the alias override in the selected Docker configuration\n"
        )
        assert all(value not in result.output for value in ("read-helper", "write-helper", "Login succeeded"))
        load.assert_called_once_with("synthetic.json")
        prompt.assert_not_called()
        stream.assert_not_called()
        resolve.assert_not_called()
        login.assert_not_called()
        store.assert_not_called()
        request.assert_not_called()

    def test_login_delegates_to_library(self):
        """The CLI forwards resolved input and connection/storage options to the SDK."""
        with patch("regshape.cli.auth.registry_login") as mock_login:
            result = self._runner().invoke(
                regshape,
                ["--insecure", "auth", "login", "-r", REGISTRY,
                 "-u", "alice", "--password-stdin", "--docker-config", "custom.json"],
                input="token\n",
            )

        assert result.exit_code == 0, result.output
        assert result.stdout == "Login succeeded.\n"
        mock_login.assert_called_once_with(
            REGISTRY, "alice", "token", insecure=True, docker_config_path="custom.json",
        )

    @pytest.mark.parametrize("status", [403, 500])
    def test_login_rejection_preserves_message(self, status):
        """Final registry rejection retains the existing stderr wording and exit code."""
        with patch("requests.request", return_value=_make_response(status)), \
             patch("regshape.libs.auth.credentials.store_credentials") as store:
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "-p", "wrong"],
            )

        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            f"Error [{REGISTRY}]: Login failed : "
            f"authentication rejected (status {status})\n"
        )
        store.assert_not_called()

    def test_login_storage_failure_preserves_message(self):
        """Storage errors keep their CLI-specific prefix after delegation to the SDK."""
        with patch("requests.request", return_value=_make_response(200)), \
             patch("regshape.libs.auth.credentials.store_credentials",
                   side_effect=AuthError("store failed", "helper unavailable")):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "-r", REGISTRY, "-u", "alice", "-p", "token"],
            )

        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            f"Error [{REGISTRY}]: Could not store credentials: "
            "store failed : helper unavailable\n"
        )


    def test_login_invalid_helper_name_uses_auth_error_rendering(self):
        """Invalid process arguments render code 1 before credential prompts or verification."""
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value={"credsStore": "desktop\x00"}),
            patch("regshape.cli.auth.registry_login") as login,
            patch("regshape.cli.auth.click.prompt") as prompt,
        ):
            result = self._runner().invoke(regshape, ["auth", "login", "-r", "docker.io"])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == "Error [docker.io]: Error while getting credentials : credential helper execution failed\n"
        login.assert_not_called()
        prompt.assert_not_called()

    @pytest.mark.parametrize("output,status", [
        (b"helper-sensitive-fixture", 1),
        (b'{"Secret":"helper-sensitive-fixture"', 0),
        (b'{"Username":42,"Secret":"helper-sensitive-fixture"}', 0),
    ])
    def test_login_resolution_fault_uses_auth_error_rendering(self, output, status):
        """Real helper-protocol faults render code 1 before prompting, verifying or storing."""
        process = MagicMock()
        process.communicate.return_value = (output, b"")
        process.returncode = status
        with (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value={"credsStore": "selected"}),
            patch("regshape.libs.auth.dockercredstore.Popen", return_value=process),
            patch("regshape.cli.auth.registry_login") as login,
            patch("regshape.cli.auth.click.prompt") as prompt,
        ):
            result = self._runner().invoke(regshape, ["auth", "login", "-r", "docker.io"])
        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr.startswith("Error [docker.io]: Error while getting credentials : credential helper")
        assert "helper-sensitive-fixture" not in result.output
        assert "Login succeeded" not in result.output
        login.assert_not_called()
        prompt.assert_not_called()


# ===========================================================================
# TestAuthLogoutCommand
# ===========================================================================

class TestAuthLogoutCommand:

    def _runner(self):
        return CliRunner()

    def test_logout_removes_credentials(self):
        """logout prints removal message when credentials exist."""
        with patch("regshape.cli.auth.erase_credentials",
                   return_value=True):
            result = self._runner().invoke(
                regshape,
                ["auth", "logout", "-r", REGISTRY],
            )
        assert result.exit_code == 0
        assert f"Removing login credentials for {REGISTRY}" in result.output

    def test_logout_not_logged_in(self):
        """logout prints informational message when no credentials stored."""
        with patch("regshape.cli.auth.erase_credentials",
                   return_value=False):
            result = self._runner().invoke(
                regshape,
                ["auth", "logout", "-r", REGISTRY],
            )
        assert result.exit_code == 0
        assert f"Not logged in to {REGISTRY}" in result.output

    def test_logout_error_exits_nonzero(self):
        """logout exits 1 when erasing credentials raises AuthError."""
        with patch("regshape.cli.auth.erase_credentials",
                   side_effect=AuthError("erase failed", "helper error")):
            result = self._runner().invoke(
                regshape,
                ["auth", "logout", "-r", REGISTRY],
            )
        assert result.exit_code == 1


# ===========================================================================
# TestAuthLoginTelemetry
# ===========================================================================

class TestAuthLoginTelemetry:
    """Verify that telemetry flags emit output to stderr and do not
    contaminate stdout (including structured --json output)."""

    def _runner(self):
        # Click 8.3+ separates stdout/stderr in Result automatically.
        # result.stdout (or result.output) = stdout only
        # result.stderr = stderr only
        return CliRunner()

    def _ok_patches(self):
        """Context managers that make a login call succeed without I/O."""
        return (
            patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                  return_value=None),
            patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                  return_value=None),
            patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                  return_value="/tmp"),
            patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                  os.path.join(".docker", "config.json")),
            patch("requests.request", return_value=_make_response(200)),
            patch("regshape.libs.auth.credentials.store_credentials"),
        )

    def test_time_scenarios_writes_to_stderr_not_stdout(self):
        """--time-scenarios emits telemetry block to stderr; stdout stays clean."""
        with contextlib.ExitStack() as stack:
            for p in self._ok_patches():
                stack.enter_context(p)
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "--time-scenarios",
                 "-r", REGISTRY, "-u", "alice", "-p", "s3cr3t"],
            )
        assert result.exit_code == 0, result.output
        assert "── telemetry" in result.stderr
        assert "auth login" in result.stderr
        assert "── telemetry" not in result.stdout

    def test_time_methods_writes_to_stderr_not_stdout(self):
        """--time-methods emits telemetry block to stderr; stdout stays clean."""
        with contextlib.ExitStack() as stack:
            for p in self._ok_patches():
                stack.enter_context(p)
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "--time-methods",
                 "-r", REGISTRY, "-u", "alice", "-p", "s3cr3t"],
            )
        assert result.exit_code == 0, result.output
        assert "── telemetry" in result.stderr
        assert "_verify_credentials" in result.stderr
        assert "── telemetry" not in result.stdout

    def test_debug_calls_writes_to_stderr_not_stdout(self):
        """--debug-calls emits curl -v style block to stderr; stdout stays clean."""
        with contextlib.ExitStack() as stack:
            for p in self._ok_patches():
                stack.enter_context(p)
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "--debug-calls",
                 "-r", REGISTRY, "-u", "alice", "-p", "s3cr3t"],
            )
        assert result.exit_code == 0, result.output
        assert "> GET" in result.stderr
        assert "< HTTP/1.1" in result.stderr
        assert "> GET" not in result.stdout

    def test_debug_calls_redacts_authorization_header(self):
        """--debug-calls never logs the raw Bearer token or password."""
        challenge_resp = _make_response(401, www_auth=BEARER_CHALLENGE)
        ok_resp = _make_response(200)
        token_resp = MagicMock()
        token_resp.status_code = 200
        token_resp.text = json.dumps({"token": "super-secret-token"})

        def fake_registry_request(method, url, **kwargs):
            if kwargs.get("headers", {}).get("Authorization"):
                return ok_resp
            return challenge_resp

        def fake_token_get(url, **kwargs):
            return token_resp

        with patch("regshape.libs.auth.credentials.dockerconfig.load_config",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.get_config_file",
                   return_value=None), \
             patch("regshape.libs.auth.credentials.dockerconfig.home_dir",
                   return_value="/tmp"), \
             patch("regshape.libs.auth.credentials.dockerconfig.DOCKER_CONFIG_FILENAME",
                   os.path.join(".docker", "config.json")), \
             patch("requests.request", side_effect=fake_registry_request), \
             patch("regshape.libs.auth.registryauth.http_request", side_effect=fake_token_get), \
             patch("regshape.libs.auth.credentials.store_credentials"):
            result = self._runner().invoke(
                regshape,
                ["auth", "login", "--debug-calls",
                 "-r", REGISTRY, "-u", "alice", "-p", "mypassword"],
            )
        assert result.exit_code == 0, result.output
        assert "mypassword" not in result.stderr
        assert "super-secret-token" not in result.stderr
        assert "<redacted>" in result.stderr
        assert "> GET" in result.stderr


@pytest.mark.parametrize("registry", ["docker.io", "Docker.IO"])
@pytest.mark.parametrize("helper", [None, "global"])
def test_hub_helper_mutations_remain_exact_only(registry, helper, tmp_path):
    """Aliased helper overrides never select write/erase helpers or mutate alias auths."""
    alias = "https://index.docker.io/v1/"
    config = _auth_config(alias, "alias-user", "alias-password")
    config["credHelpers"] = {alias: "alias-helper"}
    if helper:
        config["credsStore"] = helper
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    with (
        patch("regshape.libs.auth.credentials.dockercredstore.store") as store,
        patch("regshape.libs.auth.credentials.dockercredstore.erase") as erase,
    ):
        assert _get_cred_helper(registry, str(config_path)) == helper
        store_credentials(registry, "exact-user", "exact-password", str(config_path))
        stored_config = json.loads(config_path.read_text())
        assert stored_config["auths"][alias] == config["auths"][alias]
        assert erase_credentials(registry, str(config_path)) is True
    if helper:
        store.assert_called_once_with(store=helper, registry=registry,
                                      credentials={"Username": "exact-user", "Secret": "exact-password"})
        erase.assert_called_once_with(store=helper, registry=registry)
        assert stored_config == config
    else:
        store.assert_not_called()
        erase.assert_not_called()
        assert stored_config["auths"][registry] == {"auth": _b64("exact-user", "exact-password")}
    assert json.loads(config_path.read_text()) == config
