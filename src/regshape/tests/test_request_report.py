"""Model, scope, privacy, lifecycle and resource contracts for opt-in request reports."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import FrozenInstanceError, fields
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event
import tracemalloc

import pytest
import requests

from regshape.libs.decorators import (
    ReportURLContext, RequestReportCollector, RequestReportError, TelemetryConfig,
    get_telemetry_config, request_report_scope, telemetry_session,
)
from regshape.libs.decorators.request_report import (
    Call, Collection, Failure, Group, Operation, Range, Reference, Request, Scope, Summary,
)
from regshape.libs.decorators.sanitization import sanitize_report_url

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                                reason="Native private-namespace safety primitives unavailable")
DIGEST = "sha256:" + "a" * 64
URL = "https://registry.example/v2/team/app/manifests/latest"


@pytest.fixture
def reports(tmp_path):
    """Own a collector in pytest's trusted private directory and close it on every exit."""
    with RequestReportCollector(spool_dir=tmp_path) as collector:
        yield collector


@pytest.mark.parametrize("explicit", [False, True])
def test_lazy_factory_acquires_once_only_when_no_explicit_collector(reports, explicit):
    """Caller-owned factories wait for a scope; a supplied collector always takes precedence."""
    acquired = []

    def acquire():
        """Return the caller's live collector only when no explicit collector was configured."""
        assert not explicit
        acquired.append(reports)
        return reports

    config = TelemetryConfig(
        request_report_collector=reports if explicit else None,
        request_report_factory=acquire,
    )
    with telemetry_session(config):
        assert not acquired
        for _ in range(2):
            with request_report_scope("test", "pull") as scope:
                assert scope is not None
                assert config.request_report_collector is reports
    assert len(acquired) == int(not explicit)
    assert len(list(reports.iter_reports())) == 2


def test_lazy_factory_is_shared_across_copied_worker_contexts(reports):
    """Concurrent first scopes must share one acquired collector, without orphaned stores."""
    first_entered, second_entered, release, second_started = Event(), Event(), Event(), Event()
    acquired = []

    def acquire():
        """Hold the first acquisition while another copied context enters a root scope."""
        acquired.append(reports)
        (first_entered if len(acquired) == 1 else second_entered).set()
        assert release.wait(5)
        return reports

    config = TelemetryConfig(request_report_factory=acquire)

    def operation(*, second=False):
        """Establish independent worker scopes against the same caller-owned configuration."""
        if second:
            second_started.set()
        with request_report_scope("test", "pull") as scope:
            assert scope is not None

    with telemetry_session(config), ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(copy_context().run, operation)
        assert first_entered.wait(5)
        second = pool.submit(copy_context().run, lambda: operation(second=True))
        try:
            assert second_started.wait(5)
            assert not second_entered.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert acquired == [reports]
    assert len(list(reports.iter_reports())) == 2


def _request(scope, group, url=URL, *, attempt=1, call_id=None, hop=0, size=7):
    """Observe one complete synthetic dispatch without performing network/body I/O."""
    call = scope.start_call(group, url, attempt=attempt, call_id=call_id,
                            reason="initial" if attempt == 1 else "retry", registry_path=True)
    sequence = scope.start_request(call, url, "GET", attempt=attempt, hop=hop, registry_path=True)
    scope.record_headers(sequence, 200)
    scope.finish_request(sequence, body_state="complete", sent_body_bytes=0,
                         received_body_bytes=size)
    scope.finish_call(call, attempt, state="complete", final_url=url, last_url=url,
                      redirect_response_s=0, chain_headers_s=0.01,
                      chain_elapsed_s=0.02, registry_path=True)
    return call, sequence


def _json(report, indent=None):
    """Export through the public streaming API and decode for semantic assertions."""
    output = io.StringIO()
    report.write_json(output, indent=indent)
    assert not output.closed
    return json.loads(output.getvalue())


def test_empty_report_exact_schema_unknowns_and_borrowed_lifetime(reports):
    """No-network work has real zero counts, explicit nulls, and an empty auth group."""
    with reports.operation("local preparation", "pull"):
        pass
    report = next(reports.iter_reports())
    data = _json(report)
    assert set(data) == {"type", "schema_version", "url_redaction", "operation", "scopes", "groups",
                         "calls", "requests", "summary", "collection"}
    for key, record in (("operation", Operation), ("summary", Summary), ("collection", Collection)):
        assert set(data[key]) == {field.name for field in fields(record)}
    assert data["type"] == "request_report"
    assert data["schema_version"] == 2
    assert data["url_redaction"] == "safe"
    assert data["operation"]["source"] is data["operation"]["destination"] is None
    assert data["operation"]["outcome"] == "succeeded"
    assert data["operation"]["failure"] is None
    assert data["summary"] == {
        "operation_elapsed_s": data["summary"]["operation_elapsed_s"],
        "remote_elapsed_s": 0.0, "logical_call_count": 0, "request_attempt_count": 0,
        "authentication_request_count": 0, "redirect_hop_count": 0,
        "unique_endpoint_count": 0, "assets_uploaded": None, "assets_already_present": None,
        "verified_download_bytes": None, "acknowledged_upload_bytes": None,
        "sent_body_bytes": 0, "received_body_bytes": 0,
    }
    assert data["collection"] == {"complete": True, "missing_request_count": 0, "failure": None}
    assert data["calls"] == data["requests"] == []
    assert len(data["groups"]) == 1
    assert data["groups"][0] == {
        "id": "authentication", "category": "authentication", "name": "Authentication",
        "kind": None, "digest": None, "digest_source": None, "verified": False, "references": [],
    }
    assert set(data["scopes"][0]) == {field.name for field in fields(Scope)}
    assert _json(report, 2) == data
    with pytest.raises(FrozenInstanceError):
        report.operation.name = "changed"


def test_contextual_url_fields_are_sanitized_before_each_live_spool_write(reports):
    """Original, physical, proposed, final and last URLs never persist raw or encoded credentials."""
    registry = ReportURLContext(
        "registry", "https://registry.example", repository="team/app", digest=DIGEST,
    )
    storage = ReportURLContext("storage", "https://storage.example", digest=DIGEST)
    original = (
        "https://user:spool-canary@registry.example/v2/team/app/blobs/uploads/spool-canary"
        "?_state=spool%2Dcanary&digest=sha256%3A" + "a" * 64 + "#spool-canary"
    )
    redirected = (
        "https://user:spool-canary@storage.example/download/spool-canary/" + "a" * 64
        + "?sig=spool%2Dcanary&spool%2Dcanary=private#spool-canary"
    )

    def assert_private():
        """Scan exported/model bytes and every live owned spool file at each observation boundary."""
        for path in reports._store.path.parent.iterdir():
            if path.is_file():
                content = path.read_bytes()
                assert b"spool-canary" not in content and b"spool%2Dcanary" not in content

    with reports.operation("upload", "push", source=original, destination=redirected) as scope:
        group = scope.add_group("Blob", kind="blob", digest=DIGEST)
        call = scope.start_call(group, original, url_context=registry)
        assert_private()
        first = scope.start_request(call, original, "POST", url_context=registry)
        assert_private()
        scope.record_headers(first, 307)
        scope.record_redirect(first, redirected, url_context=storage)
        assert_private()
        scope.finish_request(first, body_state="complete", sent_body_bytes=0, received_body_bytes=0,
                             redirect_target=redirected, url_context=storage)
        assert_private()
        second = scope.start_request(call, redirected, "GET", hop=1, url_context=storage)
        scope.record_redirect(first, sanitize_report_url(redirected, url_context=storage),
                              next_sequence=second, url_context=storage)
        scope.record_headers(second, 200)
        scope.finish_request(second, body_state="complete", sent_body_bytes=0, received_body_bytes=7)
        scope.finish_call(call, 1, state="complete", final_url=redirected, last_url=redirected,
                          url_context=storage)
        assert_private()
    [report] = reports.iter_reports()
    [retained_call] = report.iter_calls()
    first_request, second_request = report.iter_requests()
    assert retained_call.original_endpoint == sanitize_report_url(original, url_context=registry)
    assert retained_call.final_endpoint == retained_call.last_endpoint == second_request.endpoint
    assert first_request.endpoint == retained_call.original_endpoint
    assert first_request.redirect_target == second_request.endpoint
    assert first_request.redirect_to_sequence == second_request.sequence
    assert "/blobs/uploads/<redacted:upload-session>" in first_request.endpoint
    assert "/download/<redacted:path-credential>/" in second_request.endpoint
    assert report.summary.request_attempt_count == report.summary.unique_endpoint_count == 2
    assert report.summary.redirect_hop_count == 1
    exported = json.dumps(_json(report))
    assert "spool-canary" not in exported and "spool%2Dcanary" not in exported
    assert_private()


def test_unproven_public_shaped_cursor_never_enters_report_storage(reports):
    """Neither endpoint grammar nor earlier public cursor use authorizes a later unproven continuation."""
    context = ReportURLContext("registry", "https://registry.example", repository="team/app")
    url = "https://registry.example/v2/team/app/tags/list?n=100&last=release-canary"
    with reports.operation("tags", "pull") as scope:
        group = scope.add_group("Discovery", category="discovery")
        call = scope.start_call(group, url, url_context=context)
        sequence = scope.start_request(call, url, "GET", url_context=context)
        scope.finish_request(sequence, body_state="complete", sent_body_bytes=0, received_body_bytes=0)
        scope.finish_call(call, 1, state="complete", final_url=url, last_url=url, url_context=context)
    [report] = reports.iter_reports()
    assert "release-canary" not in json.dumps(_json(report))
    assert b"release-canary" not in reports._store.path.read_bytes()
    assert next(report.iter_requests()).endpoint.endswith("?n=100&last=<redacted:unclassified>")


def test_sanitized_platform_expansion_freezes_coverage_without_aborting_operation(tmp_path):
    """A valid input platform that expands past the record cap cannot escape the observed-coverage handler."""
    platform = "https://registry.example/v2/?" + "&".join(["x=y"] * 800)
    assert len(platform) < 4096 and len(sanitize_report_url(platform)) > 32768
    verified = False
    with pytest.raises(RequestReportError, match="report_coverage"):
        with RequestReportCollector(spool_dir=tmp_path) as reports:
            with reports.operation("pull", "pull") as scope:
                group = scope.add_group("Layer", kind="layer")
                scope.add_reference(group, Reference(None, 0, "layer", platform))
            [report] = reports.iter_reports()
            assert report.operation.outcome == "succeeded"
            assert not report.collection.complete
            assert report.collection.failure.code == "report_coverage"
            assert list(report.iter_references(group)) == []
            assert "x=y" not in json.dumps(_json(report))
            verified = True
    assert verified


