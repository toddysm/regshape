"""Verify opt-in CLI reports and quiet defaults against real models and dispatches.

Network fixtures replace only adapter I/O; commands retain SDK validation,
streaming, workers, publication, telemetry and result/error lifetimes.
"""

import io
import json
import os
import sys
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext

import click
import pytest
import requests

from regshape.libs.auth.credentials import RegistryCredentials
from regshape.cli.downloads import DownloadWarnings
from regshape.cli.main import regshape
from regshape.cli.request_report import render_text, request_reporting
from regshape.cli.telemetry import telemetry_options
from regshape.libs.blobs import DownloadStats, DownloadStatus
from regshape.libs.decorators import (
    ReportURLContext,
    RequestReportCollector,
    TelemetryConfig,
    configure_telemetry,
    get_telemetry_config,
    request_report_scope,
    telemetry_session,
    track_scenario,
    track_time,
)
from regshape.libs.decorators._request_report_store import ReportStore
from regshape.libs.decorators.request_report import Reference, RequestReport
from regshape.libs.decorators.sanitization import sanitize_report_location
from regshape.libs.errors import RequestReportError
from regshape.libs.models.blob import BlobInfo
from regshape.libs.models.mediatype import OCI_IMAGE_CONFIG, OCI_IMAGE_MANIFEST
from regshape.tests.artifact_fixtures import address, document, edge, write_layout
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414 - minimum Click fixture.
from regshape.tests.test_pull_request_report import _registry
from regshape.tests.test_push_request_report import _Registry
from regshape.tests.test_request_observation import _ImmutableError
from regshape.tests.test_request_observation import network as network  # noqa: PLC0414 - physical dispatch fixture.

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                                reason="Request report storage requires native private namespaces")
SOURCE = "registry.example/repo:moving"
URL = "https://registry.example/v2/repo/manifests/moving"
DIGEST = "sha256:" + "a" * 64


@pytest.fixture(autouse=True)
def isolated_telemetry(monkeypatch):
    """Keep retained CLI configs and credential resolution local to each test."""
    previous = get_telemetry_config()
    monkeypatch.setattr("regshape.libs.transport.client.resolve_auth_credentials", lambda *a, **kw: RegistryCredentials(None, None))
    configure_telemetry(TelemetryConfig())
    yield
    configure_telemetry(previous)


def _payloads():
    """Build a simple valid artifact with ordered config/layer descriptors and exact digests."""
    config, layer = b'{"architecture":"amd64","os":"linux"}', b"synthetic-layer"
    root = document(config=edge(config, OCI_IMAGE_CONFIG), layers=[edge(layer)])
    return root, {address(root): root, address(config): config, address(layer): layer}, config, layer


@pytest.mark.parametrize("command", ["artifact", "config", "layer", "blob", "manifest"])
@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("requested", [False, True])
def test_pull_leaves_keep_stdout_and_report_actual_requests(
    tmp_path, monkeypatch, network, runner, command, format_, requested,
):
    """Every pull leaf stays quiet by default; opt-in reports do not change bytes or result JSON."""
    root, objects, config, layer = _payloads()
    _registry(monkeypatch, network, root, objects)
    output = tmp_path / "output"
    if command == "artifact":
        args = ["artifact", "pull", "-a", SOURCE, "-o", str(output), "--json", "--sequential"]
    elif command in {"config", "layer"}:
        args = [command, "get", "-a", SOURCE, "-o", str(output), "--json", "--sequential"]
        if command == "layer":
            args += ["--index", "0"]
    elif command == "blob":
        args = ["blob", "get", "--artifact", f"registry.example/repo@{address(layer)}",
                "-o", str(output), "--sequential"]
    else:
        args = ["manifest", "get", "-a", SOURCE, "--raw"]
    args += ["--no-progress"]
    if requested:
        args += ["--request-report"]
    else:
        def forbidden(**kwargs):
            """Reject hidden report collection even when its output would not be printed."""
            raise AssertionError("default invocation allocated a report collector")

        monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", forbidden)
    result = runner.invoke(regshape, [*args, "--telemetry-format", format_])
    assert result.exit_code == 0, (result.stderr, result.exception)
    if command == "manifest":
        assert result.stdout == root.decode() + "\n"
    else:
        data = json.loads(result.stdout)
        assert "request_report" not in data and "report" not in data
        if command in {"config", "layer"}:
            assert len(data) == 8
            assert output.read_bytes() == (config if command == "config" else layer)
        elif command == "blob":
            assert output.read_bytes() == layer
    assert network.ledger
    if not requested:
        assert result.stderr == ""
        return
    if format_ == "json":
        [report] = map(json.loads, result.stderr.splitlines())
        assert report["type"] == "request_report"
        assert report["schema_version"] == 2 and report["url_redaction"] == "safe"
        assert report["summary"]["request_attempt_count"] == len(network.ledger)
        assert sorted(row["sequence"] for row in report["requests"]) == list(range(1, len(network.ledger) + 1))
        assert all(row["method"] == "GET" for row in report["requests"])
        assert report["collection"]["complete"]
    else:
        assert result.stderr.startswith("Pull request report\nURL disclosure: safe\n")
        for sequence in range(1, len(network.ledger) + 1):
            assert f"#{sequence}  GET " in result.stderr
        assert f"Requests attempted: {len(network.ledger)}\n" in result.stderr
        assert "Time to full response: 8.000000 s" in result.stderr
        assert "Authentication" in result.stderr and "\x1b" not in result.stderr


def test_text_and_json_use_stored_disclosure_provenance_and_library_url_strings(tmp_path):
    """The renderer labels the library's mode and never re-redacts contextual endpoints."""
    context = ReportURLContext("registry", "https://registry.example",
                               repository="repo", reference="moving")
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        with collector.operation("manifest", "pull") as scope:
            group = scope.add_group("Manifest", kind="manifest")
            call = scope.start_call(group, URL, url_context=context)
            sequence = scope.start_request(call, URL, "GET", url_context=context)
            scope.record_headers(sequence, 200)
            scope.finish_request(sequence, body_state="complete", sent_body_bytes=0, received_body_bytes=1)
            scope.finish_call(call, 1, state="complete", final_url=URL, last_url=URL, url_context=context)
        [report] = collector.iter_reports()
        text, structured = io.StringIO(), io.StringIO()
        with telemetry_session(TelemetryConfig()):
            render_text(report, text)
            report.write_json(structured)
        data = json.loads(structured.getvalue())
        assert text.getvalue().splitlines()[:2] == ["Pull request report", "URL disclosure: safe"]
        assert data["schema_version"] == 2 and data["url_redaction"] == report.url_redaction == "safe"
        assert data["requests"][0]["endpoint"] == URL
        assert f"GET {URL}" in text.getvalue()
        assert f"Original: {URL}" in text.getvalue()
        assert f"Final: {URL}" in text.getvalue()


