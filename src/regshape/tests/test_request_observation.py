"""Physical adapter, auth and nonbuffering lifecycle contracts with a synthetic dispatch ledger.

The adapter stub replaces only network I/O; real Requests redirect, buffering,
hook and upload orchestration remains in use on current and minimum urllib3.
"""

import gzip
import io
import sys
import threading
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import pytest
import requests
from urllib3.response import HTTPResponse

from regshape.libs._http import ClosingResponse
from regshape.libs.decorators import RequestReportCollector, TelemetryConfig, telemetry_session
from regshape.libs.decorators.call_details import http_request
from regshape.libs.decorators.sanitization import ReportURLContext, sanitize_report_url
from regshape.libs.errors import AuthError, RequestReportError
from regshape.libs.transport import RegistryClient, RetryConfig, TransportConfig
from regshape.libs.transport.download import DownloadTransport
from regshape.libs.blobs import DownloadOptions
from regshape.tests.test_download_transport import server as server

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                                reason="Report spooling requires native private namespaces")
BASE = "https://registry.example"
PATH = "/v2/repo/blobs/sha256:" + "a" * 64


class _ImmutableError(RuntimeError):
    """Reject attribute mutation to expose exception-ownership regressions in context wrappers."""

    def __setattr__(self, name, value):
        """Disallow helpers assigning traceback or attaching diagnostics to the primary error."""
        raise AssertionError("Primary exception was mutated")


class _Network:
    """A deterministic clock and ordered physical dispatch/consumption ledger."""

    def __init__(self) -> None:
        """Start synthetic operation time with no network calls or route responses."""
        self.now = 100.0
        self.routes = []
        self.ledger = []
        self.raw = []
        self.reads = 0
        self.read_error = None

    def clock(self) -> float:
        """Expose monotonic seconds advanced only at explicit transport/consumer boundaries."""
        return self.now

    def send(self, request, **kwargs):
        """Consume the actual prepared upload once, then return headers or raise the supplied error."""
        self.ledger.append((request.method, request.url))
        uploaded = bytearray()
        body = request.body
        if hasattr(body, "read"):
            while chunk := body.read(3):
                uploaded.extend(chunk)
        elif isinstance(body, bytes):
            uploaded.extend(body)
        elif body is not None and not isinstance(body, str):
            for chunk in body:
                uploaded.extend(chunk)
        self.now += 2
        result = self.routes.pop(0)
        if isinstance(result, BaseException):
            raise result
        status, headers, payload = result
        network = self

        class Reader(io.BytesIO):
            """Record when payload bytes are consumed; header observation cannot advance reads."""

            def read(self, size=-1):
                """Advance the clock for each real read, retaining original I/O behavior."""
                network.reads += 1
                network.now += 3
                if network.read_error is not None and network.reads > 1:
                    raise network.read_error
                return super().read(size)

            def read1(self, size=-1):
                """Emulate a single network-buffer read even when the caller requests all bytes."""
                return self.read(2 if size is None or size < 0 else min(2, size))

        raw = HTTPResponse(
            body=Reader(payload), headers=headers, status=status,
            preload_content=False, decode_content=False, request_method=request.method,
        )
        self.raw.append(raw)
        response = requests.Response()
        response.status_code, response.headers = status, requests.structures.CaseInsensitiveDict(headers)
        response.raw, response.request, response.url = raw, request, request.url
        response.uploaded = bytes(uploaded)
        return response


@pytest.fixture
def network(monkeypatch):
    """Replace network dispatch and the monotonic clock, not Sessions or response readers."""
    network = _Network()

    def send(adapter, request, **kwargs):
        """Bind below observation and preserve native adapter access for authentication hooks."""
        response = network.send(request, **kwargs)
        response.connection = adapter
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    monkeypatch.setattr("time.perf_counter", network.clock)
    return network


@pytest.fixture
def reports(tmp_path):
    """Keep report views alive until all assertions and streamed responses have settled."""
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        yield collector


def _client(**kwargs):
    """Build a credential-isolated registry client without accessing the host credential store."""
    return RegistryClient(TransportConfig(
        "registry.example", username="synthetic-user", password="synthetic-password", **kwargs,
    ))


def _result(reports, network):
    """Compare physical dispatches and exact query-free endpoint identities with complete records.

    The independent ledger includes failed dispatches and every redirect/auth
    attempt. Methods and queries do not distinguish unique endpoints; raw
    opaque paths do, even when their rendered paths are identical.
    """
    [report] = reports.iter_reports()
    requests_ = list(report.iter_requests())
    assert report.collection.complete
    assert report.summary.request_attempt_count == len(network.ledger) == len(requests_)
    assert sorted(row.sequence for row in requests_) == list(range(1, len(requests_) + 1))
    for row in requests_:
        assert row.method == network.ledger[row.sequence - 1][0]
    endpoints = set()
    for _, url in network.ledger:
        parsed = urlsplit(url)
        endpoints.add((
            parsed.scheme.lower(), parsed.hostname.lower(),
            parsed.port if parsed.port is not None else (443 if parsed.scheme.lower() == "https" else 80),
            parsed.path or "/",
        ))
    assert report.summary.unique_endpoint_count == len(endpoints)
    return report, requests_, list(report.iter_calls())


@pytest.mark.parametrize("method", ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "CUSTOM", "A" * 129])
@pytest.mark.parametrize("middleware", [False, True])
def test_every_method_and_no_body_completes_at_headers(reports, network, method, middleware):
    """Ordinary and legacy requests count adapter dispatch once, including protocol-defined no-body replies."""
    network.routes = [(204, {}, b"")]
    with reports.operation("upload", "push"):
        response = _client(enable_middleware=middleware).request(method, PATH, stream=True)
        assert network.reads == 0
        network.now += 10
        response.close()
    _, rows, calls = _result(reports, network)
    assert rows[0].status == 204 and rows[0].body_state == "complete"
    assert rows[0].headers_s == rows[0].full_response_s == rows[0].elapsed_s == 2
    assert calls[0].chain_state == "complete"


@pytest.mark.parametrize("length", ["00", "0, 0", " 0 "])
def test_native_empty_framing_completes_without_reading(reports, network, length):
    """Use urllib3's validated empty framing, not a literal Content-Length spelling."""
    network.routes = [(200, {"Content-Length": length}, b"")]
    with reports.operation("download", "pull"):
        response = _client().get(PATH, stream=True)
        assert network.reads == 0
        network.now += 10
        response.close()
    _, [row], [call] = _result(reports, network)
    assert row.body_state == call.chain_state == "complete"
    assert row.full_response_s == row.headers_s == row.elapsed_s == 2
    assert row.received_body_bytes == 0


def test_invalid_range_metadata_does_not_reject_transport_request(reports, network, caplog):
    """A reversed range still reaches the server; only its invalid report annotation is omitted."""
    network.routes = [(416, {"Content-Length": "0"}, b"")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, headers={"Range": "bytes=9-3"}, stream=True) as response:
            assert response.request.headers["Range"] == "bytes=9-3"
            assert response.status_code == 416
    _, [row], [call] = _result(reports, network)
    assert row.status == 416 and call.range is None
    assert "Unrepresentable byte range omitted from HTTP report" in caplog.text