@pytest.mark.parametrize("action", ["add", "describe", "reorder"])
def test_sanitized_group_name_expansion_freezes_coverage_without_aborting_operation(tmp_path, action):
    """All group-label paths retain bounded metadata and report lost coverage without interrupting callers."""
    label = "https://registry.example/v2/?" + "&".join(["x=y"] * 800)
    assert len(label) < 4096 and len(sanitize_report_url(label)) > 32768
    verified = False
    with pytest.raises(RequestReportError, match="report_coverage"):
        with RequestReportCollector(spool_dir=tmp_path) as reports:
            with reports.operation("pull", "pull") as scope:
                if action == "add":
                    scope.add_group(label, kind="layer")
                elif action == "describe":
                    group = scope.add_group("Layer", kind="unknown")
                    scope.describe_group(group, kind="layer", name=label)
                else:
                    scope.add_group("Layer", kind="layer", digest=DIGEST, order=1)
                    scope.add_group(label, kind="layer", digest=DIGEST, order=0)
                group = scope.add_group("Blob")
                _request(scope, group)
            [report] = reports.iter_reports()
            assert report.operation.outcome == "succeeded"
            assert not report.collection.complete
            assert report.collection.failure.code == "report_coverage"
            assert report.summary.request_attempt_count == report.collection.missing_request_count == 1
            assert len(json.dumps(_json(report))) < 32768
            verified = True
    assert verified


def test_disclosure_provenance_is_persisted_before_records_and_is_read_only(reports):
    """Each later export reads stored safe provenance, not whichever telemetry configuration is active."""
    assert reports.url_redaction == "safe"
    assert reports._store.db.execute("SELECT key,value FROM metadata").fetchall() == [
        ("url_redaction", "safe"),
    ]
    assert reports._store.db.execute("SELECT count(*) FROM records").fetchone() == (0,)
    with pytest.raises(AttributeError):
        reports.url_redaction = "unsafe"
    with reports.operation("local", "pull"):
        pass
    [report] = reports.iter_reports()
    with pytest.raises(AttributeError):
        report.url_redaction = "unsafe"
    with telemetry_session(TelemetryConfig(output_format="json")):
        assert report.url_redaction == _json(report)["url_redaction"] == "safe"


@pytest.mark.parametrize("valid", [False, True])
def test_linux_process_identity_needs_no_ps(monkeypatch, valid):
    """Native procfs identity parses parenthesized process names and rejects incomplete evidence."""
    from unittest.mock import patch

    from regshape.libs.decorators import _request_report_store as store

    def read(path):
        """Return synthetic kernel evidence without depending on the host's operating system."""
        if str(path) == "/proc/self/stat":
            return "42 (synthetic ) worker) " + " ".join(["S"] + ["0"] * 18 + ["12345"])
        assert str(path) == "/proc/sys/kernel/random/boot_id"
        return "synthetic-boot\n" if valid else ""

    monkeypatch.setattr(store.sys, "platform", "linux")
    monkeypatch.setattr(store.Path, "read_text", read)
    with patch.object(
        store.subprocess, "check_output", side_effect=FileNotFoundError("ps absent"),
    ) as external:
        if valid:
            assert store._process_start_identity(42) == {
                "source": "linux-proc-stat", "value": "synthetic-boot:12345",
            }
        else:
            with pytest.raises(RequestReportError, match="spool_allocation"):
                store._process_start_identity(42)
        external.assert_not_called()


def test_unsafe_urls_preserve_all_fields_and_later_export_provenance(tmp_path):
    """Raw URL components survive storage/exports, long URLs never become truncated labels."""
    from regshape.cli.request_report import render_text
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    diagnostics = io.StringIO()
    url = "https://user:example-password@STORAGE.example/custom/path?unknown-name=example-value&sig=" + "x" * 40000 + "#fragment"
    with telemetry_session(TelemetryConfig(output=diagnostics)), RequestReportCollector(
        spool_dir=tmp_path, url_redaction="unsafe",
    ) as collector:
        before = diagnostics.getvalue()
        assert before.startswith(UNSAFE_URL_WARNING + "\n")
        directory = Path(collector.spool_directory)
        assert str(directory) in before and f"PID {os.getpid()}" in before
        marker = json.loads((directory / "report-owner.json").read_text())
        assert marker["url_redaction"] == "unsafe" and marker["pid"] == os.getpid()
        assert marker["process_start_identity"]["source"] == (
            "linux-proc-stat" if sys.platform == "linux" else "ps-lstart"
        )
        assert marker["process_start_identity"]["value"] and marker["created_at"]
        assert directory.stat().st_mode & 0o777 == 0o700
        assert (directory / "report-owner.json").stat().st_mode & 0o777 == 0o600
        assert b"example-password" not in (directory / "report-owner.json").read_bytes()
        with pytest.raises(AttributeError):
            collector.spool_directory = tmp_path
        with collector.operation("unsafe", "pull", source=url, destination="/private/user-path") as scope:
            group = scope.add_group("blob", kind="blob")
            call, sequence = _request(scope, group, url)
            scope.record_redirect(sequence, url)
        [report] = collector.iter_reports()
        assert b"example-password" in collector._store.path.read_bytes()
        with telemetry_session(TelemetryConfig(output=diagnostics)):
            report.ensure_unsafe_warning()
            data = _json(report)
            text = io.StringIO()
            render_text(report, text)
        assert report.url_redaction == data["url_redaction"] == "unsafe"
        assert data["operation"]["source"] == url
        assert data["operation"]["destination"] == "/<redacted-path>"
        assert data["requests"][0]["endpoint"] == data["requests"][0]["redirect_target"] == url
        assert all(data["calls"][0][field] == url for field in (
            "original_endpoint", "final_endpoint", "last_endpoint",
        ))
        assert "URL disclosure: unsafe (credentials may be present)" in text.getvalue()
        assert url in text.getvalue()
        assert diagnostics.getvalue().count(UNSAFE_URL_WARNING) >= 2
        assert report.collection.complete
    assert not directory.exists() and list(tmp_path.iterdir()) == []
    with pytest.raises(RuntimeError, match="closed"):
        _ = collector.spool_directory


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
@pytest.mark.parametrize("url", [
    "https://user:parser-password-canary@registry.example:port-canary/private",
    "https://user:parser-password-canary@bad\uff0fhost.example/private",
])
def test_malformed_request_endpoint_never_retains_raw_parser_exceptions(tmp_path, mode, url):
    """Unsafe display bypasses component classification, not the finite endpoint error contract."""
    with (
        telemetry_session(TelemetryConfig(url_redaction=mode, output=io.StringIO())),
        RequestReportCollector(spool_dir=tmp_path, url_redaction=mode) as collector,
        collector.operation("invalid-endpoint", "pull") as scope,
    ):
        group = scope.add_group("blob", kind="blob")
        call = scope.start_call(group, URL)
        with pytest.raises(ValueError, match="^Invalid request-report endpoint$") as caught:
            scope.start_request(call, url, "GET")
        assert caught.value.__cause__ is caught.value.__context__ is None
        scope.finish_call(call, 1, state="failed")


@pytest.mark.parametrize("verbosity", [0, 1])
def test_delayed_unsafe_operation_revalidates_current_invocation_before_storage(tmp_path, verbosity):
    """A retained operation cannot bypass telemetry-off rejection or a later invocation's warning."""
    from unittest.mock import patch

    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    config = TelemetryConfig(url_redaction="unsafe", output=io.StringIO())
    with telemetry_session(config):
        collector = RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe")
        delayed = collector.operation("delayed", "pull", source="https://registry.example/?sig=delayed-secret")
    config.output, config.verbosity = io.StringIO(), verbosity
    store_write = collector._store.write

    def write(records):
        """Assert the renewed warning has reached its sink before any operation records are retained."""
        assert config.output.getvalue().startswith(UNSAFE_URL_WARNING + "\n")
        return store_write(records)

    try:
        with telemetry_session(config), patch.object(collector._store, "write", side_effect=write):
            if verbosity == 0:
                with pytest.raises(ValueError, match="Unsafe URL diagnostics require verbosity greater than zero"):
                    with delayed:
                        pass
                assert list(collector.iter_reports()) == []
                assert b"delayed-secret" not in collector._store.path.read_bytes()
                assert config.output.getvalue() == ""
            else:
                with delayed:
                    pass
                [report] = collector.iter_reports()
                assert report.operation.source == "https://registry.example/?sig=delayed-secret"
                assert config.output.getvalue().count(UNSAFE_URL_WARNING) == 1
    finally:
        collector.close()


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
@pytest.mark.parametrize("verbosity", [0, 1])
def test_retained_unsafe_scope_revalidates_current_invocation_before_storage(tmp_path, mode, verbosity):
    """Every URL observer rejects disabled capture or warns on the new sink before writing."""
    from unittest.mock import patch

    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    with telemetry_session(TelemetryConfig(url_redaction="unsafe", output=io.StringIO())):
        with RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe") as collector:
            with collector.operation("retained", "pull") as scope:
                group = scope.add_group("blob")
                call = scope.start_call(group, "https://registry.example/original")
                request = scope.start_request(call, "https://registry.example/original", "GET")
                before = list(collector._store.db.execute("SELECT * FROM records"))
                diagnostics = io.StringIO()
                config = TelemetryConfig(url_redaction=mode, verbosity=verbosity, output=diagnostics)
                raw_url = "https://storage.example/retained?sig=retained-secret"
                actions = (
                    lambda: scope.start_call(group, raw_url),
                    lambda: scope.start_request(call, raw_url, "GET", hop=1),
                    lambda: scope.finish_call(call, 1, state="complete", final_url=raw_url, last_url=raw_url),
                    lambda: scope.finish_request(request, body_state="complete", redirect_target=raw_url),
                    lambda: scope.record_redirect(request, raw_url),
                )
                original_write = collector._store.write

                def write(*args, **kwargs):
                    """Require actual current-sink warning acceptance before any observer write."""
                    assert diagnostics.getvalue().count(UNSAFE_URL_WARNING) == 1
                    return original_write(*args, **kwargs)

                with telemetry_session(config), patch.object(collector._store, "write", side_effect=write):
                    for action in actions:
                        if verbosity == 0:
                            with pytest.raises(ValueError, match="Unsafe URL diagnostics require verbosity"):
                                action()
                        else:
                            action()
                    if verbosity == 0:
                        assert list(collector._store.db.execute("SELECT * FROM records")) == before
                        assert b"retained-secret" not in collector._store.path.read_bytes()
                        assert (scope._inv.calls, scope._inv.requests, scope._inv.active_requests) == (1, 1, 1)
                        assert diagnostics.getvalue() == ""
                    else:
                        scope.finish_request(2, body_state="complete")
                        assert b"retained-secret" in collector._store.path.read_bytes()
                        assert diagnostics.getvalue().count(UNSAFE_URL_WARNING) == 1
                if verbosity == 0:
                    scope.finish_request(request, body_state="complete")