@pytest.mark.parametrize("command", ["manifest", "blob", "chunked", "mount", "layout", "docker"])
@pytest.mark.parametrize("requested", [False, True])
def test_push_leaves_log_equivalent_report_without_changing_results(
    tmp_path, monkeypatch, network, runner, command, requested,
):
    """All push leaves require report opt-in; logs alone never enable report collection."""
    registry = _Registry(monkeypatch, network)
    root, objects, _, layer = _payloads()
    source = tmp_path / "source"
    source.write_bytes(root if command == "manifest" else layer)
    if command == "manifest":
        args = ["manifest", "put", "-a", SOURCE, "-f", str(source)]
    elif command in {"blob", "chunked"}:
        args = ["blob", "upload", "--artifact", f"registry.example/repo@{address(layer)}",
                "-f", str(source), "--no-progress"]
        if command == "chunked":
            args += ["--chunked", "--chunk-size", "3"]
    elif command == "mount":
        args = ["blob", "mount", "--artifact", f"registry.example/repo@{address(layer)}", "--from-repo", "source"]
    elif command == "layout":
        layout = tmp_path / "layout"
        write_layout(layout, root, objects, root_type=OCI_IMAGE_MANIFEST)
        args = ["layout", "push", "--path", str(layout), "--artifact", SOURCE, "--json", "--no-progress"]
    else:
        def export(image, output, **kwargs):
            """Replace only the local Docker export, leaving registry push entirely real."""
            network.now += 13
            write_layout(output, root, objects, root_type=OCI_IMAGE_MANIFEST)
        monkeypatch.setattr("regshape.libs.docker.operations.export_image", export)
        args = ["docker", "push", "-i", "local:latest", "--artifact", SOURCE, "--json", "--no-progress"]
    log = tmp_path / "requests.log"
    log.write_text("existing\n")
    if requested:
        args += ["--request-report"]
    else:
        def forbidden(**kwargs):
            """Catch default collection costs rather than only testing hidden output."""
            raise AssertionError("default invocation allocated a report collector")

        monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", forbidden)
    result = runner.invoke(regshape, ["--log-file", str(log), *args, "--telemetry-format", "json"])
    assert result.exit_code == 0, (result.stderr, result.exception)
    if command == "manifest":
        assert result.stdout == f"Pushed: {address(root)}\n"
    else:
        data = json.loads(result.stdout)
        assert "request_report" not in data and "report" not in data
    assert registry.publications or command in {"blob", "chunked", "mount"}
    if not requested:
        assert result.stderr == ""
        assert log.read_text() == "existing\n"
        return
    [report] = map(json.loads, result.stderr.splitlines())
    assert report["operation"]["direction"] == "push"
    assert log.read_text() == "existing\n" + result.stderr
    assert report["summary"]["request_attempt_count"] == len(network.ledger)
    assert [row["method"] for row in sorted(report["requests"], key=lambda r: r["sequence"])] == [
        method for method, _ in network.ledger
    ]
    assert report["summary"]["assets_uploaded"] == (0 if command == "mount" else
                                                  3 if command in {"layout", "docker"} else 1)
    assert report["collection"]["complete"]
    if command == "layout":
        assert report["operation"]["source"] == sanitize_report_location(str(layout))
    assert "private-session" not in result.stderr and "private-query" not in result.stderr


@pytest.mark.parametrize("command", [
    "artifact", "config", "layer", "blob", "manifest", "manifest_put",
    "upload", "chunked", "mount", "layout", "docker",
])
@pytest.mark.parametrize("requested", [False, True])
def test_transfer_errors_remain_visible_with_and_without_report(
    tmp_path, monkeypatch, network, runner, command, requested,
):
    """Every eligible command preserves its failure; only opt-in allocates and exports a report."""
    root, objects, _, layer = _payloads()
    source, output, log = tmp_path / "source", tmp_path / "output", tmp_path / "log"
    source.write_bytes(root if command == "manifest_put" else layer)
    if command in {"artifact", "config", "layer"}:
        args = [command, "pull" if command == "artifact" else "get",
                "-a", SOURCE, "-o", str(output), "--no-progress", "--sequential"]
        if command == "layer":
            args += ["--index", "0"]
    elif command == "manifest":
        args = ["manifest", "get", "-a", SOURCE, "--raw", "--no-progress"]
    elif command == "manifest_put":
        args = ["manifest", "put", "-a", SOURCE, "-f", str(source)]
    elif command in {"blob", "upload", "chunked", "mount"}:
        leaf = "get" if command == "blob" else "mount" if command == "mount" else "upload"
        args = ["blob", leaf, "--artifact", f"registry.example/repo@{address(layer)}"]
        if leaf == "mount":
            args += ["--from-repo", "source"]
        elif leaf == "get":
            args += ["-o", str(output), "--no-progress", "--sequential"]
        else:
            args += ["-f", str(source), "--no-progress"]
            if command == "chunked":
                args += ["--chunked", "--chunk-size", "3"]
    elif command == "layout":
        layout = tmp_path / "layout"
        write_layout(layout, root, objects, root_type=OCI_IMAGE_MANIFEST)
        args = ["layout", "push", "--path", str(layout), "--artifact", SOURCE, "--no-progress"]
    else:
        def export(image, output, **kwargs):
            """Keep Docker preparation local while exercising the real registry error path."""
            write_layout(output, root, objects, root_type=OCI_IMAGE_MANIFEST)

        monkeypatch.setattr("regshape.libs.docker.operations.export_image", export)
        args = ["docker", "push", "-i", "local:latest", "--artifact", SOURCE, "--no-progress"]
    if requested:
        args += ["--request-report"]
    else:
        def forbidden(**kwargs):
            """Ensure default error reporting never allocates diagnostic storage."""
            raise AssertionError("quiet failure allocated a report collector")

        monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", forbidden)
    network.routes = [requests.ConnectionError("private-connection-canary") for _ in range(16)]
    result = runner.invoke(regshape, [
        "--log-file", str(log), *args, "--telemetry-format", "json",
    ])
    assert result.exit_code == 1, (result.stderr, result.exception)
    assert result.stdout == "" and "Error" in result.stderr
    assert "private-connection-canary" not in result.stderr + log.read_text()
    assert network.ledger
    events = [json.loads(line) for line in result.stderr.splitlines() if line.startswith("{")]
    if requested:
        [report] = events
        assert report["type"] == "request_report"
        assert report["operation"]["outcome"] == "failed"
        assert report["summary"]["request_attempt_count"] == len(network.ledger)
        assert [json.loads(line) for line in log.read_text().splitlines()] == [report]
    else:
        assert not events and log.read_text() == ""


