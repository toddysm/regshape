"""Validate file/log separation, guard progress sinks and defer safe download warnings.

The collector never prints from a status callback. Commands place this scope
outside telemetry, progress and result output; it owns neither workers nor sinks.
Local validation reuses the stderr guard without collecting download statuses.
"""

import io
import logging
import os
import sys
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Literal, TypeVar, final
from unicodedata import normalize

import click
from click.core import ParameterSource

from regshape.cli.formatting import emit_error
from regshape.cli.progress import (
    ProgressDisplay,
    _redirect_stderr_handlers,
    _restore_stderr_handlers,
)
from regshape.libs.blobs.download import DownloadOptions, DownloadStatus
from regshape.libs.decorators import get_telemetry_config

if sys.platform == "win32":
    import ctypes
    import msvcrt

_DARWIN_PC_CASE_SENSITIVE = 11  # sys/unistd.h; not exposed in Python's pathconf_names.
_R = TypeVar("_R")
_P = TypeVar("_P", bound="ProgressOutput")


def separate_log_output(output: str, *, source: bool = False) -> None:
    """Reject log aliases of transfer files before telemetry creates or appends to either.

    Resolve parent/symlink spellings and detect existing hard links. On Darwin,
    query the actual volume's case policy before comparing absent leaf names.
    Linux has no portable read-only case-policy query, so ambiguous same-parent
    names fail closed, including canonical Unicode spelling differences.
    Missing parents are left to SDK output preflight, before telemetry opens.
    This is a usage check, not a reservation against concurrent namespace changes.
    ``source`` identifies an upload input (file or directory), not a download output.
    Directory sources reject logs within the source namespace by ancestor
    identity. Existing outside logs must have one link: ambiguous hard-linked
    logs fail closed without an unbounded walk of the source graph.
    """
    ctx = click.get_current_context()
    log_path = ctx.obj.get("log_file") if ctx.obj else None
    if not log_path:
        return
    target, log = Path(output).resolve(), Path(log_path).resolve()
    target_exists, log_exists = target.exists(), log.exists()
    aliases = target == log or (target_exists and log_exists and target.samefile(log))
    if source and target.is_dir():
        if any(parent.exists() and parent.samefile(target) for parent in (log, *log.parents)):
            raise click.BadParameter(
                "Telemetry log must be outside the source layout.", param_hint="--log-file",
            )
        if log_exists and log.stat().st_nlink != 1:
            raise click.BadParameter(
                "Cannot prove source/log separation for a non-unique log file; "
                "choose a new log path outside the source layout.", param_hint="--log-file",
            )
    target_name, log_name = normalize("NFD", target.name), normalize("NFD", log.name)
    if (
        not aliases and not (target_exists or log_exists)
        and target_name.casefold() == log_name.casefold()
        and target.parent.exists() and log.parent.exists()
        and target.parent.samefile(log.parent)
    ):
        if sys.platform == "darwin":
            sensitive = os.pathconf(target.parent, _DARWIN_PC_CASE_SENSITIVE)
            if sensitive not in (0, 1):
                raise OSError("Cannot establish filesystem case sensitivity")
            aliases = sensitive == 0 or target_name == log_name
        elif sys.platform.startswith("linux"):
            raise click.BadParameter(
                "Cannot prove log/output separation for case- or Unicode-equivalent filenames on Linux; "
                "choose names differing beyond case.", param_hint="--log-file",
            )
    if aliases:
        role = "upload source" if source else "download output"
        raise click.BadParameter(
            f"Telemetry log and {role} must name different paths.", param_hint="--log-file",
        )