def test_unsafe_operation_urls_use_spool_budget_not_retained_python_labels(tmp_path):
    """Completed and overflowed operations cannot retain unbounded source/destination URLs outside storage."""
    with telemetry_session(TelemetryConfig(url_redaction="unsafe", output=io.StringIO())):
        collector = RequestReportCollector(spool_dir=tmp_path, max_spool_bytes=512 * 1024, url_redaction="unsafe")
        try:
            for index in range(12):
                url = f"https://storage.example/{index}?sig=" + "x" * 100000
                with collector.operation("metadata", "pull", source=url, destination=url):
                    pass
            reports = list(collector.iter_reports())
            expected = "https://storage.example/0?sig=" + "x" * 100000
            assert reports[0].operation.source == reports[0].operation.destination == expected
            assert any(not report.collection.complete for report in reports)
            assert all(
                report.collection.failure.code == "spool_limit"
                for report in reports if not report.collection.complete
            )
            assert sum(
                len(invocation.operation.source or "") + len(invocation.operation.destination or "")
                for invocation in collector._invocations.values()
            ) == 0
            assert sum(path.stat().st_size for path in Path(collector.spool_directory).iterdir()) <= 512 * 1024
        finally:
            collector.close()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mode", ["", "unknown", None, True])
def test_unknown_url_mode_rejected_before_allocation(tmp_path, mode):
    """Neither configuration nor collector substitutes safe mode for an unsupported value."""
    with pytest.raises(ValueError, match="^Invalid URL redaction mode\\.$"):
        RequestReportCollector(spool_dir=tmp_path, url_redaction=mode)
    with pytest.raises(ValueError, match="^Invalid URL redaction mode\\.$"):
        TelemetryConfig(url_redaction=mode)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
def test_explicit_unsafe_capture_and_export_reject_telemetry_off(tmp_path, mode):
    """Telemetry-off cannot allocate unsafe storage or silently suppress notices on later exports."""
    from regshape.cli.request_report import render_text

    with telemetry_session(TelemetryConfig(output=io.StringIO())), RequestReportCollector(
        spool_dir=tmp_path, url_redaction="unsafe",
    ) as collector:
        with collector.operation("unsafe", "pull", source="https://registry.example/?sig=example"):
            pass
        [report] = collector.iter_reports()
        before = list(tmp_path.iterdir())
        diagnostics, output = io.StringIO(), io.StringIO()
        with telemetry_session(TelemetryConfig(
            verbosity=0, url_redaction=mode, output=diagnostics,
        )):
            for operation in (
                lambda: RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe"),
                lambda: collector.operation("disabled", "pull"),
                lambda: report.write_json(output),
                lambda: render_text(report, output),
            ):
                with pytest.raises(ValueError, match="Unsafe URL diagnostics require verbosity"):
                    operation()
            assert list(tmp_path.iterdir()) == before
            assert output.getvalue() == diagnostics.getvalue() == ""


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
@pytest.mark.parametrize("lazy", [False, True])
def test_collector_config_mismatch_is_rejected_before_scope(tmp_path, mode, lazy):
    """Explicit and factory collectors cannot mix policies or capture any operation records."""
    other = "unsafe" if mode == "safe" else "safe"
    with RequestReportCollector(spool_dir=tmp_path, url_redaction=mode) as collector:
        message = "^URL redaction mode mismatch: collector and telemetry configuration must match\\.$"
        with pytest.raises(ValueError, match=message):
            if lazy:
                with telemetry_session(TelemetryConfig(
                    url_redaction=other, request_report_factory=lambda: collector,
                )):
                    request_report_scope("never started", "pull")
            else:
                TelemetryConfig(request_report_collector=collector, url_redaction=other)
        assert list(collector.iter_reports()) == []
        assert collector._store.db.execute("SELECT count(*) FROM records").fetchone() == (0,)


def test_mismatched_factory_retains_collector_for_caller_cleanup(tmp_path):
    """Rejected lazy acquisition remains reachable under the caller's existing ownership contract."""
    config = TelemetryConfig(
        url_redaction="unsafe", output=io.StringIO(),
        request_report_factory=lambda: RequestReportCollector(spool_dir=tmp_path),
    )
    with telemetry_session(config):
        try:
            with pytest.raises(ValueError, match="URL redaction mode mismatch"):
                request_report_scope("not started", "pull")
            collector = config.request_report_collector
            assert collector is not None
            assert Path(collector.spool_directory).is_dir()
            assert list(collector.iter_reports()) == []
        finally:
            if config.request_report_collector is not None:
                config.request_report_collector.close()
    assert not list(tmp_path.iterdir())


def test_matching_unsafe_python_example_and_safe_worker_isolation(tmp_path):
    """The documented matching configuration works; nested and reused workers restore safe policy."""
    output = io.StringIO()
    url = "https://user:example-password@registry.example/private?unknown=value#fragment"
    with RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe") as collector:
        config = TelemetryConfig(request_report_collector=collector, url_redaction="unsafe", output=output)
        with telemetry_session(config), request_report_scope("unsafe", "pull") as scope:
            group = scope.add_group("blob", kind="blob")
            def worker():
                """Borrow the scope within a copied invocation and restore the worker on exit."""
                with scope.bind():
                    _request(scope, group, url)
                    return get_telemetry_config().url_redaction

            with ThreadPoolExecutor(max_workers=1) as pool:
                assert pool.submit(copy_context().run, worker).result() == "unsafe"
                assert pool.submit(lambda: get_telemetry_config().url_redaction).result() == "safe"
            with telemetry_session(TelemetryConfig(output=output)):
                with request_report_scope("safe reentry", "pull") as nested:
                    assert nested is None
        assert get_telemetry_config() is not config
    with RequestReportCollector(spool_dir=tmp_path) as safe:
        with safe.operation("safe later", "pull") as scope:
            _request(scope, scope.add_group("blob", kind="blob"), url)
        [report] = safe.iter_reports()
        assert "example-password" not in json.dumps(_json(report))


@pytest.mark.parametrize("failure", ["marker", "publication", "process_identity"])
def test_unsafe_marker_or_publication_failure_precedes_capture(tmp_path, monkeypatch, failure):
    """Marker and diagnostic failures remove the owned namespace rather than accepting raw records."""
    from regshape.libs.artifacts.storage import SafeDirectory
    from regshape.libs.decorators import output
    from regshape.libs.decorators import _request_report_store

    create = SafeDirectory.create_file
    publish = output.url_diagnostic

    def fail_marker(directory, name):
        """Fail only unsafe ownership evidence after the namespace has been allocated."""
        if failure == "marker" and name == "report-owner.json":
            raise OSError("synthetic private path")
        return create(directory, name)

    def fail_publication(message, **kwargs):
        """Fail the exact owned-directory notice after marker creation, before database records."""
        if failure == "publication" and message.startswith("Unsafe request-report spool:"):
            raise OSError("synthetic private output")
        return publish(message, **kwargs)

    def no_process_identity(*args, **kwargs):
        """Simulate an unavailable owner-start identity, never substituting a made-up value."""
        raise OSError("synthetic process identity unavailable")

    monkeypatch.setattr(SafeDirectory, "create_file", fail_marker)
    monkeypatch.setattr(output, "url_diagnostic", fail_publication)
    if failure == "process_identity":
        monkeypatch.setattr(_request_report_store, "_process_start_identity", no_process_identity)
    with pytest.raises(RequestReportError, match="spool_allocation"):
        RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe")
    assert list(tmp_path.iterdir()) == []


def test_abrupt_unsafe_exit_leaves_discoverable_private_owned_spool(tmp_path):
    """A stopped child's exact nonsecret marker permits targeted nonrecursive cleanup only."""
    import stat

    script = """
import os
from regshape.libs.decorators import RequestReportCollector
c = RequestReportCollector(spool_dir=__import__('sys').argv[1], url_redaction='unsafe')
with c.operation('crash fixture', 'pull') as s:
    g = s.add_group('blob', kind='blob')
    s.start_call(g, 'https://storage.example/private?sig=example-crash-credential')
os._exit(0)
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True, check=True,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
    )
    [directory] = tmp_path.iterdir()
    assert str(directory) in child.stderr and not directory.is_symlink()
    assert directory.stat().st_uid == os.geteuid()
    marker = json.loads((directory / "report-owner.json").read_text())
    assert f'PID {marker["pid"]}' in child.stderr and marker["process_start_identity"]["value"]
    assert "example-crash-credential" not in child.stderr
    with pytest.raises(ProcessLookupError):
        os.kill(marker["pid"], 0)
    assert set(path.name for path in directory.iterdir()) == {"report.sqlite", "report-owner.json"}
    for name in ("report.sqlite", "report-owner.json"):
        path = directory / name
        assert stat.S_ISREG(path.lstat().st_mode) and not path.is_symlink()
        assert path.stat().st_uid == os.geteuid() and path.stat().st_mode & 0o777 == 0o600
        path.unlink()
    directory.rmdir()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stored", [None, "unknown", "unsafe"])
@pytest.mark.parametrize("view", ["property", "export"])
def test_missing_or_unsupported_stored_provenance_is_not_silently_labeled_safe(tmp_path, stored, view):
    """Caught provenance failures freeze collection, leave output empty and still fail collector exit."""
    verified = False
    with pytest.raises(RequestReportError, match="spool_read"):
        with RequestReportCollector(spool_dir=tmp_path) as reports:
            with reports.operation("local", "pull"):
                pass
            [report] = reports.iter_reports()
            if stored is None:
                reports._store.db.execute("DELETE FROM metadata WHERE key='url_redaction'")
            else:
                reports._store.db.execute(
                    "UPDATE metadata SET value=? WHERE key='url_redaction'", (stored,),
                )
            reports._store.db.commit()
            output = io.StringIO()
            with pytest.raises(RequestReportError, match="spool_read"):
                if view == "export":
                    report.write_json(output)
                else:
                    _ = report.url_redaction
            assert output.getvalue() == ""
            assert report.operation.outcome == "succeeded"
            assert not report.collection.complete
            assert report.collection.failure.code == "spool_read"
            verified = True
    assert verified


def test_telemetry_borrows_collector_and_nested_operations_keep_parent(reports):
    """Session flushing does not consume/finalize reports or reset parent accounting."""
    previous = get_telemetry_config()
    config = TelemetryConfig(request_report_collector=reports)
    with telemetry_session(config):
        with request_report_scope("outer", "pull") as outer:
            group = outer.add_group("Root", kind="manifest")
            _request(outer, group)
            with request_report_scope("nested", "pull") as child:
                _request(child, group)
            assert list(reports.iter_reports()) == []
            _request(outer, group)
    assert get_telemetry_config() is previous
    [report] = reports.iter_reports()
    assert report.summary.request_attempt_count == report.summary.logical_call_count == 3
    scopes = list(report.iter_scopes())
    assert scopes[1].parent_id == scopes[0].id
    assert {call.scope_id for call in report.iter_calls()} == {scope.id for scope in scopes}
    assert all(scope.finished_offset_s is not None for scope in scopes)


def test_concurrent_independent_invocations_and_explicit_worker_binding(reports):
    """Independent threads never share roots; explicitly bound workers attach once."""
    with reports.operation("parent", "pull") as parent:
        group = parent.add_group("Shared", kind="blob", digest=DIGEST, digest_source="requested")

        def bound_worker():
            """Bind only the parent's capability, then create one nested child scope."""
            with parent.bind():
                with reports.operation("worker child", "pull") as child:
                    _request(child, group)

        def independent_worker(index):
            """Create an independent operation even while another root is active."""
            with reports.operation(f"independent {index}", "push", independent=True) as scope:
                own = scope.add_group("Own", kind="blob")
                _request(scope, own, size=index)

        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(bound_worker)]
            futures += [pool.submit(independent_worker, i) for i in (1, 2)]
            for future in futures:
                future.result()
        with reports.operation("independent same context", "push", independent=True) as separate:
            assert separate._inv is not parent._inv
        _request(parent, group)
    result = list(reports.iter_reports())
    assert len(result) == 4
    assert [report.operation.id for report in result] == ["op-1", "op-2", "op-3", "op-4"]
    assert [report.summary.request_attempt_count for report in result] == [2, 1, 1, 0]
    assert len(list(result[0].iter_scopes())) == 2
    assert all(len(list(report.iter_scopes())) == 1 for report in result[1:])