def test_independent_telemetry_does_not_enable_report(tmp_path, monkeypatch, network, runner):
    """Explicit debug/timing/metrics and logging still work without collecting any request report."""
    root, objects, _, _ = _payloads()
    _registry(monkeypatch, network, root, objects)

    def forbidden(*args, **kwargs):
        """Catch storage acquisition through either the adapter or an unexpected library path."""
        raise AssertionError("independent telemetry allocated report storage")

    monkeypatch.setattr("regshape.libs.decorators.request_report.ReportStore", forbidden)
    log = tmp_path / "telemetry.log"
    result = runner.invoke(regshape, [
        "--log-file", str(log), "manifest", "get", "-a", SOURCE, "--raw", "--no-progress",
        "--debug-calls", "--time-methods", "--time-scenarios", "--metrics",
        "--telemetry-format", "json",
    ])
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stdout == root.decode() + "\n"
    assert log.read_text() == result.stderr
    events = [json.loads(line) for line in result.stderr.splitlines()]
    kinds = {event["type"] for event in events}
    assert {"debug_call", "scenario", "metrics"} <= kinds
    assert any(event.get("methods") for event in events if event["type"] == "scenario")
    assert "request_report" not in kinds


def test_suppression_acquires_nothing_and_debug_flags_remain_opt_in(tmp_path, monkeypatch, network, runner):
    """Verbosity zero overrides explicit reports and other flags without acquiring storage."""
    root, objects, _, _ = _payloads()
    _registry(monkeypatch, network, root, objects)

    def forbidden():
        """Fail if a disabled command attempts collector acquisition."""
        raise AssertionError("disabled reporting allocated a collector")

    monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", forbidden)
    result = runner.invoke(regshape, [
        "manifest", "get", "-a", SOURCE, "--raw", "--no-progress", "-tv", "0",
        "--metrics", "--debug-calls", "--time-methods", "--time-scenarios",
        "--unsafe-urls", "--request-report",
    ])
    assert result.exit_code == 0 and result.stderr == ""
    assert result.stdout == root.decode() + "\n"


@pytest.mark.parametrize("format_", ["text", "json"])
def test_unsafe_cli_leaf_mode_warning_log_and_stored_provenance(tmp_path, network, runner, format_):
    """The thin flag selects library capture policy and keeps warnings off unchanged result stdout."""
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    url = "https://storage.example/private-capability?sig=example-signature&unknown-name=example-value#example-fragment"

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Use the same library scope acquisition as supported transfer leaves."""
        with request_report_scope("fixture", "pull") as scope:
            _observe(scope, scope.add_group("blob", kind="blob"), url)
        click.echo("unchanged")

    log = tmp_path / "unsafe.log"
    result = runner.invoke(command, ["--request-report", "--unsafe-urls", "--telemetry-format", format_], obj={"log_file": str(log)})
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stdout == "unchanged\n"
    assert result.stderr == log.read_text()
    assert result.stderr.count(UNSAFE_URL_WARNING) == 1
    assert "Unsafe request-report spool:" in result.stderr
    assert url in result.stderr
    if format_ == "json":
        warning, location, report = map(json.loads, result.stderr.splitlines())
        assert warning["type"] == "warning" and location["type"] == "diagnostic"
        assert report["url_redaction"] == "unsafe" and report["schema_version"] == 2
        assert report["calls"][0]["original_endpoint"] == url
    else:
        assert "URL disclosure: unsafe (credentials may be present)" in result.stderr


def test_unsafe_flag_does_not_add_debug_only_coverage_or_enable_diagnostics(runner):
    """A telemetry-only leaf remains inert without debug; selection has no environment default."""
    @click.command()
    @telemetry_options
    def command():
        """Expose current mode without invoking a URL-emitting diagnostic path."""
        click.echo(get_telemetry_config().url_redaction)

    selected = runner.invoke(command, ["--unsafe-urls"])
    assert selected.exit_code == 0 and selected.stdout == "unsafe\n" and selected.stderr == ""
    following = runner.invoke(command, [], env={"REGSHAPE_UNSAFE_URLS": "1"})
    assert following.exit_code == 0 and following.stdout == "safe\n" and following.stderr == ""


@pytest.mark.parametrize("reporting", [False, True])
@pytest.mark.parametrize("failure", [None, "error", "exit"])
def test_embedded_unsafe_leaf_restores_outer_policy_after_deferred_output(network, runner, reporting, failure):
    """Success/error and report/debug-only leaves cannot change a caller's subsequent disclosure."""
    from regshape.libs.decorators.call_details import http_request
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    url = "https://storage.example/private-capability?sig=embedded-secret"
    network.routes = [(200, {"Content-Length": "0"}, b"")] * 2
    outer_output = io.StringIO()
    outer = TelemetryConfig(debug_calls_enabled=True, output=outer_output)

    @telemetry_options
    def callback():
        """Exercise actual HTTP diagnosis followed by normal or failing deferred rendering."""
        assert get_telemetry_config().url_redaction == "unsafe"
        if isinstance(get_telemetry_config().output, io.TextIOWrapper):
            get_telemetry_config().output.reconfigure(write_through=True)
        with request_report_scope("embedded", "pull"):
            http_request(url).close()
        if failure == "error":
            raise click.ClickException("embedded failure")
        if failure == "exit":
            click.get_current_context().exit(1)
        click.echo("unchanged")

    command = click.command()(request_reporting(callback) if reporting else callback)
    with telemetry_session(outer):
        result = runner.invoke(command, [
            "--unsafe-urls", "--debug-calls", *(["--request-report"] if reporting else []),
        ])
        assert result.exit_code == (1 if failure else 0), (result.stderr, result.exception)
        assert "embedded-secret" in result.stderr
        assert result.stderr.count(UNSAFE_URL_WARNING) == 1
        if reporting:
            assert "URL disclosure: unsafe (credentials may be present)" in result.stderr
            if failure == "error":
                assert result.stderr.index("Error: embedded failure") < result.stderr.index("Pull request report")
        assert get_telemetry_config() is outer
        assert outer_output.getvalue() == ""
        http_request(url).close()
        assert outer_output.getvalue()
        assert "embedded-secret" not in outer_output.getvalue()
        assert UNSAFE_URL_WARNING not in outer_output.getvalue()


def test_dry_run_gets_library_owned_empty_report_without_a_client(tmp_path, monkeypatch, runner):
    """A local plan is not a registry upload and issues neither probes nor credential lookups."""
    root, objects, _, _ = _payloads()
    layout = tmp_path / "layout"
    write_layout(layout, root, objects, root_type=OCI_IMAGE_MANIFEST)

    def forbidden(*args, **kwargs):
        """Reject client construction on a local-only execution path."""
        raise AssertionError("dry run constructed a registry client")

    monkeypatch.setattr("regshape.cli.layout.RegistryClient", forbidden)
    result = runner.invoke(regshape, [
        "layout", "push", "--path", str(layout), "--artifact", SOURCE, "--dry-run",
        "--json", "--telemetry-format", "json", "--request-report",
    ])
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["dry_run"]
    report = json.loads(result.stderr)
    assert report["operation"]["source"] == sanitize_report_location(str(layout))
    assert report["requests"] == report["calls"] == []
    assert report["summary"]["request_attempt_count"] == report["summary"]["remote_elapsed_s"] == 0
    assert report["summary"]["assets_uploaded"] is None


