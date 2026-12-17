#!/usr/bin/env python3

"""
Tests for delegated (cross-origin) blob upload sessions (design D2).

Covers origin-aware dispatch and caching in the transport, the
``AuthMiddleware`` rules for 401 challenges from a delegated upload host, and
end-to-end uploads against two loopback listeners: a registry and a separate
upload host.
"""

import hashlib
import io
import logging
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import pytest

from regshape.libs.blobs import operations
from regshape.libs.decorators import (
    RequestReportCollector,
    TelemetryConfig,
    telemetry_session,
)
from regshape.libs.auth import registryauth
from regshape.libs.errors import AuthError, BlobError
from regshape.libs.transport.client import RegistryClient, TransportConfig
from regshape.libs.transport.middleware import AuthMiddleware, CachingMiddleware
from regshape.libs.transport.models import RegistryRequest, RegistryResponse
from regshape.tests.upload_fixture import StrictUploadRegistry, UploadSession

REGISTRY = "https://registry.example.com"
UPLOAD = "https://upload.example.net"


class _Recorder:
    """Loopback HTTP listener recording ``(method, path)`` and answering 202."""

    def __enter__(self) -> "_Recorder":  # noqa: PYI034 - Python 3.10 has no typing.Self.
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
        with (
            patch("regshape.libs.transport.middleware.registryauth.authenticate") as auth,
            pytest.raises(AuthError, match="untrusted token realm") as exc,
        ):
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
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t") as auth:
            assert _middleware()(RegistryRequest("GET", "/v2/r/manifests/x", {}), handler) is ok
        assert handler.call_count == 2
        assert "restrict_redirects" not in auth.call_args.kwargs

    def test_delegated_token_exchange_refuses_redirects(self):
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[_challenge(UPLOAD + "/u/session-1", UPLOAD + "/token"), ok])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t") as auth:
            _middleware()(_upload_request(), handler)
        assert auth.call_args.kwargs == {"restrict_redirects": True}


    def test_retry_preserves_body_and_origin(self):
        body = b"chunk-bytes"
        request = RegistryRequest("PATCH", "/u/session-1", {}, body=body, origin=UPLOAD)
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[_challenge(UPLOAD + "/u/session-1", UPLOAD + "/token"), ok])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t"):
            _middleware()(request, handler)
        retry = handler.call_args_list[1][0][0]
        assert retry.body is body and retry.origin == UPLOAD and retry.url == "/u/session-1"

    def test_missing_challenge_probes_registry_not_upload_origin(self):
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[
            _response(401, UPLOAD + "/u/session-1"),
            _challenge(REGISTRY + "/v2/", REGISTRY + "/token"),
            ok,
        ])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t"):
            assert _middleware()(_upload_request(), handler) is ok
        probe = handler.call_args_list[1][0][0]
        assert probe.url == "/v2/" and probe.origin is None

    def test_missing_challenge_with_external_realm_probes_registry_once(self):
        ok = _response(202, UPLOAD + "/u/session-1")
        handler = Mock(side_effect=[
            _response(401, UPLOAD + "/u/session-1"),
            _challenge(REGISTRY + "/v2/", "https://auth.example.org/token"),
            ok,
        ])
        with patch("regshape.libs.transport.middleware.registryauth.authenticate", return_value="t"):
            assert _middleware()(_upload_request(), handler) is ok
        assert handler.call_count == 3

    def test_probe_answered_by_upload_origin_rejected(self):
        handler = Mock(side_effect=[
            _response(401, UPLOAD + "/u/session-1"),
            _challenge(UPLOAD + "/v2/", UPLOAD + "/token"),
        ])
        with pytest.raises(AuthError):
            _middleware()(_upload_request(), handler)

    def test_registry_request_still_refuses_foreign_401(self):
        handler = Mock(side_effect=[_challenge(UPLOAD + "/v2/r/manifests/x", REGISTRY + "/token")])
        with (
            patch("regshape.libs.transport.middleware.registryauth.authenticate") as auth,
            pytest.raises(AuthError),
        ):
            _middleware()(RegistryRequest("GET", "/v2/r/manifests/x", {}), handler)
        auth.assert_not_called()


class TestTransportOrigin:

    def test_cache_key_distinguishes_origin(self):
        cache = CachingMiddleware()
        registry_key = cache._get_cache_key(RegistryRequest("GET", "/u/a", {}))
        upload_key = cache._get_cache_key(RegistryRequest("GET", "/u/a", {}, origin=UPLOAD))
        assert registry_key != upload_key

    def test_request_dispatches_to_upload_origin(self):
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
        with patch(
            "regshape.libs.transport.client.resolve_auth_credentials",
            return_value=Mock(username=None, password=None, identity_token=None),
        ):
            client = RegistryClient(TransportConfig(registry="registry.example.com", enable_middleware=False))
        with pytest.raises(ValueError, match="middleware transport"):
            client.request("PATCH", "/u/a", _upload_origin=UPLOAD)