def test_completed_child_rejects_observers_and_binding(reports):
    """A closed child cannot record work or reactivate while its parent remains active."""
    with reports.operation("parent", "pull") as parent:
        group = parent.add_group("Blob", kind="blob")
        with reports.operation("child", "pull") as child:
            _request(child, group)
        with pytest.raises(RuntimeError, match="complete"):
            child.add_group("Late group", kind="blob")
        with pytest.raises(RuntimeError, match="complete"):
            child.start_call(group, URL)
        with pytest.raises(RuntimeError, match="complete"):
            with child.bind():
                pass
        _request(parent, group)
    [report] = reports.iter_reports()
    assert report.summary.request_attempt_count == 2


def test_closed_scope_in_copied_context_cannot_parent_new_operation(reports):
    """An inherited task context cannot attach new work to an already-finished child."""
    with reports.operation("parent", "pull"):
        with reports.operation("child", "pull"):
            context = copy_context()

        def late_operation():
            """Try to create a descendant through the stale copied parent capability."""
            with reports.operation("late", "pull"):
                pass

        with pytest.raises(RuntimeError, match="complete"):
            context.run(late_operation)
    [report] = reports.iter_reports()
    assert len(list(report.iter_scopes())) == 2


def test_scope_binding_reentry_cannot_lose_previous_context(reports):
    """Reject concurrent reuse of one binding while preserving its original restore token."""
    with reports.operation("parent", "pull") as parent:
        binding = parent.bind()
        with binding:
            with pytest.raises(RuntimeError, match="entered"):
                with binding:
                    pass
        with reports.operation("child", "pull") as child:
            assert child.record.parent_id == parent.record.id


@pytest.mark.parametrize("location", [
    "/home/user/private-project/path-canary",
    "./private-project/path-canary",
    "../private-project/path-canary",
    r"C:\Users\private-project\path-canary",
    "opaque/path-canary",
    "file:///home/user/private-project/path-canary",
    "registry.example/team/../path-canary",
])
def test_opaque_locations_are_redacted_before_retention(reports, location):
    """Local/unrecognized locations expose no private segments in model, JSON or SQLite."""
    with reports.operation("copy", "pull", source=location, destination=location):
        pass
    [report] = reports.iter_reports()
    assert report.operation.source == report.operation.destination == "/<redacted-path>"
    retained = json.dumps(_json(report)).encode() + reports._store.path.read_bytes()
    assert b"path-canary" not in retained
    assert b"private-project" not in retained


@pytest.mark.parametrize("location", [
    "registry.example/team/app:latest",
    "localhost:5000/team/app",
    "registry.example/team/app@" + DIGEST,
])
def test_validated_registry_locations_retain_useful_identity(reports, location):
    """Strictly validated registry references keep their repository and tag/digest metadata."""
    with reports.operation("copy", "push", source=location, destination=location):
        pass
    [report] = reports.iter_reports()
    assert report.operation.source == report.operation.destination == location


def test_scope_context_retains_only_presanitized_labels(reports):
    """Deferred contexts retain no raw locations/labels, including expanded control escapes."""
    context = reports.operation(
        "copy" + "\u202e" * 700 + " HTTPS://user:label-canary@host/path?token=location-canary",
        "pull", source="/home/private/location-canary",
        destination="https://user:location-canary@host/path?token=location-canary",
    )
    assert "canary" not in repr(vars(context))
    with context:
        pass
    [report] = reports.iter_reports()
    assert report.operation.name.startswith("copy\\u202e")
    assert "canary" not in json.dumps(_json(report))


def test_shared_references_retry_cause_and_grouped_order(reports):
    """Repeated attempts/descriptor occurrences survive; auth causes identify exact attempts."""
    with reports.operation("pull", "pull") as scope:
        asset = scope.add_group("Layer 0", kind="layer", digest=DIGEST, digest_source="descriptor")
        same = scope.add_group("Config", kind="config", digest=DIGEST, digest_source="descriptor")
        assert same == asset
        scope.add_reference(asset, Reference(None, 0, "layer", "linux/amd64"))
        scope.add_reference(asset, Reference(None, None, "config", None))
        call, _ = _request(scope, asset)
        _request(scope, asset, attempt=2, call_id=call)
        auth = scope.start_call("authentication", "https://auth.example/token",
                                related_call_id=call, related_call_attempt=2)
        sequence = scope.start_request(auth, "https://auth.example/token", "POST")
        scope.record_headers(sequence, 200)
        scope.finish_request(sequence, body_state="complete", sent_body_bytes=10, received_body_bytes=20)
        scope.finish_call(auth, 1, state="complete", chain_elapsed_s=0.1)
        discovery = scope.add_group("Registry discovery", category="discovery")
        _request(scope, discovery, url="https://registry.example/v2/")
    [report] = reports.iter_reports()
    assert [group.category for group in report.iter_groups()] == ["authentication", "discovery", "asset"]
    calls = list(report.iter_calls())
    assert [item.group_id for item in calls] == ["authentication", "discovery", asset, asset]
    assert [(item.id, item.attempt) for item in calls[-2:]] == [(call, 1), (call, 2)]
    assert (calls[0].related_call_id, calls[0].related_call_attempt) == (call, 2)
    assert [request.sequence for request in report.iter_requests()] == [3, 4, 1, 2]
    assert report.summary.request_attempt_count == 4
    assert report.summary.logical_call_count == 3
    assert report.summary.authentication_request_count == 1
    assert len(list(report.iter_references(asset))) == 2
    data = _json(report)
    assert data["groups"][-1]["references"][0]["ordinal"] == 0
    for key, record in (("calls", Call), ("requests", Request)):
        assert set(data[key][0]) == {field.name for field in fields(record)}
    assert set(data["groups"][-1]) == {field.name for field in fields(Group)} | {"references"}


def test_exact_endpoint_identity_is_not_sanitized_display(reports):
    """Method/query/userinfo/default ports do not split identity; opaque path/case/encoding do."""
    urls = [
        "https://user:canary@STORAGE.example:443/a/secret-one?secret=one#frag",
        "https://storage.example/a/secret-one?different=two",
        "https://storage.example/a/secret-two",
        "https://storage.example/A/secret-two",
        "https://storage.example/a/%73ecret-two",
    ]
    with reports.operation("test", "pull") as scope:
        asset = scope.add_group("Blob", kind="blob")
        for url in urls:
            _request(scope, asset, url=url)
    [report] = reports.iter_reports()
    assert report.summary.unique_endpoint_count == 4
    hidden_path = "/<redacted:unclassified-segment>/<redacted:unclassified-segment>"
    assert {request.endpoint for request in report.iter_requests()} == {
        "https://storage.example:443" + hidden_path + "?secret=<redacted:credential>",
        "https://storage.example" + hidden_path + "?<redacted:parameter-name>=<redacted:unclassified>",
        "https://storage.example" + hidden_path,
    }
    raw = json.dumps(_json(report))
    for secret in ("canary", "secret-one", "secret-two", "different", "frag"):
        assert secret not in raw
    for path in report._inv.collector._store.path.parent.iterdir():
        if path.is_file():
            content = path.read_bytes()
            assert all(secret.encode() not in content for secret in ("canary", "secret-one", "secret-two"))


def test_failure_fields_nulls_and_timing_units(reports, monkeypatch):
    """Header/body clocks differ; interrupted bytes/status and primary outcome remain truthful."""
    clock = [10.0]
    monkeypatch.setattr("regshape.libs.decorators.request_report.time.perf_counter", lambda: clock[0])
    failure = OSError("raw-secret-never-retained")
    with pytest.raises(OSError) as caught:
        with reports.operation("pull", "pull") as scope:
            group = scope.add_group("Blob", kind="blob")
            call = scope.start_call(group, URL)
            clock[0] = 11.0
            sequence = scope.start_request(call, URL, "GET")
            clock[0] = 11.25
            scope.record_headers(sequence, 429)
            clock[0] = 12.5
            scope.finish_request(sequence, body_state="incomplete", sent_body_bytes=0,
                                 received_body_bytes=15, error=failure)
            scope.finish_call(call, 1, state="failed", last_url=URL, chain_elapsed_s=1.5)
            clock[0] = 14.0
            raise failure
    assert caught.value is failure
    [report] = reports.iter_reports()
    [request] = report.iter_requests()
    assert (request.started_offset_s, request.headers_s, request.full_response_s,
            request.elapsed_s, request.status) == (1, 0.25, None, 1.5, 429)
    assert request.failure.code == "OSError"
    assert report.summary.operation_elapsed_s == 4
    assert report.summary.remote_elapsed_s == 1.5
    assert report.operation.outcome == "failed"
    assert report.summary.received_body_bytes == 15
    assert "raw-secret" not in json.dumps(_json(report))


@pytest.mark.parametrize("captured", [False, True])
def test_parallel_remote_interval_is_not_sum_of_request_durations(reports, monkeypatch, captured):
    """Overlapping requests retain first-to-last boundaries even when captured facts persist out of order."""
    clock = [10.0]
    monkeypatch.setattr("regshape.libs.decorators.request_report.time.perf_counter", lambda: clock[0])
    with reports.operation("parallel", "pull") as scope:
        group = scope.add_group("Blob", kind="blob")
        one = scope.start_call(group, URL)
        two = scope.start_call(group, URL)
        if captured:
            clock[0] = 11.3
            second = scope.start_request(two, URL, "GET", observed_at=11.2)
            first = scope.start_request(one, URL, "GET", observed_at=11.0)
        else:
            clock[0] = 11.0
            first = scope.start_request(one, URL, "GET")
            clock[0] = 11.2
            second = scope.start_request(two, URL, "GET")
        clock[0] = 11.3
        scope.record_headers(first, 200)
        scope.record_headers(second, 200)
        if captured:
            clock[0] = 14.0
            scope.finish_request(second, body_state="complete", sent_body_bytes=0,
                                 received_body_bytes=6, observed_at=13.0)
            scope.finish_request(first, body_state="complete", sent_body_bytes=0,
                                 received_body_bytes=4, observed_at=12.0)
        else:
            clock[0] = 12.0
            scope.finish_request(first, body_state="complete", sent_body_bytes=0, received_body_bytes=4)
            clock[0] = 13.0
            scope.finish_request(second, body_state="complete", sent_body_bytes=0, received_body_bytes=6)
        clock[0] = 15.0
        scope.record_asset_totals(verified_download_bytes=10)
        with reports.operation("nested", "pull") as child:
            with pytest.raises(ValueError, match="top-level"):
                child.record_asset_totals(verified_download_bytes=6)
    [report] = reports.iter_reports()
    assert report.summary.operation_elapsed_s == 5
    assert report.summary.remote_elapsed_s == 2
    assert sum(request.full_response_s for request in report.iter_requests()) == 2.8
    assert report.summary.verified_download_bytes == 10