def _observe(scope, group, url=URL, *, attempt=1, call_id=None, hops=1):
    """Record deterministic physical facts through public APIs without network or clock inference."""
    call_id = scope.start_call(
        group, url, attempt=attempt, call_id=call_id,
        reason="initial" if attempt == 1 else "authentication", registry_path=True,
    )
    for hop in range(hops):
        sequence = scope.start_request(
            call_id, url, "CUSTOM-METHOD", attempt=attempt, hop=hop, registry_path=True,
        )
        scope.record_headers(sequence, 307 if hop + 1 < hops else 200)
        scope.finish_request(
            sequence, body_state="complete", sent_body_bytes=0, received_body_bytes=3,
            redirect_to_sequence=sequence + 1 if hop + 1 < hops else None,
            redirect_target=url if hop + 1 < hops else None, registry_path=True,
        )
    scope.finish_call(
        call_id, attempt, state="complete", final_url=url, last_url=url,
        redirect_response_s=0.1, chain_headers_s=0.2, chain_elapsed_s=0.3, registry_path=True,
    )
    return call_id


def test_text_json_same_model_preserves_attempts_hops_order_and_untrusted_labels(tmp_path):
    """Text projects all stored rows and exact library totals without terminal injection or truncation."""
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        with collector.operation("fixture", "pull") as scope:
            group = scope.add_group("Layer 0\x1b[2J\u202e", kind="layer", digest=DIGEST,
                                    digest_source="descriptor")
            scope.add_reference(group, Reference(None, 0, "layer", "linux/amd64"))
            scope.add_reference(group, Reference(None, 2, "content", None))
            _observe(scope, "authentication", "https://auth.example/token?secret=canary")
            call = _observe(scope, group, hops=3)
            _observe(scope, group, call_id=call, attempt=2)
        [report] = collector.iter_reports()
        text, json_output = io.StringIO(), io.StringIO()
        render_text(report, text)
        report.write_json(json_output)
        data, rendered = json.loads(json_output.getvalue()), text.getvalue()
        assert rendered.index("Group: Authentication") < rendered.index("Group: Layer 0")
        for row in data["requests"]:
            assert f'#{row["sequence"]}  {row["method"]} {row["endpoint"]}' in rendered
            assert f'Time to full response: {row["full_response_s"]:.6f} s' in rendered
        assert rendered.count("  Call ") == len(data["calls"]) == 3
        assert "attempt 2 (authentication)" in rendered
        assert "Redirects to #3" in rendered and "Redirects to #4" in rendered
        assert "Redirect responses: 0.100000 s" in rendered
        assert "Original request to final headers: 0.200000 s" in rendered
        assert "Complete request chain: 0.300000 s" in rendered
        assert f'Requests attempted: {data["summary"]["request_attempt_count"]}' in rendered
        assert "ordinal: 0" in rendered and "ordinal: 2" in rendered
        assert DIGEST in rendered and "\x1b" not in rendered and "\u202e" not in rendered
        assert "canary" not in rendered and "canary" not in json_output.getvalue()


@pytest.mark.parametrize("direction", ["pull", "push"])
def test_heading_colors_follow_metadata_without_styling_prefix_or_body(tmp_path, direction):
    """Only complete typed heading values gain SGR; plain text and stored JSON stay identical."""
    kinds = [
        ("index", "95"), ("manifest", "96"), ("config", "93"),
        ("layer", "94"), ("blob", "94"), ("content", "94"),
        ("unknown", None), (None, None),
    ]
    headings = []
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        with collector.operation("fixture", direction) as scope:
            _observe(scope, "authentication", "https://auth.example/token")
            for ordinal, (kind, code) in enumerate(kinds, 1):
                name = f"Object {ordinal} (Manifest-looking label)"
                digest = f"sha256:{ordinal:064x}"
                group = scope.add_group(name, kind=kind, digest=digest, digest_source="descriptor")
                scope.add_reference(group, Reference(None, ordinal, "root", "linux/amd64"))
                _observe(scope, group, hops=2)
                value = f"{name} - {digest}"
                headings.append(f"Group: \x1b[{code}m{value}\x1b[0m" if code else f"Group: {value}")
        [report] = collector.iter_reports()
        colored, plain, structured = io.StringIO(), io.StringIO(), io.StringIO()
        render_text(report, colored, color=True)
        render_text(report, plain)
        report.write_json(structured)
        raw = colored.getvalue()
        assert [line for line in raw.splitlines() if line.startswith("Group: ")] == [
            "Group: Authentication", *headings,
        ]
        assert all("\x1b" not in line for line in raw.splitlines() if not line.startswith("Group: "))
        assert click.unstyle(raw) == plain.getvalue()
        assert "\x1b" not in plain.getvalue() and "\x1b" not in structured.getvalue()
        assert all(group["name"].startswith("Object ") for group in json.loads(
            structured.getvalue(),
        )["groups"] if group["category"] != "authentication")


@pytest.mark.parametrize("first,second,code", [
    ("config", "layer", "93"), ("layer", "config", "94"),
    ("content", "config", "94"), ("blob", "config", "94"),
])
def test_shared_asset_heading_keeps_first_library_kind_and_all_references(tmp_path, first, second, code):
    """Shared digests retain the first truthful classification, not the last or preferred role."""
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        with collector.operation("fixture", "pull") as scope:
            group = scope.add_group("First occurrence", kind=first, digest=DIGEST)
            scope.add_reference(group, Reference(None, 0, first, None))
            assert scope.add_group("Later occurrence", kind=second, digest=DIGEST) == group
            scope.add_reference(group, Reference(None, 1, second, None))
        [report] = collector.iter_reports()
        output = io.StringIO()
        render_text(report, output, color=True)
        raw = output.getvalue()
        assert f"Group: \x1b[{code}mFirst occurrence - {DIGEST}\x1b[0m\n" in raw
        assert "Later occurrence" not in raw
        assert f"  Reference: {first}; ordinal: 0;" in raw
        assert f"  Reference: {second}; ordinal: 1;" in raw


