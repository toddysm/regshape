#!/usr/bin/env python3

"""
:mod: `decorators` - Telemetry decorators for RegShape
=======================================================

    module:: decorators
    :platform: Unix, Windows
    :synopsis: Provides framework-neutral telemetry decorators and scoped
                configuration through a shared TelemetryConfig context variable.

                ``@track_time``     -- per-method execution timing
                ``@track_scenario`` -- named multi-step workflow timing
                ``@debug_call``     -- HTTP request/response header logging

    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import logging
import sys
from _thread import LockType, RLock as RLockType
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock, RLock
from types import TracebackType
from typing import IO, Literal, Optional

from regshape.libs._http import report_secondary_failure
from regshape.libs.decorators.metrics import PerformanceMetrics
from regshape.libs.decorators.request_report import (
    RequestReport,
    RequestReportCollector,
    ReportScope,
    request_report_scope,
)
from regshape.libs.errors import RequestReportError
from regshape.libs.decorators.streams import TextOutput
from regshape.libs.decorators.sanitization import ReportURLContext, URLRedaction, validate_url_redaction


@dataclass
class _UnsafeURLWarning:
    """Share diagnostic and enabled-logger warning boundaries across copied worker configurations."""

    lock: RLockType = field(default_factory=RLock)
    state: Literal["new", "emitting", "emitted"] = "new"
    log_levels: dict[str, int] = field(default_factory=dict)
    generation: object = field(default_factory=object)

    def __enter__(self) -> None:
        """Serialize producers, but reject reentry/caller waits that would prevent worker acknowledgment."""
        from regshape.libs.decorators.streams import diagnostic_consumer, diagnostic_notice

        blocking = not (diagnostic_notice.get() or diagnostic_consumer.get())
        if not self.lock.acquire(blocking=blocking):
            raise RuntimeError("Unsafe URL warning output is reentrant.")
        if self.state == "emitting":
            self.lock.release()
            raise RuntimeError("Unsafe URL warning output is reentrant.")

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Release the warning lock without annotating/replacing immutable sink or operation exceptions."""
        self.lock.release()
        return False

    def emit(self, logger: logging.Logger | None, log_level: int) -> None:
        """Publish before capture, repeating logger notices only at higher emitted severity.

        Raising a logger notice to the raw entry's severity prevents an error-only
        handler from discarding the warning while retaining the credential URL.
        Sink failures and warning-handler reentry block raw emission.
        """
        from regshape.libs._logging import emit_log
        from regshape.libs.decorators.output import UNSAFE_URL_WARNING, url_diagnostic
        with self:
            level = max(logging.WARNING, log_level)
            needs_log = logger is not None and self.log_levels.get(logger.name, -1) < level
            if self.state == "emitted" and not needs_log:
                return
            previous = self.state
            self.state = "emitting"
            try:
                if previous != "emitted":
                    url_diagnostic(UNSAFE_URL_WARNING, warning=True)
                if needs_log and logger is not None:
                    emit_log(logger, level, UNSAFE_URL_WARNING)
            except BaseException:
                self.state = previous
                raise
            if needs_log and logger is not None:
                self.log_levels[logger.name] = level
            self.state = "emitted"


