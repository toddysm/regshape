"""Network-free credential-boundary regressions using real Requests redirect machinery.

An in-memory adapter receives PreparedRequests, including synthetic Basic auth
at token endpoints. Credential lookups use synthetic config/helper fixtures;
no real configuration, socket, proxy or netrc access is used.
The tests distinguish the challenge issuer from a registry-approved token realm.
Hub cases verify actual prepared API dispatch and reject redirected alias issuers.
"""

import base64
import hashlib
import io
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Barrier
from unittest.mock import call, patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from requests.adapters import BaseAdapter
from urllib3.response import HTTPResponse

from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.auth.download import negotiate_download_token
from regshape.libs.blobs import DownloadOptions, get_blob
from regshape.libs.errors import AuthError, CredentialNotFoundError
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.libs.transport.download import DownloadTransport
from regshape.libs.transport.middleware import RetryConfig
from regshape.libs.transport.urls import (
    REDIRECT_STATUSES,
    require_authentication_origin,
)

BASE = "https://registry.example"
CDN = "https://cdn.example"
TOKEN_ORIGIN = "https://tokens.example"
ATTACKER = "https://attacker.example"
CREDENTIALS = ("synthetic-user", "synthetic-password")
PAYLOAD = b"verified blob from the content delivery network"
DIGEST = "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()
BLOB = "/v2/repo/blobs/" + DIGEST


def challenge(realm: str) -> str:
    """Return a synthetic Bearer challenge without conflating issuer and token-service origin."""
    return f'Bearer realm="{realm}/token",service="registry.example"'


class WireResponse(requests.Response):
    """Real response/raw-stream pair with visible closure and prepared-request origin."""

    def __init__(
        self, request: requests.PreparedRequest, status: int, body: bytes = b"",
        headers: dict | None = None,
    ) -> None:
        """Associate exact response origin with the request sent by Requests' adapter."""
        super().__init__()
        self.request = request
        self.url = request.url
        self.status_code = status
        self.headers.update(headers or {})
        self.raw = HTTPResponse(body=io.BytesIO(body), preload_content=False)
        self.close_calls = 0

    def close(self) -> None:
        """Count release attempts without bypassing the actual Requests/urllib3 close behavior."""
        self.close_calls += 1
        super().close()


