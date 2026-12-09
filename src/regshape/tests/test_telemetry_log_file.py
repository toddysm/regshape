#!/usr/bin/env python3

"""Framework-neutral telemetry sessions, import isolation, and log output."""

import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from regshape.libs.decorators import (
    TelemetryConfig,
    configure_telemetry,
    get_telemetry_config,
    telemetry_session,
    track_time,
)
from regshape.libs.decorators.output import (
    flush_telemetry,
    print_telemetry_block,
    telemetry_write,
)
from regshape.libs.decorators.metrics import PerformanceMetrics


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("url_realm", [False, True])
def test_unsafe_debug_preserves_url_components_not_other_secrets(output_format, direct, url_realm):
    """URL/header/log values are raw only on explicit selection; bodies and opaque credentials stay hidden."""
    import requests
    from regshape.libs.decorators.call_details import debug_call, format_curl_debug, format_curl_debug_json
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    url = "https://example-user:example-password@storage.example/private/path?secret=example-signature&unknown-name=unknown-value#example-fragment"
    headers = {
        "Location": url,
        "Content-Location": "../private?sig=relative-signature#relative-fragment",
        "Link": f'<{url}>; rel="next"; private-extension="hidden-extension"',
        "WWW-Authenticate": f'Bearer realm="{url if url_realm else "hidden-opaque-realm"}", nonce="hidden-nonce"',
        "Authorization": "Bearer hidden-authorization",
        "Cookie": "hidden-cookie",
        "X-Custom": "hidden-opaque",
        "Content-Type": 'application/json; unknown="hidden-media"',
    }
    output, log = io.StringIO(), io.StringIO()
    if direct:
        formatter = format_curl_debug_json if output_format == "json" else format_curl_debug
        formatter("GET", url, headers, 200, "hidden-reason", headers, output,
                  resp_body=b"hidden-body", log_file=log, url_redaction="unsafe")
    else:
        response = requests.Response()
        response.status_code, response.headers, response._content = 200, headers, b"hidden-body"
        response.request = requests.Request("GET", url, headers=headers).prepare()

        @debug_call
        def send():
            """Assert the warning is already published before any request-side work."""
            assert UNSAFE_URL_WARNING in output.getvalue()
            return response

        with telemetry_session(TelemetryConfig(
            debug_calls_enabled=True, output_format=output_format,
            output=output, log_file=log, url_redaction="unsafe",
        )):
            send()
    rendered = output.getvalue()
    assert rendered == log.getvalue() and rendered.count(UNSAFE_URL_WARNING) == 1
    assert url in rendered
    assert "../private?sig=relative-signature#relative-fragment" in rendered
    assert "hidden-" not in rendered
    if output_format == "json":
        warning, event = map(json.loads, rendered.splitlines())
        assert warning["type"] == "warning"
        assert event["request"]["url"] == url
        assert event["request"]["headers"]["Location"] == url
        assert event["response"]["body_preview"] is None


def test_explicit_worker_configs_share_warning_and_new_invocations_do_not():
    """Only explicit invocation workers share warning ownership, not independent dataclass copies."""
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    output = io.StringIO()
    config = TelemetryConfig(url_redaction="unsafe", output=output)

    def worker():
        """Use an independently activated worker copy with shared invocation warning ownership."""
        copied = replace(config)
        copied._unsafe_warning = config._unsafe_warning
        copied._warning_shared = True
        with telemetry_session(copied):
            get_telemetry_config().warn_unsafe_urls()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: worker(), range(8)))
    assert output.getvalue().count(UNSAFE_URL_WARNING) == 1
    with telemetry_session(TelemetryConfig(url_redaction="unsafe", output=output)) as fresh:
        fresh.warn_unsafe_urls()
    assert output.getvalue().count(UNSAFE_URL_WARNING) == 2


def test_copied_unsafe_config_warns_before_new_output_and_log():
    """A fresh copy cannot inherit an emitted notice for different diagnostic destinations."""
    from dataclasses import replace
    from regshape.libs.decorators.call_details import format_curl_debug
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    original = TelemetryConfig(url_redaction="unsafe", output=io.StringIO())
    with telemetry_session(original):
        original.warn_unsafe_urls()
    output, log = io.StringIO(), io.StringIO()
    copied = replace(original, output=output, log_file=log)
    with telemetry_session(copied):
        format_curl_debug(
            "GET", "https://registry.example/?sig=copied-secret", {}, 200, "", {},
            output, log_file=log, url_redaction="unsafe",
        )
    assert output.getvalue() == log.getvalue()
    assert output.getvalue().startswith(UNSAFE_URL_WARNING + "\n")
    assert output.getvalue().count(UNSAFE_URL_WARNING) == 1
    assert "copied-secret" in output.getvalue()