@dataclass
class TelemetryConfig:
    """
    Runtime configuration for telemetry decorators.

    :param time_methods_enabled: When True, ``@track_time`` accumulates
        per-method timing entries into :attr:`method_timings`.
    :param time_scenarios_enabled: When True, ``@track_scenario`` renders a
        telemetry summary block at the end of the decorated workflow.
    :param debug_calls_enabled: When True, ``@debug_call`` prints each HTTP
        round-trip in ``curl -v`` style.
    :param metrics_enabled: When True, aggregate performance metrics are
        collected and displayed.
    :param verbosity: Detail level for telemetry output (0=off, 1=normal,
        2=verbose).
    :param output_format: Output format — ``"text"`` (default) or ``"json"``.
    :param output: Writable stream for telemetry output (defaults to stderr so
        it does not interfere with structured stdout output).
    :param log_file_path: Optional file path for telemetry log output.
    :param log_file: Optional caller-owned log stream. A telemetry session
        borrows this stream, or opens log_file_path when no stream is supplied.
    :param method_timings: Ordered list of ``(qualname, elapsed)`` pairs
        accumulated by ``@track_time`` during the current invocation. Consumed
        and cleared by ``@track_scenario`` (or by :func:`flush_telemetry` for
        commands that have no scenario wrapper).
    :param metrics: Aggregate performance metrics.
    :param request_report_collector: Optional caller-owned request-report store.
        Defaults to None. Supplying a collector or factory opts into collection;
        other telemetry flags do not. Export/logging of reports remains explicit.
        Operations explicitly establish reporting scopes;
        telemetry-session exit neither finalizes reports nor closes the collector.
    :param request_report_factory: Optional caller-owned lazy acquisition callback.
        Defaults to None, leaving automatic acquisition disabled.
        The first explicit operation scope installs its returned collector only
        when no collector is present. Preflight-only invocations acquire nothing.
        The caller retains cleanup ownership and acquisition errors propagate.
        Acquisition is serialized per configuration, including copied contexts;
        the callback must not recursively establish reporting scopes.
    :param url_redaction: Per-invocation URL disclosure, ``safe`` by default.
        A supplied collector must have the same immutable mode before dispatch.
        Dataclass copies start independent warning lifetimes; only the transport
        coordinator explicitly shares its invocation's warning with workers.
    :ivar cleanup_failed: Session-owned flush/owned-log cleanup status, reset on
        successful entry. True even when an operation error suppresses a cleanup
        exception; outer coordinators must not retry a failed diagnostic log.
    """
    time_methods_enabled: bool = False
    time_scenarios_enabled: bool = False
    debug_calls_enabled: bool = False
    metrics_enabled: bool = False
    verbosity: int = 1
    output_format: str = "text"
    output: TextOutput = field(default_factory=lambda: sys.stderr)
    log_file_path: Optional[str] = None
    log_file: Optional[IO] = field(default=None, repr=False)
    method_timings: list[tuple[str, float]] = field(default_factory=list)
    metrics: PerformanceMetrics = field(default_factory=PerformanceMetrics)
    request_report_collector: RequestReportCollector | None = field(default=None, repr=False)
    request_report_factory: Callable[[], RequestReportCollector] | None = field(default=None, repr=False)
    url_redaction: URLRedaction = "safe"
    _unsafe_warning: _UnsafeURLWarning = field(default_factory=_UnsafeURLWarning, init=False, repr=False, compare=False)
    _warning_shared: bool = field(default=False, init=False, repr=False, compare=False)
    _session_depth: int = field(default=0, init=False, repr=False, compare=False)
    _session_lock: RLockType = field(default_factory=RLock, init=False, repr=False, compare=False)
    _request_report_lock: LockType = field(default_factory=Lock, init=False, repr=False, compare=False)
    cleanup_failed: bool = field(default=False, init=False, repr=False)

    def __post_init__(self) -> None:
        """Validate explicit policy before any configuration can initiate diagnostics."""
        self.validate_url_mode()

    def validate_url_mode(self) -> None:
        """Reject unknown/mismatched capture policy without acquiring storage or dispatching."""
        validate_url_redaction(self.url_redaction)
        collector = self.request_report_collector
        if collector is not None and collector._url_redaction != self.url_redaction:
            raise ValueError(
                "URL redaction mode mismatch: collector and telemetry configuration must match."
            )

    def warn_unsafe_urls(
        self, logger: logging.Logger | None = None, *, log_level: int = logging.WARNING,
    ) -> None:
        """Warn once through diagnostics and before raw URLs in each enabled middleware logger.

        Logger warnings repeat when a higher-severity raw entry could reach
        handlers that filtered the earlier notice. Worker copies share state.
        """
        if self.url_redaction != "unsafe":
            return
        from regshape.libs.decorators.output import _require_url_diagnostics

        _require_url_diagnostics(self.verbosity)
        self._unsafe_warning.emit(logger, log_level)


_telemetry_config: ContextVar[TelemetryConfig] = ContextVar(
    'telemetry_config', default=TelemetryConfig()
)


def configure_telemetry(config: TelemetryConfig) -> None:
    """
    Set the active telemetry configuration.

    This only activates the configuration; it does not open or close files or
    flush telemetry. Use :func:`telemetry_session` for a managed scope.

    :param config: The telemetry configuration to activate.
    :type config: TelemetryConfig
    :raises ValueError: If URL mode is unknown or disagrees with a supplied collector.
    """
    config.validate_url_mode()
    _telemetry_config.set(config)


def get_telemetry_config() -> TelemetryConfig:
    """
    Return the active telemetry configuration.

    :return: The current TelemetryConfig (defaults to all-disabled if
        ``configure_telemetry`` has not been called).
    :rtype: TelemetryConfig
    """
    return _telemetry_config.get()