def test_preheader_error_unknown_bytes_and_no_fabricated_final_endpoint(reports):
    """Dispatch failure retains nullable status/header/full-response and safe exception code."""
    with reports.operation("push", "push") as scope:
        group = scope.add_group("Blob", kind="blob")
        call = scope.start_call(group, URL, byte_range=Range(0, None))
        sequence = scope.start_request(call, URL, "CUSTOM")
        scope.finish_request(sequence, body_state="not_received", error=TimeoutError("secret"),
                             stage="dispatch")
        scope.finish_call(call, 1, state="failed", last_url=URL)
    [report] = reports.iter_reports()
    [request] = report.iter_requests()
    assert request.status is request.headers_s is request.full_response_s is None
    assert request.elapsed_s is not None
    assert request.failure.code == "TimeoutError"
    assert report.summary.sent_body_bytes is report.summary.received_body_bytes is None
    [call] = report.iter_calls()
    assert call.final_endpoint is None and call.last_endpoint is not None
    assert call.range == Range(0, None)


@pytest.mark.parametrize(("exception_type", "code"), [
    (requests.exceptions.ConnectTimeout, "TimeoutError"),
    (requests.exceptions.ReadTimeout, "TimeoutError"),
    (requests.exceptions.ConnectionError, "ConnectionError"),
])
def test_requests_transport_failures_keep_timeout_and_connection_classifications(
    reports, exception_type, code,
):
    """Transport-native failures retain safe distinctions without retaining their messages."""
    with reports.operation("pull", "pull") as scope:
        group = scope.add_group("Blob")
        call = scope.start_call(group, URL)
        sequence = scope.start_request(call, URL, "GET")
        scope.finish_request(
            sequence, body_state="not_received",
            error=exception_type("secret-transport-message"), stage="dispatch",
        )
        scope.finish_call(call, 1, state="failed")
    [report] = reports.iter_reports()
    data = _json(report)
    assert data["requests"][0]["failure"]["code"] == code
    assert "secret-transport-message" not in json.dumps(data)


@pytest.mark.parametrize("totals_after_failure", [False, True])
def test_frozen_detail_preserves_explicit_operation_asset_totals(tmp_path, totals_after_failure):
    """Authoritative in-memory totals survive detail failure regardless of observation order."""
    totals = {
        "assets_uploaded": 2, "assets_already_present": 3,
        "verified_download_bytes": 100, "acknowledged_upload_bytes": 50,
    }
    with pytest.raises(RequestReportError, match="spool_limit"):
        with RequestReportCollector(spool_dir=tmp_path) as collector:
            with collector.operation("push", "push") as scope:
                group = scope.add_group("Blob")
                _request(scope, group)
                if not totals_after_failure:
                    scope.record_asset_totals(**totals)
                scope._inv.freeze(RequestReportError("spool_limit"))
                if totals_after_failure:
                    scope.record_asset_totals(**totals)
            [report] = collector.iter_reports()
            summary = _json(report)["summary"]
            assert {name: summary[name] for name in totals} == totals
            assert summary["unique_endpoint_count"] is None
            assert summary["sent_body_bytes"] is summary["received_body_bytes"] is None
            assert not report.collection.complete


def test_spool_failure_freezes_detail_preserves_clocks_and_lost_terminal(tmp_path, monkeypatch):
    """A retained header row losing EOF is unknown, not an apparently complete prefix."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    with pytest.raises(RequestReportError):
        with collector:
            with collector.operation("pull", "pull") as scope:
                group = scope.add_group("Blob", kind="blob")
                call = scope.start_call(group, URL)
                sequence = scope.start_request(call, URL, "GET")
                scope.record_headers(sequence, 200)

                def unavailable(statements):
                    """Inject disk/write failure without allowing later detail writes."""
                    raise sqlite3.OperationalError("secret-disk-path")

                monkeypatch.setattr(collector._store, "write", unavailable)
                scope.finish_request(sequence, body_state="complete",
                                     sent_body_bytes=0, received_body_bytes=100)
                missing = scope.start_request(call, URL, "GET", attempt=2)
                scope.finish_request(missing, body_state="complete",
                                     sent_body_bytes=0, received_body_bytes=10)
            [report] = collector.iter_reports()
            assert report.collection.missing_request_count == 1
            assert report._inv.failure.__context__ is report._inv.failure.__traceback__ is None
            assert report.summary.request_attempt_count == 2
            assert report.summary.unique_endpoint_count is None
            assert report.summary.received_body_bytes is None
            [request] = report.iter_requests()
            assert request.status == 200 and request.headers_s is not None
            assert request.elapsed_s is request.full_response_s is request.received_body_bytes is None
            assert request.body_state == "unknown"
            [call] = report.iter_calls()
            assert call.chain_state == "incomplete" and call.chain_elapsed_s is None
            [scope_record] = report.iter_scopes()
            assert scope_record.finished_offset_s is None
            assert report.summary.operation_elapsed_s >= report.summary.remote_elapsed_s > 0
            assert "secret-disk-path" not in json.dumps(_json(report))


def test_frozen_detail_keeps_auth_retry_counts_and_nulls_unretained_cause(tmp_path, monkeypatch):
    """Constant-size accounting survives without needing a retained call/category lookup."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    with pytest.raises(RequestReportError):
        with collector:
            with collector.operation("pull", "pull") as scope:
                asset = scope.add_group("Blob", kind="blob")
                call, _ = _request(scope, asset)
                scope._inv.freeze(RequestReportError("spool_limit"))
                _request(scope, asset, call_id=call, attempt=2)
                auth = scope.start_call("authentication", "https://auth.example/token",
                                        related_call_id=call, related_call_attempt=2)
                sequence = scope.start_request(auth, "https://auth.example/token", "POST")
                scope.finish_request(sequence, body_state="complete",
                                     sent_body_bytes=0, received_body_bytes=20)
            [report] = collector.iter_reports()
            assert report.summary.logical_call_count == 2
            assert report.summary.request_attempt_count == 3
            assert report.summary.authentication_request_count == 1
            assert report.collection.missing_request_count == 2
            assert report.collection.failure.code == "spool_limit"
            assert len(list(report.iter_requests())) == 1


def test_detail_read_failure_does_not_abort_dispatch_accounting(tmp_path, monkeypatch):
    """A read failure freezes observation and is raised only after report inspection."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    with pytest.raises(RequestReportError):
        with collector:
            with collector.operation("pull", "pull") as scope:
                group = scope.add_group("Blob", kind="blob")
                call = scope.start_call(group, URL)

                def unreadable(*args):
                    """Simulate a metadata lookup failure without leaking its raw message."""
                    raise sqlite3.OperationalError("secret-read-detail")

                monkeypatch.setattr(collector._store, "get", unreadable)
                sequence = scope.start_request(call, URL, "GET")
                scope.finish_request(sequence, body_state="complete",
                                     sent_body_bytes=0, received_body_bytes=4)
            [report] = collector.iter_reports()
            assert report.operation.outcome == "succeeded"
            assert report.collection.failure.code == "spool_read"
            assert report.summary.request_attempt_count == report.collection.missing_request_count == 1
            assert "secret-read-detail" not in json.dumps(_json(report))


@pytest.mark.parametrize("view", ["scopes", "groups", "export"])
@pytest.mark.parametrize("safe_error", [False, True])
def test_caught_iterator_read_failure_still_freezes_collection(tmp_path, monkeypatch, view, safe_error):
    """Catching a read/export failure cannot make collection complete or context exit succeed."""
    code = "spool_write" if safe_error else "spool_read"
    with pytest.raises(RequestReportError, match=code):
        with RequestReportCollector(spool_dir=tmp_path) as collector:
            with collector.operation("pull", "pull"):
                pass
            [report] = collector.iter_reports()

            def unreadable(*args):
                """Fail iterator consumption through either storage-error channel."""
                if safe_error:
                    raise RequestReportError("spool_write")
                raise sqlite3.OperationalError("secret-read-detail")

            monkeypatch.setattr(collector._store, "rows", unreadable)
            with pytest.raises(RequestReportError, match=code):
                if view == "export":
                    report.write_json(io.StringIO())
                else:
                    list(report.iter_scopes() if view == "scopes" else report.iter_groups())
            assert not report.collection.complete
            assert report.collection.failure.code == code
            assert collector._invocations[1].failure.__context__ is None
            assert "secret-read-detail" not in repr(report.collection)


def test_duplicate_hops_and_duplicate_completion_do_not_change_counts(reports):
    """One physical hop cannot be inserted twice or completed twice while another is active."""
    with reports.operation("pull", "pull") as scope:
        group = scope.add_group("Blob", kind="blob")
        call = scope.start_call(group, URL)
        first = scope.start_request(call, URL, "GET")
        with pytest.raises(ValueError, match="Duplicate physical"):
            scope.start_request(call, URL, "GET")
        second = scope.start_request(call, URL, "GET", hop=1)
        scope.finish_request(first, body_state="complete", sent_body_bytes=0, received_body_bytes=3)
        with pytest.raises(ValueError, match="already completed"):
            scope.finish_request(first, body_state="complete", sent_body_bytes=0, received_body_bytes=3)
        scope.finish_request(second, body_state="complete", sent_body_bytes=0, received_body_bytes=5)
    [report] = reports.iter_reports()
    assert report.summary.request_attempt_count == 2
    assert report.summary.received_body_bytes == 8
    assert report.summary.redirect_hop_count == 1


def test_lost_child_completion_is_null_but_operation_clock_survives(tmp_path, monkeypatch):
    """A child whose completion cannot persist does not receive an invented end time."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    with pytest.raises(RequestReportError):
        with collector:
            with collector.operation("outer", "pull"):
                with collector.operation("child", "pull") as child:
                    child._inv.freeze(RequestReportError("spool_write"))
            [report] = collector.iter_reports()
            scopes = list(report.iter_scopes())
            assert len(scopes) == 2
            assert all(scope.finished_offset_s is None for scope in scopes)
            assert report.summary.operation_elapsed_s > 0
            assert report.summary.request_attempt_count == report.collection.missing_request_count == 0