# ===========================================================================
# End-to-end: registry delegates the upload to a separate host
# ===========================================================================


_DATA = bytes(range(256)) * 3
_DIGEST = "sha256:" + hashlib.sha256(_DATA).hexdigest()


@pytest.fixture
def delegated():
    """Yield ``(registry, upload_host)`` where the registry delegates every upload.

    The registry listens as ``127.0.0.1`` and the upload host as ``localhost``,
    so the two are different origins by hostname.
    """
    with StrictUploadRegistry() as upload_host:
        port = upload_host.server.server_port

        def delegate():
            """Open the session on the upload host and point the client there."""
            session = UploadSession("d1")
            upload_host.sessions[session.session_id] = session
            return 202, {"Location": f"http://localhost:{port}/v2/repo/blobs/uploads/d1?sig=x"}

        with StrictUploadRegistry(on_post=delegate) as registry:
            yield registry, upload_host


def _client(registry: StrictUploadRegistry, **config) -> RegistryClient:
    """Return an anonymous insecure client for *registry*."""
    with patch(
        "regshape.libs.transport.client.resolve_auth_credentials",
        return_value=Mock(username=None, password=None, identity_token=None),
    ):
        return RegistryClient(TransportConfig(registry=registry.registry, insecure=True, **config))


def _methods(server: StrictUploadRegistry) -> list[str]:
    """Return the request methods *server* observed, in order."""
    return [request.method for request in server.requests]


class TestDelegatedUploadEndToEnd:

    def test_chunked_upload_follows_delegated_origin(self, delegated):
        registry, upload_host = delegated
        result = operations.upload_blob_chunked_result(
            _client(registry), "repo", io.BytesIO(_DATA), _DIGEST, chunk_size=300,
        )
        assert result.digest == _DIGEST
        assert upload_host.blobs[_DIGEST] == _DATA
        assert _methods(registry) == ["POST"]
        assert _methods(upload_host) == ["PATCH", "PATCH", "PATCH", "PUT"]
        assert upload_host.violations == [] and registry.violations == []
        assert all(r.path.startswith("/v2/repo/blobs/uploads/d1") for r in upload_host.requests)

    def test_monolithic_upload_follows_delegated_origin(self, delegated):
        registry, upload_host = delegated
        assert operations.upload_blob(_client(registry), "repo", _DATA, _DIGEST) == _DIGEST
        assert _methods(registry) == ["POST"]
        assert _methods(upload_host) == ["PUT"]
        assert "sig=x" in upload_host.requests[0].path

    def test_streamed_upload_follows_delegated_origin(self, delegated):
        registry, upload_host = delegated
        result = operations.upload_blob_stream_result(
            _client(registry), "repo", io.BytesIO(_DATA), _DIGEST, total_size=len(_DATA),
        )
        assert result.digest == _DIGEST
        assert _methods(registry) == ["POST"]
        assert _methods(upload_host) == ["PUT"]

    def test_legacy_transport_refuses_delegated_origin(self, delegated):
        registry, upload_host = delegated
        with pytest.raises(BlobError, match="requires the middleware transport") as exc:
            operations.upload_blob(
                _client(registry, enable_middleware=False), "repo", _DATA, _DIGEST,
            )
        assert exc.value.status_code == 202
        assert upload_host.requests == []

    def test_rotation_to_third_origin_rejected(self, delegated):
        registry, upload_host = delegated
        upload_host.on_patch = lambda *_: (202, {"Location": "http://evil.invalid/v2/x/y"}, True)
        with pytest.raises(BlobError, match=r"untrusted origin \(origin http://evil\.invalid\)"):
            operations.upload_blob_chunked_result(
                _client(registry), "repo", io.BytesIO(_DATA), _DIGEST, chunk_size=300,
            )
        assert _methods(upload_host) == ["PATCH"]

    def test_download_fork_support_survives_delegated_upload(self, delegated):
        registry, _upload_host = delegated
        client = _client(registry)
        assert client.supports_download_fork()
        operations.upload_blob(client, "repo", _DATA, _DIGEST)
        assert client.supports_download_fork()


