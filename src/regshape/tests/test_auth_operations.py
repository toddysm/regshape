"""Verify SDK authentication outcomes, configuration and persistence ordering."""

import base64
import json
from unittest.mock import MagicMock, call, patch

import pytest
import requests

from regshape.libs.auth import login, validate_login_configuration, verify_credentials
from regshape.libs.auth.credentials import resolve_credentials
from regshape.libs.errors import (
    AuthError,
    CredentialNotFoundError,
    CredentialStoreError,
)

REGISTRY = "registry.example.com"


@pytest.mark.parametrize("operation", [verify_credentials, login])
@pytest.mark.parametrize("registry", [REGISTRY, "docker.io"])
@pytest.mark.parametrize(
    ("username", "password"), [(None, None), (None, "token"), ("alice", None)]
)
def test_missing_credentials_rejected_before_io(
    operation, registry, username, password, tmp_path
):
    """Missing explicit credentials cannot resolve or overwrite stored credentials."""
    config_path = tmp_path / "config.json"
    original_config = json.dumps({"auths": {REGISTRY: {"auth": "Z29vZDpzZWNyZXQ="}}})
    config_path.write_text(original_config)
    options = {"docker_config_path": str(config_path)} if operation is login else {}

    with (
        patch("regshape.libs.transport.client.RegistryClient") as factory,
        patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
        pytest.raises(AuthError, match="username and password must not be None"),
    ):
        operation(registry, username, password, **options)

    factory.assert_not_called()
    load.assert_not_called()
    store.assert_not_called()
    assert config_path.read_text() == original_config


@pytest.mark.parametrize("options", [{}, {"insecure": True, "timeout": 27}])
def test_verify_credentials_success(options):
    """A 200 response succeeds without storage and forwards connection settings."""
    with (
        patch("regshape.libs.transport.client.RegistryClient") as factory,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
    ):
        response = factory.return_value.get.return_value
        response.status_code = 200

        assert verify_credentials(REGISTRY, "alice", "token", **options) is None

    config = factory.call_args.args[0]
    assert (config.registry, config.username, config.password) == (
        REGISTRY,
        "alice",
        "token",
    )
    assert config.insecure == options.get("insecure", False)
    assert config.timeout == options.get("timeout", 10)
    factory.return_value.get.assert_called_once_with("/v2/")
    response.close.assert_called_once_with()
    store.assert_not_called()


@pytest.mark.parametrize("status", [201, 401, 403, 500])
def test_verify_credentials_rejects_non_200(status):
    """Even a different successful HTTP status is rejected and its response closed."""
    with patch("regshape.libs.transport.client.RegistryClient") as factory:
        response = factory.return_value.get.return_value
        response.status_code = status

        with pytest.raises(AuthError) as caught:
            verify_credentials(REGISTRY, "alice", "token")

    assert str(caught.value) == (
        f"Login failed : authentication rejected (status {status})"
    )
    response.close.assert_called_once_with()


@pytest.mark.parametrize(
    "error",
    [
        AuthError("Authentication failed", "token rejected"),
        requests.exceptions.ConnectionError("refused"),
    ],
)
def test_verify_credentials_propagates_errors(error):
    """Authentication and transport failures retain their original identity."""
    with patch("regshape.libs.transport.client.RegistryClient") as factory:
        factory.return_value.get.side_effect = error
        with pytest.raises(type(error)) as caught:
            verify_credentials(REGISTRY, "alice", "token")

    assert caught.value is error


def test_login_verifies_before_storing():
    """Login stores the same explicit credentials only after verification returns."""
    calls = MagicMock()
    with (
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
    ):
        calls.attach_mock(verify, "verify")
        calls.attach_mock(store, "store")

        assert (
            login(
                REGISTRY,
                "alice",
                "token",
                insecure=True,
                timeout=27,
                docker_config_path="custom-config.json",
            )
            is None
        )

    assert calls.mock_calls == [
        call.verify(REGISTRY, "alice", "token", insecure=True, timeout=27),
        call.store(
            REGISTRY,
            "alice",
            "token",
            docker_config_path="custom-config.json",
        ),
    ]


@pytest.mark.parametrize(
    "error",
    [
        AuthError("Login failed", "rejected"),
        requests.exceptions.Timeout("timed out"),
    ],
)
def test_login_does_not_store_failed_credentials(error):
    """Verification failure is propagated without invoking any credential storage."""
    with (
        patch("regshape.libs.auth.credentials.verify_credentials", side_effect=error),
        patch("regshape.libs.auth.credentials.store_credentials") as store,
        pytest.raises(type(error)) as caught,
    ):
        login(REGISTRY, "alice", "token")

    assert caught.value is error
    store.assert_not_called()


def test_login_reports_storage_failure():
    """A storage failure remains an AuthError with the original error and cause."""
    error = AuthError("store failed", "helper unavailable")
    with (
        patch("regshape.libs.auth.credentials.verify_credentials"),
        patch("regshape.libs.auth.credentials.store_credentials", side_effect=error),
        pytest.raises(CredentialStoreError) as caught,
    ):
        login(REGISTRY, "alice", "token")

    assert isinstance(caught.value, AuthError)
    assert caught.value.error is error
    assert caught.value.__cause__ is error
    assert str(caught.value) == (
        "Could not store credentials : store failed : helper unavailable"
    )