def test_explicit_publication_uncertainty_and_cancellation(reports):
    """Actual operation policy owns uncertain publication and cancellation classifications."""
    primary = KeyboardInterrupt("secret cancellation")
    with pytest.raises(KeyboardInterrupt) as caught:
        with reports.operation("push", "push") as scope:
            scope.mark_publication_uncertain()
            raise primary
    assert caught.value is primary
    [report] = reports.iter_reports()
    assert report.operation.outcome == "cancelled"
    assert report.operation.failure.publication_uncertain
    assert report.operation.failure.code == "KeyboardInterrupt"
    with pytest.raises(ValueError):
        Failure("secret exception class name", "operation")


def test_iterator_is_invalidated_mid_page_by_collector_close(tmp_path):
    """A page already read into memory cannot outlive storage ownership."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    with collector.operation("pull", "pull") as scope:
        group = scope.add_group("Blob", kind="blob")
        _request(scope, group)
        _request(scope, group)
    [report] = collector.iter_reports()
    iterator = report.iter_requests()
    next(iterator)
    collector.close()
    with pytest.raises(RuntimeError):
        next(iterator)


def test_explicit_graph_order_is_independent_from_group_creation_order(reports):
    """Workers may declare later graph assets first without changing grouped output order."""
    with reports.operation("pull", "pull") as scope:
        later = scope.add_group("Content 1", kind="content", order=2)
        root = scope.add_group("Root manifest", kind="manifest", order=0)
        first = scope.add_group("Content 0", kind="content", order=1)
        _request(scope, later)
        _request(scope, root)
        _request(scope, first)
    [report] = reports.iter_reports()
    assert [group.id for group in report.iter_groups()] == ["authentication", root, first, later]
    assert [request.sequence for request in report.iter_requests()] == [2, 3, 1]


@pytest.mark.parametrize("shared_first", [False, True])
def test_shared_digest_uses_earliest_explicit_graph_order(reports, shared_first):
    """Late discovery of an earlier shared occurrence reorders groups, calls and requests."""
    other_digest = "sha256:" + "b" * 64
    with reports.operation("pull", "pull") as scope:
        if shared_first:
            shared = scope.add_group("Later shared", kind="layer", digest=DIGEST, order=2)
            _request(scope, shared)
        other = scope.add_group("Other", kind="blob", digest=other_digest, order=1)
        _request(scope, other)
        shared = scope.add_group("First shared", kind="config", digest=DIGEST, order=0)
        _request(scope, shared)
        if not shared_first:
            assert scope.add_group("Later shared", kind="layer", digest=DIGEST, order=2) == shared
            _request(scope, shared)
    [report] = reports.iter_reports()
    assert [group.id for group in report.iter_groups()] == ["authentication", shared, other]
    assert [group.name for group in report.iter_groups()] == ["Authentication", "First shared", "Other"]
    assert _json(report)["groups"][1]["kind"] == "config"
    assert [call.group_id for call in report.iter_calls()] == [shared, shared, other]
    assert [request.sequence for request in report.iter_requests()] == (
        [1, 3, 2] if shared_first else [2, 3, 1]
    )


@pytest.mark.parametrize("invalid", [
    {"redirect_target": "https://host:invalid-port/private?token=secret"},
    {"redirect_to_sequence": 0},
    {"error": ValueError("secret-primary"), "stage": "invalid"},
    {"observed_at": float("nan")},
    {"observed_at": True},
    {"observed_at": -1},
])
def test_invalid_completion_metadata_does_not_consume_dispatch(reports, invalid):
    """Rejected completion metadata leaves the real request completable exactly once."""
    with reports.operation("pull", "pull") as scope:
        group = scope.add_group("Blob", kind="blob")
        call = scope.start_call(group, URL)
        sequence = scope.start_request(call, URL, "GET")
        with pytest.raises(ValueError):
            scope.finish_request(sequence, body_state="complete", received_body_bytes=7, **invalid)
        scope.finish_request(sequence, body_state="complete", received_body_bytes=7)
    [report] = reports.iter_reports()
    assert report.collection.complete
    assert report.summary.received_body_bytes == 7
    [request] = report.iter_requests()
    assert request.body_state == "complete" and request.elapsed_s is not None
    assert request.redirect_target is request.redirect_to_sequence is None


@pytest.mark.parametrize("known_first", [False, True])
def test_unknown_digest_merges_shared_details_and_keeps_provisional_handles(
    reports, known_first, monkeypatch,
):
    """Reconciliation preserves paged references, in-flight work, retries and old parent handles."""
    with reports.operation("pull", "pull") as scope:
        if known_first:
            known = scope.add_group("Later shared", kind="layer", digest=DIGEST, order=1)
        provisional = scope.add_group("Root manifest", kind="manifest", order=0)
        if not known_first:
            known = scope.add_group("Later shared", kind="layer", digest=DIGEST, order=1)
        call = scope.start_call(provisional, URL)
        sequence = scope.start_request(call, URL, "GET")
        for ordinal in range(257):
            scope.add_reference(provisional, Reference(None, ordinal, "root", None))
        scope.add_reference(known, Reference(provisional, 257, "layer", None))
        _request(scope, known)
        store = scope._inv.collector._store
        original_write = store.write
        batches = []

        def measured_write(statements):
            """Measure actual reconciliation batch sizes rather than only the configured limit."""
            if any(sql.startswith("UPDATE records SET ") for sql, _ in statements):
                batches.append(len(statements))
            return original_write(statements)

        monkeypatch.setattr(store, "write", measured_write)
        scope.update_group(provisional, digest=DIGEST, digest_source="verified", verified=True)
        assert max(batches) <= 256
        assert sum(batches) == 259
        scope.finish_request(sequence, body_state="complete", received_body_bytes=7)
        scope.finish_call(call, 1, state="complete")
        _request(scope, provisional, call_id=call, attempt=2)
        scope.add_reference(provisional, Reference(provisional, 258, "root", None))
        assert scope.add_group("Shared again", digest=DIGEST) == known
    [report] = reports.iter_reports()
    assert report.collection.complete
    groups = list(report.iter_groups())
    assert [group.id for group in groups] == ["authentication", known]
    assert groups[1].name == "Root manifest" and groups[1].kind == "manifest"
    assert groups[1].verified
    assert {record.group_id for record in report.iter_calls()} == {known}
    assert [record.sequence for record in report.iter_requests()] == [1, 3, 2]
    references = list(report.iter_references(provisional))
    assert [reference.ordinal for reference in references] == list(range(259))
    assert [reference.parent_group_id for reference in references[-2:]] == [known, known]
    assert len(_json(report)["groups"][1]["references"]) == 259


@pytest.mark.parametrize("weaker_first", [False, True])
@pytest.mark.parametrize("observer", ["update", "declare"])
def test_shared_verification_is_not_downgraded_by_later_headers(reports, weaker_first, observer):
    """Both shared-observer entry points retain verification regardless of header arrival order."""
    updates = [{"digest_source": "verified", "verified": True},
               {"digest_source": "response_header"}]
    with reports.operation("pull", "pull") as scope:
        group_id = scope.add_group("Root", digest=DIGEST)
        for update in reversed(updates) if weaker_first else updates:
            if observer == "declare":
                assert scope.add_group("Root", digest=DIGEST, **update) == group_id
            else:
                scope.update_group(group_id, digest=DIGEST, **update)
    [report] = reports.iter_reports()
    _, group = report.iter_groups()
    assert group.verified and group.digest_source == "verified"


@pytest.mark.parametrize("exception_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("rollback_denied", [False, True])
def test_cancelled_sqlite_write_rolls_back_before_other_observation(
    reports, exception_type, rollback_denied, caplog,
):
    """Rollback the whole batch or refuse further use, without replacing the original cancellation."""
    primary = exception_type("secret-adapter-cancellation")

    class CancelledValue:
        """Synthetic SQLite value interrupted during parameter adaptation inside a transaction."""

        def __conform__(self, protocol):
            """Cancel the second insert after the first row has already been written."""
            raise primary

    store = reports._store
    if rollback_denied:
        def authorizer(action, argument, *unused):
            """Reject only rollback, simulating a secondary native cleanup failure."""
            return sqlite3.SQLITE_DENY if (
                action == sqlite3.SQLITE_TRANSACTION and argument == "ROLLBACK"
            ) else sqlite3.SQLITE_OK

        store.db.set_authorizer(authorizer)
    insert = "INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)"
    with pytest.raises(exception_type) as caught:
        store.write([
            (insert, (0, "probe", "first", "0", "{}")),
            (insert, (0, "probe", "second", "1", CancelledValue())),
        ])
    assert caught.value is primary
    assert "secret-adapter-cancellation" not in caplog.text
    if rollback_denied:
        # Python 3.10 cannot disable an authorizer by passing None.
        store.db.set_authorizer(lambda *unused: sqlite3.SQLITE_OK)
        with pytest.raises(RequestReportError, match="spool_write"):
            store.get(0, "probe", "first")
        return
    assert not store.db.in_transaction
    assert store.get(0, "probe", "first") is None
    store.write([(insert, (0, "probe", "after", "2", "{}"))])
    assert store.get(0, "probe", "after") == ("2", "{}")


@pytest.mark.parametrize("kind", ["call", "request", "digest", "merge"])
def test_cancelled_observation_cannot_leave_complete_collection(tmp_path, monkeypatch, kind):
    """Interrupted metadata allocation freezes collection and counts any missing dispatch detail."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    primary = KeyboardInterrupt("secret-observation")
    try:
        with pytest.raises(KeyboardInterrupt) as caught:
            with collector.operation("pull", "pull") as scope:
                group = scope.add_group("Root")
                call = scope.start_call(group, URL) if kind == "request" else None
                if kind == "merge":
                    scope.add_group("Shared", digest=DIGEST)
                    _request(scope, group)
                original_write = collector._store.write

                def cancelled_write(statements):
                    """Cancel the selected observer write, leaving finalization itself usable."""
                    if any(parameters[1] == kind or kind == "merge" and sql.startswith(
                        "UPDATE records SET group_id",
                    ) for sql, parameters in statements):
                        raise primary
                    return original_write(statements)

                monkeypatch.setattr(collector._store, "write", cancelled_write)
                if kind == "request":
                    scope.start_request(call, URL, "GET")
                elif kind == "call":
                    scope.start_call(group, URL)
                elif kind == "merge":
                    scope.update_group(group, digest=DIGEST, digest_source="response_header")
                else:
                    scope.add_group("Resolved", digest=DIGEST)
        assert caught.value is primary
        [report] = collector.iter_reports()
        assert not report.collection.complete
        assert report.collection.failure.code == "spool_write"
        assert report.collection.missing_request_count == (1 if kind == "request" else 0)
    finally:
        collector.close()