def test_safe_config_clone_and_session_do_not_contend_on_warning_lock():
    """A coordinator caller can clone/enter safe telemetry while another thread owns its warning lock."""
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from threading import Event
    from regshape.libs.decorators.streams import diagnostic_consumer

    config = TelemetryConfig(output=io.StringIO())
    acquired, release = Event(), Event()

    def hold():
        """Model a concurrent configuration operation without emitting an unsafe notice."""
        with config._unsafe_warning.lock:
            acquired.set()
            assert release.wait(5)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(hold)
        assert acquired.wait(5)
        token = diagnostic_consumer.set(True)
        try:
            copied = replace(config)
            with telemetry_session(config), telemetry_session(copied):
                assert get_telemetry_config() is copied
        finally:
            diagnostic_consumer.reset(token)
            release.set()
        future.result(timeout=5)


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"}, reason="Native report spool required")
def test_reused_unsafe_config_renews_warning_before_capture_and_reopened_log(tmp_path):
    """New invocations renew collector/log notices; nested sessions and worker copies do not."""
    from regshape.libs.decorators import RequestReportCollector
    from regshape.libs.decorators.call_details import format_curl_debug
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    output = io.StringIO()
    url = "https://registry.example/?sig=example-secret"
    with telemetry_session(TelemetryConfig(output=io.StringIO())), RequestReportCollector(
        spool_dir=tmp_path, url_redaction="unsafe",
    ) as collector:
        config = TelemetryConfig(
            url_redaction="unsafe", request_report_collector=collector, output=output,
        )
        for index in range(2):
            path = tmp_path / f"diagnostics-{index}.log"
            config.log_file, config.log_file_path = None, str(path)
            with telemetry_session(config):
                with collector.operation("unsafe", "pull", source=url):
                    assert path.read_text().startswith(UNSAFE_URL_WARNING + "\n")
                with telemetry_session(config):
                    format_curl_debug(
                        "GET", url, {}, 200, "", {}, output,
                        log_file=config.log_file, url_redaction="unsafe",
                    )
            text = path.read_text()
            assert text.count(UNSAFE_URL_WARNING) == 1 and url in text
    assert output.getvalue().count(UNSAFE_URL_WARNING) == 2


@pytest.mark.parametrize("json_format", [False, True])
def test_direct_unsafe_formatter_warning_uses_its_own_format(json_format):
    """Direct formatter selection keeps warning/result streams parseable despite opposite ambient format."""
    from regshape.libs.decorators.call_details import format_curl_debug, format_curl_debug_json
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    output, log = io.StringIO(), io.StringIO()
    formatter = format_curl_debug_json if json_format else format_curl_debug
    with telemetry_session(TelemetryConfig(
        url_redaction="unsafe", output=output, log_file=log,
        output_format="text" if json_format else "json",
    )):
        formatter(
            "GET", "https://registry.example/?sig=example-secret", {}, 200, "", {}, output,
            log_file=log, url_redaction="unsafe",
        )
    assert output.getvalue() == log.getvalue()
    if json_format:
        warning, event = map(json.loads, output.getvalue().splitlines())
        assert warning == {"type": "warning", "message": UNSAFE_URL_WARNING}
        assert event["request"]["url"].endswith("sig=example-secret")
    else:
        assert output.getvalue().startswith(UNSAFE_URL_WARNING + "\n")