@pytest.mark.parametrize("source", ["auths", "helper"])
def test_resolved_hub_pair_verifies_before_exact_key_storage(source):
    """Intentional SDK login permits a resolved pair when read/write helpers match."""
    registry = "docker.io"
    alias = "https://index.docker.io/v1/"
    config = {"auths": {alias: {"auth": base64.b64encode(b"stored-user:stored-password").decode()}}}
    if source == "helper":
        config["credsStore"] = "selected"
    calls = MagicMock()
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
        patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=[
            CredentialNotFoundError("missing"), {"Username": "stored-user", "Secret": "stored-password"},
        ]) as get,
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
    ):
        calls.attach_mock(verify, "verify")
        calls.attach_mock(store, "store")
        pair = resolve_credentials(registry, docker_config_path="synthetic.json")
        assert pair == ("stored-user", "stored-password")
        login(registry, *pair, docker_config_path="synthetic.json")
    assert load.call_args_list == [call("synthetic.json"), call("synthetic.json")]
    assert get.call_count == (2 if source == "helper" else 0)
    assert calls.mock_calls == [
        call.verify(registry, *pair, insecure=False, timeout=10),
        call.store(registry, *pair, docker_config_path="synthetic.json"),
    ]


@pytest.mark.parametrize("resolved", [False, True])
@pytest.mark.parametrize("config", [
    {"credHelpers": {"registry-1.docker.io": "reader"}, "credsStore": "writer"},
    {"credHelpers": {"https://index.docker.io/v1/": "reader"}},
    {"credHelpers": {"Docker.IO": "", "docker.io": "reader"}, "credsStore": "writer"},
])
def test_hub_login_rejects_conflicting_helpers_before_io(config, resolved):
    """Even explicit pairs cannot bypass a read/write helper conflict or cause writes."""
    registry = "Docker.IO"
    pair = ("synthetic-user", "synthetic-token")
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config),
        patch("regshape.libs.auth.credentials.dockercredstore.get",
              return_value={"Username": pair[0], "Secret": pair[1]}) as get,
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
        patch("requests.request") as request,
    ):
        if resolved:
            pair = resolve_credentials(registry, docker_config_path="synthetic.json")
        with pytest.raises(AuthError, match="add a credHelpers entry for 'Docker.IO'") as caught:
            login(registry, *pair, docker_config_path="synthetic.json")
    assert get.call_count == int(resolved)
    verify.assert_not_called()
    request.assert_not_called()
    store.assert_not_called()
    assert "matching the Docker Hub helper, or remove the alias override" in str(caught.value)
    assert all(value not in str(caught.value) for value in ("synthetic-user", "synthetic-token", "reader", "writer"))


@pytest.mark.parametrize("conflict", [False, True])
def test_login_configuration_preflight_is_read_only(conflict):
    """The public SDK preflight compares helpers without credentials, HTTP or mutations."""
    config = {
        "credHelpers": {"index.docker.io": "read-helper"},
        "credsStore": "write-helper" if conflict else "read-helper",
    }
    original_config = json.dumps(config, sort_keys=True)
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
        patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
        patch("requests.request") as request,
    ):
        if conflict:
            with pytest.raises(AuthError, match="add a credHelpers entry for 'Docker.IO'"):
                validate_login_configuration("Docker.IO", docker_config_path="synthetic.json")
        else:
            assert validate_login_configuration("Docker.IO", docker_config_path="synthetic.json") is None
    load.assert_called_once_with("synthetic.json")
    get.assert_not_called()
    verify.assert_not_called()
    store.assert_not_called()
    request.assert_not_called()
    assert json.dumps(config, sort_keys=True) == original_config


@pytest.mark.parametrize("registry", ["docker.io", "Docker.IO", "index.docker.io", "REGISTRY-1.DOCKER.IO"])
@pytest.mark.parametrize("source", ["auths", "global", "overrides"])
def test_hub_login_matching_helpers_keep_verify_then_exact_store(registry, source):
    """Same suffixes, exact overrides and direct auths preserve verification/storage order."""
    config = {"auths": {"https://index.docker.io/v1/": {"auth": "dXNlcjp0b2tlbg=="}}}
    if source == "global":
        config["credsStore"] = "selected"
        config["credHelpers"] = {"index.docker.io": ""}
    elif source == "overrides":
        config["credHelpers"] = {registry: "selected", "https://index.docker.io/v1/": "other"}
        config["credsStore"] = "other"
    calls = MagicMock()
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
        patch("regshape.libs.auth.credentials.dockercredstore.get") as get,
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
    ):
        calls.attach_mock(verify, "verify")
        calls.attach_mock(store, "store")
        login(registry, "entered-user", "entered-token", docker_config_path="synthetic.json")
    load.assert_called_once_with("synthetic.json")
    get.assert_not_called()
    assert calls.mock_calls == [
        call.verify(registry, "entered-user", "entered-token", insecure=False, timeout=10),
        call.store(registry, "entered-user", "entered-token", docker_config_path="synthetic.json"),
    ]


@pytest.mark.parametrize("registry", [REGISTRY, "docker.io:443", "https://index.docker.io/v1/"])
def test_non_hub_login_does_not_apply_helper_consistency_guard(registry):
    """Exact-only authorities retain login behavior without an extra configuration read."""
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config") as load,
        patch("regshape.libs.auth.credentials.verify_credentials") as verify,
        patch("regshape.libs.auth.credentials.store_credentials") as store,
    ):
        login(registry, "entered", "token")
    load.assert_not_called()
    verify.assert_called_once()
    store.assert_called_once_with(registry, "entered", "token", docker_config_path=None)