@pytest.mark.parametrize("suffix", [
    pytest.param("?" + "&".join(["x=y"] * 800), id="many-query-pairs"),
    pytest.param("/" + "p/" * 1200, id="many-path-segments"),
])
def test_expanded_sanitized_urls_do_not_prevent_actual_dispatch_or_redirect(reports, network, suffix):
    """Marker expansion beyond scalar limits preserves all five URL fields and actual request behavior."""
    path = PATH + suffix
    url = BASE + path
    shown = sanitize_report_url(url)
    assert len(url) < 4096 and len(shown) > 32768
    network.routes = [
        (307, {"Content-Length": "0", "Location": url}, b""),
        (204, {}, b""),
    ]
    with reports.operation("download", "pull"):
        with _client().get(path, stream=True) as response:
            assert response.status_code == 204
    report, [first, second], [call] = _result(reports, network)
    assert network.ledger == [("GET", url), ("GET", url)]
    assert call.original_endpoint == call.final_endpoint == call.last_endpoint == shown
    assert first.endpoint == first.redirect_target == second.endpoint == shown
    assert report.summary.redirect_hop_count == 1
    output = io.StringIO()
    report.write_json(output)
    assert shown in output.getvalue()


@pytest.mark.parametrize("field", ["name", "source", "destination"])
@pytest.mark.parametrize("fails", [False, True])
def test_expanded_operation_metadata_freezes_collection_without_blocking_dispatch(
    tmp_path, network, field, fails,
):
    """Oversized sanitized labels stay bounded while real operations and primary errors retain precedence."""
    url = BASE + PATH + "?" + "&".join(["x=y"] * 800)
    assert len(url) < 4096 and len(sanitize_report_url(url)) > 32768
    arguments = {"name": "download", "direction": "pull", field: url}
    primary = _ImmutableError("primary-canary") if fails else None
    network.routes = [primary if fails else (204, {}, b"")]
    verified = False
    with pytest.raises(RequestReportError, match="report_coverage"):
        with RequestReportCollector(spool_dir=tmp_path) as reports:
            if fails:
                with pytest.raises(_ImmutableError) as caught:
                    with reports.operation(**arguments):
                        _client().get(PATH, stream=True)
                assert caught.value is primary
            else:
                with reports.operation(**arguments):
                    with _client().get(PATH, stream=True) as response:
                        assert response.status_code == 204
            [report] = reports.iter_reports()
            assert network.ledger == [("GET", BASE + PATH)]
            assert report.summary.request_attempt_count == report.collection.missing_request_count == 1
            assert not report.collection.complete
            assert report.collection.failure.code == "report_coverage"
            assert getattr(report.operation, field) == "<redacted:oversized-metadata>"
            assert report.operation.outcome == ("failed" if fails else "succeeded")
            output = io.StringIO()
            report.write_json(output)
            assert len(output.getvalue()) < 32768
            assert "x=y" not in output.getvalue()
            verified = True
    assert verified


@pytest.mark.parametrize("origin", ["http://[fe80::1%25eth0]", "http://[fe80::1%25eth0]:5000"])
def test_scoped_ipv6_reporting_does_not_prevent_prepared_request_dispatch(reports, network, origin):
    """Reporting accepts the scoped authority that Requests actually prepares and dispatches."""
    url = origin + "/v2/"
    network.routes = [(204, {}, b"")]
    with reports.operation("scoped registry", "pull"):
        with http_request(url, "GET", stream=True) as response:
            assert response.status_code == 204
    _, [row], [call] = _result(reports, network)
    assert network.ledger == [("GET", url)]
    assert row.endpoint == call.original_endpoint == call.final_endpoint == url


@pytest.mark.parametrize("redirect", [False, True])
def test_digest_adapter_resends_are_authentication_attempts(reports, network, redirect):
    """Requests' adapter-level Digest resend starts an attempt, retaining any subsequent redirect."""
    network.routes = [
        (401, {"Content-Length": "0", "WWW-Authenticate": 'Digest realm="test", nonce="nonce", qop="auth"'}, b""),
        *([(302, {"Content-Length": "0", "Location": "/final"}, b"")] if redirect else []),
        (200, {"Content-Length": "6"}, b"abcdef"),
    ]
    with reports.operation("download", "pull"):
        with http_request(BASE + PATH, "GET", stream=True,
                          auth=requests.auth.HTTPDigestAuth("user", "password")) as response:
            assert response.content == b"abcdef"
    report, rows, calls = _result(reports, network)
    assert [row.attempt for row in rows] == ([1, 2, 2] if redirect else [1, 2])
    assert [row.hop for row in rows] == ([0, 0, 1] if redirect else [0, 0])
    assert rows[0].redirect_to_sequence is None
    assert report.summary.redirect_hop_count == int(redirect)
    assert len({row.call_id for row in rows}) == 1
    assert [call.reason for call in calls] == ["initial", "authentication"]
    assert all(call.chain_state == "complete" for call in calls)


def test_digest_resend_error_keeps_primary_and_failed_attempt(reports, network):
    """An adapter-level auth resend failure belongs to its new attempt without changing the exception."""
    primary = _ImmutableError("private-digest-canary")
    network.routes = [
        (401, {"Content-Length": "0", "WWW-Authenticate": 'Digest realm="test", nonce="nonce", qop="auth"'}, b""),
        primary,
    ]
    with reports.operation("download", "pull"):
        with pytest.raises(_ImmutableError) as caught:
            http_request(BASE + PATH, "GET", auth=requests.auth.HTTPDigestAuth("user", "password"))
        assert caught.value is primary
    _, rows, calls = _result(reports, network)
    assert [row.attempt for row in rows] == [1, 2]
    assert rows[0].failure is None and rows[0].redirect_to_sequence is None
    assert rows[1].failure.stage == "dispatch"
    assert [call.chain_state for call in calls] == ["complete", "failed"]
    assert calls[1].reason == "authentication"


@pytest.mark.skipif(not hasattr(HTTPResponse, "json"), reason="Native raw JSON is version-optional")
@pytest.mark.parametrize("valid", [False, True])
def test_native_raw_json_observes_transfer_before_parsing(reports, network, valid):
    """Raw JSON parsing retains native results/errors after accounting for the complete transfer."""
    payload = b'{"value": 1}' if valid else b"not-json"
    network.routes = [(200, {"Content-Length": str(len(payload))}, payload)]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            if valid:
                assert response.raw.json() == {"value": 1}
            else:
                with pytest.raises(ValueError):
                    response.raw.json()
    _, [row], [call] = _result(reports, network)
    assert row.received_body_bytes == len(payload)
    assert row.body_state == call.chain_state == "complete"
    assert row.failure is None


def test_stream_eof_includes_backpressure_without_eager_reads(reports, network):
    """Headers arrive before any payload read; full response includes caller pauses through iterator EOF."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        response = _client().get(PATH, stream=True)
        assert network.reads == 0
        chunks = response.iter_content(3)
        network.now += 7
        assert next(chunks) == b"abc"
        network.now += 11
        assert list(chunks) == [b"def"]
        response.close()
    _, rows, calls = _result(reports, network)
    assert rows[0].headers_s == 2
    expected = 2 + 7 + 11 + 3 * network.reads
    assert rows[0].full_response_s == rows[0].elapsed_s == expected
    assert rows[0].received_body_bytes == 6 and rows[0].sent_body_bytes == 0
    assert calls[0].chain_elapsed_s == expected and calls[0].chain_headers_s == 2


@pytest.mark.parametrize("consume", ["none", "prefix", "zero", "readinto"])
def test_close_before_eof_is_incomplete(reports, network, consume):
    """Closing or zero-byte reads never fabricate EOF or a complete body duration."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        response = _client().get(PATH, stream=True)
        if consume == "prefix":
            assert response.raw.read(2) == b"ab"
        elif consume == "zero":
            assert response.raw.read(0) == b""
        elif consume == "readinto":
            assert response.raw.readinto(bytearray(2)) == 2
        network.now += 5
        response.close()
        response.close()
    _, rows, calls = _result(reports, network)
    assert rows[0].headers_s == 2 and rows[0].full_response_s is None
    assert rows[0].body_state == "incomplete" and rows[0].elapsed_s >= 7
    assert calls[0].chain_state == "incomplete"


