"""Render explicitly requested library reports after results, warnings and diagnostics.

The invocation adapter owns diagnostic resources and borrows tracked output
streams. Library operations choose scope boundaries and supply every identity,
count, timing and sanitized value.
Rendering streams grouped records without retaining the request history in RAM.
"""

import json
import logging
import os
import sys
from collections.abc import Callable
from contextvars import ContextVar, Token
from functools import wraps
from types import TracebackType
from typing import IO, Any, Literal, TextIO, TypeVar

import click

from regshape.cli.downloads import _DownloadOutput, _same_output_sink
from regshape.cli.layout_inspect import _FailedFlushStream
from regshape.cli.progress import (
    _DOWNLOAD_COLORS,
    _redirect_stderr_handlers,
    _restore_stderr_handlers,
)
from regshape.libs._http import report_secondary_failure
from regshape.libs.decorators import (
    TelemetryConfig,
    configure_telemetry,
    get_telemetry_config,
)
from regshape.libs.decorators.request_report import (
    Call,
    Failure,
    Request,
    RequestReport,
    RequestReportCollector,
)
from regshape.libs.decorators.streams import TextOutput
from regshape.libs.errors import RequestReportError

_R = TypeVar("_R")
_active: ContextVar["_CommandReport | None"] = ContextVar("cli_request_report", default=None)


def _text(value: object) -> str:
    """Escape controls, bidi and non-ASCII text for any terminal encoding, without redacting again."""
    return "Unknown" if value is None else json.dumps(str(value), ensure_ascii=True)[1:-1]


def _duration(seconds: float | None) -> str:
    """Display library-rounded seconds without losing its microsecond precision or nulls."""
    return "Unknown" if seconds is None else f"{seconds:.6f} s"


def _line(output: TextOutput, text: str = "") -> None:
    """Write one complete text line; treat short writes as export failures without retrying."""
    text += "\n"
    if output.write(text) != len(text):
        raise RequestReportError("report_export", "export")


def _request(output: TextOutput, request: Request) -> None:
    """Render one physical attempt/hop, including incomplete bodies and rejected redirects."""
    _line(output, f"  #{request.sequence}  {_text(request.method)} {_text(request.endpoint)}")
    status = "Not received" if request.status is None else str(request.status)
    _line(output, f"      Status: {status}")
    _line(output, f"      Time to headers: {_duration(request.headers_s)}")
    if request.full_response_s is not None:
        _line(output, f"      Time to full response: {_duration(request.full_response_s)}")
    elif request.body_state in {"incomplete", "not_received"}:
        _line(output, f"      Full response: Incomplete after {_duration(request.elapsed_s)}")
    else:
        _line(output, "      Time to full response: Unknown")
    _line(output, f"      Body state: {_text(request.body_state)}")
    _line(output, f"      Elapsed: {_duration(request.elapsed_s)}")
    if request.failure is not None:
        _line(output, f"      Failure: {_text(request.failure.code)} ({_text(request.failure.stage)})")
        if request.failure.publication_uncertain:
            _line(output, "      Publication: Uncertain")
    if request.redirect_target is not None:
        _line(output, f"      Redirect target: {_text(request.redirect_target)}")
    if request.redirect_to_sequence is not None:
        _line(output, f"      Redirects to #{request.redirect_to_sequence}")


def _call(output: TextOutput, call: Call) -> None:
    """Present retained call metadata, never inferring final endpoints or retry causes."""
    _line(output, f"  Call {_text(call.id)}, attempt {call.attempt} ({_text(call.reason)})")
    if call.related_call_id is not None:
        _line(output, f"  Following call {_text(call.related_call_id)}, attempt {call.related_call_attempt}")
    if call.range is not None:
        end = "open" if call.range.end is None else str(call.range.end)
        _line(output, f"  Range: {call.range.start}-{end} (inclusive)")
    if call.upload_id is not None:
        _line(output, f"  Upload: {_text(call.upload_id)}")
    if call.chunk_index is not None:
        _line(output, f"  Chunk: {call.chunk_index} (zero-based)")
    _line(output, f"  Original: {_text(call.original_endpoint)}")
    if call.final_endpoint is not None:
        _line(output, f"  Final: {_text(call.final_endpoint)}")
    elif call.last_endpoint is not None:
        _line(output, f"  Last observed endpoint: {_text(call.last_endpoint)}")
    _line(output, f"  Chain state: {_text(call.chain_state)}")
    if call.chain_state == "blocked":
        _line(output, "  Not followed: blocked by policy")
    annotations = {
        "already_present": "Already present; upload skipped",
        "missing_blob": "Missing blob; upload follows",
        "mounted": "Mounted; upload skipped",
        "mount_not_accepted": "Mount not accepted",
    }
    if call.annotation is not None:
        _line(output, f"  {annotations[call.annotation]}")