def separate_file_log(
    parameter: str, *, source: bool = False,
) -> Callable[[Callable[..., _R]], Callable[..., _R]]:
    """Guard an optional parsed transfer path before telemetry or command acquisition."""
    def decorate(function: Callable[..., _R]) -> Callable[..., _R]:
        """Retain Click option metadata and the command's original return contract."""
        @wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> _R:
            """Use shared path, symlink, hard-link and volume-case usage checks."""
            path = kwargs.get(parameter)
            if path is not None:
                try:
                    separate_log_output(path, source=source)
                except (OSError, RuntimeError) as error:
                    emit_error("--log-file", f"Cannot inspect log/output separation: {error}")
            return function(*args, **kwargs)
        return wrapper
    return decorate


def download_options(function: Callable[..., Any]) -> Callable[..., Any]:
    """Attach shared pooled/range/legacy controls without resolving credentials or opening files."""
    for option in reversed((
        click.option("--concurrency", type=click.IntRange(1, 32), default=4, show_default=True,
                     help="Maximum concurrent download requests."),
        click.option("--ranges-per-blob", type=click.IntRange(1, 32), default=1, show_default=True,
                     help="Concurrent ranges per blob; 1 uses a full GET."),
        click.option("--range-size", type=click.IntRange(65_536, 67_108_864),
                     default=8_388_608, show_default=True, metavar="BYTES",
                     help="HTTP range bytes, separate from the streaming I/O buffer."),
        click.option("--sequential", is_flag=True,
                     help="Use one pooled request at a time (not legacy transport)."),
        click.option("--legacy-transport", is_flag=True,
                     help="Use the original serial transport without pooled status/retry controls."),
        click.option("--download-retries", type=click.IntRange(0, 10), default=None,
                     metavar="N", help="Pooled retry budget, including 429 (default: 3; 0 disables)."),
        click.option("--scratch-dir", type=click.Path(exists=True, file_okay=False), default=None,
                     metavar="PATH", help="Existing trusted root for bounded private range spools."),
    )):
        function = option(function)
    return function


def download_policy(
    ctx: click.Context, *, concurrency: int, ranges_per_blob: int, range_size: int,
    sequential: bool, legacy_transport: bool, download_retries: int | None,
    scratch_dir: str | None,
) -> DownloadOptions:
    """Map explicit Click controls to SDK policy, rejecting conflicts before credential lookup."""
    explicit = {
        name for name in (
            "concurrency", "ranges_per_blob", "sequential", "download_retries", "scratch_dir",
        )
        if ctx.get_parameter_source(name) not in (None, ParameterSource.DEFAULT)
    }
    if legacy_transport and explicit:
        raise click.UsageError("--legacy-transport conflicts with explicit pooled download controls")
    if sequential and explicit.intersection(("concurrency", "ranges_per_blob")):
        raise click.UsageError("--sequential conflicts with explicit --concurrency/--ranges-per-blob")
    try:
        return DownloadOptions(
            concurrency=1 if sequential or legacy_transport else concurrency,
            ranges_per_blob=1 if sequential or legacy_transport else ranges_per_blob,
            range_size=range_size, max_retries=download_retries, scratch_dir=scratch_dir,
            transport="legacy" if legacy_transport else "pooled",
        )
    except ValueError as error:
        raise click.BadParameter(str(error)) from error