def test_buffered_compressed_body_counts_encoded_bytes(reports, network):
    """Requests retains decoding behavior while the report counts only encoded payload bytes."""
    encoded = gzip.compress(b"payload" * 100)
    network.routes = [(200, {"Content-Length": str(len(encoded)), "Content-Encoding": "gzip"}, encoded)]
    with reports.operation("download", "pull"):
        response = _client().get(PATH)
        assert response.content == b"payload" * 100
    _, rows, _ = _result(reports, network)
    assert rows[0].body_state == "complete" and rows[0].received_body_bytes == len(encoded)
    assert rows[0].full_response_s > rows[0].headers_s


def test_raw_iteration_preserves_urllib3_decoding_and_encoded_counts(reports, network):
    """Raw iteration delegates urllib3's decoder rather than substituting undecoded readline calls."""
    encoded = gzip.compress(b"first\nsecond\nlast")
    network.routes = [(200, {"Content-Length": str(len(encoded)), "Content-Encoding": "gzip"}, encoded)]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            assert list(response.raw) == [b"first\n", b"second\n", b"last"]
    _, [row], _ = _result(reports, network)
    assert row.body_state == "complete" and row.received_body_bytes == len(encoded)


@pytest.mark.parametrize("complete", [False, True])
def test_finite_decoded_read_waits_for_pending_decoder_output(reports, network, complete):
    """Encoded EOF cannot complete a finite read while modern urllib3 still holds unconsumed decoder input."""
    payload = b"a" * 100_000
    encoded = gzip.compress(payload)
    network.routes = [(200, {"Content-Length": str(len(encoded)), "Content-Encoding": "gzip"}, encoded)]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            prefix = response.raw.read(200, decode_content=True)
            assert prefix and payload.startswith(prefix)
            partial = len(prefix) < len(payload)
            network.now += 7
            if complete and partial:
                remaining = bytearray()
                while chunk := response.raw.read(65_536, decode_content=True):
                    remaining.extend(chunk)
                assert remaining == payload[len(prefix):]
    _, [row], [call] = _result(reports, network)
    consumed = complete or not partial
    assert row.body_state == ("complete" if consumed else "incomplete")
    assert (row.full_response_s is not None) is consumed
    if complete and partial:
        assert row.full_response_s == call.chain_elapsed_s
        assert row.full_response_s >= row.headers_s + 7


@pytest.mark.parametrize("mode", ["complete", "prefix", "error"])
def test_raw_context_manager_preserves_observation_and_close_ownership(reports, network, mode):
    """Raw context ownership observes EOF/early close and propagates the exact consumer failure."""
    error = _ImmutableError("raw-consumer")
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with pytest.raises(_ImmutableError) if mode == "error" else nullcontext() as caught:
        with reports.operation("download", "pull"):
            with _client().get(PATH, stream=True) as response:
                with response.raw as raw:
                    assert raw is response.raw
                    assert raw.read(6 if mode == "complete" else 2) == (
                        b"abcdef" if mode == "complete" else b"ab"
                    )
                    if mode == "error":
                        raise error
                assert raw.closed
    if mode == "error":
        assert caught.value is error
    _, [row], [call] = _result(reports, network)
    assert row.body_state == ("complete" if mode == "complete" else "incomplete")
    assert row.received_body_bytes == (6 if mode == "complete" else 2)
    assert call.chain_state == ("failed" if mode == "error" else row.body_state)
    assert network.raw[0].closed