@pytest.mark.parametrize("kind", ["call", "request"])
def test_cancelled_terminal_lookup_cannot_leave_complete_collection(tmp_path, monkeypatch, kind):
    """Interrupted completion lookup marks retained but unfinished terminal records incomplete."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    primary = KeyboardInterrupt("secret-terminal-lookup")
    try:
        with pytest.raises(KeyboardInterrupt) as caught:
            with collector.operation("pull", "pull") as scope:
                group = scope.add_group("Root")
                call = scope.start_call(group, URL)
                sequence = scope.start_request(call, URL, "GET")
                if kind == "call":
                    scope.finish_request(sequence, body_state="complete", received_body_bytes=7)
                original_get = collector._store.get

                def cancelled_get(operation, record_kind, key):
                    """Cancel only the terminal observer lookup, not scope finalization."""
                    if record_kind == kind:
                        raise primary
                    return original_get(operation, record_kind, key)

                monkeypatch.setattr(collector._store, "get", cancelled_get)
                if kind == "call":
                    scope.finish_call(call, 1, state="complete")
                else:
                    scope.finish_request(sequence, body_state="complete", received_body_bytes=7)
        assert caught.value is primary
        [report] = collector.iter_reports()
        assert not report.collection.complete
        assert report.collection.failure.code == "spool_read"
        assert report.summary.request_attempt_count == 1
    finally:
        collector.close()


def test_partial_reconciliation_failure_freezes_detail_without_failing_operation(
    tmp_path, monkeypatch,
):
    """A failed migration retains resolvable known rows and truthful invocation accounting."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    try:
        with collector.operation("pull", "pull") as scope:
            provisional = scope.add_group("Root", order=0)
            known = scope.add_group("Shared", digest=DIGEST, order=1)
            _request(scope, provisional)
            original_write = collector._store.write

            def failed_move(statements):
                """Interrupt after one committed detail batch, before the alias is published."""
                original_write(statements)
                if any(sql.startswith("UPDATE records SET group_id") for sql, _ in statements):
                    raise OSError("secret-migration")

            monkeypatch.setattr(collector._store, "write", failed_move)
            scope.update_group(provisional, digest=DIGEST, digest_source="response_header")
        [report] = collector.iter_reports()
        assert report.operation.outcome == "succeeded"
        assert not report.collection.complete
        assert report.collection.failure.code == "spool_write"
        assert report.summary.request_attempt_count == 1
        assert [call.group_id for call in report.iter_calls()] == [provisional]
        assert {group.id for group in report.iter_groups()} == {"authentication", provisional, known}
        assert "secret-migration" not in json.dumps(_json(report))
    finally:
        collector.close()


def test_reconciled_handles_remain_resolvable_after_collection_freezes(tmp_path):
    """A later capacity failure does not invalidate already retained canonical references."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    try:
        with collector.operation("pull", "pull") as scope:
            provisional = scope.add_group("Root", order=0)
            known = scope.add_group("Shared", digest=DIGEST, order=1)
            _request(scope, provisional)
            scope.add_reference(provisional, Reference(provisional, 0, "root", None))
            scope.update_group(provisional, digest=DIGEST, digest_source="response_header")
        scope._inv.freeze(RequestReportError("spool_limit"))
        [report] = collector.iter_reports()
        assert not report.collection.complete
        assert {record.group_id for record in report.iter_calls()} == {known}
        assert [reference.parent_group_id for reference in report.iter_references(provisional)] == [known]
        assert len(_json(report)["groups"][1]["references"]) == 1
    finally:
        collector.close()


@pytest.mark.parametrize("primary_present", [False, True])
def test_scope_finalization_cancellation_preserves_primary_and_finishes_accounting(
    tmp_path, monkeypatch, caplog, primary_present,
):
    """A cancelled detail completion cannot mask an operation error or strand its report."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    primary = ValueError("secret-operation")
    cancellation = SystemExit("secret-finalization")
    try:
        with pytest.raises(ValueError if primary_present else SystemExit) as caught:
            with collector.operation("pull", "pull") as scope:
                original_put = scope._inv.put

                def cancelled_completion(kind, *args, **kwargs):
                    """Cancel only scope persistence, after the operation has already entered."""
                    if kind == "scope":
                        raise cancellation
                    return original_put(kind, *args, **kwargs)

                monkeypatch.setattr(scope._inv, "put", cancelled_completion)
                if primary_present:
                    raise primary
        assert caught.value is (primary if primary_present else cancellation)
        [report] = collector.iter_reports()
        assert report.summary.operation_elapsed_s >= 0
        assert scope._inv.active_scopes == 0
        assert report.operation.outcome == ("failed" if primary_present else "succeeded")
        assert not report.collection.complete
        assert "secret-operation" not in caplog.text
        assert "secret-finalization" not in caplog.text
    finally:
        collector.close()