class _DownloadOutput(io.TextIOBase, IO[str]):
    """Track diagnostic failures throughout one command without owning its stderr.

    Failed destinations reject subsequent I/O, including display/telemetry cleanup.
    Aliased proxies share their first failure immediately, before any outer exit.
    ``failure`` retains the first exact sink exception for operation boundaries
    that must distinguish diagnostic I/O from acquisition I/O.
    Known failures propagate through nested coordinating proxies without I/O.
    """

    def __init__(self, stream: IO[str], *, failure_owner: "_DownloadOutput | None" = None) -> None:
        """Borrow a text sink, optionally sharing failure state with a known aliased proxy."""
        super().__init__()
        self.stream = stream
        self._failure_owner: _DownloadOutput = self if failure_owner is None else failure_owner._failure_owner
        self._failed = False
        self._failure: BaseException | None = None
        self._buffer: _DownloadBinaryOutput | None = None

    @property
    def failed(self) -> bool:
        """Expose the immediate failure state shared by every known alias."""
        return self._failure_owner._failed

    @failed.setter
    def failed(self, value: bool) -> None:
        """Update the canonical failure state rather than one proxy's private copy."""
        self._failure_owner._failed = value

    @property
    def failure(self) -> BaseException | None:
        """Expose the exact first exception retained for the shared destination."""
        return self._failure_owner._failure

    @failure.setter
    def failure(self, error: BaseException | None) -> None:
        """Store the destination exception for all aliases; mark_failed retains the first."""
        self._failure_owner._failure = error

    def mark_failed(self, error: BaseException | None = None) -> None:
        """Share a known failed destination with outer proxies, retaining the first exact error."""
        self.failed = True
        if self.failure is None:
            self.failure = error
        if isinstance(self.stream, _DownloadOutput):
            self.stream.mark_failed(error)

    def _verify_healthy(self) -> None:
        """Reject known failures without I/O, retaining ordinary exception identity.

        Cancellation is not re-raised by an encoding-wrapper destructor; the
        command boundary already retains it as the primary error or exit cause.
        """
        if self.failed:
            if isinstance(self.failure, Exception):
                raise self.failure
            raise OSError("Output destination already failed") from self.failure

    def write(self, text: str) -> int:
        """Record actual text writes; Click's empty probes perform no destination I/O."""
        if not isinstance(text, str):
            raise TypeError("Download diagnostics require text")
        if not text:
            return 0
        self._verify_healthy()
        try:
            return self.stream.write(text)
        except BaseException as error:
            self.mark_failed(error)
            raise

    def flush(self) -> None:
        """Record flush failures without changing their exception identity."""
        self._verify_healthy()
        try:
            self.stream.flush()
        except BaseException as error:
            self.mark_failed(error)
            raise

    def writable(self) -> bool:
        """Expose the borrowed destination's text-output capability."""
        return True

    def isatty(self) -> bool:
        """Preserve progress suppression and Click's platform terminal handling."""
        return self.stream.isatty()

    def fileno(self) -> int:
        """Measure the borrowed terminal rather than redirected stdout."""
        return self.stream.fileno()

    @property
    def encoding(self) -> str | None:  # type: ignore[override]  # TextIOBase's runtime codec is read-only/nullable.
        """Preserve the borrowed sink's codec for encoding-safe progress glyph selection."""
        return getattr(self.stream, "encoding", None)

    @property
    def buffer(self) -> "_DownloadBinaryOutput":
        """Expose a tracked binary buffer for Click's encoding adaptation and binary echo.

        Streams without a binary buffer retain their usual AttributeError.
        The borrowed buffer shares text failure state and is never closed.
        """
        if self._buffer is None:
            self._buffer = _DownloadBinaryOutput(getattr(self.stream, "buffer"), self)
        return self._buffer

    @property
    def closed(self) -> bool:
        """Expose borrowed-sink closure so deferred telemetry never flushes a closed destination."""
        return self.stream.closed

    def close(self) -> None:
        """Never close or flush the borrowed sink, including during adapter destruction."""