def render_text(report: RequestReport, output: TextOutput, *, color: bool = False) -> None:
    """Stream the library's group/call/hop order and exact summary to a borrowed text sink.

    All descriptor occurrences are shown, including shared roles and zero-based
    ordinals. Nullable facts remain Unknown. Sink/storage errors propagate; the
    caller owns flushing and failure precedence. URL disclosure is read from
    persisted library provenance, never inferred from the current CLI options.
    ``color`` styles only known group heading values; the invocation adapter
    enables it only for eligible terminals, never logs. Borrowed sinks default
    to plain text. The library's first retained kind governs shared assets.
    """
    mode = report.url_redaction
    report.ensure_unsafe_warning()
    operation = report.operation
    summary = report.summary
    collection = report.collection
    suffix = "" if operation.outcome == "succeeded" else f" - {operation.outcome.upper()}"
    if not collection.complete:
        suffix += " - COLLECTION INCOMPLETE"
    _line(output, f"{operation.direction.title()} request report{suffix}")
    label = "unsafe (credentials may be present)" if mode == "unsafe" else "safe"
    _line(output, f"URL disclosure: {label}")
    if operation.failure is not None and operation.failure.publication_uncertain:
        _line(output, "Publication is uncertain. Verify the destination before retrying. No rollback was performed.")
    if summary.request_attempt_count == 0:
        _line(output, "  No remote requests were made.")
    calls = iter(report.iter_calls())
    requests = iter(report.iter_requests())
    call = next(calls, None)
    request = next(requests, None)
    for group in report.iter_groups():
        _line(output)
        digest = "" if group.digest is None else f" - {_text(group.digest)}"
        heading = f"{_text(group.name)}{digest}"
        if color and group.category != "authentication" and group.kind is not None:
            foreground = _DOWNLOAD_COLORS.get(group.kind)
            if foreground is not None:
                heading = click.style(heading, fg=foreground)
        _line(output, f"Group: {heading}")
        if group.digest is not None:
            _line(output, f"  Digest source: {_text(group.digest_source)}; verified: {group.verified}")
        for reference in report.iter_references(group.id):
            _line(
                output,
                f"  Reference: {_text(reference.role)}; ordinal: {_text(reference.ordinal)}; "
                f"parent: {_text(reference.parent_group_id)}; platform: {_text(reference.platform)}",
            )
        if group.category == "authentication" and (call is None or call.group_id != group.id):
            _line(output, "  No authentication endpoints accessed.")
        while call is not None and call.group_id == group.id:
            _call(output, call)
            while request is not None and (request.call_id, request.attempt) == (call.id, call.attempt):
                _request(output, request)
                request = next(requests, None)
            _line(output, f"  Redirect responses: {_duration(call.redirect_response_s)}")
            _line(output, f"  Original request to final headers: {_duration(call.chain_headers_s)}")
            _line(output, f"  Complete request chain: {_duration(call.chain_elapsed_s)}")
            call = next(calls, None)
    _line(output)
    _line(output, "Summary")
    rows = (
        ("Outcome", operation.outcome.title()),
        ("Remote activity elapsed", _duration(summary.remote_elapsed_s)),
        ("Whole-operation elapsed", _duration(summary.operation_elapsed_s)),
        ("Logical calls", summary.logical_call_count),
        ("Requests attempted", summary.request_attempt_count),
        ("Unique endpoints", summary.unique_endpoint_count),
        ("Authentication requests", summary.authentication_request_count),
        ("Redirect hops followed", summary.redirect_hop_count),
        ("Assets uploaded", summary.assets_uploaded),
        ("Assets already present", summary.assets_already_present),
        ("Verified download bytes", summary.verified_download_bytes),
        ("Acknowledged upload bytes", summary.acknowledged_upload_bytes),
        ("Sent body bytes", summary.sent_body_bytes),
        ("Received body bytes", summary.received_body_bytes),
        ("Report collection", "Complete" if collection.complete else "Incomplete"),
        ("Missing request records", collection.missing_request_count),
    )
    for label, value in rows:
        _line(output, f"  {label}: {_text(value)}")
    if collection.failure is not None:
        _line(output, f"  Collection failure: {_text(collection.failure.code)}")