@pytest.mark.parametrize("output_format", ["text", "json"])
@pytest.mark.parametrize("direct", [False, True])
def test_debug_metadata_policy_covers_primary_and_log(output_format, direct) -> None:
    """Direct/decorated debug output cannot leak URLs through headers, previews or reasons."""
    import requests
    from regshape.libs.decorators import ReportURLContext
    from regshape.libs.decorators.call_details import debug_call, format_curl_debug, format_curl_debug_json

    url = "https://user-canary:password-canary@registry.example/v2/repo/blobs/uploads/session-canary?sig=signature-canary&secret-name-canary=value#fragment-canary"
    headers = {
        "Location": "/v2/repo/blobs/uploads/header-session-canary?_state=state-canary",
        "Link": '</v2/repo/tags/list?secret-query-canary=value>; rel="next"; extension-name-canary="extension-value-canary"',
        "WWW-Authenticate": 'Bearer realm="https://auth.example/realm-canary?token=realm-token-canary", service="service-canary", unknown-name-canary="unknown-value-canary"',
        "Content-Type": 'application/json; charset=utf-8; media-name-canary="media-value-canary"',
        "Accept": 'application/json; q=0.5; accept-name-canary="accept-value-canary"',
        "X-Custom": "header-value-canary",
        "Authorization": "Bearer credential-canary",
    }
    primary, log = io.StringIO(), io.StringIO()
    body = b'{"echo":"body-canary https://storage.example/?sig=echo-signature-canary"}'
    if direct:
        formatter = format_curl_debug_json if output_format == "json" else format_curl_debug
        formatter(
            "PUT", url, headers, 404, "reason-canary", headers, primary,
            resp_body=body, verbosity=2, elapsed=0.25, log_file=log,
            url_context=ReportURLContext("registry", "https://registry.example", repository="repo"),
        )
    else:
        class NoBodyRead(requests.Response):
            """Expose cached bytes but fail any diagnostic attempt to read content."""

            @property
            def content(self):
                """Reject active reads; diagnostic byte sizes must use the existing cache."""
                raise AssertionError("diagnostics read response content")

        response = NoBodyRead()
        response.status_code, response.headers, response.reason = 404, headers, "reason-canary"
        response._content = body
        response.request = requests.Request("PUT", url).prepare()

        @debug_call
        def send(url, method="PUT", headers=None):
            """Return an already received response without any network dispatch."""
            return response

        with telemetry_session(TelemetryConfig(
            debug_calls_enabled=True, output_format=output_format,
            verbosity=2, output=primary, log_file=log,
        )):
            assert send(url, headers=headers) is response
    assert primary.getvalue() == log.getvalue()
    assert "canary" not in primary.getvalue()
    assert "404" in primary.getvalue()
    assert "application/json; charset=utf-8" in primary.getvalue()
    if output_format == "json":
        event = json.loads(primary.getvalue())
        assert event["response"]["reason"] == ""
        assert event["response"]["body_preview"] is None
        assert event["response"]["body_size"] == len(body)


@pytest.mark.parametrize("channel", ["output", "log"])
@pytest.mark.parametrize("action", [
    "report", "debug", "debug-safe-default", "debug-different-sink", "debug-opposite-format",
])
def test_short_unsafe_notice_write_stops_raw_output_and_capture(tmp_path, channel, action):
    """Explicit short notice writes in either borrowed sink reject unsafe debug/capture before raw data."""
    from regshape.libs.decorators import RequestReportCollector
    from regshape.libs.decorators.call_details import format_curl_debug_json
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING

    class ShortNotice(io.StringIO):
        """Accept raw text normally but report a genuinely incomplete warning write."""

        def write(self, text):
            """Retain a notice prefix and return its actual short length."""
            if UNSAFE_URL_WARNING in text:
                return super().write(text[:12])
            return super().write(text)

    output, log = io.StringIO(), io.StringIO()
    if channel == "output":
        output = ShortNotice()
    else:
        log = ShortNotice()
    with telemetry_session(TelemetryConfig(
        url_redaction="safe" if action == "debug-safe-default" else "unsafe",
        output_format="text" if action == "debug-opposite-format" else "json",
        output=io.StringIO() if action == "debug-different-sink" else output, log_file=log,
    )):
        with pytest.raises(OSError, match="Incomplete URL diagnostic notice write"):
            if action != "report":
                format_curl_debug_json(
                    "GET", "https://storage.example/?sig=short-write-secret", {}, 200, "", {},
                    output, log_file=log, url_redaction="unsafe",
                )
            else:
                with RequestReportCollector(spool_dir=tmp_path, url_redaction="unsafe"):
                    pytest.fail("Unsafe capture proceeded after an incomplete warning")
    assert "short-write-secret" not in output.getvalue() + log.getvalue()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("formatter_name", ["format_curl_debug", "format_curl_debug_json"])
def test_direct_debug_rejects_malformed_authority_without_retaining_parse_errors(formatter_name) -> None:
    """Malformed URLs with explicit context fail before output without a raw parser exception chain."""
    from regshape.libs.decorators import ReportURLContext, call_details

    output = io.StringIO()
    with pytest.raises(ValueError) as caught:
        getattr(call_details, formatter_name)(
            "GET", "https://registry.example:port-canary/private", {}, 200, "", {}, output,
            url_context=ReportURLContext("registry", "https://registry.example"),
        )
    assert output.getvalue() == ""
    assert "canary" not in str(caught.value)
    assert caught.value.__cause__ is caught.value.__context__ is None


