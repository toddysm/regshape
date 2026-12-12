"""Integrated CLI dispatch, retention, storage-failure and default-budget validation.

Only adapter I/O is synthetic. Existing library receivers, auth, redirect
policy, observers, publication and CLI finalization remain active. Resource
tests use pytest-owned private storage, never the layout benchmark fixtures.
"""

import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from urllib.parse import urlsplit

import pytest

from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.auth import registryauth
from regshape.cli.main import regshape
from regshape.libs.blobs import BlobDownload, DownloadOptions, get_blobs
from regshape.libs.catalog import list_catalog, list_catalog_all
from regshape.libs.decorators import (
    RequestReportCollector,
    TelemetryConfig,
    telemetry_session,
)
from regshape.libs.errors import RequestReportError
from regshape.libs.decorators.call_details import http_request
from regshape.libs.manifests import get_manifest
from regshape.libs.referrers import list_referrers
from regshape.libs.tags import list_tags, list_tags_all
from regshape.libs.transport.observation import observe_transfer
from regshape.tests.artifact_fixtures import address
from regshape.tests.test_artifact_options import runner as runner
from regshape.tests.test_pull_request_report import _registry
from regshape.tests.test_request_observation import (
    _Network,
    BASE,
    PATH,
    _client,
    _result,
    network as network,
    reports as reports,
)
from regshape.tests.test_request_report import _request
from regshape.tests.test_request_report_cli import (
    SOURCE,
    _payloads,
    isolated_telemetry as isolated_telemetry,
)

pytestmark = pytest.mark.skipif(
    sys.platform not in {"darwin", "linux"},
    reason="Native private report namespace required",
)


@pytest.mark.parametrize("worker", [False, True])
def test_unsafe_physical_redirects_match_independent_dispatch_ledger(tmp_path, network, worker):
    """Observed original/redirect/final/last values remain raw through real Requests redirects."""
    target = "https://storage.example/download/example-capability?sig=example-signature&unknown-name=example-value#example-fragment"
    network.routes = [(307, {"Location": target, "Content-Length": "0"}, b""),
                      (200, {"Content-Length": "2"}, b"ok")]
    output = io.StringIO()
    with RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe") as collector:
        with telemetry_session(TelemetryConfig(
            request_report_collector=collector, url_redaction="unsafe", output=output,
        )), collector.operation("redirect", "pull"):
            receive = observe_transfer(lambda: http_request(BASE + PATH).content)
            if worker:
                from contextvars import copy_context
                with ThreadPoolExecutor(max_workers=1) as pool:
                    assert pool.submit(copy_context().run, receive).result() == b"ok"
            else:
                assert receive() == b"ok"
        report, rows, calls = _result(collector, network)
        rows.sort(key=lambda row: row.sequence)
        assert [row.endpoint for row in rows] == [url for _, url in network.ledger]
        assert rows[0].redirect_target == network.ledger[1][1]
        assert calls[0].original_endpoint == network.ledger[0][1]
        assert calls[0].final_endpoint == calls[0].last_endpoint == network.ledger[1][1]
        assert report.url_redaction == "unsafe"
        assert "example-signature" in calls[0].final_endpoint


def test_safe_reentry_cannot_borrow_unsafe_parent_storage(tmp_path, network):
    """A fresh safe invocation inside an unsafe scope neither records raw URLs nor inherits its mode."""
    url = "https://storage.example/private?sig=example-safe-reentry-secret"
    network.routes = [(200, {"Content-Length": "2"}, b"ok"),
                      (200, {"Content-Length": "2"}, b"ok")]
    output = io.StringIO()
    with RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe") as collector:
        with telemetry_session(TelemetryConfig(
            request_report_collector=collector, url_redaction="unsafe", output=output,
        )), collector.operation("unsafe parent", "pull"):
            with telemetry_session(TelemetryConfig(debug_calls_enabled=True, output=output)):
                assert http_request(url).content == b"ok"
            assert "example-safe-reentry-secret" not in output.getvalue()
            assert http_request(BASE + PATH).content == b"ok"
        [report] = collector.iter_reports()
        assert report.summary.request_attempt_count == 1
        assert [row.endpoint for row in report.iter_requests()] == [BASE + PATH]
        assert b"example-safe-reentry-secret" not in collector._store.path.read_bytes()