@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("terminal", [False, True])
@pytest.mark.parametrize("no_color", [None, "", "1"])
def test_terminal_heading_policy_never_colors_logs_or_json(
    tmp_path, monkeypatch, runner, format_, terminal, no_color,
):
    """Real invocation sinks honor terminal/NO_COLOR policy even when Click color is forced."""
    if no_color is None:
        monkeypatch.delenv("NO_COLOR", raising=False)
    else:
        monkeypatch.setenv("NO_COLOR", no_color)
    sink = io.StringIO()
    monkeypatch.setattr(sink, "isatty", lambda: terminal)
    original = runner.isolation

    @contextmanager
    def isolation(*args, **kwargs):
        """Replace only diagnostic stderr while preserving the runner's output lifecycle."""
        with original(*args, **kwargs) as streams:
            monkeypatch.setattr(sys, "stderr", sink)
            yield streams

    monkeypatch.setattr(runner, "isolation", isolation)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Exercise actual terminal and log adapters with a library-owned typed report."""
        with request_report_scope("fixture", "pull") as scope:
            group = scope.add_group("Manifest", kind="manifest", digest=DIGEST)
            _observe(scope, group)
        click.echo("done")

    log = tmp_path / "report.log"
    result = runner.invoke(command, ["--request-report", "--telemetry-format", format_],
                           obj={"log_file": str(log)}, color=True)
    assert result.exit_code == 0, result.exception
    assert result.stdout == "done\n"
    raw, logged = sink.getvalue(), log.read_text()
    assert ("\x1b[96m" in raw) == (terminal and not no_color and format_ == "text")
    assert "\x1b" not in logged
    assert logged == click.unstyle(raw)
    if format_ == "json":
        assert "\x1b" not in raw
        assert json.loads(raw)["groups"][1]["kind"] == "manifest"


@pytest.mark.parametrize("primary", [
    None, click.ClickException("expected failure"), KeyboardInterrupt(),
    CancelledError(), RuntimeError("private-message"),
])
def test_results_diagnostics_warnings_and_primary_errors_precede_report(runner, primary):
    """The outer handoff renders last and preserves unexpected/immutable error identity."""
    @click.command()
    @request_reporting
    @telemetry_options
    @track_time
    def command():
        """Finalize one library operation, then emit the command's result or error."""
        with request_report_scope("test", "pull"):
            if primary is not None:
                raise primary
        click.echo('{"result":"unchanged"}')
        click.echo("Warning: deferred", err=True)

    result = runner.invoke(command, ["--request-report", "--time-methods"])
    assert result.exit_code == (0 if primary is None else 1)
    assert result.stderr.index("telemetry") < result.stderr.index("Pull request report")
    assert result.stderr.endswith("  Missing request records: 0\n")
    if primary is None:
        assert json.loads(result.stdout) == {"result": "unchanged"}
        assert result.stderr.index("Warning: deferred") < result.stderr.index("Pull request report")
    else:
        assert not result.stdout
        if isinstance(primary, (CancelledError, RuntimeError)):
            assert result.exception is primary
        if isinstance(primary, KeyboardInterrupt):
            assert result.stderr.count("Aborted!") == 1
            assert result.stderr.index("Aborted!") < result.stderr.index("Pull request report - CANCELLED")
        assert "private-message" not in result.stderr


def test_collection_failure_follows_result_and_precedes_incomplete_report(monkeypatch, runner):
    """Spool exhaustion changes diagnostic exit status, never the successful operation outcome."""
    def limited(**kwargs):
        """Allocate valid storage, then exhaust its detail budget before operation entry."""
        collector = RequestReportCollector(**kwargs)
        collector._store.budget = 1
        return collector

    monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", limited)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Complete a no-network operation whose metadata budget is exhausted."""
        with request_report_scope("local", "push"):
            pass
        click.echo("Acknowledged push")

    result = runner.invoke(command, ["--request-report"])
    assert result.exit_code == 1 and result.stdout == "Acknowledged push\n"
    assert result.stderr.index("collection failed") < result.stderr.index("Push request report")
    assert "COLLECTION INCOMPLETE" in result.stderr and "Outcome: Succeeded" in result.stderr
    assert "not rolled back" in result.stderr


class _FailingSink(io.StringIO):
    """Fail a selected write/flush once and count forbidden retries to that borrowed sink."""

    def __init__(self, *, fail_flush=False):
        """Start healthy and fail only after report output begins."""
        super().__init__()
        self.fail_flush = fail_flush
        self.started = False
        self.failures = 0
        self.after_failure = 0
        self.error = BrokenPipeError("private-sink-message")

    def write(self, text):
        """Reject a report write, or all writes after the first known failure."""
        if self.failures:
            self.after_failure += 1
            raise self.error
        self.started |= "request report" in text
        if self.started and not self.fail_flush:
            self.failures += 1
            raise self.error
        return super().write(text)

    def flush(self):
        """Fail report flushing without closing the caller's sink."""
        if self.started and self.fail_flush:
            if self.failures:
                self.after_failure += 1
            self.failures += 1
            raise self.error
        return super().flush()


@pytest.mark.parametrize("fail_flush", [False, True])
@pytest.mark.parametrize("primary", [None, RuntimeError("primary")])
def test_stderr_failure_is_not_retried_and_log_report_survives(
    tmp_path, monkeypatch, runner, fail_flush, primary,
):
    """A failed stderr remains borrowed; a healthy append log still receives the full report."""
    sink = _FailingSink(fail_flush=fail_flush)
    original = runner.isolation

    @contextmanager
    def isolation(*args, **kwargs):
        """Substitute only diagnostic stderr for the complete invocation lifetime."""
        with original(*args, **kwargs) as streams:
            monkeypatch.setattr(sys, "stderr", sink)
            yield streams

    monkeypatch.setattr(runner, "isolation", isolation)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Create a settled report before the destination fails during rendering."""
        with request_report_scope("test", "push"):
            if primary is not None:
                raise primary
        click.echo("Pushed")

    log = tmp_path / "report.log"
    result = runner.invoke(command, ["--request-report"], obj={"log_file": str(log)})
    assert result.exit_code == 1
    assert sink.failures == 1 and sink.after_failure == 0
    assert not sink.closed
    assert "Push request report" in log.read_text()
    assert log.read_text().endswith("Missing request records: 0\n")
    if primary is not None:
        assert result.exception is primary


def test_real_deferred_download_warning_precedes_report(monkeypatch, runner):
    """The report outlives the real warning context, not merely an inline diagnostic."""
    def download(*, download_status_callback, **kwargs):
        """Complete a library scope and notify the existing warning collector of a fallback."""
        with request_report_scope("test", "pull"):
            download_status_callback(DownloadStatus(
                "blob", DIGEST, "fallback", "full", "etag_changed", None, 2, DownloadStats(),
            ))
        return BlobInfo(digest=DIGEST, content_type="application/octet-stream", size=3)

    monkeypatch.setattr("regshape.cli.blob.get_blob", download)
    result = runner.invoke(regshape, [
        "blob", "get", "--artifact", f"registry.example/repo@{DIGEST}", "--no-progress",
        "--request-report",
    ])
    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["digest"] == DIGEST
    assert result.stderr.count("Warning: ETag changed") == 1
    assert result.stderr.index("Warning: ETag changed") < result.stderr.index("Pull request report")


def test_collector_initialization_failure_is_sanitized(monkeypatch, runner):
    """A storage-acquisition failure is visible without raw exception content or a false result."""
    def unavailable(**kwargs):
        """Reject spool acquisition with a sensitive-looking diagnostic."""
        raise OSError("private-canary")

    monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", unavailable)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Never acknowledge an operation when diagnostic initialization fails."""
        with request_report_scope("test", "pull"):
            pass
        click.echo("unexpected")

    result = runner.invoke(command, ["--request-report"])
    assert result.exit_code == 1 and not result.stdout
    assert "Request report initialization failed (OSError)" in result.stderr
    assert "private-canary" not in result.stderr