@pytest.mark.parametrize("explicit_context", [False, True])
@pytest.mark.parametrize("origin", ["auth.example", "redirected.example"])
@pytest.mark.parametrize("output_format", ["text", "json"])
def test_authentication_debug_keeps_whole_header_and_body_suppression(explicit_context, origin, output_format) -> None:
    """Direct/marked authentication stays suppressed even when URL provenance is narrowed on redirect."""
    from regshape.libs.decorators import ReportURLContext
    from regshape.libs.decorators.call_details import format_curl_debug, format_curl_debug_json
    from regshape.libs.transport.observation import observe_authentication

    output = io.StringIO()
    formatter = format_curl_debug_json if output_format == "json" else format_curl_debug
    emit = formatter if explicit_context else observe_authentication(formatter)
    emit(
        "POST", f"https://{origin}/token", {"Content-Type": "application/json"},
        200, "reason-canary", {"Content-Length": "431", "Location": "https://storage.example/private-canary"}, output,
        resp_body=b"token-canary", req_content_length=431,
        url_context=ReportURLContext("authentication", "https://auth.example") if explicit_context else None,
    )
    if output_format == "json":
        event = json.loads(output.getvalue())
        assert event["request"]["headers"] == event["response"]["headers"] == {}
        assert "content_length" not in event["request"]
        assert event["response"]["body_preview"] is None and event["response"]["body_size"] == 0
    else:
        assert "Content-Type" not in output.getvalue() and "Content-Length" not in output.getvalue()
    assert "canary" not in output.getvalue()


@pytest.mark.parametrize("operation", ["upload", "blob", "manifest", "tag-list", "tag-delete", "catalog", "referrers"])
@pytest.mark.parametrize("status", [400, 404])
def test_operation_errors_do_not_retain_remote_payloads(operation, status) -> None:
    """Library error classes/status/canonical codes survive without server-controlled detail."""
    import requests
    from regshape.libs.blobs import operations as blobs
    from regshape.libs.manifests import operations as manifests
    from regshape.libs.tags import operations as tags
    from regshape.libs.catalog import operations as catalog
    from regshape.libs.referrers import operations as referrers
    from regshape.libs.errors import BlobError, ManifestError, TagError, CatalogError, ReferrerError

    functions = {
        "upload": (blobs._raise_for_upload_error, BlobError, ("registry-canary", "session-canary")),
        "blob": (blobs._raise_for_blob_error, BlobError, ("registry-canary", "repo-canary", "digest-canary")),
        "manifest": (manifests._raise_for_manifest_error, ManifestError, ("registry-canary", "repo-canary", "reference-canary")),
        "tag-list": (tags._raise_for_list_error, TagError, ("registry-canary", "repo-canary")),
        "tag-delete": (tags._raise_for_delete_error, TagError, ("registry-canary", "repo-canary", "tag-canary")),
        "catalog": (catalog._raise_for_catalog_error, CatalogError, ("registry-canary",)),
        "referrers": (referrers._raise_for_list_error, ReferrerError, ("registry-canary", "repo-canary", "digest-canary")),
    }
    function, error_type, args = functions[operation]
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps({"errors": [{
        "code": "BLOB_UPLOAD_UNKNOWN", "message": "https://storage.example/echo-canary?sig=signature-canary",
        "detail": {"session": "session-canary"},
    }]}).encode()
    with pytest.raises(error_type) as caught:
        function(response, *args)
    error = caught.value
    assert str(status) in str(error) and "BLOB_UPLOAD_UNKNOWN" in str(error)
    assert "canary" not in str(error) + repr(error.args) + repr(vars(error))
    assert error.__cause__ is error.__context__ is None
    if isinstance(error, BlobError):
        assert error.status_code == status