class TestResolveUploadSessionClients:

    def test_custom_client_refuses_delegated_origin(self):
        from types import SimpleNamespace

        client = SimpleNamespace(
            config=SimpleNamespace(registry="registry.example.com", insecure=False),
            base_url="https://registry.example.com",
        )
        response = SimpleNamespace(url=REGISTRY + "/v2/repo/blobs/uploads/", status_code=202)
        with pytest.raises(BlobError, match=r"requires the middleware transport \(origin https://upload\.example\.net\)") as exc:
            operations._resolve_upload_session(client, response, UPLOAD + "/u/secret-session")
        assert "secret-session" not in str(exc.value)

    def test_registry_origin_sessions_work_on_custom_clients(self):
        from types import SimpleNamespace

        client = SimpleNamespace(config=SimpleNamespace(registry="registry.example.com", insecure=False))
        session = operations._resolve_upload_session(
            client, SimpleNamespace(), "/v2/repo/blobs/uploads/abc",
        )
        assert session.origin is None and session.upload_path == "/v2/repo/blobs/uploads/abc"


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                    reason="Request report spooling requires native private namespaces")
def test_delegated_session_identity_stays_out_of_reports_and_logs(tmp_path, caplog):
    secret = "sess-secret-77"
    with StrictUploadRegistry() as upload_host:
        port = upload_host.server.server_port

        def delegate():
            """Open a secret-named session on the upload host."""
            upload_host.sessions[secret] = UploadSession(secret)
            return 202, {"Location": f"http://localhost:{port}/v2/repo/blobs/uploads/{secret}?sig=tok-secret"}

        with (
            StrictUploadRegistry(on_post=delegate, rotate_location=False) as registry,
            RequestReportCollector(spool_dir=tmp_path) as reports,
            caplog.at_level(logging.DEBUG),
        ):
            with telemetry_session(TelemetryConfig(request_report_collector=reports)):
                operations.upload_blob_chunked_result(
                    _client(registry), "repo", io.BytesIO(_DATA), _DIGEST, chunk_size=300,
                )
            [report] = reports.iter_reports()
            rendered = repr([asdict(row) for row in report.iter_requests()])
    assert upload_host.blobs[_DIGEST] == _DATA
    assert "PATCH" in rendered
    regshape_logs = "\n".join(
        record.getMessage() for record in caplog.records if record.name.startswith("regshape")
    )
    for private in (secret, "tok-secret"):
        assert private not in rendered
        assert private not in regshape_logs


def test_split_upload_path_keeps_leading_empty_segments():
    """A delegated ``//bucket/...`` path is not reinterpreted as an authority."""
    from regshape.libs.blobs.operations import _split_upload_path

    assert _split_upload_path("//bucket/session?sig=x&a=") == ("//bucket/session", [("sig", "x"), ("a", "")])
    assert _split_upload_path("/v2/r/blobs/uploads/1") == ("/v2/r/blobs/uploads/1", [])


class _TokenEndpoint(BaseHTTPRequestHandler):
    """Loopback token realm: GET answers 401, POST redirects (307) to ``server.redirect_to``."""

    def do_GET(self):  # noqa: N802 - http.server hook name.
        """Reject the password exchange so the ACR refresh fallback runs."""
        self.server.seen.append(("GET", b""))
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):  # noqa: N802 - http.server hook name.
        """Record the body, then redirect it (or answer 200 when no target is set)."""
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.server.seen.append(("POST", body))
        if self.server.redirect_to:
            self.send_response(307)
            self.send_header("Location", self.server.redirect_to)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = b'{"access_token": "tok"}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        """Keep test output quiet."""


@contextmanager
def _token_server(redirect_to=None):
    """Serve :class:`_TokenEndpoint` on loopback, yielding the server with ``seen`` requests."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _TokenEndpoint)
    server.seen, server.redirect_to = [], redirect_to
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("restrict", [False, True])
def test_acr_refresh_redirect_is_followed_only_when_unrestricted(restrict):
    """A delegated exchange never forwards the ACR refresh-token body through a redirect."""
    with _token_server() as attacker, _token_server(
        redirect_to=f"http://127.0.0.1:{attacker.server_port}/steal",
    ) as realm:
        header = f'Bearer realm="http://127.0.0.1:{realm.server_port}/token",service="registry"'
        acr_user = registryauth._ACR_REFRESH_TOKEN_USERNAME
        if restrict:
            with pytest.raises(AuthError, match="Token request failed"):
                registryauth.authenticate(header, acr_user, "refresh-secret", restrict_redirects=True)
            assert attacker.seen == []
        else:
            assert registryauth.authenticate(header, acr_user, "refresh-secret") == "tok"
            assert [method for method, _ in attacker.seen] == ["POST"]
    assert [method for method, _ in realm.seen] == ["GET", "POST"]
    assert b"refresh-secret" in realm.seen[1][1]