class WireAdapter(BaseAdapter):
    """Route prepared requests locally while retaining Sessions, hooks, redirects and auth headers."""

    def __init__(self) -> None:
        """Keep route callbacks and request/response evidence, with no network resources."""
        self.routes: dict[str, Callable[[requests.PreparedRequest], WireResponse]] = {}
        self.sent: list[requests.PreparedRequest] = []
        self.responses: list[WireResponse] = []

    def send(self, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        """Dispatch a prepared request to a registered synthetic endpoint; unknown endpoints fail."""
        self.sent.append(request)
        parts = urlsplit(request.url)
        key = f"{parts.scheme}://{parts.netloc}{parts.path}"
        assert key in self.routes, f"Unexpected synthetic endpoint: {key}"
        response = self.routes[key](request)
        self.responses.append(response)
        return response

    def close(self) -> None:
        """Release no sockets: the adapter owns only reusable in-memory route/evidence records."""

    def reply(
        self, url: str, status: int, body: bytes = b"", headers: dict | None = None,
    ) -> None:
        """Install a fixed response route, leaving actual redirect handling to Requests."""
        self.routes[url] = lambda request: WireResponse(request, status, body, headers)


@pytest.fixture(params=["pooled", "legacy"])
def wire(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> WireAdapter:
    """Exercise both backends on the local adapter, with proxies/netrc and sockets disabled."""
    adapter = WireAdapter()
    original = requests.Session.__init__

    def isolated(session: requests.Session) -> None:
        """Keep real session behavior but prohibit proxies, netrc and real network adapters."""
        original(session)
        session.trust_env = False
        session.mount("https://", adapter)
        session.mount("http://", adapter)

    monkeypatch.setattr(requests.Session, "__init__", isolated)
    monkeypatch.setattr("regshape.libs.transport.download._DownloadAdapter", lambda concurrency: adapter)
    options = DownloadOptions() if request.param == "pooled" else DownloadOptions.legacy()
    monkeypatch.setattr(__name__ + ".get_blob", partial(get_blob, download_options=options))
    return adapter


def client(middleware: bool, registry: str = "registry.example") -> RegistryClient:
    """Use the supplied registry with explicit synthetic credentials, bypassing storage."""
    return RegistryClient(TransportConfig(
        registry=registry, username=CREDENTIALS[0], password=CREDENTIALS[1],
        enable_middleware=middleware,
    ))


def download(
    middleware: bool, path: Path, bounded: bool = True, registry: str = "registry.example",
):
    """Receive from the supplied registry on the selected backend with optional size bounds."""
    return get_blob(
        client(middleware, registry), "repo", DIGEST, str(path),
        **({"max_bytes": len(PAYLOAD), "total_size": len(PAYLOAD)} if bounded else {}),
    )


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("registry", [
    "docker.io", "index.docker.io", "registry-1.docker.io",
    "Docker.IO", "INDEX.Docker.IO", "REGISTRY-1.DOCKER.IO",
])
def test_hub_dispatch_uses_actual_api_hostname(
    tmp_path: Path, wire: WireAdapter, middleware: bool, registry: str,
) -> None:
    """Ordinary and both real blob backends dispatch directly to the Hub API without redirects."""
    api = "https://registry-1.docker.io"
    wire.reply(api + BLOB, 200, PAYLOAD)
    original = client(middleware, registry)
    with original.get(BLOB) as response:
        assert response.content == PAYLOAD
    assert download(middleware, tmp_path / "blob", registry=registry).digest == DIGEST
    assert (tmp_path / "blob").read_bytes() == PAYLOAD
    assert original.config.registry == registry
    assert all(urlsplit(request.url).hostname == "registry-1.docker.io" for request in wire.sent)
    assert all(urlsplit(request.url).path == BLOB for request in wire.sent)
    assert len(wire.sent) == 2


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("source", ["auths", "helper"])
@pytest.mark.parametrize("foreign_issuer", [False, True])
def test_stored_hub_credentials_respect_actual_challenge_origin(
    tmp_path: Path, wire: WireAdapter, middleware: bool, source: str, foreign_issuer: bool,
) -> None:
    """Resolved aliases authenticate at the API origin, never at a redirected credential alias."""
    api = "https://registry-1.docker.io"
    alias = "https://index.docker.io/v1/"
    foreign = "https://index.docker.io/challenge"
    config = {"auths": {alias: {"auth": base64.b64encode(":".join(CREDENTIALS).encode()).decode()}}}
    if source == "helper":
        config["credHelpers"] = {alias: "selected"}

    def registry_reply(request: requests.PreparedRequest) -> WireResponse:
        """Require a token from the trusted API issuer without bypassing Requests auth."""
        if request.headers.get("Authorization") == "Bearer synthetic-token":
            return WireResponse(request, 200, PAYLOAD)
        return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})

    wire.routes[api + BLOB] = registry_reply
    if foreign_issuer:
        wire.reply(api + BLOB, 307, headers={"Location": foreign})
        wire.reply(foreign, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})
    wire.reply(TOKEN_ORIGIN + "/token", 200, b'{"token":"synthetic-token"}')
    path = tmp_path / "blob"
    with (
        patch("regshape.libs.auth.credentials.dockerconfig.load_config", return_value=config) as load,
        patch("regshape.libs.auth.credentials.dockercredstore.get", side_effect=[
            CredentialNotFoundError("missing"), {"Username": CREDENTIALS[0], "Secret": CREDENTIALS[1]},
        ]) as get,
    ):
        original = RegistryClient(TransportConfig("Docker.IO", enable_middleware=middleware))
        if foreign_issuer:
            with pytest.raises(AuthError, match="response origin"):
                original.get(BLOB)
            with pytest.raises(AuthError, match="response origin"):
                get_blob(original, "repo", DIGEST, str(path), max_bytes=len(PAYLOAD), total_size=len(PAYLOAD))
            assert not path.exists()
            assert not any(request.url.startswith(TOKEN_ORIGIN) for request in wire.sent)
            assert all("Authorization" not in request.headers for request in wire.sent)
        else:
            with original.get(BLOB) as response:
                assert response.content == PAYLOAD
            assert get_blob(original, "repo", DIGEST, str(path), max_bytes=len(PAYLOAD), total_size=len(PAYLOAD)).digest == DIGEST
            assert path.read_bytes() == PAYLOAD
            tokens = [request for request in wire.sent if request.url.startswith(TOKEN_ORIGIN)]
            assert tokens
            expected = "Basic " + base64.b64encode(":".join(CREDENTIALS).encode()).decode()
            assert all(request.headers["Authorization"] == expected for request in tokens)
        load.assert_called_once_with(None)
        assert get.call_args_list == ([
            call(store="selected", registry="Docker.IO"), call(store="selected", registry=alias),
        ] if source == "helper" else [])
    assert original.config.registry == "Docker.IO"


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("registry", ["doc\u212aer.io", "DOC\u212aER.IO", "b\u00fccher.example"])
def test_non_ascii_registry_rejected_before_credentials_or_request_preparation(
    tmp_path: Path, wire: WireAdapter, middleware: bool, registry: str,
) -> None:
    """Ordinary and both blob backends reject Unicode before credential lookup or IDNA preparation."""
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)) as resolve,
        patch.object(requests.Session, "prepare_request", side_effect=AssertionError("IDNA preparation")) as prepare,
    ):
        with pytest.raises(ValueError, match="ASCII"):
            client(middleware, registry).get(BLOB)
        with pytest.raises(ValueError, match="ASCII"):
            download(middleware, tmp_path / "blob", registry=registry)
        resolve.assert_not_called()
        prepare.assert_not_called()
    assert wire.sent == []
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("registry", [
    "docker.io:443", "index.docker.io:5000", "registry-1.docker.io:443",
    "docker.io.", "docker.io.example", "auth.docker.io", "registry.example", "xn--bcher-kva.example",
])
def test_non_alias_authorities_keep_actual_dispatch_target(
    tmp_path: Path, wire: WireAdapter, middleware: bool, registry: str,
) -> None:
    """Explicit ports and non-alias hosts keep their actual authority on ordinary/blob requests."""
    base = f"https://{registry}"
    wire.reply(base + BLOB, 200, PAYLOAD)
    with client(middleware, registry).get(BLOB) as response:
        assert response.content == PAYLOAD
    assert download(middleware, tmp_path / "blob", registry=registry).digest == DIGEST
    assert [urlsplit(request.url).netloc for request in wire.sent] == [registry, registry]


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("issuer", ["docker.io", "index.docker.io", "cdn.example"])
@pytest.mark.parametrize("probe", [False, True])
@pytest.mark.parametrize("auth", [challenge(ATTACKER), 'Basic realm="foreign"', None])
def test_hub_redirected_alias_cannot_initiate_authentication(
    tmp_path: Path, wire: WireAdapter, middleware: bool, issuer: str,
    probe: bool, auth: str | None,
) -> None:
    """Credential-equivalent hosts are foreign 401 issuers, including fallback probes."""
    api = "https://registry-1.docker.io"
    foreign = f"https://{issuer}/challenge"
    start = api + ("/v2/" if probe else BLOB)
    if probe:
        wire.reply(api + BLOB, 401)
    wire.reply(start, 307, headers={"Location": foreign})
    wire.reply(foreign, 401, headers={"WWW-Authenticate": auth} if auth else {})
    wire.reply(ATTACKER + "/token", 200, b'{"token":"synthetic-token"}')
    with pytest.raises(AuthError, match="response origin"):
        download(middleware, tmp_path / "blob", registry="docker.io")
    expected = [api + BLOB, start, foreign] if probe else [start, foreign]
    assert [request.url for request in wire.sent] == expected
    assert all("Authorization" not in request.headers for request in wire.sent)
    assert wire.responses[-1].close_calls == 1
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("status", REDIRECT_STATUSES)
def test_token_redirect_rejected_before_requests_buffers_response_next(method: str, status: int) -> None:
    """Reject token redirects unread; failed ACR fallback retains the original GET 401."""
    adapter = WireAdapter()

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Return an ACR GET rejection or a redirect with a body Requests must not buffer."""
        if method == "POST" and request.method == "GET":
            return WireResponse(request, 401)
        return WireResponse(
            request, status, b"untrusted token redirect body",
            {"Location": ATTACKER + "/collect"},
        )

    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        DownloadTransport(client(True), DownloadOptions.sequential()) as worker,
        patch.object(HTTPResponse, "read", side_effect=AssertionError("Redirect body was consumed")) as read,
    ):
        worker._session.trust_env = False
        expected = "Status code: 401" if method == "POST" else "Token endpoint redirects"
        with pytest.raises(AuthError, match=expected) as caught:
            negotiate_download_token(
                challenge(TOKEN_ORIGIN), "00000000-0000-0000-0000-000000000000",
                CREDENTIALS[1], base_url=BASE,
                scope="repository:repo:pull", session=worker._session, timeout=12,
            )
        read.assert_not_called()
        assert worker._download_context.active == 0
        assert all(response.close_calls == 1 for response in adapter.responses)
        assert [request.method for request in adapter.sent] == (["GET", "POST"] if method == "POST" else ["GET"])
        assert all(value not in str(caught.value) for value in (*CREDENTIALS, TOKEN_ORIGIN, ATTACKER))


@pytest.mark.parametrize("refresh", [False, True])
def test_token_exchanges_request_identity_encoding(refresh: bool) -> None:
    """Prepared GET/refresh POST override optional session codecs without mutating defaults."""
    adapter = WireAdapter()

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Return identity JSON only when the token exchange does not advertise Brotli."""
        assert request.headers["Accept-Encoding"] == "identity"
        if refresh and request.method == "GET":
            return WireResponse(request, 401)
        return WireResponse(request, 200, b'{"token":"synthetic"}')

    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        DownloadTransport(client(True), DownloadOptions.sequential()) as worker,
    ):
        worker._session.trust_env = False
        worker._session.headers["Accept-Encoding"] = "gzip, deflate, br"
        token = negotiate_download_token(
            challenge(TOKEN_ORIGIN),
            "00000000-0000-0000-0000-000000000000" if refresh else CREDENTIALS[0],
            CREDENTIALS[1], base_url=BASE, scope="repository:repo:pull",
            session=worker._session, timeout=12,
        )
        assert token.authorization == "Bearer synthetic"
        assert worker._session.headers["Accept-Encoding"] == "gzip, deflate, br"
        assert worker._download_context.active == 0
    assert [request.method for request in adapter.sent] == (["GET", "POST"] if refresh else ["GET"])
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("phase", ["discovery", "expiry"])
@pytest.mark.parametrize("error_type", [
    requests.exceptions.Timeout, requests.exceptions.ReadTimeout,
    requests.exceptions.ConnectionError, requests.exceptions.SSLError,
])
@pytest.mark.parametrize("budget", [None, 0, 1])
@pytest.mark.parametrize("persistent", [False, True])
def test_token_transport_errors_preserve_retry_policy_and_sanitization(
    phase: str, error_type: type[requests.exceptions.RequestException],
    budget: int | None, persistent: bool, caplog: pytest.LogCaptureFixture,
) -> None:
    """Token discovery/refresh errors retain default or exact subclass retry rules without secrets."""
    adapter = WireAdapter()
    attempts = 0
    fail_enabled = phase == "discovery"

    def object_response(request: requests.PreparedRequest) -> WireResponse:
        """Challenge anonymous reads and accept the synthetic token after recovery."""
        if request.headers.get("Authorization") == "Bearer synthetic":
            return WireResponse(request, 200, PAYLOAD)
        return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Inject a token transport failure with private context that must not escape."""
        nonlocal attempts
        attempts += 1
        if fail_enabled and (persistent or attempts == 1):
            raise error_type("synthetic private endpoint", request=request)
        return WireResponse(request, 200, b'{"token":"synthetic","expires_in":3600}')

    def assert_released(delay: float) -> None:
        """Verify failed token exchanges free the sole operation slot before each retry."""
        assert worker._download_context.active == 0

    adapter.routes[BASE + BLOB] = object_response
    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    original = RegistryClient(TransportConfig(
        "registry.example", username=CREDENTIALS[0], password=CREDENTIALS[1],
        enable_retries=budget is not None,
        retry_config=RetryConfig(max_retries=budget, exceptions=(error_type,)) if budget is not None else None,
    ))
    retry_budget = 3 if budget is None else budget
    successful = not persistent and retry_budget > 0
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        patch("regshape.libs.transport.middleware.time.sleep", side_effect=assert_released) as sleep,
        DownloadTransport(original, DownloadOptions.sequential()) as worker,
    ):
        worker._session.trust_env = False
        if phase == "expiry":
            with worker.get(BLOB, stream=True) as response:
                assert response.content == PAYLOAD
            auth = worker._download_context.auth.states["repository:repo:pull"]
            auth.token = replace(auth.token, expires_at=0)
            attempts = 0
            fail_enabled = True
        if successful:
            with worker.get(BLOB, stream=True) as response:
                assert response.status_code == 200 and response.content == PAYLOAD
        else:
            with pytest.raises(error_type, match="Download token transport failed") as caught:
                worker.get(BLOB, stream=True)
            assert type(caught.value) is error_type
            assert caught.value.request is None and caught.value.response is None
            assert caught.value.__cause__ is None and caught.value.__suppress_context__
        assert worker._download_context.active == 0
    assert attempts == (2 if successful else retry_budget + 1)
    assert sleep.call_count == (1 if successful else retry_budget)
    assert "synthetic private endpoint" not in caplog.text
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("budget", [0, 1, 2])
def test_token_transport_retry_shares_object_status_budget(budget: int) -> None:
    """A registry 429 and a later token timeout cannot each allocate a fresh retry budget."""
    adapter = WireAdapter()
    objects = 0
    tokens = 0

    def object_response(request: requests.PreparedRequest) -> WireResponse:
        """Throttle once, then require a token before returning bytes."""
        nonlocal objects
        objects += 1
        if objects == 1:
            return WireResponse(request, 429)
        if not request.headers.get("Authorization"):
            return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})
        return WireResponse(request, 200, PAYLOAD)

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Fail the first token exchange with a retryable timeout."""
        nonlocal tokens
        tokens += 1
        if tokens == 1:
            raise requests.exceptions.Timeout("synthetic token timeout")
        return WireResponse(request, 200, b'{"token":"synthetic"}')

    adapter.routes[BASE + BLOB] = object_response
    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        patch("regshape.libs.transport.middleware.time.sleep") as sleep,
        DownloadTransport(client(True), DownloadOptions(concurrency=1, max_retries=budget)) as worker,
    ):
        worker._session.trust_env = False
        if budget == 1:
            with pytest.raises(requests.exceptions.Timeout, match="Download token transport failed"):
                worker.get(BLOB, stream=True)
        else:
            with worker.get(BLOB, stream=True) as response:
                assert response.status_code == (200 if budget == 2 else 429)
        assert worker._download_context.active == 0
    assert tokens == budget and sleep.call_count == budget
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("binding", ["realm", "service"])
def test_concurrent_changed_challenges_do_not_reuse_incompatible_generation(binding: str) -> None:
    """Same-repository peers with different realms/audiences negotiate their own accepted token."""
    adapter = WireAdapter()
    rejected = Barrier(2)
    initial_path = BASE + "/v2/repo/manifests/latest"
    paths = [BASE + f"/v2/repo/blobs/{name}" for name in ("first", "second")]
    realms = [TOKEN_ORIGIN + f"/{name}" for name in ("first", "second")]
    services = ["registry.example", "registry.example"]
    if binding == "service":
        realms = [TOKEN_ORIGIN + "/shared"] * 2
        services = ["first", "second"]
    bindings = dict(zip(paths, zip(realms, services)))
    token_values = {pair: name for pair, name in zip(bindings.values(), ("first", "second"))}
    token_values[(TOKEN_ORIGIN + "/initial", "registry.example")] = "initial"
    exchanges = []

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Issue only the token bound to the exact requested endpoint and service."""
        parts = urlsplit(request.url)
        pair = (f"{parts.scheme}://{parts.netloc}{parts.path}", parse_qs(parts.query)["service"][0])
        exchanges.append(pair)
        return WireResponse(request, 200, f'{{"token":"{token_values[pair]}"}}'.encode())

    def object_response(request: requests.PreparedRequest) -> WireResponse:
        """Reject both initial generations together, making incompatible refresh reuse observable."""
        path = request.url
        pair = bindings.get(path, (TOKEN_ORIGIN + "/initial", "registry.example"))
        expected = "Bearer " + token_values[pair]
        authorization = request.headers.get("Authorization")
        if authorization == expected:
            return WireResponse(request, 200, PAYLOAD)
        if path in bindings and authorization == "Bearer initial":
            rejected.wait(timeout=5)
        realm, service = pair
        header = f'Bearer realm="{realm}",service="{service}"'
        return WireResponse(request, 401, headers={"WWW-Authenticate": header})

    def receive(worker: RegistryClient, path: str) -> bytes:
        """Consume and close a worker's object response, asserting successful authentication."""
        worker._session.trust_env = False
        with worker.get(path, stream=True) as response:
            assert response.status_code == 200
            return response.content

    for realm, _service in token_values:
        adapter.routes[realm] = token_response
    for path in [initial_path, *paths]:
        adapter.routes[path] = object_response
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        DownloadTransport(client(True), DownloadOptions(concurrency=2)) as root,
    ):
        assert receive(root, initial_path) == PAYLOAD
        context = root._download_context
        workers = [context.fork(), context.fork()]
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(receive, worker, path) for worker, path in zip(workers, paths)]
            assert [future.result(timeout=5) for future in futures] == [PAYLOAD, PAYLOAD]
        assert context.active == 0
    assert len(exchanges) == 3 and set(exchanges) == set(token_values)
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("peers", [2, 4])
def test_headerless_concurrent_rejections_share_refreshed_generation(peers: int) -> None:
    """Waiting headerless 401s reuse one replacement instead of provoking token throttling."""
    adapter = WireAdapter()
    rejected = Barrier(peers)
    tokens = 0
    probes = 0
    stale = False

    def object_response(request: requests.PreparedRequest) -> WireResponse:
        """Reject all old-token peers together without supplying an object-level challenge."""
        authorization = request.headers.get("Authorization")
        if stale and authorization == "Bearer token-1":
            rejected.wait(timeout=5)
        elif tokens and authorization == f"Bearer token-{tokens}":
            return WireResponse(request, 200, PAYLOAD)
        return WireResponse(request, 401)

    def probe_response(request: requests.PreparedRequest) -> WireResponse:
        """Expose the token realm only on the base endpoint, as in ACR."""
        nonlocal probes
        probes += 1
        return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Allow initial issuance and one refresh, then throttle any redundant exchange."""
        nonlocal tokens
        tokens += 1
        if tokens > 2:
            return WireResponse(request, 429)
        return WireResponse(request, 200, f'{{"token":"token-{tokens}"}}'.encode())

    def receive(worker: RegistryClient) -> bytes:
        """Consume a successful worker response and release its pool lease."""
        worker._session.trust_env = False
        with worker.get(BLOB, stream=True) as response:
            assert response.status_code == 200
            return response.content

    adapter.routes[BASE + BLOB] = object_response
    adapter.routes[BASE + "/v2/"] = probe_response
    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        DownloadTransport(client(True), DownloadOptions(concurrency=peers, max_retries=0)) as root,
    ):
        assert receive(root) == PAYLOAD
        stale = True
        context = root._download_context
        workers = [context.fork() for _ in range(peers)]
        with ThreadPoolExecutor(max_workers=peers) as executor:
            futures = [executor.submit(receive, worker) for worker in workers]
            assert [future.result(timeout=5) for future in futures] == [PAYLOAD] * peers
        assert context.active == 0
    assert tokens == probes == 2
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("redirects", [False, True])
@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("budget", [None, 0, 1, 2])
@pytest.mark.parametrize("persistent", [False, True])
def test_fallback_probe_shares_retry_budget_and_retry_after(
    redirects: bool, status: int, budget: int | None, persistent: bool,
) -> None:
    """Probe and authenticated-object failures share one budget, close streams and honor backoff."""
    adapter = WireAdapter()
    probes = 0
    objects = 0
    tokens = 0
    object_failed = False

    def object_response(request: requests.PreparedRequest) -> WireResponse:
        """Omit the challenge until negotiation succeeds, then fail one authenticated request."""
        nonlocal objects, object_failed
        objects += 1
        if not request.headers.get("Authorization"):
            return WireResponse(request, 401)
        if not object_failed:
            object_failed = True
            return WireResponse(request, status, headers={"Retry-After": "5"})
        return WireResponse(request, 200, PAYLOAD)

    def probe_response(request: requests.PreparedRequest) -> WireResponse:
        """Fail base probes transiently or until exhaustion before supplying the token realm."""
        nonlocal probes
        probes += 1
        if persistent or probes == 1:
            return WireResponse(request, status, headers={"Retry-After": "5"})
        return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})

    def token_response(request: requests.PreparedRequest) -> WireResponse:
        """Record one synthetic token negotiation without network access."""
        nonlocal tokens
        tokens += 1
        return WireResponse(request, 200, b'{"token":"synthetic"}')

    def assert_released(delay: float) -> None:
        """Ensure neither a retryable probe nor an object response retains the only pool slot."""
        assert worker._download_context.active == 0

    adapter.routes[BASE + BLOB] = object_response
    adapter.routes[BASE + "/v2/"] = probe_response
    adapter.routes[TOKEN_ORIGIN + "/token"] = token_response
    original = RegistryClient(TransportConfig(
        "registry.example", username=CREDENTIALS[0], password=CREDENTIALS[1],
        enable_retries=budget is not None,
        retry_config=RetryConfig(max_retries=budget, status_codes=(status,)) if budget is not None else None,
    ))
    retry_budget = 3 if budget is None else budget
    expected_retries = retry_budget if persistent else min(2, retry_budget)
    successful = not persistent and retry_budget >= 2
    with (
        patch("regshape.libs.transport.download._DownloadAdapter", return_value=adapter),
        patch("regshape.libs.transport.middleware.time.sleep", side_effect=assert_released) as sleep,
        DownloadTransport(original, DownloadOptions.sequential()) as worker,
    ):
        worker._session.trust_env = False
        with worker.get(BLOB, stream=True, allow_redirects=redirects) as response:
            assert response.status_code == (200 if successful else status)
            if successful:
                assert response.content == PAYLOAD
        assert worker._download_context.active == 0
    assert probes == (retry_budget + 1 if persistent else (1 if retry_budget == 0 else 2))
    assert tokens == (0 if persistent or retry_budget == 0 else 1)
    assert objects == (retry_budget + 1 if persistent else {0: 1, 1: 3, 2: 4, 3: 4}[retry_budget])
    assert sleep.call_count == expected_retries
    assert all(call.args == (5.0,) for call in sleep.call_args_list)
    assert all(response.close_calls == 1 for response in adapter.responses)


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("auth", [challenge(ATTACKER), 'Basic realm="foreign"', None])
def test_redirected_401_never_negotiates_registry_credentials(
    tmp_path: Path, wire: WireAdapter, middleware: bool, bounded: bool, auth: str | None,
) -> None:
    """Foreign 401s fail before token exchange or no-challenge /v2/ fallback, and release owned output."""
    wire.reply(BASE + BLOB, 307, headers={"Location": CDN + "/payload"})
    wire.reply(CDN + "/payload", 401, headers={"WWW-Authenticate": auth} if auth else {})
    wire.reply(ATTACKER + "/token", 200, b'{"token":"synthetic-token"}')
    wire.reply(BASE + "/v2/", 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})
    with pytest.raises(AuthError, match="response origin") as caught:
        download(middleware, tmp_path / "blob", bounded)
    assert [request.url for request in wire.sent] == [BASE + BLOB, CDN + "/payload"]
    assert all("Authorization" not in request.headers for request in wire.sent)
    assert wire.responses[-1].close_calls == 1
    assert not list(tmp_path.iterdir())
    assert all(value not in str(caught.value) for value in (*CREDENTIALS, CDN))


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("auth", [challenge(ATTACKER), None])
def test_redirected_probe_401_cannot_select_a_foreign_realm(
    tmp_path: Path, wire: WireAdapter, middleware: bool, bounded: bool, auth: str | None,
) -> None:
    """Both the legacy plain probe and hook-preserving probes validate their actual final issuer."""
    wire.reply(BASE + BLOB, 401)
    wire.reply(BASE + "/v2/", 302, headers={"Location": CDN + "/challenge"})
    wire.reply(CDN + "/challenge", 401, headers={"WWW-Authenticate": auth} if auth else {})
    wire.reply(ATTACKER + "/token", 200, b'{"token":"synthetic-token"}')
    with pytest.raises(AuthError, match="response origin"):
        download(middleware, tmp_path / "blob", bounded)
    assert len(wire.sent) == 3
    assert wire.responses[0].close_calls == 1
    assert wire.responses[-1].close_calls == 1
    assert not any(request.url.startswith(ATTACKER) for request in wire.sent)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("middleware", [False, True])
@pytest.mark.parametrize("probe", [False, True])
@pytest.mark.parametrize("retry_unauthorized", [False, True])
@pytest.mark.parametrize("registry", ["registry.example", "Docker.IO"])
def test_registry_issued_external_realm_and_signed_cdn_success(
    tmp_path: Path, wire: WireAdapter, middleware: bool, probe: bool, retry_unauthorized: bool,
    registry: str,
) -> None:
    """A trusted issuer may delegate tokens externally; signed-CDN success remains credential-free."""
    base = "https://registry-1.docker.io" if registry == "Docker.IO" else BASE

    def registry_response(request: requests.PreparedRequest) -> WireResponse:
        """Challenge unauthenticated registry access and redirect the negotiated retry."""
        if "Authorization" not in request.headers:
            return WireResponse(
                request, 401,
                headers={} if probe else {"WWW-Authenticate": challenge(TOKEN_ORIGIN)},
            )
        return WireResponse(request, 307, headers={"Location": CDN + "/payload"})

    wire.routes[base + BLOB] = registry_response
    wire.reply(base + "/v2/", 302, headers={"Location": base + "/challenge"})
    wire.reply(base + "/challenge", 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})
    wire.reply(TOKEN_ORIGIN + "/token", 200, b'{"token":"synthetic-token"}')
    wire.reply(
        CDN + "/payload", 401 if retry_unauthorized else 200,
        b"" if retry_unauthorized else PAYLOAD,
        {"WWW-Authenticate": challenge(ATTACKER)} if retry_unauthorized else {},
    )
    wire.reply(ATTACKER + "/token", 200, b'{"token":"attacker-token"}')
    if retry_unauthorized:
        with pytest.raises(AuthError, match="response origin"):
            download(middleware, tmp_path / "blob", registry=registry)
        assert not list(tmp_path.iterdir())
    else:
        result = download(middleware, tmp_path / "blob", registry=registry)
        assert result.digest == DIGEST
        assert (tmp_path / "blob").read_bytes() == PAYLOAD
    token_requests = [request for request in wire.sent if request.url.startswith(TOKEN_ORIGIN)]
    assert len(token_requests) == 1
    expected = "Basic " + base64.b64encode(":".join(CREDENTIALS).encode()).decode()
    assert token_requests[0].headers["Authorization"] == expected
    assert all("Authorization" not in request.headers for request in wire.sent if request.url.startswith(CDN))
    assert not any(request.url.startswith(ATTACKER) for request in wire.sent)
    assert wire.responses[0].close_calls == 1
    assert wire.responses[-1].close_calls == 1


@pytest.mark.parametrize("middleware", [False, True])
def test_anonymous_signed_cdn_success_still_works(
    tmp_path: Path, wire: WireAdapter, middleware: bool,
) -> None:
    """An anonymously readable redirected blob does not require origin equality for a successful body."""
    wire.reply(BASE + BLOB, 307, headers={"Location": CDN + "/payload"})
    wire.reply(CDN + "/payload", 200, PAYLOAD)
    assert download(middleware, tmp_path / "blob").digest == DIGEST
    assert len(wire.sent) == 2
    assert all("Authorization" not in request.headers for request in wire.sent)


@pytest.mark.parametrize("middleware", [False, True])
def test_adapter_control_reproduces_disclosure_when_guard_is_removed(
    tmp_path: Path, wire: WireAdapter, middleware: bool,
) -> None:
    """Negative control: only disabling the guard reproduces synthetic credential disclosure plus digest success."""
    wire.reply(BASE + BLOB, 307, headers={"Location": CDN + "/payload"})

    def foreign(request: requests.PreparedRequest) -> WireResponse:
        """Challenge once, then serve valid digest-matching bytes after the unsafe exchange."""
        prior = sum(item.url == CDN + "/payload" for item in wire.sent)
        return WireResponse(
            request, 401 if prior == 1 else 200,
            b"" if prior == 1 else PAYLOAD,
            {"WWW-Authenticate": challenge(ATTACKER)} if prior == 1 else {},
        )

    wire.routes[CDN + "/payload"] = foreign
    wire.reply(ATTACKER + "/token", 200, b'{"token":"synthetic-token"}')
    with patch("regshape.libs.transport.client.require_authentication_origin"), patch(
        "regshape.libs.transport.middleware.require_authentication_origin",
    ), patch(
        "regshape.libs.transport.download.require_authentication_origin",
    ):
        assert download(middleware, tmp_path / "blob").digest == DIGEST
    exposed = [item for item in wire.sent if item.url.startswith(ATTACKER)]
    assert len(exposed) == 1 and exposed[0].headers["Authorization"].startswith("Basic ")


@pytest.mark.parametrize("actual", [
    None, "", "/v2/", "https://cdn.example/v2/", "http://registry.example/v2/",
    "https://registry.example:444/v2/", "https://user@registry.example/v2/",
    "https://registry.example:bad/v2/", " https://registry.example/v2/",
    "https://registry.example\\other/v2/",
])
def test_auth_origin_rejects_missing_malformed_or_changed_origin(actual: str | None) -> None:
    """Unknown response identity is never replaced with the original requested URL."""
    prepared = requests.Request("GET", BASE + "/v2/").prepare()
    response = WireResponse(prepared, 401)
    response.url = actual
    with pytest.raises(AuthError, match="response origin"):
        require_authentication_origin(response, BASE)
    assert response.close_calls == 1


def test_auth_origin_normalizes_host_case_and_default_port() -> None:
    """Equivalent HTTPS origins pass without closing a response still owned by the caller."""
    response = WireResponse(requests.Request("GET", BASE + "/v2/").prepare(), 401)
    response.url = "https://REGISTRY.example:443/v2/"
    require_authentication_origin(response, BASE)
    assert response.close_calls == 0
    response.close()


@pytest.mark.parametrize("middleware", [False, True])
def test_rejected_response_close_error_does_not_mask_origin_error(
    tmp_path: Path, wire: WireAdapter, middleware: bool,
) -> None:
    """A failing close preserves the rejection and prevents all credential negotiation."""
    wire.reply(BASE + BLOB, 307, headers={"Location": CDN + "/payload"})
    original_close = WireResponse.close

    def foreign(request: requests.PreparedRequest) -> WireResponse:
        """Return a cross-origin challenge whose owned close fails after releasing its stream."""
        response = WireResponse(request, 401, headers={"WWW-Authenticate": challenge(ATTACKER)})

        def fail_close() -> None:
            """Release the body and raise a secondary cleanup fault."""
            original_close(response)
            raise OSError("synthetic close failure")

        response.close = fail_close
        return response

    wire.routes[CDN + "/payload"] = foreign
    with pytest.raises(AuthError, match="response origin"):
        download(middleware, tmp_path / "blob")
    assert len(wire.sent) == 2 and not list(tmp_path.iterdir())