@pytest.mark.parametrize("error_name", ["ConnectionError", "Timeout", "InvalidURL", "ChunkedEncodingError"])
def test_raw_transport_errors_are_detached_before_library_handoff(error_name) -> None:
    """Shared HTTP callers receive the original Requests class with no secret-bearing fields/chains."""
    import requests
    from regshape.libs.decorators.call_details import http_request

    error_type = getattr(requests.exceptions, error_name)
    raw = error_type("raw-message-canary", request=requests.Request("GET", "https://example/?sig=request-canary").prepare())
    raw.__cause__ = ValueError("raw-cause-canary")
    with patch("requests.request", side_effect=raw), pytest.raises(error_type) as caught:
        http_request("https://registry.example/v2/")
    error = caught.value
    assert type(error) is error_type and error is not raw
    assert error.request is error.response is None
    assert error.__cause__ is error.__context__ is None
    assert "canary" not in str(error) + repr(error.args) + repr(vars(error))


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
def test_middleware_logs_do_not_capture_raw_failures(caplog, mode) -> None:
    """Selected URL policy applies to log text/extras while exception/header secrets stay protected."""
    import logging
    import requests
    from regshape.libs.transport.middleware import LoggingMiddleware
    from regshape.libs.transport.models import RegistryRequest

    middleware = LoggingMiddleware("regshape.safety-test")
    request = RegistryRequest(
        "GET", "https://registry.example/private-canary?sig=signature-canary",
        headers={
            "X-Custom": "header-canary", "Content-Type": "application/json; name-canary=value-canary",
            "WWW-Authenticate": 'Basic realm="customer realm-canary private-password"',
        },
    )
    raw = requests.ConnectionError("error-canary")
    caplog.set_level(logging.INFO, logger="regshape.safety-test")
    with telemetry_session(TelemetryConfig(url_redaction=mode, output=io.StringIO())):
        middleware.process_request(request)
        with pytest.raises(requests.ConnectionError):
            middleware.handle_error(request, raw)
    assert len(caplog.records) == (4 if mode == "unsafe" else 2)
    if mode == "unsafe":
        from regshape.libs.decorators.output import UNSAFE_URL_WARNING

        assert caplog.records[0].getMessage() == UNSAFE_URL_WARNING
        assert caplog.records[2].getMessage() == UNSAFE_URL_WARNING
    assert all(not record.exc_info for record in caplog.records)
    recorded = caplog.text + repr([vars(record) for record in caplog.records])
    assert "error-canary" not in recorded and "header-canary" not in recorded
    assert "name-canary" not in recorded and "value-canary" not in recorded
    assert "realm-canary" not in recorded and "private-password" not in recorded
    assert ("signature-canary" in recorded) == (mode == "unsafe")


@pytest.mark.parametrize("mode", ["safe", "unsafe"])
def test_middleware_safe_logging_preserves_verbosity_zero_behavior(caplog, mode):
    """Telemetry-off keeps existing safe transport logging but cannot enable raw URL logs."""
    import logging
    import requests
    from regshape.libs.transport.middleware import LoggingMiddleware
    from regshape.libs.transport.models import RegistryRequest, RegistryResponse

    middleware = LoggingMiddleware("regshape.telemetry-off")
    request = RegistryRequest("GET", "https://registry.example/?sig=hidden-signature", headers={})
    response = RegistryResponse(200, {}, b"", requests.Response())
    error = requests.ConnectionError("hidden-error")
    diagnostics = io.StringIO()
    caplog.set_level(logging.INFO, logger="regshape.telemetry-off")
    with telemetry_session(TelemetryConfig(url_redaction=mode, verbosity=0, output=diagnostics)):
        assert middleware.process_request(request) is request
        assert middleware.process_response(request, response) is response
        with pytest.raises(requests.ConnectionError) as caught:
            middleware.handle_error(request, error)
        assert caught.value is error
    assert len(caplog.records) == (3 if mode == "safe" else 0)
    if mode == "safe":
        assert [record.getMessage().split(":")[0] for record in caplog.records[:2]] == [
            "HTTP Request", "HTTP Response",
        ]
        assert caplog.records[-1].getMessage().startswith("HTTP Error for GET ")
    assert "hidden-" not in caplog.text
    assert diagnostics.getvalue() == ""


def test_unsafe_middleware_warning_precedes_error_with_filtered_handler(caplog):
    """A handler filtering lower-severity notices still receives warning before raw error URLs."""
    import logging
    import requests
    from regshape.libs.decorators.output import UNSAFE_URL_WARNING
    from regshape.libs.transport.middleware import LoggingMiddleware
    from regshape.libs.transport.models import RegistryRequest

    output = io.StringIO()
    middleware = LoggingMiddleware("regshape.filtered-unsafe")
    request = RegistryRequest("GET", "https://registry.example/?sig=example-secret", headers={})
    caplog.set_level(logging.INFO, logger="regshape.filtered-unsafe")
    caplog.handler.setLevel(logging.ERROR)
    with telemetry_session(TelemetryConfig(url_redaction="unsafe", output=output)):
        middleware.process_request(request)
        with pytest.raises(requests.ConnectionError):
            middleware.handle_error(request, requests.ConnectionError("hidden-error"))
    assert [record.getMessage() for record in caplog.records] == [
        UNSAFE_URL_WARNING,
        "HTTP Error for GET https://registry.example/?sig=example-secret",
    ]
    assert output.getvalue().count(UNSAFE_URL_WARNING) == 1