@pytest.mark.parametrize("entry", ["wrapper", "session", "adapter"])
@pytest.mark.parametrize("mode,verbosity", [("safe", 1), ("unsafe", 0), ("safe-own", 1)])
def test_same_session_hook_suspends_unsafe_parent_attempt(tmp_path, network, entry, mode, verbosity):
    """Disabled/safe hook reentry cannot borrow an in-flight unsafe adapter/redirect attempt."""
    import requests

    from contextlib import nullcontext
    from regshape.libs.transport.observation import _ObservedSession

    nested_url = "https://storage.example/private?sig=example-nested-secret"
    target = "https://storage.example/redirect?sig=example-nested-redirect-secret"
    network.routes = [
        (200, {"Content-Length": "2"}, b"ok"),
        (307, {"Content-Length": "0", "Location": target}, b""),
        (200, {"Content-Length": "2"}, b"ok"),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    with (
        RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe") as collector,
        RequestReportCollector(spool_dir=tmp_path) as safe,
    ):
        with telemetry_session(TelemetryConfig(
            url_redaction="unsafe", request_report_collector=collector, output=io.StringIO(),
        )), collector.operation("parent", "pull"), _ObservedSession() as session:
            def reenter(response, **kwargs):
                """Reuse the actual in-flight session with a distinct safe or disabled invocation."""
                with telemetry_session(TelemetryConfig(
                    url_redaction="safe" if mode == "safe-own" else mode,
                    verbosity=verbosity, output=io.StringIO(),
                    request_report_collector=safe if mode == "safe-own" else None,
                )), (safe.operation("safe hook", "pull") if mode == "safe-own" else nullcontext()):
                    nested = (
                        http_request(nested_url, session=session) if entry == "wrapper"
                        else response.connection.send(requests.Request("GET", nested_url).prepare())
                        if entry == "adapter"
                        else session.get(nested_url)
                    )
                    if entry == "adapter":
                        assert nested.status_code == 307
                        nested.close()
                        nested = response.connection.send(requests.Request("GET", target).prepare())
                    assert nested.content == b"ok"
                return response

            assert http_request(BASE + PATH, session=session, hooks={"response": reenter}).content == b"ok"
            assert http_request(BASE + PATH, session=session).content == b"ok"
        [report] = collector.iter_reports()
        assert len(network.ledger) == 4
        assert report.collection.complete
        assert report.summary.request_attempt_count == 2 and report.summary.redirect_hop_count == 0
        assert [row.endpoint for row in report.iter_requests()] == [BASE + PATH, BASE + PATH]
        assert b"example-nested" not in collector._store.path.read_bytes()
        if mode == "safe-own":
            [safe_report] = safe.iter_reports()
            assert safe_report.collection.complete and safe_report.summary.request_attempt_count == 2
            assert safe_report.url_redaction == "safe"
            assert b"example-nested" not in safe._store.path.read_bytes()


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
def test_url_redaction_benchmark_accounts_for_signed_redirect_workload(mode):
    """The actual fresh-process driver completes 1,000 physical requests with all URL bytes counted."""
    script = Path(__file__).with_name("benchmark_url_redaction.py")
    root = Path(__file__).resolve().parents[3]
    result = subprocess.run(
        [sys.executable, str(script), "--worker", "--root", str(root),
         "--mode", mode, "--requests", "1000", "--concurrency", "4"],
        check=True, capture_output=True, text=True, timeout=120,
    )
    evidence = json.loads(result.stdout)
    assert evidence["collection"] == {"complete": True, "missing_request_count": 0, "failure": None}
    assert evidence["summary"]["request_attempt_count"] == 1000
    assert evidence["summary"]["logical_call_count"] == 750
    assert evidence["summary"]["authentication_request_count"] == 250
    assert evidence["summary"]["redirect_hop_count"] == 250
    assert evidence["summary"]["unique_endpoint_count"] == 253
    assert evidence["persisted_url_utf8_bytes"] > (3_000_000 if mode == "unsafe" else 0)
    assert evidence["spool_bytes"] <= 268435456 and evidence["cleanup_complete"]
    assert all(evidence[key] > 0 for key in ("collection_s", "text_s", "json_s", "peak_rss_bytes"))


@pytest.mark.parametrize("overrun", ["median", "p95", "rss", "spool"])
def test_url_redaction_benchmark_rejects_each_exact_budget_overrun(overrun):
    """A complete workload cannot pass when any elapsed, memory or URL-adjusted spool gate fails."""
    from regshape.tests.benchmark_url_redaction import _gates

    baseline = {
        "collection_s": 1.0, "text_s": 1.0, "json_s": 1.0,
        "peak_rss_bytes": 40 * 1024**2, "spool_bytes": 1024**2,
        "persisted_url_utf8_bytes": 1024**2,
    }
    reference = [dict(baseline) for _ in range(20)]
    candidate = [dict(baseline) for _ in range(20)]
    with pytest.raises(RuntimeError, match="Twenty complete samples"):
        _gates(reference[:-1], candidate)
    assert _gates(reference, candidate)["passed"]
    if overrun == "median":
        for sample in candidate:
            sample["collection_s"] = 1.200001
    elif overrun == "p95":
        candidate[-1]["text_s"] = candidate[-2]["text_s"] = 1.250001
    elif overrun == "rss":
        candidate[-1]["peak_rss_bytes"] += 8 * 1024**2 + 1
    else:
        candidate[-1]["persisted_url_utf8_bytes"] += 1024**2
        candidate[-1]["spool_bytes"] += 4 * 1024**2
        assert _gates(reference, candidate)["passed"]
        candidate[-1]["spool_bytes"] += 1
    assert not _gates(reference, candidate)["passed"]


@pytest.mark.parametrize("kind", ["tags", "catalog"])
@pytest.mark.parametrize("proven", [False, True])
@pytest.mark.parametrize("empty", [False, True])
def test_link_cursor_requires_current_page_evidence(reports, network, kind, proven, empty):
    """Follow functional Link cursors unchanged but never promote tag-shaped opaque tokens."""
    catalog = kind == "catalog"
    item = "team/app" if catalog else "release-1"
    cursor = item if proven else "opaque-cursor-canary"
    route = "/v2/_catalog" if catalog else "/v2/repo/tags/list"
    key = "repositories" if catalog else "tags"
    page = {key: [] if empty else [item]}
    final = {key: []}
    if not catalog:
        page["name"] = final["name"] = "repo"
    raw = json.dumps(page).encode()
    tail = json.dumps(final).encode()
    link = f'<{route}?n=1&last={cursor}>; rel="next"'
    network.routes = [
        (200, {"Content-Length": str(len(raw)), "Link": link}, raw),
        (200, {"Content-Length": str(len(tail))}, tail),
    ]
    with reports.operation("list", "pull"):
        if catalog:
            result = list_catalog_all(_client(), page_size=1).repositories
        else:
            result = list_tags_all(_client(), "repo", page_size=1).tags
    _, rows, calls = _result(reports, network)
    assert result == ([] if empty else [item])
    assert len(network.ledger) == len(rows) == len(calls) == 2
    assert cursor in network.ledger[1][1] or cursor.replace("/", "%2F") in network.ledger[1][1]
    shown = cursor.replace("/", "%2F") if proven and not empty else "<redacted:unclassified>"
    expected = BASE + route + "?n=1&last=" + shown
    assert rows[0].endpoint == BASE + route + "?n=1"
    assert rows[1].endpoint == calls[1].original_endpoint == calls[1].final_endpoint == expected
    assert b"opaque-cursor-canary" not in reports._store.path.read_bytes()


@pytest.mark.parametrize("catalog", [False, True])
def test_explicit_pagination_selector_is_public_without_an_asset_binding(reports, network, catalog):
    """A public single-page selector supplies evidence even without optional transfer attribution."""
    payload = b'{"repositories":[]}' if catalog else b'{"name":"repo","tags":[]}'
    network.routes = [(200, {"Content-Length": str(len(payload))}, payload)]
    with reports.operation("list", "pull"):
        if catalog:
            list_catalog(_client(), page_size=3, last="team/app")
        else:
            list_tags(_client(), "repo", page_size=3, last="release-1")
    _, [row], [call] = _result(reports, network)
    route = "/v2/_catalog" if catalog else "/v2/repo/tags/list"
    last = "team%2Fapp" if catalog else "release-1"
    assert row.endpoint == call.original_endpoint == call.last_endpoint == (
        BASE + route + "?n=3&last=" + last
    )


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize("worker", [False, True])
def test_middleware_http_before_and_after_continuation_has_independent_provenance(
    reports, network, semantic, worker,
):
    """Only terminal dispatches borrow operation evidence, even outside active adapter attempts."""
    payload = b'{"name":"repo","tags":[]}'
    network.routes = [(200, {"Content-Length": str(len(payload))}, payload)] * 3
    raw_url = BASE + "/v2/repo/tags/list?n=3&last=release-canary"

    def unrelated():
        """Use independent semantic evidence or raw HTTP that matches the outer public selector."""
        if semantic:
            assert list_tags(_client(), "other", page_size=3, last="nested").tags == []
        else:
            assert http_request(raw_url).content == payload

    def middleware(request, next_handler):
        """Exercise both sides of the continuation, where no physical attempt is active."""
        unrelated()
        response = next_handler(request)
        unrelated()
        return response

    def receive():
        """Keep the original worker identity available for the intended registry request."""
        return list_tags(
            _client(middlewares=[middleware]), "repo", page_size=3, last="release-canary",
        )

    with reports.operation("middleware isolation", "pull"):
        assert (observe_transfer(receive)() if worker else receive()).tags == []
    _, rows, calls = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    unclassified = "<redacted:unclassified>"
    unrelated_endpoint = (
        BASE + "/v2/other/tags/list?n=3&last=nested" if semantic else
        BASE + "/" + "/".join(["<redacted:unclassified-segment>"] * 4)
        + f"?n={unclassified}&last={unclassified}"
    )
    assert [row.endpoint for row in rows] == [unrelated_endpoint, raw_url, unrelated_endpoint]
    assert len({call.id for call in calls}) == 3
    assert all(row.attempt == 1 for row in rows)


@pytest.mark.parametrize("semantic", [False, True])
@pytest.mark.parametrize("worker", [False, True])
def test_operation_context_is_not_inherited_by_reentrant_or_later_http(
    reports, network, semantic, worker,
):
    """Reentrant semantic calls use their own evidence; raw calls never inherit an active worker's."""
    network.routes = [
        (200, {"Content-Length": "2"}, b"{}"),
        (200, {"Content-Length": "2"}, b"ok"),
        (200, {"Content-Length": "2"}, b"ok"),
    ]

    def hook(response, **kwargs):
        """Perform an independently classified call during Requests' active response-hook boundary."""
        if semantic:
            assert get_manifest(_client(), "other", "nested")[0] == "ok"
        else:
            assert http_request(BASE + PATH).content == b"ok"

    def middleware(request, next_handler):
        """Inject a hook without bypassing the real semantic operation or client observer."""
        request.response_hook = hook
        return next_handler(request)

    def receive():
        """Exercise either ordinary logical allocation or the coordinator's worker wrapper."""
        return get_manifest(_client(middlewares=[middleware]), "repo", "moving")

    with reports.operation("manifest and unrelated HTTP", "pull"):
        assert (observe_transfer(receive)() if worker else receive())[0] == "{}"
        assert http_request(BASE + PATH).content == b"ok"
    _, rows, calls = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    assert rows[0].endpoint == BASE + "/v2/repo/manifests/moving"
    if semantic:
        assert rows[1].endpoint == BASE + "/v2/other/manifests/nested"
    else:
        assert rows[1].endpoint == rows[2].endpoint
    assert "/repo/" not in rows[2].endpoint and "a" * 64 not in rows[2].endpoint
    assert len({call.id for call in calls}) == 3


@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("authentication", [False, True])
def test_debug_output_reentry_cannot_reuse_consumed_registry_dispatch(
    reports, network, monkeypatch, format_, authentication,
):
    """A telemetry sink cannot reuse registry or authentication evidence after the send finishes."""
    payload = b'{"token":"token-canary"}' if authentication else b'{"name":"repo","tags":[]}'
    network.routes = [
        (200, {"Content-Length": str(len(payload))}, payload),
        (200, {"Content-Length": "2"}, b"ok"),
    ]
    output = io.StringIO()
    write = output.write
    dispatched = False
    raw_url = BASE + (
        "/token?service=registry&scope=repository%3Arepo%3Apull" if authentication else
        "/v2/repo/tags/list?n=3&last=release-canary"
    )

    def reentrant_write(text):
        """Reenter exactly once while debug_call still owns the returned registry response."""
        nonlocal dispatched
        if not dispatched:
            dispatched = True
            assert http_request(raw_url).content == b"ok"
        return write(text)

    monkeypatch.setattr(output, "write", reentrant_write)
    with reports.operation("debug output reentry", "pull"):
        with telemetry_session(TelemetryConfig(
            debug_calls_enabled=True, output_format=format_, output=output,
        )):
            if authentication:
                assert registryauth._get_auth_token({
                    "realm": BASE + "/token", "service": "registry", "scope": "repository:repo:pull",
                }) == "token-canary"
            else:
                assert list_tags(_client(), "repo", page_size=3, last="release-canary").tags == []
    _, rows, calls = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    assert dispatched and rows[0].endpoint == raw_url
    assert "release-canary" not in rows[1].endpoint
    final_parameter = "scope" if authentication else "last"
    assert rows[1].endpoint.endswith(final_parameter + "=<redacted:unclassified>")
    assert len({call.id for call in calls}) == 2
    assert all(row.attempt == 1 for row in rows)


def test_referrer_subject_and_selected_type_survive_collection_without_group_binding(reports, network):
    """Referrer provenance retains the exact selected subject/type without an optional asset binding."""
    digest = "sha256:" + "a" * 64
    payload = b'{"schemaVersion":2,"manifests":[]}'
    network.routes = [(200, {"Content-Length": str(len(payload))}, payload)]
    with reports.operation("referrers", "pull"):
        assert not list_referrers(
            _client(), "repo", digest, artifact_type="application/example.sbom",
        ).manifests
    _, [row], [call] = _result(reports, network)
    expected = BASE + "/v2/repo/referrers/" + digest + "?artifactType=application%2Fexample.sbom"
    assert row.endpoint == call.original_endpoint == call.final_endpoint == call.last_endpoint == expected


@pytest.mark.parametrize("by_digest", [False, True])
def test_manifest_storage_redirect_uses_only_preexisting_operation_digest(reports, network, by_digest):
    """A tag alone cannot authorize a storage object even when the response advertises its digest."""
    payload = b"{}"
    digest = address(payload)
    hexadecimal = digest.split(":")[1]
    target = f"https://storage.example/download/private-capability/{hexadecimal}"
    network.routes = [
        (307, {"Content-Length": "0", "Location": target, "Docker-Content-Digest": digest}, b""),
        (200, {"Content-Length": "2"}, payload),
    ]
    with reports.operation("manifest", "pull"):
        assert get_manifest(_client(), "repo", digest if by_digest else "moving")[0] == "{}"
    _, [first, final], [call] = _result(reports, network)
    suffix = (
        f"/download/<redacted:path-credential>/{hexadecimal}" if by_digest
        else "/" + "/".join(["<redacted:unclassified-segment>"] * 3)
    )
    expected = "https://storage.example" + suffix
    assert first.redirect_target == final.endpoint == call.final_endpoint == expected


@pytest.mark.parametrize("command", ["artifact", "config", "layer", "blob", "manifest"])
@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("identity", [False, True])
def test_cli_auth_refresh_multihop_matches_physical_dispatches(
    tmp_path,
    monkeypatch,
    network,
    runner,
    command,
    format_,
    identity,
):
    """CLI stored-identity/ACR refresh retain success shapes and sanitized physical request reports."""
    root, objects, _, layer = _payloads()
    _registry(monkeypatch, network, root, objects)
    registry_send = network.send
    monkeypatch.setattr(
        "regshape.libs.transport.client.resolve_auth_credentials",
        lambda *args, **kw: (
            RegistryCredentials(identity_token="refresh-canary") if identity
            else RegistryCredentials("00000000-0000-0000-0000-000000000000", "refresh-canary")
        ),
    )
    challenged = False
    retained = []
    secrets = (
        "refresh-canary",
        "token-canary",
        "cookie-canary",
        "query-canary",
        "path-canary",
    )
    original_init = RequestReportCollector.__init__

    def acquire(collector, **kwargs):
        """Check every SQL parameter before retention and every committed private spool."""
        original_init(collector, spool_dir=tmp_path)
        write = collector._store.write

        def safe_write(statements):
            """Reject planted secrets before SQL execution, then inspect committed database bytes."""
            assert all(secret not in repr(statements) for secret in secrets)
            write(statements)
            raw = collector._store.path.read_bytes()
            assert all(secret.encode() not in raw for secret in secrets)

        monkeypatch.setattr(collector._store, "write", safe_write)
        retained.append(collector)

    monkeypatch.setattr(RequestReportCollector, "__init__", acquire)

    def dispatch(request, **kwargs):
        """Challenge once, refresh via GET/POST, then follow two real hops per selected object."""
        nonlocal challenged
        parsed = urlsplit(request.url)
        reference = parsed.path.rsplit("/", 1)[-1]
        if parsed.hostname == "storage.example":
            assert "Authorization" not in request.headers
            assert "Cookie" not in request.headers
            return registry_send(request, **kwargs)
        if parsed.path == "/token":
            status = 401 if request.method == "GET" else 200
            payload = b"" if status == 401 else b'{"token":"token-canary"}'
            result = status, {"Content-Length": str(len(payload))}, payload
        elif not challenged:
            challenged = True
            result = (
                401,
                {
                    "Content-Length": "0",
                    "WWW-Authenticate": 'Bearer realm="https://registry.example/token",service="registry",scope="repository:repo:pull"',
                    "Set-Cookie": "session=cookie-canary; Path=/",
                },
                b"",
            )
        elif parsed.path.startswith("/redirect/"):
            result = (
                307,
                {
                    "Content-Length": "0",
                    "Location": f"https://storage.example/path-canary/{reference}?sig=query-canary",
                },
                b"",
            )
        elif "/manifests/" in parsed.path and command != "manifest":
            return registry_send(request, **kwargs)
        else:
            result = (
                302,
                {
                    "Content-Length": "0",
                    "Location": f"/redirect/{reference}",
                },
                b"",
            )
        network.routes.append(result)
        return _Network.send(network, request, **kwargs)

    monkeypatch.setattr(network, "send", dispatch)
    output = tmp_path / "payload"
    if command == "artifact":
        args = ["artifact", "pull", "-a", SOURCE, "-o", str(output), "--json"]
    elif command in {"config", "layer"}:
        args = [command, "get", "-a", SOURCE, "-o", str(output), "--json"]
        if command == "layer":
            args += ["--index", "0"]
    elif command == "blob":
        args = [
            "blob",
            "get",
            "--repo",
            "registry.example/repo",
            "-d",
            next(d for d, raw in objects.items() if raw == layer),
            "-o",
            str(output),
        ]
    else:
        args = ["manifest", "get", "-a", SOURCE, "--raw"]
    if command != "manifest":
        args += ["--sequential"]
    log = tmp_path / "report.log"
    result = runner.invoke(
        regshape,
        [
            "--log-file",
            str(log),
            *args,
            "--no-progress",
            "--request-report",
            "--telemetry-format",
            format_,
        ],
    )
    assert result.exit_code == 0, (result.exception, result.stderr)
    assert len(retained) == 1 and retained[0]._store.closed
    assert log.read_text() == result.stderr
    assert all(secret not in result.stderr for secret in secrets)
    assert "\x1b" not in result.stderr
    expected_assets = (
        3 if command == "artifact" else 2 if command in {"config", "layer"} else 1
    )
    redirected_assets = expected_assets - int(
        command in {"artifact", "config", "layer"}
    )
    expected_dispatches = (2 if identity else 3) + expected_assets + 2 * redirected_assets
    expected_endpoints = 1 + expected_assets + 2 * redirected_assets
    assert len(network.ledger) == expected_dispatches
    if format_ == "json":
        report = json.loads(result.stderr)
        assert report["collection"]["complete"]
        assert report["summary"]["request_attempt_count"] == expected_dispatches
        assert report["summary"]["unique_endpoint_count"] == expected_endpoints
        assert report["summary"]["authentication_request_count"] == (1 if identity else 2)
        assert report["summary"]["redirect_hop_count"] == 2 * redirected_assets
        rows = sorted(report["requests"], key=lambda row: row["sequence"])
        assert [row["method"] for row in rows] == [
            method for method, _ in network.ledger
        ]
        auth_end = 2 if identity else 3
        assert [row["status"] for row in rows[:auth_end]] == ([401, 200] if identity else [401, 401, 200])
        auth_ids = {
            call["id"]
            for call in report["calls"]
            if call["group_id"] == "authentication"
        }
        assert rows[0]["call_id"] not in auth_ids
        assert {row["call_id"] for row in rows[1:auth_end]} == auth_ids
        assert [row["headers_s"] for row in rows] == [2] * expected_dispatches
        assert all(row["full_response_s"] is not None for row in rows)
    else:
        assert f"Requests attempted: {expected_dispatches}\n" in result.stderr
        assert f"Unique endpoints: {expected_endpoints}\n" in result.stderr
        assert f"Authentication requests: {1 if identity else 2}\n" in result.stderr
        assert f"Redirect hops followed: {2 * redirected_assets}\n" in result.stderr
        assert result.stderr.count("Time to headers: 2.000000 s") == expected_dispatches
    if command == "manifest":
        assert result.stdout == root.decode() + "\n"
    else:
        assert "request_report" not in json.loads(result.stdout)


def test_real_sqlite_lock_preserves_transfer_and_invalidates_exact_unique_count(
    tmp_path, network
):
    """A native writer lock freezes detail but never turns a received payload into transfer failure."""
    network.routes = [(200, {"Content-Length": "2"}, b"{}")]
    collector = RequestReportCollector(spool_dir=tmp_path)
    with pytest.raises(RequestReportError, match="spool_write"):
        with collector:
            with collector.operation("locked manifest", "pull"):
                with sqlite3.connect(collector._store.path, timeout=0) as blocker:
                    blocker.execute("BEGIN IMMEDIATE")
                    with telemetry_session(
                        TelemetryConfig(request_report_collector=collector)
                    ):
                        assert get_manifest(_client(), "repo", "moving")[0] == "{}"
                    blocker.rollback()
            [report] = collector.iter_reports()
            assert report.operation.outcome == "succeeded"
            assert not report.collection.complete
            assert report.collection.failure.code == "spool_write"
            assert report.summary.unique_endpoint_count is None
            assert (
                report.summary.request_attempt_count
                == report.collection.missing_request_count
                == 1
            )
            assert list(report.iter_requests()) == []
            assert len(network.ledger) == 1
            output = io.StringIO()
            report.write_json(output)
            assert (
                json.loads(output.getvalue())["summary"]["unique_endpoint_count"]
                is None
            )
    assert not collector._store.path.parent.exists()


def test_cancellation_report_waits_for_blocked_worker_draining(
    tmp_path, monkeypatch, network
):
    """A primary cancellation cannot finalize reporting or remove worker outputs before drainage."""
    first, second = b"first", b"second"
    _registry(
        monkeypatch, network, b"", {address(first): first, address(second): second}
    )
    send = network.send
    blocked, release, cancelled = Event(), Event(), Event()
    primary = KeyboardInterrupt()
    collector = RequestReportCollector(spool_dir=tmp_path)

    def dispatch(request, **kwargs):
        """Gate the second body while allowing the first worker to reach its progress callback."""
        response = send(request, **kwargs)
        read = response.raw._fp.read
        waiting = request.url.endswith(address(second))
        entered = False

        def read_body(size=-1):
            """Wait only at the first read, retaining native reader and byte accounting."""
            nonlocal entered
            if not entered:
                entered = True
                if waiting:
                    blocked.set()
                    assert release.wait(10)
                else:
                    assert blocked.wait(10)
            return read(size)

        response.raw._fp.read = read_body
        return response

    monkeypatch.setattr(network, "send", dispatch)

    def progress(event):
        """Cancel on the caller after one body committed progress while its peer remains blocked."""
        if event.bytes_completed and not cancelled.is_set():
            cancelled.set()
            raise primary

    def operation():
        """Drain the library operation before adding eleven seconds of local finalization."""
        with collector.operation("cancelled batch", "pull"):
            try:
                get_blobs(
                    _client(),
                    "repo",
                    [
                        BlobDownload(
                            address(raw),
                            output_path=tmp_path / name,
                            max_bytes=len(raw),
                        )
                        for name, raw in (("first", first), ("second", second))
                    ],
                    download_options=DownloadOptions(concurrency=2),
                    progress_callback=progress,
                )
            finally:
                network.now += 11

    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(operation)
            try:
                assert blocked.wait(10)
                assert cancelled.wait(10)
                assert not future.done()
                assert list(collector.iter_reports()) == []
                assert collector._store.path.exists()
            finally:
                release.set()
            with pytest.raises(KeyboardInterrupt) as caught:
                future.result(timeout=10)
            assert caught.value is primary
        report, rows, _ = _result(collector, network)
        assert report.operation.outcome == "cancelled"
        assert len(rows) == 2 and all(row.elapsed_s is not None for row in rows)
        assert (
            report.summary.operation_elapsed_s == report.summary.remote_elapsed_s + 11
        )
        assert collector._invocations[1].active_requests == 0
        assert not (tmp_path / "first").exists() and not (tmp_path / "second").exists()
    finally:
        release.set()
        collector.close()


def _run_benchmark(
    command: list[str], env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a benchmark in an owned session, killing its descendants on timeout/interruption.

    Follow the native Homebrew validation process-group pattern. Communicate
    borrows no terminal; failures propagate only after the driver is reaped.
    """
    with subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        settled = False
        try:
            stdout, stderr = process.communicate(timeout=60)
            settled = True
        finally:
            if not settled:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    print("Benchmark group exited before termination.", file=sys.stderr)
                process.wait(timeout=30)
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def test_benchmark_persists_paired_evidence_without_performance_acceptance(tmp_path):
    """The executable harness retains real on/off metrics, streamed output and cleanup outcomes."""
    output = tmp_path / "evidence.json"
    source = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(source)}
    result = _run_benchmark(
        [
            sys.executable,
            "-m",
            "regshape.tests.benchmark_request_report",
            "--requests",
            "1000",
            "--concurrency",
            "1",
            "--samples",
            "1",
            "--output",
            str(output),
        ],
        env,
    )
    assert result.returncode == 0, result.stderr
    evidence = json.loads(output.read_text())
    assert evidence["network_dispatches"] == 0
    assert evidence["performance_acceptance"] == "not-approved"
    off, on = evidence["records"]
    assert off["enabled"] is False and on["enabled"] is True
    assert off["spool_bytes_at_operation_end"] == 0 and off["render"] == {}
    assert (
        on["summary"]["request_attempt_count"]
        == on["summary"]["unique_endpoint_count"]
        == 1000
    )
    assert on["collection"]["complete"]
    assert 0 < on["spool_bytes_at_operation_end"] <= on["spool_budget_bytes"]
    assert on["sqlite_cache_kib"] == 2048
    assert all(
        record["cleanup_complete"] and record["operation_peak_rss_bytes"] > 0
        for record in (off, on)
    )
    assert all(render["characters"] > 0 for render in on["render"].values())
    [pair] = evidence["paired"]
    assert (
        pair["elapsed_delta_s"]
        == on["operation_elapsed_s"] - off["operation_elapsed_s"]
    )
    assert pair["operation_peak_rss_delta_bytes"] == (
        on["operation_peak_rss_bytes"] - off["operation_peak_rss_bytes"]
    )


def test_benchmark_sigterm_reaps_active_worker_and_removes_spool(tmp_path):
    """Terminate the real driver mid-sample and verify worker death, cleanup and no success evidence."""
    worker_pid = tmp_path / "worker.pid"
    output = tmp_path / "evidence.json"
    source = Path(__file__).resolve().parents[2]
    launcher = """
import sys
from pathlib import Path
from regshape.tests import benchmark_request_report as benchmark

pid_path = Path(sys.argv.pop(1))
spawn = benchmark.subprocess.Popen
def track(*args, **kwargs):
    \"\"\"Expose only the enabled worker PID to the parent termination oracle.\"\"\"
    process = spawn(*args, **kwargs)
    if "--enabled" in args[0]:
        pid_path.write_text(str(process.pid))
    return process
benchmark.subprocess.Popen = track
benchmark.main()
"""
    with subprocess.Popen(
        [
            sys.executable,
            "-c",
            launcher,
            str(worker_pid),
            "--requests",
            "100000",
            "--samples",
            "1",
            "--output",
            str(output),
        ],
        env={**os.environ, "PYTHONPATH": str(source), "TMPDIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as driver:
        try:
            deadline = time.monotonic() + 30
            while not (worker_pid.exists() and any(tmp_path.rglob("report.sqlite"))):
                assert driver.poll() is None, "Driver exited before enabled sample"
                assert time.monotonic() < deadline, "Enabled sample did not start"
                time.sleep(0.02)
            pid = int(worker_pid.read_text())
            os.kill(pid, 0)
            driver.send_signal(signal.SIGTERM)
            stdout, stderr = driver.communicate(timeout=15)
            assert driver.returncode == 128 + signal.SIGTERM, stderr
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
            assert not output.exists() and not stdout
            assert not list(tmp_path.glob("regshape-report-driver-*"))
        finally:
            try:
                os.killpg(driver.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            driver.wait(timeout=30)


def test_default_256_mib_boundary_reserves_growth_before_writes(tmp_path, monkeypatch):
    """Fill the real default store with bounded metadata transactions until its reservation rejects growth.

    Large scalar metadata avoids hundreds of thousands of setup transactions.
    Database bytes plus the memory rollback reservation must never exceed the
    actual 256 MiB ceiling, including the transaction that first fails.
    """
    collector = RequestReportCollector(spool_dir=tmp_path)
    store = collector._store
    budget = 268_435_456
    assert store.budget == budget
    path = store.path
    reservation = 0
    required_reservation = 0
    largest = 0

    def measure():
        """Measure owned file allocation plus the independent active rollback reservation."""
        nonlocal largest
        allocated = sum(entry.stat().st_size for entry in path.parent.iterdir())
        largest = max(largest, allocated + reservation)

    def trace(sql):
        """Observe native growth at statement boundaries, accounting for memory-journal reservation."""
        nonlocal reservation
        if sql == "BEGIN IMMEDIATE":
            reservation = required_reservation
        measure()

    store.db.set_trace_callback(trace)
    write = store.write

    def measured_write(statements):
        """Reserve independently from pre-transaction pages, then measure every completed/failed write."""
        nonlocal required_reservation, reservation
        pages = store.db.execute("PRAGMA page_count").fetchone()[0]
        required_reservation = pages * (4096 + 8) + 2 * 65536
        try:
            write(statements)
        finally:
            measure()
            reservation = 0

    monkeypatch.setattr(store, "write", measured_write)
    scalar = json.dumps("x" * (256 * 1024))
    with pytest.raises(RequestReportError, match="spool_limit"):
        with collector:
            with collector.operation("default budget", "pull") as scope:
                group = scope.add_group("Blob", kind="blob")
                _request(scope, group)
                for index in range(1024):
                    try:
                        store.write(
                            [
                                (
                                    "INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)",
                                    (
                                        1,
                                        "boundary-fixture",
                                        str(index),
                                        str(index),
                                        scalar,
                                    ),
                                )
                            ]
                        )
                    except RequestReportError as error:
                        assert error.code == "spool_limit"
                        scope._inv.freeze(error)
                        break
                else:
                    pytest.fail(
                        "Default spool budget did not reject bounded metadata growth"
                    )
                for _ in range(3):
                    _request(scope, group)
            [report] = collector.iter_reports()
            assert not report.collection.complete
            assert report.summary.request_attempt_count == 4
            assert report.collection.missing_request_count == 3
            assert report.summary.unique_endpoint_count is None
            assert len(list(report.iter_requests())) == 1
            assert path.stat().st_size > budget // 3
            assert largest <= budget
    assert not path.parent.exists()