@pytest.mark.parametrize("command", ["layout", "docker"])
def test_invalid_destination_precedes_unavailable_report_storage(monkeypatch, runner, tmp_path, command):
    """Portable semantic preflight retains its error even when secure storage is unavailable."""
    def unavailable():
        """Reject any collector acquisition before a valid library operation starts."""
        raise AssertionError("invalid input acquired report storage")

    monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", unavailable)
    args = [command, "push", "--artifact", "registry.example:/repo"]
    args += ["--path", str(tmp_path)] if command == "layout" else ["--image", "unused"]
    result = runner.invoke(regshape, [*args, "--request-report"])
    assert result.exit_code == (2 if command == "layout" else 1)
    assert "Invalid push destination" in result.stderr
    assert get_telemetry_config().request_report_factory is None


@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
@pytest.mark.parametrize("command", ["manifest", "blob", "manifest_put", "blob_upload"])
def test_transfer_files_cannot_alias_diagnostic_log(monkeypatch, runner, tmp_path, alias, command):
    """Reject aliases before log acquisition, HTTP or any overwrite of the existing payload."""
    output = tmp_path / "manifest.json"
    output.write_text('{"keep":"unchanged"}')
    log = tmp_path / "report.log"
    if alias == "same":
        log = output
    elif alias == "symlink":
        log.symlink_to(output)
    else:
        log.hardlink_to(output)

    def forbidden(*args, **kwargs):
        """Prohibit telemetry acquisition and credential access during alias preflight."""
        raise AssertionError("alias preflight acquired a resource")

    monkeypatch.setattr("regshape.libs.decorators.open", forbidden, raising=False)
    monkeypatch.setattr("regshape.libs.transport.client.resolve_auth_credentials", forbidden)
    if command == "manifest_put":
        args = ["manifest", "put", "-a", SOURCE, "--file", str(output)]
    elif command == "blob_upload":
        args = ["blob", "upload", "--artifact", f"registry.example/repo@{DIGEST}",
                "--file", str(output)]
    else:
        args = ["manifest", "get", "-a", SOURCE] if command == "manifest" else [
            "blob", "get", "--artifact", f"registry.example/repo@{DIGEST}",
        ]
        args += ["--output", str(output), "--no-progress"]
    result = runner.invoke(regshape, ["--log-file", str(log), *args])
    assert result.exit_code == 2 and not result.stdout
    assert "must name different paths" in result.stderr
    assert output.read_text() == log.read_text() == '{"keep":"unchanged"}'


@pytest.mark.parametrize("kind", ["index", "blob", "archive"])
@pytest.mark.parametrize("alias", ["same", "symlink", "hardlink"])
def test_layout_source_cannot_alias_diagnostic_log(monkeypatch, runner, tmp_path, kind, alias):
    """Reject directory content and archive aliases before dry-run telemetry or source acquisition."""
    root, objects, _, layer = _payloads()
    layout = tmp_path / "layout"
    write_layout(layout, root, objects, root_type=OCI_IMAGE_MANIFEST)
    if kind == "archive":
        source = tmp_path / "source.tar.gz"
        source.write_bytes(b"must-not-be-opened")
        layout = source
    elif kind == "index":
        source = layout / "index.json"
    else:
        source = layout / "blobs" / "sha256" / address(layer).split(":")[1]
    original = source.read_bytes()
    log = tmp_path / "report.log"
    if alias == "same":
        log = source
    elif alias == "symlink":
        log.symlink_to(source)
    else:
        log.hardlink_to(source)

    def forbidden(*args, **kwargs):
        """Prohibit telemetry log, report storage and credential acquisition before separation."""
        raise AssertionError("source alias preflight acquired a resource")

    monkeypatch.setattr("regshape.libs.decorators.open", forbidden, raising=False)
    monkeypatch.setattr("regshape.cli.request_report.RequestReportCollector", forbidden)
    monkeypatch.setattr("regshape.libs.transport.client.resolve_auth_credentials", forbidden)
    result = runner.invoke(regshape, [
        "--log-file", str(log), "layout", "push", "--path", str(layout),
        "--artifact", SOURCE, "--dry-run", "--json", "--request-report",
    ])
    assert result.exit_code == 2 and not result.stdout
    assert "--log-file" in result.stderr
    assert source.read_bytes() == log.read_bytes() == original


@pytest.mark.parametrize("format_", ["text", "json"])
def test_late_collection_failure_changes_diagnostic_exit(monkeypatch, runner, format_):
    """Endpoint-summary storage failure during export cannot acknowledge complete reporting."""
    def unavailable(*args):
        """Fail only the late endpoint-count read, after the operation is complete."""
        raise RequestReportError("spool_read")

    monkeypatch.setattr(ReportStore, "count_endpoints", unavailable)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Keep an acknowledged push independent of late reporting failure."""
        with request_report_scope("test", "push"):
            pass
        click.echo("Acknowledged push")

    result = runner.invoke(command, ["--request-report", "--telemetry-format", format_])
    assert result.exit_code == 1 and result.stdout == "Acknowledged push\n"
    assert "were not rolled back" in result.stderr
    if format_ == "json":
        report = json.loads(result.stderr.splitlines()[0])
        assert not report["collection"]["complete"]
        assert report["operation"]["outcome"] == "succeeded"
    else:
        assert "COLLECTION INCOMPLETE" in result.stderr and "Outcome: Succeeded" in result.stderr


@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("primary", [None, RuntimeError("private-operation")])
def test_spool_iterator_failure_keeps_stderr_healthy(monkeypatch, runner, format_, primary):
    """A detail-read error must not suppress healthy diagnostics or replace the operation error."""
    def unavailable(*args):
        """Reject spool iteration without failing any output sink."""
        raise RequestReportError("spool_read")

    monkeypatch.setattr(RequestReport, "iter_groups", unavailable)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Fail rendering only after the operation has settled."""
        with request_report_scope("test", "pull"):
            if primary is not None:
                raise primary
        click.echo("Downloaded")

    result = runner.invoke(command, ["--request-report", "--telemetry-format", format_])
    assert result.exit_code == 1
    assert "Request report export failed" in result.stderr
    assert "private-operation" not in result.stderr
    if primary is not None:
        assert result.exception is primary
    else:
        assert result.stdout == "Downloaded\n"