def test_unsafe_control_representation_and_authentication_protections():
    """URL control/bidi characters are escaped, and unsafe auth still suppresses body/non-URL metadata."""
    from regshape.libs.decorators import ReportURLContext
    from regshape.libs.decorators.call_details import format_curl_debug_json

    output = io.StringIO()
    url = "https://user:example-password@auth.example/private\x1b/path?unknown=value\u202e#fragment"
    format_curl_debug_json(
        "POST", url, {"Authorization": "Bearer hidden-authorization", "Content-Length": "91"},
        401, "hidden-reason", {"Location": url, "WWW-Authenticate": 'Bearer realm="https://auth.example/?sig=raw", nonce="hidden-nonce"'},
        output, req_content_length=91, resp_body=b"hidden-body",
        url_redaction="unsafe", url_context=ReportURLContext("authentication", "https://auth.example"),
    )
    warning, event = map(json.loads, output.getvalue().splitlines())
    assert event["request"]["url"] == url.replace("\x1b", "\\u001b").replace("\u202e", "\\u202e")
    assert "\x1b" not in output.getvalue() and "\u202e" not in output.getvalue()
    assert event["response"]["headers"]["Location"] == event["request"]["url"]
    assert event["request"]["headers"] == {}
    assert "content_length" not in event["request"]
    assert event["response"]["body_preview"] is None and event["response"]["body_size"] == 0
    assert "hidden-" not in output.getvalue()


class TestTelemetryWrite:
    """Tests for the telemetry_write() helper."""

    def test_writes_to_primary_stream(self):
        buf = io.StringIO()
        telemetry_write("hello", out=buf)
        assert buf.getvalue() == "hello\n"

    def test_writes_to_both_streams(self):
        primary = io.StringIO()
        secondary = io.StringIO()
        telemetry_write("hello", out=primary, log_file=secondary)
        assert primary.getvalue() == "hello\n"
        assert secondary.getvalue() == "hello\n"

    def test_none_log_file_is_safe(self):
        buf = io.StringIO()
        telemetry_write("hello", out=buf, log_file=None)
        assert buf.getvalue() == "hello\n"

    def test_defaults_to_stderr(self):
        """telemetry_write with no args should not raise."""
        # We can't easily capture stderr here, but we can verify no exception
        telemetry_write("test line")