def test_multihop_post_transform_records_each_real_dispatch(reports, network):
    """Redirects retain transformed methods, per-hop clocks and links without duplicating payloads."""
    network.routes = [
        (302, {"Location": "/middle", "Content-Length": "1"}, b"x"),
        (307, {"Location": "https://storage.example/final?sig=secret", "Content-Length": "1"}, b"y"),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("upload", "push"):
        assert _client().post(PATH, data=b"body").content == b"ok"
    _, rows, calls = _result(reports, network)
    assert [r.hop for r in rows] == [0, 1, 2]
    assert [r.method for r in rows] == ["POST", "GET", "GET"]
    assert [r.redirect_to_sequence for r in rows] == [2, 3, None]
    assert all(r.body_state == "complete" for r in rows)
    assert calls[0].redirect_response_s == sum(r.full_response_s for r in rows[:2])
    assert calls[0].chain_headers_s < calls[0].chain_elapsed_s
    assert "secret" not in repr(rows) + repr(calls)
    assert len(calls) == 1 and calls[0].chain_state == "complete"


@pytest.mark.parametrize("storage_host", ["registry.example", "storage.example"])
def test_contextual_three_hop_routes_match_dispatch_ledger(reports, network, storage_host):
    """Keep distinct same-host storage routes through proposed, physical and terminal boundaries."""
    digest = "a" * 64
    object_path = f"/docker/registry/v2/blobs/sha256/aa/{digest}/data"
    first = f"https://{storage_host}{object_path}?X-Amz-Expires=300&sig=first-secret"
    relative = f"/registry-v2{object_path}?sig=second-secret"
    network.routes = [
        (307, {"Location": first, "Content-Length": "0"}, b""),
        (307, {"Location": relative, "Content-Length": "0"}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    context = ReportURLContext("registry", BASE, repository="repo", digest="sha256:" + digest)
    with reports.operation("download", "pull"):
        assert _client().get(PATH, url_context=context).content == b"ok"
    report, rows, [call] = _result(reports, network)
    expected = [
        BASE + PATH,
        first.replace("first-secret", "<redacted:signature>"),
        f"https://{storage_host}" + relative.replace("second-secret", "<redacted:signature>"),
    ]
    assert [row.endpoint for row in rows] == expected
    assert [row.redirect_target for row in rows] == [*expected[1:], None]
    assert [row.redirect_to_sequence for row in rows] == [2, 3, None]
    assert [url for _, url in network.ledger] == [
        BASE + PATH, first, f"https://{storage_host}{relative}",
    ]
    assert call.original_endpoint == BASE + PATH
    assert call.final_endpoint == call.last_endpoint == expected[-1]
    assert report.summary.unique_endpoint_count == 3
    assert report.summary.redirect_hop_count == 2
    assert all(row.headers_s == 2 for row in rows)


@pytest.mark.parametrize("target,expected", [
    ("https://foreign.example/v2/repo/blobs/" + "sha256:" + "a" * 64,
     "https://foreign.example/" + "<redacted:unclassified-segment>/" * 3 + "sha256:" + "a" * 64),
    ("https://storage.example/download/capability-secret/" + "a" * 64,
     "https://storage.example/download/<redacted:path-credential>/" + "a" * 64),
    ("https://storage.example/docker/registry/v2/blobs/sha256/bb/" + "b" * 64 + "/data",
     "https://storage.example/" + "/".join(["<redacted:unclassified-segment>"] * 8)),
])
def test_redirect_context_requires_own_origin_template_and_known_digest(
    reports, network, target, expected,
):
    """A foreign registry lookalike or unrelated digest never gains operation-owned path trust."""
    network.routes = [
        (307, {"Location": target, "Content-Length": "0"}, b""),
        (200, {"Content-Length": "0"}, b""),
    ]
    context = ReportURLContext("registry", BASE, repository="repo", digest="sha256:" + "a" * 64)
    with reports.operation("download", "pull"):
        _client().get(PATH, url_context=context).close()
    _, [first, final], [call] = _result(reports, network)
    assert first.redirect_target == final.endpoint == call.final_endpoint == expected
    assert call.last_endpoint == expected


def test_blocked_contextual_target_is_not_a_final_endpoint(reports, network):
    """Record a resolved proposed capability route without following, replaying or reading its body."""
    target = "/download/capability-secret/" + "a" * 64
    network.routes = [(307, {"Location": target, "Content-Length": "4"}, b"body")]
    context = ReportURLContext("registry", BASE, repository="repo", digest="sha256:" + "a" * 64)

    def reject(response, **kwargs):
        """Retain the caller's pre-body redirect policy without consuming the proposed target."""
        raise AuthError("Redirect blocked")

    with reports.operation("download", "pull"):
        with pytest.raises(AuthError, match="Redirect blocked"):
            _client().get(PATH, url_context=context, stream=True, response_hook=reject)
        assert network.reads == 0
    report, [row], [call] = _result(reports, network)
    assert len(network.ledger) == 1 and report.summary.redirect_hop_count == 0
    assert row.redirect_target == BASE + "/download/<redacted:path-credential>/" + "a" * 64
    assert row.redirect_to_sequence is call.final_endpoint is None
    assert call.original_endpoint == call.last_endpoint == BASE + PATH
    assert call.chain_state == "blocked"


@pytest.mark.parametrize("error", [
    requests.ConnectionError("private-url"), KeyboardInterrupt(), _ImmutableError("immutable"),
])
def test_failed_intermediate_redirect_preserves_exception_and_chain(reports, network, error):
    """Failures before headers retain the real earlier hop without a fabricated final endpoint."""
    network.routes = [(302, {"Location": "/next", "Content-Length": "0"}, b""), error]
    with reports.operation("download", "pull"):
        with pytest.raises(type(error)) as caught:
            _client().get(PATH)
        if isinstance(error, requests.RequestException):
            assert caught.value is not error
            assert str(caught.value) == "Registry request failed: connection error."
            assert caught.value.__cause__ is caught.value.__context__ is None
        else:
            assert caught.value is error
    _, rows, calls = _result(reports, network)
    assert rows[0].redirect_to_sequence == 2
    assert rows[1].status is rows[1].headers_s is rows[1].full_response_s is None
    assert rows[1].body_state == "not_received" and rows[1].failure.stage == "dispatch"
    assert calls[0].final_endpoint is None
    assert calls[0].chain_state == ("cancelled" if isinstance(error, KeyboardInterrupt) else "failed")


@pytest.mark.parametrize("failure_site", ["caller_session", "response_hook"])
def test_disabled_dispatch_preserves_immutable_exception(network, monkeypatch, failure_site):
    """Unreported caller sessions and hooks keep their primary error through scope suspension."""
    error = _ImmutableError("immutable dispatch failure")

    def reject(*args, **kwargs):
        """Raise the same caller-owned immutable error at the selected Requests boundary."""
        raise error

    with requests.Session() as session:
        if failure_site == "caller_session":
            monkeypatch.setattr(session, "request", reject)
        else:
            network.routes = [(200, {"Content-Length": "0"}, b"")]
            session.hooks["response"] = [reject]
        with telemetry_session(TelemetryConfig(verbosity=0)):
            with pytest.raises(_ImmutableError) as caught:
                http_request(BASE + PATH, session=session)
        assert caught.value is error


@pytest.mark.parametrize("close_in_hook", [False, True])
def test_blocked_redirect_hook_never_dispatches_target(reports, network, close_in_hook):
    """A rejecting hook sees headers and can close before raising without losing its failure."""
    error = AuthError("Redirect blocked")
    network.routes = [(302, {"Location": "https://storage.example/secret", "Content-Length": "4"}, b"body")]

    def reject(response, **kwargs):
        """Exercise existing hook-owned close-before-raise semantics."""
        if close_in_hook:
            response.close()
        raise error

    with reports.operation("download", "pull"):
        with pytest.raises(AuthError) as caught:
            _client().get(PATH, stream=True, response_hook=reject)
        assert caught.value is error
        assert network.reads == 0
    _, rows, calls = _result(reports, network)
    assert len(rows) == 1 and rows[0].redirect_to_sequence is None
    assert rows[0].redirect_target is not None and rows[0].failure.stage == "headers"
    assert calls[0].chain_state == "blocked" and calls[0].final_endpoint is None
    assert network.raw[0].closed


@pytest.mark.parametrize("middleware", [False, True])
def test_ordinary_auth_get_post_and_asset_retry_have_explicit_causes(reports, network, middleware):
    """Token GET/refresh POST belong to Authentication; the challenged asset remains an asset."""
    challenge = f'Bearer realm="{BASE}/token",service="registry",scope="repository:repo:pull"'
    network.routes = [
        (401, {"WWW-Authenticate": challenge, "Content-Length": "0"}, b""),
        (401, {"Content-Length": "0"}, b""),
        (200, {"Content-Length": "15"}, b'{"token":"new"}'),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    client = RegistryClient(TransportConfig(
        "registry.example", enable_middleware=middleware,
        username="00000000-0000-0000-0000-000000000000", password="synthetic-refresh",
    ))
    with reports.operation("download", "pull"):
        assert client.get(PATH, url_context=ReportURLContext(
            "registry", BASE, repository="repo", digest="sha256:" + "a" * 64,
        )).content == b"ok"
    report, rows, calls = _result(reports, network)
    asset = [call for call in calls if call.group_id != "authentication"]
    auth = [call for call in calls if call.group_id == "authentication"]
    assert [call.attempt for call in asset] == [1, 2]
    assert [call.reason for call in asset] == ["initial", "authentication"]
    assert len({call.id for call in asset}) == 1
    assert [call.attempt for call in auth] == [1, 2]
    assert all((call.related_call_id, call.related_call_attempt) == (asset[0].id, 1) for call in auth)
    assert report.summary.authentication_request_count == 2
    assert [network.ledger[r.sequence - 1][0] for r in rows if r.call_id == auth[0].id] == ["GET", "POST"]
    token_url = BASE + "/token?service=registry&scope=repository%3Arepo%3Apull"
    assert [row.endpoint for row in sorted(rows, key=lambda row: row.sequence)] == [
        BASE + PATH, token_url, BASE + "/token", BASE + PATH,
    ]
    assert all(call.original_endpoint == call.final_endpoint == BASE + PATH for call in asset)


def test_status_and_connect_retries_keep_id_reason_and_ranges(reports, network):
    """Configured retries retain failed attempts and original inclusive range metadata."""
    network.routes = [
        requests.ConnectionError("synthetic"), (503, {"Content-Length": "0"}, b""),
        (206, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("download", "pull"):
        response = _client(enable_retries=True, retry_config=RetryConfig(
            max_retries=2, backoff_factor=0,
        )).get(PATH, headers={"Range": "bytes=3-4"}, url_context=ReportURLContext(
            "registry", BASE, repository="repo", digest="sha256:" + "a" * 64,
        ))
        assert response.content == b"ok"
    report, rows, calls = _result(reports, network)
    assert len(calls) == 3 and len({call.id for call in calls}) == 1
    assert [call.reason for call in calls] == ["initial", "retry", "retry"]
    assert [(call.range.start, call.range.end) for call in calls] == [(3, 4)] * 3
    assert rows[0].failure.code == "ConnectionError"
    assert all(row.sent_body_bytes == 0 for row in rows)
    assert report.summary.sent_body_bytes == 0
    assert all(row.endpoint == BASE + PATH for row in rows)
    assert all(call.original_endpoint == call.last_endpoint == BASE + PATH for call in calls)


@pytest.mark.parametrize("target", [
    "https://storage.example:bad/private-target-canary",
    "https://[malformed/private-target-canary",
])
def test_invalid_redirect_metadata_does_not_replace_rejecting_hook(reports, network, caplog, target):
    """Unrepresentable targets remain unknown, with safe diagnostics, rather than preempting transport policy."""
    error = _ImmutableError("hook-primary")
    network.routes = [(302, {"Location": target, "Content-Length": "0"}, b"")]
    hooks = []

    def reject(response, **kwargs):
        """Retain the existing redirect guard's exception and ownership."""
        hooks.append(response)
        raise error

    with reports.operation("download", "pull"):
        with pytest.raises(_ImmutableError) as caught:
            _client().get(PATH, stream=True, response_hook=reject)
    assert caught.value is error and len(hooks) == 1 and network.raw[0].closed
    _, [row], [call] = _result(reports, network)
    assert row.redirect_target is None and call.chain_state == "blocked"
    assert "Unrepresentable redirect target" in caplog.text
    assert "private-target-canary" not in caplog.text


def test_pooled_slots_excluded_and_existing_dispatch_count_not_duplicated(reports, network):
    """Pool/scheduler waits precede the adapter clock; original pooled counters remain independent."""
    network.routes = [(200, {"Content-Length": "2"}, b"ok")]
    with reports.operation("download", "pull"):
        transport = DownloadTransport(_client(), DownloadOptions.sequential())
        acquire = transport._acquire

        def delayed_acquire():
            """Insert a deterministic queue wait before the existing slot owner acquires."""
            network.now += 17
            acquire()

        transport._acquire = delayed_acquire
        with transport as root:
            with root.get(PATH, stream=True) as response:
                assert response.content == b"ok"
        assert transport.request_count == 1 and transport.active == 0
    report, rows, _ = _result(reports, network)
    assert rows[0].started_offset_s == 17
    assert rows[0].headers_s == 2
    assert report.summary.remote_elapsed_s < report.summary.operation_elapsed_s


@pytest.mark.parametrize("kind", ["file", "iterator"])
def test_nonseekable_upload_consumed_once(reports, network, kind):
    """Observation neither reads ahead nor adds seek/replay support to an upload."""
    network.routes = [(204, {}, b"")]
    reads = []

    class Source:
        """Expose a nonseekable read API whose exact consumption is independently measurable."""

        def __init__(self):
            """Retain a tiny synthetic source; production observation never copies this payload."""
            self.remaining = [b"abc", b"def", b""]

        def read(self, size=-1):
            """Return one chunk and record every transport-requested read."""
            reads.append(size)
            return self.remaining.pop(0)

    body = Source() if kind == "file" else iter([b"abc", b"def"])
    with reports.operation("upload", "push"):
        response = _client().put(PATH, data=body)
        assert response.uploaded == b"abcdef"
    _, rows, _ = _result(reports, network)
    assert rows[0].sent_body_bytes == 6
    if kind == "file":
        assert reads == [3, 3, 3]


@pytest.mark.parametrize("observed_adapter", [False, True])
def test_unsupported_borrowed_adapter_fails_before_dispatch(reports, network, observed_adapter):
    """Coverage errors are explicit, not success-shaped empty reports or global monkey patches."""
    with reports.operation("download", "pull"):
        with requests.Session() as session:
            if observed_adapter:
                from regshape.libs.transport.observation import ObservedHTTPAdapter

                session.mount("https://", ObservedHTTPAdapter())
            with pytest.raises(RequestReportError, match="report_coverage"):
                http_request(BASE + PATH, session=session)
    assert network.ledger == []


def test_finite_read_at_framed_eof_is_complete(reports, network):
    """A read that consumes the entire framed entity need not read again to prove completion."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            assert response.raw.read(6) == b"abcdef"
    _, rows, _ = _result(reports, network)
    assert rows[0].body_state == "complete" and rows[0].full_response_s == 5


def test_body_failure_after_prefix_retains_exact_error_and_consumed_bytes(reports, network):
    """A failed reader retains headers, partial encoded bytes and incomplete duration without retry."""
    error = RuntimeError("private-error-canary")
    network.read_error = error
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            chunks = response.iter_content(3)
            assert next(chunks) == b"abc"
            with pytest.raises(RuntimeError) as caught:
                next(chunks)
            assert caught.value is error
    _, rows, calls = _result(reports, network)
    assert rows[0].received_body_bytes == 3 and rows[0].failure.stage == "body"
    assert rows[0].full_response_s is None and rows[0].elapsed_s == 8
    assert calls[0].chain_state == "failed"
    assert "private-error-canary" not in repr(rows) + repr(calls)


@pytest.mark.parametrize("pooled", [False, True])
def test_http_call_from_hook_is_not_a_redirect_hop(reports, network, pooled):
    """Nested HTTP orchestration is a separate logical call while the outer response remains owned."""
    network.routes = [
        (200, {"Content-Length": "2"}, b"ok"),
        (204, {}, b""),
    ]

    def nested(response, **kwargs):
        """Perform one synthetic extra call as an existing consumer hook might do."""
        assert http_request(BASE + "/nested", session=root._session).status_code == 204
        return response

    with reports.operation("download", "pull"):
        transport = DownloadTransport(_client(), DownloadOptions.sequential()) if pooled else None
        with transport if pooled else nullcontext(_client()) as root:
            assert root.get(PATH, response_hook=nested).content == b"ok"
        if pooled:
            assert transport.request_count == 2 and transport.active == 0
    report, rows, calls = _result(reports, network)
    assert len(calls) == 2 and report.summary.redirect_hop_count == 0
    assert all(row.hop == 0 for row in rows)


@pytest.mark.parametrize("format", ["text", "json"])
@pytest.mark.parametrize("scoped", [False, True])
def test_auth_debug_output_never_exposes_tokens_payloads_or_redirect_headers(reports, network, monkeypatch, format, scoped):
    """Auth output omits untrusted response prose as well as token bodies and headers."""
    from regshape.libs.auth import registryauth

    token = "private-token-canary"
    payload = ('{"token":"' + token + '"}').encode()
    network.routes = [(200, {
        "Content-Length": str(len(payload)), "Location": BASE + "/secret-path-canary?sig=private-query-canary",
    }, payload)]
    send = network.send

    def send_with_private_reason(*args, **kwargs):
        """Emulate an authentication endpoint reflecting private data in its status reason."""
        response = send(*args, **kwargs)
        response.reason = "private-reason-canary"
        return response

    monkeypatch.setattr(network, "send", send_with_private_reason)
    output, log = io.StringIO(), io.StringIO()
    with telemetry_session(TelemetryConfig(
        debug_calls_enabled=True, output_format=format, output=output, log_file=log,
    )):
        with reports.operation("authentication", "pull") if scoped else nullcontext():
            assert registryauth._get_auth_token({
                "realm": BASE + "/token?secret=private-realm-canary", "service": "registry",
            }) == token
    exported = io.StringIO()
    if scoped:
        report, _, _ = _result(reports, network)
        report.write_json(exported)
        assert report.summary.authentication_request_count == 1
    else:
        assert list(reports.iter_reports()) == []
    combined = output.getvalue() + log.getvalue() + exported.getvalue()
    assert "private-" not in combined and "secret-path-canary" not in combined
    assert "200" in output.getvalue()


def test_pooled_redirect_counts_match_physical_adapter_dispatches(reports, network):
    """Pooled recursive Session.send calls reuse the chain and existing slot, not extra report attempts."""
    network.routes = [
        (302, {"Location": "/middle", "Content-Length": "0"}, b""),
        (307, {"Location": "https://storage.example/final", "Content-Length": "1"}, b"x"),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("download", "pull"):
        transport = DownloadTransport(_client(), DownloadOptions.sequential())
        with transport as root:
            with root.get(PATH, stream=True) as response:
                assert response.content == b"ok"
        assert transport.request_count == 3 and transport.active == 0
    report, rows, calls = _result(reports, network)
    assert len(calls) == 1 and [r.hop for r in rows] == [0, 1, 2]
    assert report.summary.redirect_hop_count == 2


def test_dispatch_failure_remains_primary_when_terminal_observer_also_fails(reports, network, monkeypatch, caplog):
    """Secondary observation failure cannot displace the safely classified transport failure."""
    primary = requests.ConnectionError("primary-canary")
    secondary = RequestReportError("spool_write")
    network.routes = [primary]
    with reports.operation("download", "pull") as scope:
        original = scope.finish_request

        def finish(*args, **kwargs):
            """Record the real terminal facts, then simulate a secondary observer failure."""
            original(*args, **kwargs)
            raise secondary

        monkeypatch.setattr(scope, "finish_request", finish)
        with pytest.raises(requests.ConnectionError) as caught:
            _client().get(PATH)
        assert caught.value is not primary
        assert str(caught.value) == "Registry request failed: connection error."
        assert caught.value.__cause__ is caught.value.__context__ is None
    _, rows, _ = _result(reports, network)
    assert rows[0].failure.stage == "dispatch"
    assert "preserving the original error" in caplog.text


def test_upload_source_failure_identity_and_consumed_prefix(reports, network):
    """Upload observation leaves callback/source errors with their existing owner, without replay."""
    primary = RuntimeError("source-canary")

    class Source:
        """Expose a nonseekable source that fails after one consumed chunk."""

        def __init__(self):
            """Start with exactly one chunk available."""
            self.first = True

        def read(self, size=-1):
            """Return the prefix once, then raise the same source failure."""
            if self.first:
                self.first = False
                return b"abc"
            raise primary

    with reports.operation("upload", "push"):
        with pytest.raises(RuntimeError) as caught:
            _client().put(PATH, data=Source())
        assert caught.value is primary
    _, rows, _ = _result(reports, network)
    assert rows[0].sent_body_bytes == 3 and rows[0].status is None


@pytest.mark.parametrize("error", [KeyboardInterrupt(), _ImmutableError("consumer")])
@pytest.mark.parametrize("complete", [False, True])
def test_stream_consumer_failure_is_retained_when_owner_closes(reports, network, error, complete):
    """Cancellation/callback errors outside the raw reader remain the primary failure during drainage."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with pytest.raises(type(error)) as caught:
        with reports.operation("download", "pull"):
            with ClosingResponse(_client().get(PATH, stream=True)) as response:
                if complete:
                    assert response.content == b"abcdef"
                else:
                    assert next(response.iter_content(3)) == b"abc"
                raise error
    assert caught.value is error
    report, rows, calls = _result(reports, network)
    cancelled = isinstance(error, KeyboardInterrupt)
    assert report.operation.outcome == ("cancelled" if cancelled else "failed")
    if complete:
        assert calls[0].chain_state == "complete" and rows[0].failure is None
        assert rows[0].full_response_s is not None
    else:
        assert calls[0].chain_state == ("cancelled" if cancelled else "failed")
        assert rows[0].failure.stage == "body" and rows[0].full_response_s is None


@pytest.mark.parametrize("method", ["iteration", "readlines", "readlines_zero", "readinto"])
def test_raw_iteration_remains_supported(reports, network, method):
    """The observer preserves raw file-like reads and complete byte accounting without another copy."""
    network.routes = [(200, {"Content-Length": "6"}, b"ab\ncd\n")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            if method == "iteration":
                assert list(response.raw) == [b"ab\n", b"cd\n"]
            elif method in {"readlines", "readlines_zero"}:
                hint = 0 if method == "readlines_zero" else -1
                assert response.raw.readlines(hint) == [b"ab\n", b"cd\n"]
            else:
                buffer = bytearray(6)
                assert response.raw.readinto(buffer) == 6 and buffer == b"ab\ncd\n"
    _, rows, _ = _result(reports, network)
    assert rows[0].body_state == "complete" and rows[0].received_body_bytes == 6


def test_raw_read1_preserves_optional_version_support_and_partial_eof(reports, network):
    """read1(None) is a partial read, and legacy versions must not falsely advertise the method."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    supported = False
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            supported = hasattr(network.raw[0], "read1")
            assert hasattr(response.raw, "read1") == supported
            if supported:
                assert response.raw.read1(None) == b"ab"
    _, rows, _ = _result(reports, network)
    assert rows[0].body_state == "incomplete" and rows[0].full_response_s is None
    assert rows[0].received_body_bytes == (2 if supported else 0)


@pytest.mark.parametrize("buffer_type", [bytearray, memoryview])
def test_buffer_protocol_upload_remains_unchanged_on_real_transport(reports, server, buffer_type):
    """Reporting must preserve urllib3's zero-copy bytes-like upload path rather than yield integers."""
    authority, state = server
    body = buffer_type(b"abc")
    client = RegistryClient(TransportConfig(
        authority, insecure=True, username="test-user", password="test-password",
    ))
    with reports.operation("upload", "push"):
        assert client.post("/token", data=body).status_code == 200
    [report] = reports.iter_reports()
    [request] = report.iter_requests()
    assert state.token_posts == 1 and bytes(body) == b"abc"
    assert request.sent_body_bytes == 3 and request.body_state == "complete"
    assert report.summary.request_attempt_count == 1 and report.collection.complete


def test_text_upload_keeps_native_transport_encoding_on_real_transport(reports, server):
    """TextIOBase uploads retain http.client's legacy text encoding path and unknown byte counts."""
    authority, state = server
    client = RegistryClient(TransportConfig(
        authority, insecure=True, username="test-user", password="test-password",
    ))
    with io.StringIO("abc") as body:
        with reports.operation("upload", "push"):
            assert client.post("/token", data=body).status_code == 200
        assert not body.closed and body.getvalue() == "abc"
    [report] = reports.iter_reports()
    [request] = report.iter_requests()
    assert state.token_posts == 1 and request.sent_body_bytes is None
    assert request.body_state == "complete" and report.collection.complete


def test_unproven_same_origin_auth_and_redirect_paths_never_reach_storage(reports, network):
    """Same-origin /v2 paths are not proof that opaque auth or redirect segments are public metadata."""
    realm = BASE + "/v2/auth/private-realm-canary"
    target = BASE + "/v2/download/private-redirect-canary"
    network.routes = [
        (401, {"WWW-Authenticate": f'Bearer realm="{realm}",service="registry"', "Content-Length": "0"}, b""),
        (200, {"Content-Length": "15"}, b'{"token":"new"}'),
        (302, {"Location": target, "Content-Length": "0"}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("download", "pull"):
        assert _client().get(PATH).content == b"ok"
    report, _, _ = _result(reports, network)
    output = io.StringIO()
    report.write_json(output)
    retained = output.getvalue().encode()
    for path in reports._store.path.parent.iterdir():
        if path.is_file():
            retained += path.read_bytes()
    assert b"private-realm-canary" not in retained
    assert b"private-redirect-canary" not in retained


@pytest.mark.parametrize("empty", [False, True])
def test_captured_http_times_exclude_delayed_terminal_persistence(reports, network, monkeypatch, empty):
    """Storage delays after observed headers/EOF cannot inflate those boundary timestamps."""
    from regshape.libs.decorators.request_report import ReportScope

    record_headers, finish_request = ReportScope.record_headers, ReportScope.finish_request

    def delayed_headers(scope, *args, **kwargs):
        """Delay acquiring the header store, after the observer has already seen arrival."""
        network.now += 19
        return record_headers(scope, *args, **kwargs)

    def delayed_finish(scope, *args, **kwargs):
        """Delay terminal metadata without moving EOF or protocol-defined no-body completion."""
        network.now += 23
        return finish_request(scope, *args, **kwargs)

    monkeypatch.setattr(ReportScope, "record_headers", delayed_headers)
    monkeypatch.setattr(ReportScope, "finish_request", delayed_finish)
    network.routes = [(204 if empty else 200, {"Content-Length": "0" if empty else "2"},
                       b"" if empty else b"ok")]
    with reports.operation("download", "pull"):
        assert _client().get(PATH).content == (b"" if empty else b"ok")
    report, [row], [call] = _result(reports, network)
    assert row.headers_s == call.chain_headers_s == 2
    expected = 2 if empty else 2 + 19 + 3 * network.reads
    assert row.full_response_s == row.elapsed_s == call.chain_elapsed_s == expected
    assert report.summary.remote_elapsed_s == expected


def test_manually_validated_probe_redirects_continue_one_chain(reports, network):
    """The auth probe's manual redirect policy links only actually dispatched validated targets."""
    from regshape.libs.transport.middleware import AuthMiddleware
    from regshape.libs.transport.models import RegistryRequest

    network.routes = [
        (302, {"Location": "/v2/probe-middle", "Content-Length": "0"}, b""),
        (307, {"Location": "/v2/probe-final", "Content-Length": "0"}, b""),
        (401, {"WWW-Authenticate": "Basic", "Content-Length": "0"}, b""),
    ]
    client = _client()
    with reports.operation("authentication", "pull"):
        response = AuthMiddleware._probe_v2_response(
            client._terminal_handler, RegistryRequest("GET", PATH, {}, allow_redirects=False),
            client.base_url,
        )
        response.raw_response.close()
    report, rows, calls = _result(reports, network)
    assert len(calls) == 1 and calls[0].chain_state == "complete"
    assert [row.hop for row in rows] == [0, 1, 2]
    assert [row.redirect_to_sequence for row in rows] == [2, 3, None]
    assert report.summary.redirect_hop_count == 2
    assert report.summary.authentication_request_count == 3


@pytest.mark.parametrize("first", [503, requests.ConnectionError("probe-connect")])
def test_manual_probe_transport_retries_start_new_attempts_before_continuation(reports, network, first):
    """A manual-hop capability must not turn downstream retries into invalid redirect continuations."""
    network.routes = [
        (401, {"Content-Length": "0"}, b""),
        (503, {"Content-Length": "0"}, b"") if first == 503 else first,
        (302, {"Location": "/v2/probe-next", "Content-Length": "0"}, b""),
        (401, {"WWW-Authenticate": "Basic", "Content-Length": "0"}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("download", "pull"):
        assert _client(enable_retries=True, retry_config=RetryConfig(
            max_retries=1, backoff_factor=0,
        )).get(PATH, allow_redirects=False).content == b"ok"
    report, rows, calls = _result(reports, network)
    auth = [call for call in calls if call.group_id == "authentication"]
    assert [call.attempt for call in auth] == [1, 2]
    assert [call.reason for call in auth] == ["initial", "retry"]
    assert len({call.id for call in auth}) == 1
    assert [row.hop for row in rows if row.call_id == auth[0].id] == [0, 0, 1]
    assert report.summary.redirect_hop_count == 1


@pytest.mark.parametrize("error", [RuntimeError("redirect-body"), KeyboardInterrupt()])
def test_redirect_body_failure_is_not_policy_blocking(reports, network, error):
    """A redirect interrupted while reading its body retains failure/cancellation rather than policy blocking."""
    network.routes = [(302, {"Location": "/next", "Content-Length": "4"}, b"body")]
    network.read_error = error
    with reports.operation("download", "pull"):
        with pytest.raises(type(error)) as caught:
            _client().get(PATH)
        assert caught.value is error
    _, [row], [call] = _result(reports, network)
    assert row.failure.stage == "body" and row.full_response_s is None
    assert call.chain_state == ("cancelled" if isinstance(error, KeyboardInterrupt) else "failed")


@pytest.mark.parametrize("api", ["data", "drain_conn"])
def test_raw_consuming_apis_observe_cached_data_and_native_drain(reports, network, api):
    """Native cached-data/drain APIs consume once and retain their original return values."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            if api == "data":
                assert response.raw.data == b"abcdef"
                reads = network.reads
                assert response.raw.data == b"abcdef" and network.reads == reads
            else:
                assert response.raw.drain_conn() is None
    _, [row], [call] = _result(reports, network)
    assert row.received_body_bytes == 6 and row.body_state == call.chain_state == "complete"


def test_native_drain_suppression_keeps_observed_partial_read_failure(reports, network):
    """Native drain may suppress an I/O failure, but the observer must still retain its incomplete body."""
    network.routes = [(200, {"Content-Length": "6"}, b"abcdef")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            assert response.raw.read(2) == b"ab"
            network.read_error = OSError("private-drain-canary")
            assert response.raw.drain_conn() is None
    _, [row], [call] = _result(reports, network)
    assert row.received_body_bytes == 2 and row.body_state == "incomplete"
    assert row.failure.stage == "body" and call.chain_state == "failed"


@pytest.mark.parametrize("status", [600, 999])
def test_unrepresentable_status_retains_response_and_header_timing(reports, server, status, caplog):
    """Transport-accepted status codes remain usable; reports omit only the out-of-schema status."""
    authority, state = server
    state.mode = "anonymous"
    state.failure_status = status
    state.pre_auth_failures = 1
    with http_request("http://" + authority + PATH, stream=True) as response:
        assert response.status_code == status
    state.pre_auth_failures = 1
    with reports.operation("download", "pull"):
        with http_request("http://" + authority + PATH, stream=True) as response:
            assert response.status_code == status and response.content == b""
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    [call] = report.iter_calls()
    assert row.status is None and row.failure is None
    assert row.headers_s is not None and row.full_response_s is not None
    assert row.body_state == call.chain_state == "complete"
    assert call.final_endpoint is not None
    assert "Unrepresentable response status omitted from HTTP report" in caplog.text


def test_long_query_does_not_change_real_dispatch_or_endpoint_identity(reports, server):
    """Discarded query length cannot prevent dispatch or split the query-independent endpoint count."""
    authority, state = server
    state.mode = "anonymous"
    url = "http://" + authority + PATH
    query = "private-query-canary" + "x" * 17000
    with reports.operation("download", "pull"):
        for target in (url, url + "?sig=" + query):
            with http_request(target) as response:
                assert response.content == state.payload
    [report] = reports.iter_reports()
    rows = list(report.iter_requests())
    assert state.requests == report.summary.request_attempt_count == len(rows) == 2
    assert report.summary.unique_endpoint_count == 1
    assert all(row.body_state == "complete" for row in rows)
    assert rows[1].endpoint == rows[0].endpoint + "?sig=<redacted:signature>"
    assert "private-query-canary" not in repr(rows) + repr(list(report.iter_calls()))


@pytest.mark.parametrize("header", [b"bytes=0-1", b"bytes=9-3"])
@pytest.mark.parametrize("diagnostics", ["none", "text", "json", "logging"])
def test_byte_valued_range_keeps_native_dispatch(reports, server, header, diagnostics, caplog):
    """Native byte headers reach the server unchanged with debug output or middleware logging enabled."""
    import logging

    authority, state = server
    state.mode = "anonymous"
    state.pre_auth_failures = 1
    state.failure_status = 206
    output = io.StringIO()
    caplog.set_level(logging.INFO, logger="regshape.transport")
    client = RegistryClient(TransportConfig(
        authority, insecure=True, username="synthetic-user", password="synthetic-password",
        enable_middleware=diagnostics == "logging", enable_logging=diagnostics == "logging",
    ))
    with telemetry_session(TelemetryConfig(
        debug_calls_enabled=diagnostics in {"text", "json"},
        output_format="json" if diagnostics == "json" else "text", output=output,
    )), reports.operation("download", "pull"):
        with client.get(PATH, headers={"Range": header}) as response:
            assert response.status_code == 206
            assert response.request.headers["Range"] == header
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    [call] = report.iter_calls()
    assert state.requests == report.summary.request_attempt_count == 1
    assert row.body_state == call.chain_state == "complete"
    if header == b"bytes=0-1":
        assert call.range.start == 0 and call.range.end == 1
    else:
        assert call.range is None


@pytest.mark.parametrize("output_format", ["text", "json"])
def test_redirected_debug_metadata_matches_final_prepared_request(network, output_format):
    """A real POST-to-GET 303 reports the destination request, not the original body metadata."""
    import json

    network.routes = [
        (303, {"Location": "/destination", "Content-Length": "0"}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    output, log = io.StringIO(), io.StringIO()
    with telemetry_session(TelemetryConfig(
        debug_calls_enabled=True, output_format=output_format, output=output, log_file=log,
    )):
        response = _client().post(
            PATH, data=b"body-canary", headers={"Content-Type": "application/octet-stream"},
        )
    assert response.content == b"ok"
    assert network.ledger == [("POST", BASE + PATH), ("GET", BASE + "/destination")]
    assert output.getvalue() == log.getvalue()
    if output_format == "json":
        request = json.loads(output.getvalue())["request"]
        assert request["method"] == "GET"
        assert request["url"] == sanitize_report_url(BASE + "/destination")
        assert "Content-Type" not in request["headers"] and "Content-Length" not in request["headers"]
        assert "content_length" not in request
    else:
        assert "> GET " in output.getvalue() and "> POST " not in output.getvalue()
        assert "> Content-Length:" not in output.getvalue() and "> Content-Type:" not in output.getvalue()


def test_long_redirect_paths_keep_exact_equality_and_safe_metadata(reports, network):
    """Long actual redirect targets remain dispatchable, redacted and distinct by their real paths."""
    target = "/private-path-canary/" + "x" * 17000 + "?sig=private-query-canary"
    network.routes = [
        (302, {"Location": target, "Content-Length": "0"}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with reports.operation("download", "pull"):
        with _client().get(PATH) as response:
            assert response.content == b"ok"
    report, rows, [call] = _result(reports, network)
    assert network.ledger[1][1] == BASE + target
    assert report.summary.unique_endpoint_count == 2
    assert report.summary.redirect_hop_count == 1
    assert rows[0].redirect_to_sequence == rows[1].sequence
    assert rows[1].body_state == call.chain_state == "complete"
    assert "private-path-canary" not in repr(rows) + repr(call)
    assert "private-query-canary" not in repr(rows) + repr(call)


@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("reader", ["read", "readinto"])
def test_native_drain_after_decoded_prefix_records_eof(reports, network, compressed, reader):
    """Native draining settles EOF even when a legacy decoder initially consumes only gzip headers."""
    payload = b"decoded body\n" * 10000
    encoded = gzip.compress(payload) if compressed else payload
    headers = {"Content-Length": str(len(encoded))}
    if compressed:
        headers["Content-Encoding"] = "gzip"
    network.routes = [(200, headers, encoded)]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            response.raw.decode_content = True
            if reader == "read":
                prefix = response.raw.read(1)
            else:
                buffer = bytearray(1)
                prefix = bytes(buffer[:response.raw.readinto(buffer)])
            assert prefix == payload[:len(prefix)]
            raw = network.raw[0]
            local = {name: vars(raw).get(name) for name in ("read", "_raw_read")}
            assert response.raw.drain_conn() is None
            assert {name: vars(raw).get(name) for name in local} == local
    _, [row], [call] = _result(reports, network)
    assert row.body_state == call.chain_state == "complete"
    assert row.full_response_s is not None and row.received_body_bytes == len(encoded)
    assert row.failure is None


@pytest.mark.parametrize("reader", ["read", "readinto"])
def test_empty_eof_with_unknown_counter_still_completes(reports, network, reader):
    """Unsupported encoded counters remain unknown without hiding a reader's empty EOF."""
    network.routes = [(200, {}, b"")]
    with reports.operation("download", "pull"):
        with _client().get(PATH, stream=True) as response:
            def unavailable():
                """Emulate an owned raw reader without a usable encoded-byte position."""
                raise io.UnsupportedOperation

            network.raw[0].tell = unavailable
            if reader == "read":
                assert response.raw.read(1) == b""
            else:
                assert response.raw.readinto(bytearray(1)) == 0
    _, [row], [call] = _result(reports, network)
    assert row.received_body_bytes is None
    assert row.body_state == call.chain_state == "complete"
    assert row.full_response_s is not None


@pytest.fixture
def chunked_server():
    """Serve real plain/compressed chunk framing without altering the installed HTTP parser."""
    payload = b"chunked body\n" * 100

    class Handler(BaseHTTPRequestHandler):
        """Return a short original entity using multiple framed network chunks."""

        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            """Keep synthetic transport details out of diagnostics."""

        def do_GET(self):
            """Encode payloads only on the explicit gzip route, then terminate chunk framing."""
            body = b"" if self.path == "/empty" else payload
            encoded = gzip.compress(body) if self.path == "/gzip" else body
            self.send_response(200)
            self.send_header("Transfer-Encoding", "chunked")
            if self.path == "/gzip":
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            for offset in range(0, len(encoded), 7):
                chunk = encoded[offset:offset + 7]
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_port}", payload
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


@pytest.mark.parametrize("encoding", ["plain", "gzip"])
@pytest.mark.parametrize("stream", [False, True])
def test_chunked_encoded_bytes_are_unknown_not_fabricated_zero(reports, chunked_server, encoding, stream):
    """Chunked transport consumption completes normally without trusting unsupported encoded tell counters."""
    origin, payload = chunked_server
    with reports.operation("download", "pull"):
        with http_request(origin + "/" + encoding, stream=stream) as response:
            assert response.content == payload
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    assert row.body_state == "complete" and row.full_response_s is not None
    assert row.received_body_bytes is None and report.summary.received_body_bytes is None
    assert report.collection.complete


@pytest.mark.parametrize("reader", ["read", "read1", "readline", "readinto"])
def test_empty_chunked_eof_is_independent_of_unknown_bytes(reports, chunked_server, reader):
    """Finite raw consumers recognize actual chunked EOF even though encoded counts become unknown."""
    origin, _ = chunked_server
    with reports.operation("download", "pull"):
        with http_request(origin + "/empty", stream=True) as response:
            if not hasattr(response.raw, reader):
                pytest.skip("Native raw reader API is version-optional")
            if reader == "readinto":
                assert response.raw.readinto(bytearray(1)) == 0
            else:
                assert getattr(response.raw, reader)(1) == b""
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    [call] = report.iter_calls()
    assert row.received_body_bytes is None
    assert row.body_state == call.chain_state == "complete"
    assert row.full_response_s is not None


@pytest.mark.parametrize("reader", ["read", "readinto"])
@pytest.mark.parametrize("complete", [False, True])
def test_chunked_gzip_header_progress_is_not_eof(reports, chunked_server, monkeypatch, reader, complete):
    """Finite legacy decoded reads may yield empty headers; later consumption owns completion time."""
    origin, payload = chunked_server
    clock = _Network()
    monkeypatch.setattr("time.perf_counter", clock.clock)
    with reports.operation("download", "pull"):
        with http_request(origin + "/gzip", stream=True) as response:
            response.raw.decode_content = True
            clock.now += 3
            if reader == "read":
                prefix = response.raw.read(1)
            else:
                buffer = bytearray(1)
                prefix = bytes(buffer[:response.raw.readinto(buffer)])
            assert payload.startswith(prefix) and len(prefix) < len(payload)
            clock.now += 5
            if complete:
                assert prefix + response.raw.read() == payload
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    [call] = report.iter_calls()
    assert row.received_body_bytes is None
    assert row.body_state == call.chain_state == ("complete" if complete else "incomplete")
    assert row.full_response_s == (8 if complete else None)
    assert row.elapsed_s == 8