class _DownloadBinaryOutput(io.BufferedIOBase):
    """Borrow a binary buffer while sharing text-proxy failure and ownership state."""

    def __init__(self, stream: IO[bytes], owner: _DownloadOutput) -> None:
        """Retain the underlying buffer only for Click's result encoding/binary writes."""
        self.stream, self.owner = stream, owner

    def write(self, data) -> int:
        """Track encoded/binary writes without forwarding Click's empty buffer probes."""
        if data == b"":
            return 0
        self.owner._verify_healthy()
        try:
            return self.stream.write(data)
        except BaseException as error:
            self.owner.mark_failed(error)
            raise

    def flush(self) -> None:
        """Track encoding-wrapper flush failures and never retry a known failed buffer."""
        self.owner._verify_healthy()
        try:
            self.stream.flush()
        except BaseException as error:
            self.owner.mark_failed(error)
            raise

    def writable(self) -> bool:
        """Expose the borrowed destination's binary-output capability."""
        return self.stream.writable()

    def fileno(self) -> int:
        """Preserve the actual process destination for Click's platform handling."""
        return self.stream.fileno()

    def isatty(self) -> bool:
        """Keep terminal detection tied to the borrowed buffer."""
        return self.stream.isatty()

    @property
    def closed(self) -> bool:
        """Reflect borrowed-buffer closure without transferring ownership."""
        return self.stream.closed

    def close(self) -> None:
        """Never close or flush the borrowed buffer during encoding-wrapper destruction."""


def _same_output_sink(output: IO[str], error: IO[str]) -> bool:
    """Recognize borrowed stream aliases without I/O, including duplicated pipe descriptors.

    Unavailable descriptor identities establish no sharing beyond object identity.
    Windows pipes require kernel-handle comparison because their stat identity is zero.
    """
    if output is error:
        return True
    try:
        output_fd, error_fd = output.fileno(), error.fileno()
        if output_fd == error_fd:
            return True
        if sys.platform == "win32":
            compare = getattr(ctypes.WinDLL("kernelbase"), "CompareObjectHandles", None)
            if compare is not None:
                compare.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                compare.restype = ctypes.c_int
                return bool(compare(
                    msvcrt.get_osfhandle(output_fd), msvcrt.get_osfhandle(error_fd),
                ))
        output_stat, error_stat = os.fstat(output_fd), os.fstat(error_fd)
        return output_stat.st_ino != 0 and os.path.samestat(output_stat, error_stat)
    except (AttributeError, OSError, ValueError):
        return False


def _raise_silent_exit(exc: BaseException | None) -> None:
    """Convert Click-reportable errors to silent exits, leaving other primary errors alone."""
    if isinstance(exc, (KeyboardInterrupt, EOFError, click.Abort)):
        raise click.exceptions.Exit(1) from exc
    if isinstance(exc, click.ClickException):
        raise click.exceptions.Exit(exc.exit_code) from exc