class _TelemetrySession(AbstractContextManager[TelemetryConfig]):
    """Own one telemetry scope without modifying active exception objects."""

    def __init__(self, config: TelemetryConfig, restore_config: bool) -> None:
        """Borrow a configuration; defer file acquisition until entering."""
        self.config = config
        self.restore_config = restore_config
        self._previous_config: TelemetryConfig
        self._owned_log_file: IO | None = None

    def __enter__(self) -> TelemetryConfig:
        """Acquire logs and renew reused invocation warnings without splitting worker-copy ownership."""
        self.config.validate_url_mode()
        if self.config.log_file is not None and self.config.log_file.closed:
            raise ValueError(
                "Telemetry log stream is closed; supply an open log_file or set "
                "log_file=None before entering another telemetry session."
            )
        warning = self.config._unsafe_warning
        with warning if self.config.url_redaction == "unsafe" else nullcontext():
            return self._activate()

    def _activate(self) -> TelemetryConfig:
        """Update session metadata separately from any pending unsafe-warning delivery."""
        warning = self.config._unsafe_warning
        with self.config._session_lock:
            self._previous_config = get_telemetry_config()
            if self.config.log_file_path and self.config.log_file is None:
                self._owned_log_file = open(self.config.log_file_path, "a")
                self.config.log_file = self._owned_log_file
            if not self.config._warning_shared and self.config._session_depth == 0:
                warning.state = "new"
                warning.log_levels.clear()
                warning.generation = object()
            self.config.cleanup_failed = False
            configure_telemetry(self.config)
            self.config._session_depth += 1
        return self.config

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Record flush/close failures independently of the preserved primary exception."""
        primary_error = exc
        token = _telemetry_config.set(self.config)
        try:
            from regshape.libs.decorators.output import flush_telemetry
            try:
                flush_telemetry()
            except BaseException as diagnostic_error:
                self.config.cleanup_failed = True
                if primary_error is None:
                    primary_error = diagnostic_error
                    raise
                report_secondary_failure(primary_error, diagnostic_error, "Telemetry flush")
            finally:
                if self._owned_log_file is not None:
                    try:
                        self._owned_log_file.close()
                    except BaseException as close_error:
                        self.config.cleanup_failed = True
                        if primary_error is None:
                            raise
                        report_secondary_failure(primary_error, close_error, "Telemetry log cleanup")
                    finally:
                        self._owned_log_file = None
        finally:
            _telemetry_config.reset(token)
            if self.restore_config:
                _telemetry_config.set(self._previous_config)
            with self.config._session_lock:
                self.config._session_depth -= 1
        return False


def telemetry_session(
    config: TelemetryConfig, *, restore_config: bool = True,
) -> AbstractContextManager[TelemetryConfig]:
    """Activate telemetry for a synchronous scope and flush it on every exit.

    Open ``log_file_path`` in append mode only if ``log_file`` is not supplied.
    Close only the stream opened by this session; retain its closed handle on
    the configuration for outer cleanup inspection. Caller-supplied streams
    are not closed. Restore the previous active configuration
    after cleanup by default, including for nested sessions and failing operations.
    Final flushing always uses this session's configuration, even if a nested
    scope retained another active configuration.
    A closed ``log_file`` is rejected on entry, before the operation runs.
    Reset it to None to reopen ``log_file_path`` in a new session.
    ``config.cleanup_failed`` records flush/owned-close errors even when a primary
    exception takes precedence; each successful session entry resets that status.

    :param config: Configuration to activate; yielded unchanged on entry.
    :param restore_config: Restore the previous active configuration on exit.
        Set False when an outer result/diagnostic scope still needs this config.
        Retention does not keep an owned log open: later telemetry writes to
        that closed handle raise ValueError. Detach it with ``log_file=None``
        for primary-output-only telemetry, or supply an open caller-owned log
        before emitting more telemetry. File cleanup and flushing are unchanged.
    :returns: A context manager for one telemetry scope.
    :raises ValueError: On entry if ``config.log_file`` is already closed.
    :raises OSError: If opening or closing the owned log fails.
    :raises BaseException: Operation and telemetry sink errors propagate.
        Secondary flush/close failures are logged without replacing an active
        error; when cleanup alone fails, its first error propagates.
    """
    return _TelemetrySession(config, restore_config)


# Sub-module imports come after the definitions above.
# The three decorator modules import `get_telemetry_config` from this package;
# because that name is already bound by the time Python executes those imports,
# the circular reference resolves cleanly.
from regshape.libs.decorators.call_details import (  # noqa: E402
    debug_call,
    format_curl_debug,
    format_curl_debug_json,
    http_request,
)
from regshape.libs.decorators.metrics import PerformanceMetrics  # noqa: E402
from regshape.libs.decorators.output import (  # noqa: E402
    flush_telemetry,
    print_telemetry_block,
    telemetry_write,
)
from regshape.libs.decorators.sanitization import (  # noqa: E402
    SENSITIVE_HEADERS,
    redact_header_value,
    redact_headers,
)
from regshape.libs.decorators.scenario import track_scenario  # noqa: E402
from regshape.libs.decorators.timing import track_time  # noqa: E402

__all__ = [
    'TelemetryConfig',
    'RequestReport',
    'RequestReportCollector',
    'RequestReportError',
    'ReportScope',
    'ReportURLContext',
    'URLRedaction',
    'request_report_scope',
    'PerformanceMetrics',
    'TextOutput',
    'configure_telemetry',
    'get_telemetry_config',
    'telemetry_session',
    'SENSITIVE_HEADERS',
    'redact_header_value',
    'redact_headers',
    'track_time',
    'track_scenario',
    'debug_call',
    'format_curl_debug',
    'format_curl_debug_json',
    'http_request',
    'print_telemetry_block',
    'flush_telemetry',
    'telemetry_write',
]