class TestLogFileIntegration:
    """Tests for log file creation, dual output, and lifecycle."""

    def test_print_telemetry_block_writes_to_log_file(self):
        """Telemetry block output goes to both primary and log file."""
        primary = io.StringIO()
        log = io.StringIO()
        configure_telemetry(TelemetryConfig(
            time_methods_enabled=True,
            output=primary,
            log_file=log,
        ))
        print_telemetry_block(
            "test scenario", 1.234,
            [("my_method", 0.5)],
            primary,
        )
        primary_text = primary.getvalue()
        log_text = log.getvalue()
        assert "── telemetry" in primary_text
        assert "test scenario" in primary_text
        assert "── telemetry" in log_text
        assert "test scenario" in log_text

    def test_flush_telemetry_writes_to_log_file(self):
        """flush_telemetry sends output to both primary and log file."""
        primary = io.StringIO()
        log = io.StringIO()
        configure_telemetry(TelemetryConfig(
            time_methods_enabled=True,
            output=primary,
            log_file=log,
            method_timings=[("some_func", 0.1)],
        ))
        flush_telemetry()
        assert "some_func" in primary.getvalue()
        assert "some_func" in log.getvalue()

    def test_log_file_append_mode(self):
        """A library session appends diagnostics and closes only its owned file."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".log",
                                          delete=False) as f:
            f.write("existing content\n")
            path = f.name

        try:
            primary = io.StringIO()
            config = TelemetryConfig(
                time_methods_enabled=True,
                output=primary,
                log_file_path=path,
                method_timings=[("appended_method", 0.2)],
            )
            previous = get_telemetry_config()
            with telemetry_session(config) as active:
                assert active is config
                assert get_telemetry_config() is config
                log_fh = config.log_file
                assert log_fh is not None and not log_fh.closed
            assert log_fh.closed
            assert config.log_file is log_fh
            assert get_telemetry_config() is previous

            with open(path) as f:
                content = f.read()
            assert "existing content" in content
            assert "appended_method" in content
        finally:
            os.unlink(path)

    def test_metrics_in_log_file(self):
        """Metrics output is written to the log file."""
        primary = io.StringIO()
        log = io.StringIO()
        metrics = PerformanceMetrics()
        metrics.record_request(status_code=200, bytes_sent=100, bytes_received=500)
        configure_telemetry(TelemetryConfig(
            metrics_enabled=True,
            output=primary,
            log_file=log,
            metrics=metrics,
        ))
        flush_telemetry()
        assert "requests: 1" in primary.getvalue()
        assert "requests: 1" in log.getvalue()


@pytest.mark.parametrize("module", [
    "regshape.libs", "regshape.libs.decorators", "regshape.libs.decorators.request_report",
    "regshape.libs.validation",
])
def test_library_import_does_not_load_cli_framework(module: str) -> None:
    """Fresh SDK imports must not transitively load Click or CLI modules."""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib, sys; importlib.import_module(sys.argv[1]); "
                "assert not any(n == 'click' or n.startswith('click.') "
                "or n == 'regshape.cli' or n.startswith('regshape.cli.') for n in sys.modules)"
            ),
            module,
        ],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_disabled_request_reporting_acquires_no_storage(monkeypatch) -> None:
    """Python defaults leave operation scopes inert and never instantiate a spool."""
    from regshape.libs.decorators import request_report_scope
    import regshape.libs.decorators.request_report as report_module

    def unexpected_store(*args, **kwargs):
        """Fail if disabled reporting attempts any storage acquisition."""
        raise AssertionError("disabled reporting allocated storage")

    monkeypatch.setattr(report_module, "ReportStore", unexpected_store)
    with telemetry_session(TelemetryConfig()):
        with request_report_scope("local", "pull") as scope:
            assert scope is None


@pytest.mark.skipif(sys.platform in {"darwin", "linux"}, reason="Native backend is available")
def test_request_spool_rejects_missing_native_safety_primitives(tmp_path) -> None:
    """Unsupported platforms fail explicitly rather than retaining insecure metadata."""
    from regshape.libs.decorators import RequestReportCollector, RequestReportError

    with pytest.raises(RequestReportError, match="spool_allocation"):
        RequestReportCollector(spool_dir=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_session_borrows_streams_and_runs_library_decorators() -> None:
    """SDK callers get automatic timing output without surrendering their streams."""
    primary = io.StringIO()
    log = io.StringIO()
    config = TelemetryConfig(
        time_methods_enabled=True, output_format="json", output=primary, log_file=log,
    )
    previous = get_telemetry_config()

    @track_time
    def operation() -> int:
        """Provide a timed library operation with a visible return value."""
        return 42

    with telemetry_session(config):
        assert operation() == 42
    assert "operation" in primary.getvalue()
    assert primary.getvalue() == log.getvalue()
    assert not primary.closed and not log.closed
    assert config.log_file is log
    assert get_telemetry_config() is previous


@pytest.mark.parametrize("restore_inner", [False, True])
@pytest.mark.parametrize("restore_outer", [False, True])
def test_nested_sessions_flush_and_restore_their_own_configuration(
    tmp_path: Path, restore_inner: bool, restore_outer: bool,
) -> None:
    """Each scope flushes its own data/log even when a nested config remains active."""
    previous = get_telemetry_config()
    outer_output = io.StringIO()
    inner_output = io.StringIO()
    log_path = tmp_path / "outer.log"
    outer = TelemetryConfig(
        output=outer_output, method_timings=[("outer", 0.1)], log_file_path=str(log_path),
    )
    inner = TelemetryConfig(output=inner_output, method_timings=[("inner", 0.2)])
    retained = outer if restore_inner else inner
    try:
        with telemetry_session(outer, restore_config=restore_outer):
            with telemetry_session(inner, restore_config=restore_inner):
                assert get_telemetry_config() is inner
            assert get_telemetry_config() is retained
            assert "inner" in inner_output.getvalue()
            assert outer_output.getvalue() == ""
        assert "outer" in outer_output.getvalue()
        assert "inner" not in outer_output.getvalue()
        assert log_path.read_text() == outer_output.getvalue()
        assert get_telemetry_config() is (previous if restore_outer else retained)
    finally:
        configure_telemetry(previous)


def test_session_can_retain_config_for_outer_diagnostics() -> None:
    """Outer diagnostics can reuse a retained configuration after the session flushes."""
    previous = get_telemetry_config()
    output = io.StringIO()
    config = TelemetryConfig(output=output, output_format="json")
    try:
        with telemetry_session(config, restore_config=False):
            config.method_timings.append(("inner", 0.1))
        get_telemetry_config().method_timings.append(("outer", 0.2))
        flush_telemetry()
        assert [json.loads(line)["name"] for line in output.getvalue().splitlines()] == [
            "inner", "outer",
        ]
    finally:
        configure_telemetry(previous)


@pytest.mark.parametrize("owned_log", [False, True])
def test_session_rejects_closed_log_before_running_operation(
    tmp_path: Path, owned_log: bool,
) -> None:
    """Closed borrowed/retained logs fail on entry; resetting an owned log permits reuse."""
    previous = get_telemetry_config()
    output = io.StringIO()
    path = tmp_path / "telemetry.log"
    config = TelemetryConfig(
        output=output, output_format="json", method_timings=[("first", 0.1)],
        log_file_path=str(path) if owned_log else None,
        log_file=None if owned_log else io.StringIO(),
    )
    with telemetry_session(config):
        pass
    log = config.log_file
    assert log is not None
    if not owned_log:
        log.close()
    config.method_timings.append(("second", 0.2))
    with (
        pytest.raises(ValueError, match="Telemetry log stream is closed"),
        telemetry_session(config),
    ):
        pytest.fail("A closed log must be rejected before the operation runs")
    assert get_telemetry_config() is previous
    assert config.log_file is log
    assert config.method_timings == [("second", 0.2)]
    assert [json.loads(line)["name"] for line in output.getvalue().splitlines()] == ["first"]
    if owned_log:
        config.log_file = None
        with telemetry_session(config):
            pass
        assert [json.loads(line)["name"] for line in path.read_text().splitlines()] == [
            "first", "second",
        ]
        assert config.log_file is not None and config.log_file.closed
        assert get_telemetry_config() is previous


def test_retained_owned_log_requires_detaching_before_late_telemetry(tmp_path: Path) -> None:
    """Retention leaves the owned log closed; detaching it allows primary-only diagnostics."""
    previous = get_telemetry_config()
    output = io.StringIO()
    path = tmp_path / "telemetry.log"
    config = TelemetryConfig(
        output=output, output_format="json", log_file_path=str(path),
        method_timings=[("inner", 0.1)],
    )
    try:
        with telemetry_session(config, restore_config=False):
            pass
        assert get_telemetry_config() is config
        assert config.log_file is not None and config.log_file.closed
        config.method_timings.append(("late", 0.2))
        with pytest.raises(ValueError, match="closed file"):
            flush_telemetry()
        assert config.method_timings == []
        config.log_file = None
        config.method_timings.append(("detached", 0.3))
        flush_telemetry()
        assert [json.loads(line)["name"] for line in output.getvalue().splitlines()] == [
            "inner", "late", "detached",
        ]
        assert [json.loads(line)["name"] for line in path.read_text().splitlines()] == ["inner"]
    finally:
        configure_telemetry(previous)


@pytest.mark.parametrize("primary", [None, ValueError("operation"), SystemExit(3)])
def test_session_preserves_first_error_and_closes_log(
    primary: BaseException | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Operation/exit errors win over flush and close errors; cleanup-only errors surface."""
    previous = get_telemetry_config()
    logfile = MagicMock(spec=io.TextIOBase)
    logfile.close.side_effect = OSError("close failed")
    flush_error = RuntimeError("flush failed")
    expected = primary if primary is not None else flush_error
    config = TelemetryConfig(log_file_path="synthetic.log")
    with (
        patch("regshape.libs.decorators.open", create=True, return_value=logfile),
        patch("regshape.libs.decorators.output.flush_telemetry", side_effect=flush_error),
        pytest.raises(type(expected)) as caught,
        telemetry_session(config),
    ):
        if primary is not None:
            raise primary
    assert caught.value is expected
    logfile.close.assert_called_once()
    assert config.log_file is logfile
    assert get_telemetry_config() is previous
    assert "Telemetry log cleanup" in caplog.text
    if primary is not None:
        assert "Telemetry flush" in caplog.text


def test_session_surfaces_close_only_failure() -> None:
    """A sole close failure propagates after restoring the outer configuration."""
    previous = get_telemetry_config()
    logfile = MagicMock(spec=io.TextIOBase)
    failure = OSError("close failed")
    logfile.close.side_effect = failure
    config = TelemetryConfig(log_file_path="synthetic.log")
    with (
        patch("regshape.libs.decorators.open", create=True, return_value=logfile),
        pytest.raises(OSError) as caught,
        telemetry_session(config),
    ):
        pass
    assert caught.value is failure
    assert config.log_file is logfile
    assert get_telemetry_config() is previous


def test_session_open_failure_does_not_activate_config(tmp_path: Path) -> None:
    """An unavailable log path fails before replacing the caller's telemetry scope."""
    previous = get_telemetry_config()
    config = TelemetryConfig(log_file_path=str(tmp_path / "missing" / "telemetry.log"))
    with pytest.raises(FileNotFoundError), telemetry_session(config):
        pytest.fail("A failed log acquisition must not enter the session")
    assert config.log_file is None
    assert get_telemetry_config() is previous