class _CommandReport:
    """Keep reports alive through command output, appending after the telemetry log closes."""

    def __init__(self, *, requested: bool = False) -> None:
        """Retain the opt-in; acquire nothing until an enabled library scope passes preflight."""
        self.requested = requested
        self.collector: RequestReportCollector | None = None
        self.config: TelemetryConfig | None = None
        self.token: Token[_CommandReport | None]
        self.stderr: TextIO
        self.stdout: TextIO
        self.shared_stdout = False
        self.output: _DownloadOutput
        self.result_output: _DownloadOutput
        self.log_output: _DownloadOutput | None = None
        self.report_log: TextIO | None = None
        self.telemetry_failed = False
        self.log_streams: list[tuple[logging.StreamHandler, IO[str]]] = []

    def __enter__(self) -> "_CommandReport":  # noqa: PYI034 - Python 3.10, no typing_extensions dependency.
        """Track borrowed result/diagnostic sinks and make this invocation the activation target."""
        self.token = _active.set(self)
        self.stderr = sys.stderr
        self.stdout = sys.stdout
        self.output = _DownloadOutput(self.stderr)
        self.shared_stdout = _same_output_sink(self.stdout, self.stderr)
        self.result_output = self.output if self.stdout is self.stderr else _DownloadOutput(
            self.stdout, failure_owner=self.output if self.shared_stdout else None,
        )
        sys.stdout = self.result_output
        sys.stderr = self.output
        try:
            _redirect_stderr_handlers(
                self.stderr, self.output, self.log_streams, include_last_resort=True,
            )
        except BaseException:
            sys.stderr = self.stderr
            sys.stdout = self.stdout
            _restore_stderr_handlers(self.output, self.log_streams)
            _active.reset(self.token)
            raise
        return self

    def activate(self, config: TelemetryConfig) -> None:
        """Track cleanup on every invocation; opt in to lazy collection only at nonzero verbosity."""
        if self.config is not None:
            raise RuntimeError("Command request reporting is already active")
        self.config = config
        if self.requested and config.verbosity > 0:
            config.request_report_factory = self.acquire

    def acquire(self) -> RequestReportCollector:
        """Acquire only the library collector, surfacing safe errors before remote side effects."""
        try:
            if self.config is None:
                raise RuntimeError("Command request reporting is not active")
            self.collector = RequestReportCollector(url_redaction=self.config.url_redaction)
        except (RequestReportError, OSError, ValueError) as error:
            code = Failure.from_exception(error, "collection").code
            raise click.ClickException(
                f"Request report initialization failed ({code}). "
                "Secure report storage is unsupported or unavailable; "
                "omit --request-report to disable request reporting without disabling other telemetry."
            ) from error
        return self.collector

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Render last on every exit and preserve primary errors over reporting failures.

        Click normally prints usage/cancellation outside the callback. Print those
        once here, before the report, and retain their exit status with a silent
        Exit. Other operation exceptions retain identity, including cancellation
        types not translated by Click. Failed report sinks are never retried.
        Collection failures discovered during rendering also make reporting fail.
        A failed final result flush is diagnosed separately before available
        reports; its exception remains the cause of a sole-failure exit.
        Flush borrowed diagnostics even when no report follows, so buffered
        independent telemetry is delivered before restoring the caller's streams.
        Result failures propagate across shared destinations before diagnostics;
        failed stdout buffers are guarded against shutdown flush retries.
        """
        primary = exc
        translated: click.exceptions.Exit | None = None
        failure: BaseException | None = None
        failure_diagnosed = False
        try:
            if self.shared_stdout and self.result_output.failed:
                self.output.mark_failed(self.result_output.failure)
            if self.config is None or (self.collector is None and exc is not None):
                return False
            config = self.config
            # Deferred warning/display adapters have restored the invocation's stderr.
            config.output = self.output
            try:
                if isinstance(exc, (KeyboardInterrupt, EOFError, click.Abort)):
                    translated = click.exceptions.Exit(1)
                    if not self.output.failed:
                        click.echo("\nAborted!", err=True)
                elif isinstance(exc, click.ClickException):
                    translated = click.exceptions.Exit(exc.exit_code)
                    if not self.output.failed:
                        exc.show()
                elif (
                    exc is not None and not isinstance(exc, (SystemExit, click.exceptions.Exit))
                    and not self.output.failed
                ):
                    code = Failure.from_exception(exc, "operation").code
                    click.echo(f"Error: Operation did not complete ({code}).", err=True)
                if exc is None:
                    try:
                        sys.stdout.flush()
                    except BaseException as error:  # noqa: BLE001 - retain result failure while delivering healthy reports.
                        failure = error
                        if self.shared_stdout:
                            self.output.mark_failed(error)
                        if not self.output.failed:
                            click.echo(
                                "Error: Command result output flush failed. "
                                "Published output or acknowledged pushes were not rolled back.",
                                err=True,
                            )
                            failure_diagnosed = True
                    if not self.output.failed:
                        self.output.flush()
            except BaseException as error:  # noqa: BLE001 - retain cancellation while delivering available reports.
                if failure is None:
                    failure = error
            if (
                self.collector is not None and config.log_file_path and not self.telemetry_failed
                and (self.log_output is None or not self.log_output.failed)
            ):
                try:
                    self.report_log = open(config.log_file_path, "a")  # noqa: SIM115 - closed below without masking primary.
                    self.log_output = _DownloadOutput(self.report_log)
                except BaseException as error:  # noqa: BLE001 - a diagnostic cannot replace the primary error.
                    failure = error if failure is None else failure
                    self.log_output = None
            else:
                self.log_output = None
            for report in self.collector.iter_reports() if self.collector is not None else ():
                collection = report.collection
                if collection.failure is not None and failure is None:
                    failure = RequestReportError(collection.failure.code, collection.failure.stage)
                    if not self.output.failed:
                        try:
                            click.echo(
                                f"Error: Request report collection failed ({collection.failure.code}). "
                                "Published output or acknowledged pushes were not rolled back.",
                                err=True,
                            )
                            failure_diagnosed = True
                            if primary is not None:
                                report_secondary_failure(primary, failure, "Request-report collection")
                        except BaseException as diagnostic_error:  # noqa: BLE001 - restoration must survive a failed diagnostic.
                            if failure is None:
                                failure = diagnostic_error
                for sink in (self.output, self.log_output):
                    if sink is None or sink.failed:
                        continue
                    try:
                        if config.output_format == "json":
                            report.write_json(sink)
                            _line(sink)
                        else:
                            render_text(
                                report, sink,
                                color=(
                                    sink is self.output and self.stderr.isatty()
                                    and not os.environ.get("NO_COLOR")
                                ),
                            )
                        sink.flush()
                    except BaseException as error:  # noqa: BLE001 - retain sink/cancellation identity and try only healthy sinks.
                        if failure is None:
                            failure = error
                        if isinstance(error, RequestReportError) and error.code == "report_export":
                            sink.mark_failed(error)
                collection = report.collection
                if collection.failure is not None and failure is None:
                    failure = RequestReportError(collection.failure.code, collection.failure.stage)
            if failure is not None and not self.output.failed and not failure_diagnosed:
                click.echo(
                    "Error: Request report export failed. "
                    "Published output or acknowledged pushes were not rolled back.",
                    err=True,
                )
                failure_diagnosed = True
        except BaseException as error:  # noqa: BLE001 - cleanup and original exception take precedence over export.
            if failure is None:
                failure = error
        finally:
            cleanup_primary = primary if primary is not None else failure
            for resource in (self.collector, self.report_log):
                if resource is None:
                    continue
                try:
                    if resource is self.collector:
                        self.collector.close()
                    else:
                        resource.close()
                except BaseException as error:  # noqa: BLE001 - close all owned resources on cancellation too.
                    if failure is None:
                        failure = error
                    if cleanup_primary is None:
                        cleanup_primary = error
                    elif error is not cleanup_primary and not self.output.failed:
                        try:
                            report_secondary_failure(cleanup_primary, error, "Request-report cleanup")
                        except BaseException as diagnostic_error:  # noqa: BLE001 - restore stream/context bindings even if logging fails.
                            if failure is None:
                                failure = diagnostic_error
            if failure is not None and not failure_diagnosed and not self.output.failed:
                try:
                    click.echo(
                        "Error: Request reporting failed. "
                        "Published output or acknowledged pushes were not rolled back.",
                        err=True,
                    )
                except BaseException as diagnostic_error:  # noqa: BLE001 - restoration must survive a failed diagnostic.
                    if failure is None:
                        failure = diagnostic_error
            _restore_stderr_handlers(self.output, self.log_streams)
            if self.config is not None and self.config.output is self.output:
                self.config.output = self.stderr
            if self.config is not None and self.config.request_report_collector is self.collector:
                self.config.request_report_collector = None
            if self.config is not None and self.config.request_report_factory == self.acquire:
                self.config.request_report_factory = None
            if sys.stderr is self.output:
                sys.stderr = _FailedFlushStream(self.stderr) if self.output.failed else self.stderr
            if sys.stdout is self.result_output:
                stdout_failed = self.result_output.failed or (self.shared_stdout and self.output.failed)
                sys.stdout = _FailedFlushStream(self.stdout) if stdout_failed else self.stdout
            _active.reset(self.token)
        if failure is not None:
            if primary is not None:
                if self.output.failed:
                    if translated is not None:
                        raise translated from primary
                    raise primary from failure
                if not failure_diagnosed:
                    report_secondary_failure(primary, failure, "Request reporting")
            else:
                raise click.exceptions.Exit(1) from failure
        if translated is not None:
            raise translated from exc
        return False


def activate_reporting(config: TelemetryConfig) -> bool:
    """Install a library factory only on opt-in; retain outer context restoration even when quiet."""
    reporting = _active.get()
    if reporting is not None:
        reporting.activate(config)
    return reporting is not None


def bind_reporting_log(config: TelemetryConfig) -> None:
    """Track enabled-log failures without changing library session ownership or close timing."""
    reporting = _active.get()
    if reporting is not None and reporting.config is config and config.log_file is not None:
        reporting.log_output = _DownloadOutput(config.log_file)
        config.log_file = reporting.log_output


def reporting_telemetry_failed() -> None:
    """Do not reopen an append log whose telemetry finalization already failed."""
    reporting = _active.get()
    if reporting is not None:
        reporting.telemetry_failed = True


def request_reporting(function: Callable[..., _R]) -> Callable[..., _R]:
    """Expose report opt-in outside telemetry and deferred result/warning decorators.

    With no opt-in, library configuration retains its collector/factory defaults:
    no report collection, storage, export or log output. Other telemetry is independent.
    """
    @click.option(
        "--request-report",
        is_flag=True,
        default=False,
        help=(
            "Collect and print the detailed request report (off by default). "
            "Uses --telemetry-format; --telemetry-verbosity 0 disables it."
        ),
    )
    @wraps(function)
    def wrapper(*args: Any, request_report: bool = False, **kwargs: Any) -> _R:
        """Restore caller policy after all deferred output, including early Click exits."""
        previous_config = get_telemetry_config()
        try:
            with _CommandReport(requested=request_report):
                return function(*args, **kwargs)
        finally:
            configure_telemetry(previous_config)
    return wrapper