class ProgressOutput:
    """Track invocation stderr failures across progress, diagnostics and Click cancellation.

    Enter before telemetry setup so renderer/logging stream identities agree.
    Failed destinations are not retried; Click cancellation retains exit 1
    without trying to print to a known failed sink.
    All borrowed streams and logging handlers are restored without I/O.
    """

    def __init__(self) -> None:
        """Start without borrowed streams or a display; take no output ownership."""
        self.display: ProgressDisplay | None = None
        self._stderr: IO[str] | None = None
        self._output: _DownloadOutput | None = None
        self._log_streams: list[tuple[logging.StreamHandler, IO[str]]] = []

    def __enter__(self: _P) -> _P:  # noqa: PYI019 - support Python 3.10 without typing_extensions
        """Track stderr before telemetry setup, retaining renderer/logging stream identity."""
        self._stderr = sys.stderr
        self._output = _DownloadOutput(self._stderr)
        sys.stderr = self._output
        try:
            _redirect_stderr_handlers(
                self._stderr, self._output, self._log_streams, include_last_resort=True,
            )
        except BaseException:
            self._restore_output()
            raise
        return self

    def result_failed(self) -> None:
        """Share failed-result alias state with outer coordinators, without retrying any sink."""
        if self._output is not None and self._shares_result_sink():
            self._output.mark_failed()

    def _shares_result_sink(self) -> bool:
        """Use shared destination detection while retaining current stderr object aliases."""
        return sys.stdout is sys.stderr or (
            self._stderr is not None and _same_output_sink(sys.stdout, self._stderr)
        )

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Finish while preserving primary failures, then restore bindings without I/O."""
        try:
            return self._finish(exc)
        finally:
            self._restore_output()

    def _restore_output(self) -> None:
        """Restore only invocation-owned bindings, never flushing a possibly failed sink."""
        if self._output is not None:
            _restore_stderr_handlers(self._output, self._log_streams)
            config = get_telemetry_config()
            if config.output is self._output and self._stderr is not None:
                config.output = self._stderr
            if sys.stderr is self._output and self._stderr is not None:
                sys.stderr = self._stderr

    @property
    def output_failed(self) -> bool:
        """Include renderer failures even when a substituted callback bypassed stream tracking."""
        return (
            (self._output is not None and self._output.failed)
            or (self.display is not None and self.display.sink_failed)
        )

    def _finish(self, exc: BaseException | None) -> Literal[False]:
        """Leave healthy Click reporting unchanged; silence it only for known failed sinks."""
        if self.output_failed:
            _raise_silent_exit(exc)
        return False


@final
class DownloadWarnings(ProgressOutput):
    """Coalesce changed-ETag observations independently of redraws and tracked stderr.

    Only validated digests are retained, not ETags, URLs or diagnostic messages.
    The set is bounded by the invocation's distinct blob inputs/graph budget.
    """

    def __init__(self, *, artifact: bool = False) -> None:
        """Select count-based artifact wording or the standalone verified digest."""
        super().__init__()
        self.artifact = artifact
        self._affected: set[str] = set()

    def observe(self, event: DownloadStatus) -> None:
        """Remember a fixed reason once per blob, without output or completion claims."""
        if event.reason == "etag_changed" and event.digest is not None:
            self._affected.add(event.digest)

    def _finish(self, exc: BaseException | None) -> Literal[False]:
        """Warn after result/diagnostic cleanup, never retrying failed sinks or masking errors."""
        if self.output_failed:
            _raise_silent_exit(exc)
            return False
        if not self._affected:
            return False
        primary = exc
        if primary is None:
            try:
                sys.stdout.flush()
            except BaseException as flush_error:
                if self._shares_result_sink():
                    if self._output is not None:
                        self._output.mark_failed(flush_error)
                    _raise_silent_exit(flush_error)
                    raise
                primary = flush_error
        reported: click.exceptions.Exit | None = None
        try:
            if isinstance(primary, (KeyboardInterrupt, EOFError, click.Abort)):
                reported = click.exceptions.Exit(1)
                click.echo("\nAborted!", err=True)
            elif isinstance(primary, click.ClickException):
                reported = click.exceptions.Exit(primary.exit_code)
                primary.show()
            elif primary is not None and not isinstance(primary, (SystemExit, click.exceptions.Exit)):
                click.echo(f"Error: Download did not complete ({type(primary).__name__}).", err=True)
            click.echo(self._message(success=primary is None), err=True, color=False)
        except BaseException as warning_error:
            if primary is None:
                if self._output is not None and self._output.failed:
                    _raise_silent_exit(warning_error)
                raise
            if reported is not None:
                raise reported from warning_error
            raise primary from warning_error
        if reported is not None:
            raise reported from exc
        if exc is None and primary is not None:
            raise primary
        return False

    def _message(self, *, success: bool) -> str:
        """Return fixed safe text; only complete command success asserts verification."""
        if self.artifact:
            count = len(self._affected)
            if success:
                return (
                    f"Warning: ETag changed for {count} blobs; restarted them as "
                    "full-stream downloads and verified their digests."
                )
            return (
                f"Warning: ETag changed for {count} blobs; full-stream fallbacks were "
                "attempted, but the operation did not complete."
            )
        if success:
            digest = next(iter(self._affected))
            return (
                f"Warning: ETag changed during ranged download of {digest}; restarted "
                "as a full-stream download and verified the digest."
            )
        return (
            "Warning: ETag changed during ranged download; a full-stream fallback was "
            "attempted, but the operation did not complete."
        )