def test_primary_error_does_not_reopen_failed_telemetry_log(monkeypatch, runner, tmp_path):
    """An owned log's suppressed close error remains visible to outer report coordination."""
    primary = RuntimeError("private-operation")
    reopened = []

    class Log(io.StringIO):
        """Close the real owned handle before surfacing its cleanup failure."""

        def close(self):
            """Release storage even though the close boundary fails."""
            super().close()
            raise OSError("private-close")

    def append(*args):
        """Record any forbidden reacquisition of the already failed telemetry destination."""
        reopened.append(args)
        return io.StringIO()

    log = Log()
    monkeypatch.setattr("regshape.libs.decorators.open", lambda *args: log, raising=False)
    monkeypatch.setattr("regshape.cli.request_report.open", append, raising=False)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Retain the exact operation error while telemetry log cleanup also fails."""
        with request_report_scope("test", "pull"):
            raise primary

    result = runner.invoke(
        command, ["--request-report"], obj={"log_file": str(tmp_path / "report.log")},
    )
    assert result.exception is primary and log.closed
    assert not reopened
    assert "Pull request report - FAILED" in result.stderr
    assert "private-operation" not in result.stderr and "private-close" not in result.stderr


@pytest.mark.parametrize("boundary,warnings_enabled,timed_scenario", [
    ("write", True, False), ("flush", True, False), ("deferred_flush", True, False),
    ("write", False, False), ("flush", False, False),
    ("write", False, True), ("flush", False, True),
])
def test_aliased_result_failure_reaches_outer_report_scope(
    monkeypatch, tmp_path, boundary, warnings_enabled, timed_scenario,
):
    """Distinct wrappers/descriptors for one pipe must not retry a failed result destination."""
    primary = BrokenPipeError("private-pipe")
    read_fd, output_fd = os.pipe()
    error_fd = os.dup(output_fd)
    failed = False
    retries = 0

    class PipeSink(io.StringIO):
        """Expose real duplicated pipe identities with deterministic shared sink failure."""

        def __init__(self, fd, *, result=False):
            """Borrow the descriptor without writing to or closing the kernel pipe."""
            super().__init__()
            self.fd, self.result = fd, result

        def fileno(self):
            """Allow the shared destination detector to compare actual kernel identities."""
            return self.fd

        def write(self, text):
            """Fail once on result output and reject any later diagnostic retry."""
            nonlocal failed, retries
            if not isinstance(text, str) or not text:
                return super().write(text)
            if failed:
                retries += 1
                raise primary
            if self.result and boundary == "write":
                failed = True
                raise primary
            return super().write(text)

        def flush(self):
            """Model a final-result flush failure shared by both pipe descriptors."""
            nonlocal failed, retries
            if failed:
                retries += 1
                raise primary
            if self.result and boundary in {"flush", "deferred_flush"} and self.getvalue():
                failed = True
                raise primary

    @click.command()
    @request_reporting
    def command():
        """Place result delivery outside telemetry, with or without a warning coordinator."""
        with DownloadWarnings() if warnings_enabled else nullcontext() as warnings:
            def deliver_result():
                """Fail result delivery while retaining warning coordination where present."""
                try:
                    if boundary == "deferred_flush":
                        assert warnings is not None
                        warnings.observe(DownloadStatus(
                            "blob", DIGEST, "fallback", "full", "etag_changed", None, 2, DownloadStats(),
                        ))
                        sys.stdout.write("Published")
                    else:
                        click.echo("Published")
                except BaseException:
                    if warnings is not None:
                        warnings.result_failed()
                    raise

            @telemetry_options
            @track_scenario("test")
            def operation():
                """Optionally deliver inside a timed scenario before telemetry log finalization."""
                with request_report_scope("test", "pull"):
                    pass
                if timed_scenario:
                    deliver_result()

            operation(time_scenarios=timed_scenario)
            if not timed_scenario:
                deliver_result()

    output, error = PipeSink(output_fd, result=True), PipeSink(error_fd)
    log = tmp_path / "report.log"
    try:
        with monkeypatch.context() as streams:
            streams.setattr(sys, "stdout", output)
            streams.setattr(sys, "stderr", error)
            with (
                click.Context(command, obj={"log_file": str(log)}),
                pytest.raises(BrokenPipeError) as caught,
            ):
                command.callback(request_report=True)
            assert caught.value is primary
            sys.stdout.flush()
            sys.stderr.flush()
        assert failed and retries == 0
        assert "Pull request report" in log.read_text()
        assert not output.closed and not error.closed
    finally:
        os.close(read_fd)
        os.close(output_fd)
        os.close(error_fd)


@pytest.mark.parametrize("boundary", ["open", "short_write", "flush", "close"])
def test_report_log_failure_preserves_result_and_healthy_stderr(
    boundary, network, monkeypatch, tmp_path, runner,
):
    """Final append/export failures close owned handles and never roll back a completed download."""
    root, objects, _, _ = _payloads()
    _registry(monkeypatch, network, root, objects)
    closed = 0
    failed = False

    class Log(io.StringIO):
        """Fail at one report-only boundary while tracking retry and close ownership."""

        def write(self, text):
            """Reject a short write exactly once without permitting a retry."""
            nonlocal failed
            assert not failed
            if boundary == "short_write":
                failed = True
                return 0
            return super().write(text)

        def flush(self):
            """Fail final delivery after all report text has been accepted."""
            nonlocal failed
            assert not failed
            if boundary == "flush":
                failed = True
                raise OSError("private-canary")
            return super().flush()

        def close(self):
            """Release storage even when the close boundary itself fails."""
            nonlocal closed
            closed += 1
            super().close()
            if boundary == "close":
                raise OSError("private-canary")

    log = Log()

    def append(path, mode):
        """Replace only the final report's append acquisition; initial telemetry stays real."""
        assert mode == "a"
        if boundary == "open":
            raise OSError("private-canary")
        return log

    monkeypatch.setattr("regshape.cli.request_report.open", append, raising=False)
    result = runner.invoke(regshape, [
        "--log-file", str(tmp_path / "report.log"), "manifest", "get",
        "-a", SOURCE, "--raw", "--no-progress", "--request-report",
    ])
    assert result.exit_code == 1
    assert result.stdout == root.decode() + "\n"
    assert result.stderr.count("Pull request report") == 1
    assert "were not rolled back" in result.stderr and "private-canary" not in result.stderr
    assert closed == int(boundary != "open")
    if boundary == "open":
        log.close()
    assert get_telemetry_config().request_report_collector is None


