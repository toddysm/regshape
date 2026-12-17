#!/usr/bin/env python3

"""
Tests for delegated (cross-origin) blob upload sessions (design D2).

Covers origin-aware dispatch and caching in the transport, the
``AuthMiddleware`` rules for 401 challenges from a delegated upload host, and
end-to-end uploads against two loopback listeners: a registry and a separate
upload host.
"""

from unittest.mock import Mock, patch

import pytest

from regshape.libs.errors import AuthError
from regshape.libs.transport.middleware import AuthMiddleware, CachingMiddleware
from regshape.libs.transport.models import RegistryRequest, RegistryResponse

REGISTRY = "https://registry.example.com"


class _Recorder:
    """Loopback HTTP listener recording ``(method, path)`` and answering 202."""

    def __enter__(self) -> "_Recorder":
        """Start the listener on an ephemeral 127.0.0.1 port."""
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread

        recorder = self
        self.paths: list[tuple[str, str]] = []

        class Handler(BaseHTTPRequestHandler):
            """Record each request and reply with an empty 202."""

            def _reply(self) -> None:
                """Drain any body, record the request and send 202."""
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                recorder.paths.append((self.command, self.path))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_PATCH = do_PUT = do_POST = _reply

            def log_message(self, *args) -> None:
                """Silence default stderr logging."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=self._server.serve_forever, daemon=True).start()
        self.authority = f"127.0.0.1:{self._server.server_address[1]}"
        self.origin = f"http://{self.authority}"
        return self

    def __exit__(self, *exc) -> None:
        """Stop and close the listener."""
        self._server.shutdown()
        self._server.server_close()
UPLOAD = "https://upload.example.net"


def _response(status: int, url: str, headers: dict | None = None) -> RegistryResponse:
    """Build a pipeline response whose raw response was received from *url*."""
    raw = Mock()
    raw.status_code = status
    raw.url = url
    raw.headers = headers or {}
    raw.content = b""
    return RegistryResponse(status, headers or {}, b"", raw)


def _challenge(url: str, realm: str) -> RegistryResponse:
    """Build a Bearer 401 from *url* advertising *realm*."""
    return _response(401, url, {"WWW-Authenticate": f'Bearer realm="{realm}",service="svc"'})


def _middleware() -> AuthMiddleware:
    """Return an anonymous AuthMiddleware bound to the test registry."""
    return AuthMiddleware(registry="registry.example.com", base_url=REGISTRY)


def _upload_request() -> RegistryRequest:
    """Return a PATCH bound to the delegated upload origin."""
    return RegistryRequest("PATCH", "/u/session-1", {}, origin=UPLOAD)


class TestAuthMiddlewareDelegatedOrigin:

    @pytest.mark.parametrize("realm", [
        REGISTRY + "/token", UPLOAD + "/token",
    ])
    def test_realm_on_registry_or_upload_origin_accepted(self, realm):
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[_challenge(UPLOAD + "/u/session-1", realm), ok])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="tok"):
            assert _middleware()(_upload_request(), handler) is ok
        retry = handler.call_args_list[1][0][0]
        assert retry.origin == UPLOAD
        assert retry.headers["Authorization"] == "Bearer tok"

    def test_realm_vouched_by_registry_probe_accepted(self):
        realm = "https://auth.example.org/token"
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[
            _challenge(UPLOAD + "/u/session-1", realm + "?x=1"),
            _challenge(REGISTRY + "/v2/", realm),
            ok,
        ])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="tok"):
            assert _middleware()(_upload_request(), handler) is ok
        probe = handler.call_args_list[1][0][0]
        assert probe.url == "/v2/" and probe.origin is None

    def test_unvouched_realm_rejected_without_echo(self):
        handler = Mock(side_effect=[
            _challenge(UPLOAD + "/u/session-1", "https://evil.example/steal"),
            _challenge(REGISTRY + "/v2/", "https://auth.example.org/token"),
        ])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate") as auth:
            with pytest.raises(AuthError, match="untrusted token realm") as exc:
                _middleware()(_upload_request(), handler)
        auth.assert_not_called()
        assert "evil" not in str(exc.value)

    @pytest.mark.parametrize("realm", [
        "http://upload.example.net/token", "https://user:pw@upload.example.net/token",
    ])
    def test_insecure_or_credentialed_realm_rejected(self, realm):
        handler = Mock(side_effect=[_challenge(UPLOAD + "/u/session-1", realm)])
        with pytest.raises(AuthError, match="untrusted token realm"):
            _middleware()(_upload_request(), handler)

    def test_challenge_from_third_origin_rejected(self):
        handler = Mock(side_effect=[_challenge("https://evil.example/u", UPLOAD + "/token")])
        with pytest.raises(AuthError):
            _middleware()(_upload_request(), handler)

    def test_registry_request_behavior_unchanged(self):
        ok = _response(200, REGISTRY + "/v2/r/manifests/x")
        handler = Mock(side_effect=[
            _challenge(REGISTRY + "/v2/r/manifests/x", "https://auth.example.org/token"), ok,
        ])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t"):
            assert _middleware()(RegistryRequest("GET", "/v2/r/manifests/x", {}), handler) is ok
        assert handler.call_count == 2


class TestTransportOrigin:

    def test_cache_key_distinguishes_origin(self):
        cache = CachingMiddleware()
        registry_key = cache._get_cache_key(RegistryRequest("GET", "/u/a", {}))
        upload_key = cache._get_cache_key(RegistryRequest("GET", "/u/a", {}, origin=UPLOAD))
        assert registry_key != upload_key

    def test_request_dispatches_to_upload_origin(self):
        from regshape.libs.transport.client import RegistryClient, TransportConfig

        with _Recorder() as registry, _Recorder() as upload:
            with patch(
                "regshape.libs.transport.client.resolve_auth_credentials",
                return_value=Mock(username=None, password=None, identity_token=None),
            ):
                client = RegistryClient(TransportConfig(registry=registry.authority, insecure=True))
            client.request("PATCH", "/u/a?sig=1", _upload_origin=upload.origin)
            client.request("GET", "/v2/")
        assert upload.paths == [("PATCH", "/u/a?sig=1")]
        assert registry.paths == [("GET", "/v2/")]

    def test_legacy_transport_rejects_upload_origin(self):
        from regshape.libs.transport.client import RegistryClient, TransportConfig

        with patch(
            "regshape.libs.transport.client.resolve_auth_credentials",
            return_value=Mock(username=None, password=None, identity_token=None),
        ):
            client = RegistryClient(TransportConfig(registry="registry.example.com", enable_middleware=False))
        with pytest.raises(ValueError, match="middleware transport"):
            client.request("PATCH", "/u/a", _upload_origin=UPLOAD)