def test_allocation_failure_removes_partial_owned_spool(tmp_path, monkeypatch):
    """An acquisition failure neither leaks a partial spool nor its raw path/message."""
    def failed_connect(*args, **kwargs):
        """Fail after directory/file acquisition but before opening SQLite."""
        raise sqlite3.OperationalError("secret-path-from-sqlite")

    monkeypatch.setattr("regshape.libs.decorators._request_report_store.sqlite3.connect", failed_connect)
    with pytest.raises(RequestReportError, match="spool_allocation") as caught:
        RequestReportCollector(spool_dir=tmp_path)
    assert "secret-path" not in str(caught.value)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("exception_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("cleanup_cancellation", [False, True])
def test_cancelled_allocation_releases_owned_files_and_handles(
    tmp_path, monkeypatch, exception_type, cleanup_cancellation, caplog,
):
    """Construction cancellation closes every acquired handle and preserves the exact primary."""
    from regshape.libs.decorators._request_report_store import ReportStore

    primary = exception_type("cancelled-allocation")
    closed = []
    original_close = ReportStore.close

    def cancelled_connect(*args, **kwargs):
        """Cancel after private directory/file creation but before the connection is assigned."""
        raise primary

    def close(store):
        """Record the failed constructor's released resources for ownership assertions."""
        original_close(store)
        closed.append(store)
        if cleanup_cancellation:
            raise SystemExit("secret-cleanup")

    monkeypatch.setattr("regshape.libs.decorators._request_report_store.sqlite3.connect", cancelled_connect)
    monkeypatch.setattr(ReportStore, "close", close)
    with pytest.raises(exception_type) as caught:
        RequestReportCollector(spool_dir=tmp_path)
    assert caught.value is primary
    assert "secret-cleanup" not in caplog.text
    assert list(tmp_path.iterdir()) == []
    assert len(closed) == 1
    assert closed[0].closed and closed[0].db is None
    assert closed[0].directory.closed and closed[0].parent.closed


def test_short_export_write_is_explicit_and_never_retried(reports):
    """A sink claiming partial success fails once without a success-shaped fallback."""
    with reports.operation("local", "pull"):
        pass
    [report] = reports.iter_reports()

    class ShortSink:
        """Return a short count on every write while tracking retries."""

        def __init__(self):
            """Start with no borrowed-sink writes."""
            self.writes = 0

        def write(self, text):
            """Pretend no characters were accepted."""
            self.writes += 1
            return 0

    sink = ShortSink()
    with pytest.raises(RequestReportError, match="report_export"):
        report.write_json(sink)
    assert sink.writes == 1


@pytest.mark.parametrize("cleanup_type", ["error", "cancel"])
def test_primary_exception_wins_over_collection_and_cleanup(tmp_path, monkeypatch, caplog, cleanup_type):
    """Class-based scopes preserve even immutable exceptions; cleanup errors are secondary."""
    class ImmutableError(Exception):
        """Reject Python-side traceback/attribute mutation by context-manager helpers."""

        def __setattr__(self, name, value):
            """Any attempted mutation would replace the primary and fail this test."""
            raise AssertionError("immutable exception mutated")

    collector = RequestReportCollector(spool_dir=tmp_path)
    primary = ImmutableError("secret-primary")
    original_close = collector.close

    def broken_close():
        """Inject a safe cleanup failure; the test later releases the actual store."""
        if cleanup_type == "cancel":
            raise SystemExit("secret-cleanup")
        raise RequestReportError("spool_cleanup", "cleanup")

    try:
        with pytest.raises(ImmutableError) as caught:
            with collector:
                monkeypatch.setattr(collector, "close", broken_close)
                with collector.operation("push", "push") as scope:
                    scope._inv.freeze(RequestReportError("spool_limit"))
                    raise primary
        assert caught.value is primary
        assert "secret-primary" not in caplog.text
        assert "secret-cleanup" not in caplog.text
        assert "preserving the original error" in caplog.text
        assert sum("Request-report collection failed" in record.getMessage()
                   for record in caplog.records) == 1
    finally:
        original_close()


@pytest.mark.parametrize("failure_code", ["spool_limit", "spool_write"])
def test_new_root_reservation_failure_never_prevents_operation(tmp_path, monkeypatch, failure_code):
    """A later operation still runs when root-detail reservation exhausts its shared spool."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    operation_ran = []
    with pytest.raises(RequestReportError, match=failure_code):
        with collector:
            with collector.operation("first", "pull"):
                pass

            def unavailable(statements):
                """Fail subsequent reservations as if the budget/disk became unavailable."""
                raise RequestReportError(failure_code)

            monkeypatch.setattr(collector._store, "write", unavailable)
            with collector.operation("second", "push") as scope:
                operation_ran.append(True)
                group = scope.add_group("Blob", kind="blob")
                _request(scope, group)
            first, second = collector.iter_reports()
            assert first.collection.complete
            assert not second.collection.complete
            assert second.operation.outcome == "succeeded"
            assert second.collection.failure.code == failure_code
            assert second.summary.request_attempt_count == second.collection.missing_request_count == 1
            assert list(second.iter_requests()) == []
            assert second.summary.operation_elapsed_s > 0
    assert operation_ran == [True]


@pytest.mark.parametrize("message,failure_code", [
    ("database or disk is full", "spool_limit"),
    ("secret-write-path", "spool_write"),
])
def test_sqlite_failure_without_error_code_is_sanitized(tmp_path, monkeypatch, message, failure_code):
    """Python 3.10-style SQLite failures keep correct safe codes without retaining messages."""
    original_connect = sqlite3.connect

    class FailingConnection(sqlite3.Connection):
        """Allow schema setup but reject record insertions without sqlite_errorcode."""

        def execute(self, sql, parameters=()):
            """Raise the older exception shape only after the collector has acquired its store."""
            if sql.startswith("INSERT"):
                raise sqlite3.OperationalError(message)
            return super().execute(sql, parameters)

    def failing_connect(*args, **kwargs):
        """Preserve native SQLite behavior except for the injected insertion failure."""
        return original_connect(*args, **kwargs, factory=FailingConnection)

    monkeypatch.setattr("regshape.libs.decorators._request_report_store.sqlite3.connect", failing_connect)
    with pytest.raises(RequestReportError, match=failure_code):
        with RequestReportCollector(spool_dir=tmp_path) as collector:
            with collector.operation("pull", "pull"):
                pass
            [report] = collector.iter_reports()
            assert report.collection.failure.code == failure_code
            assert message not in json.dumps(_json(report))


def test_real_limit_boundary_and_private_cleanup(tmp_path):
    """Bound database bytes plus reserved memory-journal payload without disk journal writes."""
    budget = 262144
    collector = RequestReportCollector(max_spool_bytes=budget, spool_dir=tmp_path)
    path = collector._store.path
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    observed_journal_sizes = []
    observed_totals = []
    reserved_journal = 0
    page_bytes = collector._store.db.execute("PRAGMA page_size").fetchone()[0]

    def observe_transaction(sql):
        """Measure disk bytes plus the pre-write rollback reservation, including after growth."""
        nonlocal reserved_journal
        if sql.startswith("PRAGMA max_page_count="):
            reserved_journal = budget - int(sql.partition("=")[2]) * page_bytes
        sizes = {p.name: p.stat().st_size for p in path.parent.iterdir()}
        observed_totals.append(sum(sizes.values()) + reserved_journal)
        if "report.sqlite-journal" in sizes:
            observed_journal_sizes.append(sizes["report.sqlite-journal"])

    collector._store.db.set_trace_callback(observe_transaction)
    with pytest.raises(RequestReportError):
        with collector:
            with collector.operation("pull", "pull") as scope:
                group = scope.add_group("Blob", kind="blob")
                count = 0
                while scope._inv.failure is None:
                    _request(scope, group)
                    count += 1
                    observe_transaction("")
                    assert sum(p.stat().st_size for p in path.parent.iterdir()) <= budget
                    assert count < 1000
                for _ in range(3):
                    _request(scope, group)
            [report] = collector.iter_reports()
            assert not report.collection.complete
            assert report.summary.request_attempt_count == count + 3
            assert report.collection.missing_request_count >= 3
            assert report.summary.unique_endpoint_count is None
            assert report.collection.failure.code == "spool_limit"
            assert not observed_journal_sizes
            assert reserved_journal > 0
            assert max(observed_totals) <= budget
    assert not path.parent.exists()
    collector.close()
    with pytest.raises(RuntimeError):
        list(collector.iter_reports())
    with pytest.raises(RuntimeError):
        list(report.iter_requests())


def test_cleanup_refuses_replaced_database(tmp_path):
    """Only original owned files are removed; pathname replacements are never adopted."""
    collector = RequestReportCollector(spool_dir=tmp_path)
    path = collector._store.path
    saved = path.with_name("original.sqlite")
    path.rename(saved)
    path.write_text("borrowed replacement")
    with pytest.raises(RequestReportError):
        collector.close()
    assert path.read_text() == "borrowed replacement"
    path.unlink()
    saved.rename(path)
    collector.close()
    assert not path.parent.exists()


def test_unsafe_iteration_bounds_serialized_page_memory(tmp_path):
    """Long unsafe records remain complete and ordered without retaining megabyte-sized pages."""
    with telemetry_session(TelemetryConfig(url_redaction="unsafe", output=io.StringIO())), (
        RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe")
    ) as collector:
        store = collector._store
        raw = json.dumps({"endpoint": "https://storage.example/?sig=" + "x" * 16384})
        store.write([
            ("INSERT INTO records VALUES (?,?,?,?,?,?)",
             (1, "request", str(index), f"{index:04}", raw, "group"))
            for index in range(270)
        ])
        already_tracing = tracemalloc.is_tracing()
        if not already_tracing:
            tracemalloc.start()
        try:
            before, _ = tracemalloc.get_traced_memory()
            count = 0
            for record in store.rows(1, "request", "group"):
                assert record == raw
                assert tracemalloc.get_traced_memory()[0] - before < 1024**2
                count += 1
            assert count == 270
        finally:
            if not already_tracing:
                tracemalloc.stop()


def test_streaming_export_pages_and_shared_references(reports, monkeypatch):
    """More than one page exports through bounded writes, never a full report array."""
    with reports.operation("many", "pull") as scope:
        group = scope.add_group("Content 0", kind="content")
        for index in range(270):
            scope.add_reference(group, Reference(None, index, "content", None))
            _request(scope, group)
    [report] = reports.iter_reports()

    class BoundedSink(io.StringIO):
        """Reject any attempt to encode the large report in a single write."""

        def __init__(self):
            """Count writes so iterators can assert consumption interleaves with export."""
            super().__init__()
            self.writes = 0

        def write(self, text):
            """Allow bounded scalar/punctuation writes and record their maximum size."""
            assert len(text) < 4096
            self.writes += 1
            return super().write(text)

    sink = BoundedSink()
    requests = report.iter_requests
    references = report.iter_references

    def streamed_requests():
        """Fail if the exporter collects every request before writing any of them."""
        last_write = -1
        for request in requests():
            assert sink.writes > last_write
            last_write = sink.writes
            yield request

    def streamed_references(group_id):
        """Apply the same no-materialization check to one asset's descriptor occurrences."""
        last_write = -1
        for reference in references(group_id):
            assert sink.writes > last_write
            last_write = sink.writes
            yield reference

    with monkeypatch.context() as patch:
        patch.setattr(report, "iter_requests", streamed_requests)
        patch.setattr(report, "iter_references", streamed_references)
        report.write_json(sink)
    data = json.loads(sink.getvalue())
    assert len(data["requests"]) == 270
    assert len(data["groups"][-1]["references"]) == 270
    assert data == _json(report, 2)
    assert report._inv.collector._store.db.execute("PRAGMA cache_size").fetchone()[0] == -2048
    assert report._inv.collector._store.db.execute("PRAGMA journal_mode").fetchone()[0] == "memory"


def test_export_preserves_original_sink_failure_without_retry(reports):
    """A borrowed sink error is not hidden/replaced and the sink is not closed/flushed."""
    with reports.operation("local", "pull"):
        pass
    [report] = reports.iter_reports()
    primary = BrokenPipeError("secret-sink-detail")

    class FailedSink:
        """Track writes and fail with the exact caller-owned exception."""

        def __init__(self):
            """Start with no writes, flushes or closes."""
            self.writes = 0

        def write(self, text):
            """Fail once; any repeated attempt would change the asserted write count."""
            self.writes += 1
            raise primary

    sink = FailedSink()
    with pytest.raises(BrokenPipeError) as caught:
        report.write_json(sink)
    assert caught.value is primary
    assert sink.writes == 1


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_invalid_budget_acquires_nothing(tmp_path, value):
    """Reject invalid configuration before creating a private spool."""
    with pytest.raises(ValueError):
        RequestReportCollector(max_spool_bytes=value, spool_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_invalid_parent_and_symlink_are_explicit(tmp_path):
    """Never silently substitute a default spool parent or follow a supplied symlink."""
    for parent in (tmp_path / "absent", tmp_path / "link"):
        if parent.name == "link":
            parent.symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(RequestReportError, match="spool_allocation"):
            RequestReportCollector(spool_dir=parent)
    assert len(list(tmp_path.iterdir())) == 1
    public = tmp_path / "public"
    public.mkdir(mode=0o777)
    public.chmod(0o777)
    borrowed = public / "borrowed"
    borrowed.write_text("not owned")
    try:
        with pytest.raises(RequestReportError, match="spool_allocation"):
            RequestReportCollector(spool_dir=public)
        assert borrowed.read_text() == "not owned"
        assert list(public.iterdir()) == [borrowed]
    finally:
        public.chmod(0o700)


def test_invalid_numbers_and_terminal_metadata_are_rejected(reports):
    """JSON never receives negative/nonfinite timing/count/range substitutes."""
    with pytest.raises(ValueError):
        Range(5, 4)
    with pytest.raises(ValueError):
        Range(True, None)
    with reports.operation("test", "pull") as scope:
        group = scope.add_group("Blob", kind="blob")
        call = scope.start_call(group, URL)
        with pytest.raises(ValueError):
            scope.finish_call(call, 1, state="complete", chain_elapsed_s=float("nan"))
        with pytest.raises(ValueError):
            scope.start_call(group, URL, related_call_id=call)
        with pytest.raises(ValueError):
            scope.record_headers(999, 99)


def test_controls_upload_identifiers_and_unknown_root_reconciliation(reports):
    """Safe labels escape terminal controls while upload session/signed paths are discarded."""
    with reports.operation("pull\x1b[31m\u202e", "pull", source="https://u:secret@host/signed?token=x") as scope:
        group = scope.add_group("Root\nmanifest", kind="unknown")
        scope.update_group(group, digest=DIGEST, digest_source="response_header")
        assert scope.add_group("Repeated", kind="blob", digest=DIGEST) == group
        _request(scope, group, url="https://host/v2/team/app/blobs/uploads/private-session?sig=secret")
    [report] = reports.iter_reports()
    raw = json.dumps(_json(report))
    assert "secret" not in raw and "private-session" not in raw and "signed" not in raw
    assert "\x1b" not in report.operation.name and "\u202e" not in report.operation.name
    [_, group] = report.iter_groups()
    assert group.digest_source == "response_header" and not group.verified
    assert sanitize_report_url(
        "https://host/v2/repo/blobs/uploads/session", registry_path=True,
        url_context=ReportURLContext("registry", "https://host", repository="repo"),
    ).endswith("/blobs/uploads/<redacted:upload-session>")


@pytest.mark.parametrize("scheme", ["HTTP", "HTTPS", "HtTpS"])
def test_embedded_mixed_case_urls_are_sanitized_before_all_label_retention(reports, scheme):
    """Case-insensitive schemes cannot leak through operation/group/platform labels or SQLite."""
    label = f"Label {scheme}://user:report-password@host/opaque-secret?token=report-token#fragment"
    with reports.operation(label, "pull") as scope:
        group = scope.add_group(label, kind="blob")
        scope.add_reference(group, Reference(None, None, "blob", label))
    [report] = reports.iter_reports()
    data = json.dumps(_json(report))
    raw = reports._store.path.read_bytes()
    for secret in ("report-password", "opaque-secret", "report-token", "fragment"):
        assert secret not in data
        assert secret.encode() not in raw
    assert "<redacted:unclassified-segment>" in report.operation.name


@pytest.mark.parametrize("module", [
    "regshape.libs.decorators", "regshape.libs.decorators.request_report",
])
def test_fresh_process_import_and_collector_do_not_import_click(module):
    """Both import and actual model/storage acquisition remain framework-independent."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    subprocess.run([
        sys.executable, "-c",
        "import importlib,sys; importlib.import_module(sys.argv[1]); "
        "from regshape.libs.decorators import RequestReportCollector; "
        "c=RequestReportCollector(); c.close(); "
        "assert not any(n=='click' or n.startswith('click.') or n=='regshape.cli' "
        "or n.startswith('regshape.cli.') for n in sys.modules)",
        module,
    ], check=True, capture_output=True, text=True, timeout=30, env=env)