@pytest.mark.parametrize("format_", ["text", "json"])
@pytest.mark.parametrize("requested", [False, True])
def test_result_stdout_flush_failure_is_not_report_export_failure(monkeypatch, tmp_path, format_, requested):
    """Keep result-flush failures nonzero even without reports, preserving their exact cause."""
    failure = BrokenPipeError("private-result-flush")
    flushes = 0

    class Result(io.StringIO):
        """Borrow a result sink that accepts output but fails its final flush."""

        def flush(self):
            """Record the one failed result flush without closing the borrowed stream."""
            nonlocal flushes
            flushes += 1
            raise failure

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Settle the operation and write result bytes without an intermediate flush."""
        with request_report_scope("test", "push"):
            pass
        sys.stdout.write("Acknowledged push\n")

    output, error = Result(), io.StringIO()
    log = tmp_path / "report.log"
    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdout", output)
        streams.setattr(sys, "stderr", error)
        with (
            click.Context(command, obj={"log_file": str(log)}),
            pytest.raises(click.exceptions.Exit) as caught,
        ):
            command.callback(request_report=requested, telemetry_format=format_)
        assert caught.value.exit_code == 1 and caught.value.__cause__ is failure
        sys.stdout.flush()
    assert flushes == 1 and output.getvalue() == "Acknowledged push\n"
    diagnostic, report = error.getvalue().split("\n", 1)
    assert diagnostic.startswith("Error: Command result output flush failed.")
    assert "were not rolled back" in diagnostic
    assert "Request report export failed" not in error.getvalue()
    assert "private-result-flush" not in error.getvalue()
    assert report == log.read_text()
    if not requested:
        assert report == ""
    elif format_ == "json":
        assert json.loads(report)["operation"]["outcome"] == "succeeded"
    else:
        assert report.startswith("Push request report\n") and "Outcome: Succeeded" in report
    assert not output.closed and not error.closed
    assert get_telemetry_config().request_report_collector is None


@pytest.mark.parametrize("fail_flush", [False, True])
def test_report_free_telemetry_flushes_borrowed_diagnostics(monkeypatch, fail_flush):
    """Deliver buffered independent telemetry and retain a final diagnostic-flush failure."""
    failure = BrokenPipeError("private-diagnostic-flush")
    flushes = 0

    class Diagnostics(io.TextIOWrapper):
        """Buffer diagnostics until the command flushes the borrowed text stream."""

        def flush(self):
            """Record a single final flush, optionally rejecting it without leaking the message."""
            nonlocal flushes
            flushes += 1
            if fail_flush:
                raise failure
            return super().flush()

    @click.command()
    @request_reporting
    @telemetry_options
    @track_scenario("independent")
    def command():
        """Write an ordinary result while emitting scenario timing without a report."""
        sys.stdout.write("Completed\n")

    buffer = io.BytesIO()
    output, error = io.StringIO(), Diagnostics(buffer, encoding="utf-8")
    try:
        with monkeypatch.context() as streams:
            streams.setattr(sys, "stdout", output)
            streams.setattr(sys, "stderr", error)
            with click.Context(command):
                if fail_flush:
                    with pytest.raises(click.exceptions.Exit) as caught:
                        command.callback(time_scenarios=True, telemetry_format="json")
                    assert caught.value.exit_code == 1
                    assert caught.value.__cause__ is failure
                    sys.stderr.flush()
                else:
                    command.callback(time_scenarios=True, telemetry_format="json")
                    event = json.loads(buffer.getvalue())
                    assert event["type"] == "scenario" and event["name"] == "independent"
            assert sys.stdout is output
        assert flushes == 1
        assert output.getvalue() == "Completed\n"
        assert not output.closed and not error.closed
    finally:
        fail_flush = False
        error.close()


@pytest.mark.parametrize("verbosity", [0, 1])
@pytest.mark.parametrize("shared", [False, True])
def test_ascii_stdout_keeps_click_text_and_binary_adaptation(monkeypatch, verbosity, shared):
    """Borrowing stdout must preserve Click's Unicode fallback and binary echo, even when quiet."""
    buffer = io.BytesIO()
    output = io.TextIOWrapper(buffer, encoding="ascii")
    error = output if shared else io.StringIO()

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Emit Unicode and binary results through Click rather than changing the process codec."""
        with request_report_scope("test", "pull"):
            pass
        click.echo("caf\u00e9")
        click.echo(b"binary")

    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdout", output)
        streams.setattr(sys, "stderr", error)
        with click.Context(command):
            command.callback(request_report=True, telemetry_verbosity=verbosity)
        assert sys.stdout is output and sys.stderr is error
    output.flush()
    assert buffer.getvalue().startswith("caf\u00e9\nbinary\n".encode())
    if shared:
        assert (b"Pull request report" in buffer.getvalue()) == bool(verbosity)
    else:
        assert buffer.getvalue() == "caf\u00e9\nbinary\n".encode()
        assert ("Pull request report" in error.getvalue()) == bool(verbosity)
    assert not buffer.closed and not output.closed and not error.closed
    output.detach()


@pytest.mark.parametrize("cancelled", [False, True])
def test_ascii_stdout_binary_failure_stays_tracked(monkeypatch, tmp_path, cancelled):
    """Click's encoding fallback must not bypass sink tracking or retry during wrapper cleanup."""
    failure = KeyboardInterrupt("private-binary-output") if cancelled else BrokenPipeError("private-binary-output")
    writes = 0

    class Buffer(io.BytesIO):
        """Accept Click's empty probes, but reject one actual encoded result write."""

        def write(self, data):
            """Count actual destination writes so shutdown/adapter cleanup retries are visible."""
            nonlocal writes
            if data:
                writes += 1
                raise failure
            return super().write(data)

    buffer = Buffer()
    output, error = io.TextIOWrapper(buffer, encoding="ascii"), io.StringIO()
    log = tmp_path / "report.log"

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Fail only the encoded result write after completing the library operation."""
        with request_report_scope("test", "pull"):
            pass
        click.echo("caf\u00e9")

    with monkeypatch.context() as streams:
        streams.setattr(sys, "stdout", output)
        streams.setattr(sys, "stderr", error)
        with (
            click.Context(command, obj={"log_file": str(log)}),
            pytest.raises(click.exceptions.Exit if cancelled else BrokenPipeError) as caught,
        ):
            command.callback(request_report=True)
        if cancelled:
            assert caught.value.exit_code == 1 and caught.value.__cause__ is failure
        else:
            assert caught.value is failure
        sys.stdout.flush()
    assert writes == 1 and "Pull request report" in error.getvalue()
    assert "Pull request report" in log.read_text()
    assert "private-binary-output" not in error.getvalue()
    assert not output.closed and not buffer.closed
    output.detach()


def test_immutable_primary_survives_collector_cleanup_failure(monkeypatch, capsys):
    """Neither cleanup nor Click error translation mutates an immutable operation exception."""
    primary = _ImmutableError("private-canary")
    original_close = RequestReportCollector.close
    closed = []

    def close(collector):
        """Release real spool resources before simulating a final cleanup error."""
        original_close(collector)
        closed.append(collector)
        raise OSError("cleanup-canary")

    monkeypatch.setattr(RequestReportCollector, "close", close)

    @click.command()
    @request_reporting
    @telemetry_options
    def command():
        """Fail inside a library scope without exposing the raw operation message."""
        with request_report_scope("test", "pull"):
            raise primary

    context = click.Context(command)
    context.__enter__()
    try:
        try:
            command.callback(request_report=True)
        except _ImmutableError as error:
            assert error is primary
        else:
            pytest.fail("operation error was hidden")
    finally:
        context.__exit__(None, None, None)
    assert len(closed) == 1 and get_telemetry_config().request_report_collector is None
    stderr = capsys.readouterr().err
    assert "Pull request report - FAILED" in stderr
    assert "were not rolled back" in stderr
    assert "private-canary" not in stderr and "cleanup-canary" not in stderr
