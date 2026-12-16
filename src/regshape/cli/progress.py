"""Render interleaved object rows, diagnostics and payload-safe terminal handoff.

Only active objects retain rate state. Opt-in validation retains compact receipt
snapshots to reuse identities without hashing content or deciding acceptance.
"""

import io
import logging
import os
import shutil
import sys
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from itertools import islice
from threading import RLock
from types import TracebackType
from typing import IO, Literal, final

import click

from regshape.libs.artifacts.models import ArtifactPhase, ArtifactProgress
from regshape.libs.decorators import get_telemetry_config
from regshape.libs.progress import (
    ManifestKind,
    ManifestPhase,
    ManifestProgress,
    TransferDirection,
    TransferPhase,
    TransferProgress,
)
from regshape.libs.validation import (
    ValidationPhase,
    ValidationProgress,
    ValidationScope,
    ValidationState,
)

logger = logging.getLogger(__name__)

_DOWNLOAD_COLORS = {
    "index": "bright_magenta",
    "manifest": "bright_cyan",
    "config": "bright_yellow",
    "layer": "bright_blue",
    "blob": "bright_blue",
    "content": "bright_blue",
}


def _redirect_stderr_handlers(
    source: IO[str], destination: IO[str],
    saved: list[tuple[logging.StreamHandler, IO[str]]], *,
    include_last_resort: bool = False,
) -> None:
    """Borrow matching handlers, recording ownership before any assignment can fail.

    An invocation guard may include a static last-resort handler after rebinding
    sys.stderr; Python's dynamic fallback already follows that rebinding.
    """
    loggers = [logging.getLogger()] + [
        item for item in list(logging.Logger.manager.loggerDict.values())
        if isinstance(item, logging.Logger)
    ]
    handlers = [handler for item in loggers for handler in list(item.handlers)]
    if include_last_resort and logging.lastResort is not None:
        handlers.append(logging.lastResort)
    for handler in handlers:
        if isinstance(handler, logging.StreamHandler) and handler.stream is source:
            handler.acquire()
            try:
                saved.append((handler, handler.stream))
                handler.stream = destination
            finally:
                handler.release()


def _restore_stderr_handlers(
    destination: IO[str], saved: list[tuple[logging.StreamHandler, IO[str]]],
) -> None:
    """Restore only handlers still bound to the borrowed destination, without flushing."""
    for handler, stream in reversed(saved):
        handler.acquire()
        try:
            if handler.stream is destination:
                handler.stream = stream
        finally:
            handler.release()
    saved.clear()


class _ManifestStage(Enum):
    """CLI-only stages after receipt; library receipt alone never means command success."""

    RECEIVED = "received"
    PROCESSING = "processing"
    WRITING = "writing"
    COMPLETED = "completed"


class _ArtifactStage(Enum):
    """Per-object verified storage, not completion of the whole artifact publication."""

    STORED = "stored"


class _ValidationStage(Enum):
    """Local work, with copy retirement distinct from SDK-established acceptance."""

    COPYING = "copying"
    COPIED = "copied"
    VALIDATING = "validating"
    COMPLETED = "completed"


_RowKey = (
    tuple[Literal["blob", "manifest", "artifact"], str]
    | tuple[Literal["validation"], str, str]
)
_RowPhase = TransferPhase | _ManifestStage | _ArtifactStage | _ValidationStage

_TERMINAL: set[_RowPhase] = {
    TransferPhase.COMPLETED, TransferPhase.SKIPPED,
    TransferPhase.FAILED, TransferPhase.CANCELLED,
    _ManifestStage.COMPLETED,
    _ArtifactStage.STORED,
    _ValidationStage.COPIED, _ValidationStage.COMPLETED,
}

_AWAITING_VALIDATION = {
    _ArtifactStage.STORED, TransferPhase.SKIPPED, _ValidationStage.COPIED,
}


@dataclass(frozen=True)
class _Row:
    """Private rendering state; namespaced keys separate blob and opaque invocation identities.

    Artifact ``kind`` selects numbering without changing identity. ``role`` is
    descriptive only; ``source`` distinguishes stored local bytes from traffic.
    Local work counters drive only the bar; receipt counters remain unchanged
    on artifact rows. ``validation_pass`` never encodes or implies pass purpose.
    """

    key: _RowKey
    label: str
    phase: _RowPhase
    bytes_completed: int
    total_bytes: int | None
    attempt: int = 1
    direction: TransferDirection = TransferDirection.DOWNLOAD
    digest: str | None = None
    kind: str | None = None
    role: str | None = None
    source: str = "network"
    work_completed: int | None = None
    work_total: int | None = None
    validation_pass: tuple[str, str] | None = None

    @property
    def is_blob(self) -> bool:
        """Distinguish verified blob rows from command-owned manifest completion."""
        return self.key[0] == "blob"

    @property
    def column_layout(self) -> bool:
        """Select artifact/local rows and blob downloads without changing upload layouts."""
        return self.key[0] in ("artifact", "validation") or (
            self.is_blob and self.direction == TransferDirection.DOWNLOAD
        )


def _row(event: TransferProgress | ManifestProgress | ArtifactProgress) -> _Row:
    """Normalize observations without fabricating a digest or weakening public event types."""
    if isinstance(event, ArtifactProgress):
        artifact_phases: dict[str, _RowPhase] = {
            "preparing": TransferPhase.PREPARING,
            "transferring": TransferPhase.TRANSFERRING,
            "received": _ManifestStage.RECEIVED,
            "verifying": TransferPhase.VERIFYING,
            "stored": _ArtifactStage.STORED,
            "skipped": TransferPhase.SKIPPED,
            "failed": TransferPhase.FAILED,
            "cancelled": TransferPhase.CANCELLED,
        }
        return _Row(
            ("artifact", event.transfer_id),
            "Manifest" if event.kind == "unknown" else event.kind.title(),
            artifact_phases[event.phase], event.bytes_completed, event.total_bytes,
            attempt=event.attempt, digest=event.digest, kind=event.kind,
            role=event.role, source=event.source,
        )
    if isinstance(event, TransferProgress):
        return _Row(
            ("blob", event.digest), "Blob", event.phase,
            event.bytes_completed, event.total_bytes,
            event.attempt, event.direction, event.digest,
        )
    if not isinstance(event, ManifestProgress):
        raise TypeError("Progress display requires a blob, manifest or artifact observation")
    phases: dict[ManifestPhase, _RowPhase] = {
        ManifestPhase.PREPARING: TransferPhase.PREPARING,
        ManifestPhase.TRANSFERRING: TransferPhase.TRANSFERRING,
        ManifestPhase.RECEIVED: _ManifestStage.RECEIVED,
        ManifestPhase.FAILED: TransferPhase.FAILED,
        ManifestPhase.CANCELLED: TransferPhase.CANCELLED,
    }
    return _Row(
        ("manifest", event.transfer_id),
        "Index" if event.kind == ManifestKind.INDEX else "Manifest",
        phases[event.phase], event.bytes_completed, event.total_bytes,
    )


def _bytes(value: float) -> str:
    """Format payload counts/rates using explicit binary units."""
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


def _safe_label(value: str) -> str:
    """Keep terminal labels printable and single-column ASCII, never control sequences."""
    return value.encode("unicode_escape").decode("ascii")


def _progress_cells(stream: IO[str]) -> tuple[str, str]:
    """Choose single-column bars conservatively for encoding and ambiguous-width locales.

    ``VTE_CJK_WIDTH=2`` requests wide ambiguous characters; ``1`` explicitly
    selects narrow ones. Without that hint, Japanese/Chinese/Korean locales use
    ASCII because the terminal's own glyph-width setting cannot be queried
    safely through a borrowed output-only stream.
    """
    ambiguous_width = os.environ.get("VTE_CJK_WIDTH")
    language = next(
        (os.environ[name] for name in ("LC_ALL", "LC_CTYPE", "LANG") if os.environ.get(name)),
        "",
    ).lower()
    if ambiguous_width == "2" or (
        ambiguous_width != "1" and language.startswith(("ja", "zh", "ko"))
    ):
        return "=", "-"
    cells = ("\u25a0", "\u25a1")
    try:
        "".join(cells).encode(getattr(stream, "encoding", None) or "utf-8")
    except UnicodeEncodeError:
        return "=", "-"
    return cells


def _failure_phase(error: BaseException) -> TransferPhase:
    """Distinguish cancellation from ordinary errors without exposing exception contents."""
    return (
        TransferPhase.CANCELLED
        if isinstance(error, (KeyboardInterrupt, SystemExit, GeneratorExit))
        else TransferPhase.FAILED
    )


class _UnflushedStream(io.TextIOBase, IO[str]):
    """Borrow a write-only Click destination while deferring its automatic flush."""

    def __init__(self, stream: IO[str]) -> None:
        """Retain the destination; closing this adapter never closes the borrowed stream."""
        super().__init__()
        self.stream = stream

    def write(self, text: str) -> int:
        """Forward a write so callers can record cursor movement before flushing."""
        return self.stream.write(text)

    def writable(self) -> bool:
        """Expose the adapter's write-only capability."""
        return True

    def flush(self) -> None:
        """Leave flushing to the renderer after it records the completed control write."""

    def isatty(self) -> bool:
        """Preserve Click's terminal detection and platform ANSI handling."""
        return self.stream.isatty()

    def fileno(self) -> int:
        """Expose the borrowed descriptor for Click's native terminal handling."""
        return self.stream.fileno()


class _TelemetryStream(io.TextIOBase, IO[str]):
    """Route complete/partial telemetry writes around an active progress row."""

    def __init__(self, display: "ProgressDisplay") -> None:
        """Borrow the display stream without taking ownership of it."""
        super().__init__()
        self.display = display
        self._diagnostic_failed = False
        self._diagnostic_error: BaseException | None = None

    def writable(self) -> bool:
        """Support print-based telemetry emission."""
        return True

    def write(self, text: str) -> int:
        """Coordinate diagnostics; after a callback failure preserve that primary exception."""
        if self.display._render_failed and self._diagnostic_failed:
            return len(text)
        try:
            self.display.write_diagnostic(text)
        except BaseException as exc:
            self.display.sink_failed = True
            if not self.display._render_failed:
                raise
            self._defer_failure(exc)
        return len(text)

    def flush(self) -> None:
        """Flush the borrowed stream without closing it."""
        if self.display.stream.closed or (self.display._render_failed and self._diagnostic_failed):
            return
        try:
            self.display.stream.flush()
        except BaseException as exc:
            self.display.sink_failed = True
            if not self.display._render_failed:
                raise
            self._defer_failure(exc)

    def _defer_failure(self, error: BaseException) -> None:
        """Retain a deferred diagnostic without moving the cursor; report only its type later."""
        self._diagnostic_failed = True
        self._diagnostic_error = error

    def report_failure(self, primary: BaseException | None) -> None:
        """Report a deferred diagnostic after cleanup without masking the original failure."""
        if self._diagnostic_error is None:
            return
        error = self._diagnostic_error
        self._diagnostic_error = None
        try:
            logger.error(
                "Telemetry output failed (%s); preserving original progress error",
                type(error).__name__,
            )
        except BaseException:
            if primary is None:
                raise
            raise primary


class _ManifestOutput:
    """Suspend a manifest row while newline-terminated result helpers write stdout.

    A class-based context preserves immutable caller exceptions. On partial
    failure the display, not stdout, supplies a safe new line before repainting.
    """

    def __init__(self, display: "ProgressDisplay") -> None:
        """Borrow the display; never replace or close the caller's stdout."""
        self.display = display

    def __enter__(self) -> None:
        """Clear the row through stderr before any payload characters are written."""
        self.display._begin_output()

    def __exit__(
        self, exc_type: type[BaseException] | None,
        exc: BaseException | None, traceback: TracebackType | None,
    ) -> Literal[False]:
        """Rebase on success or retain a safe-boundary requirement on partial failure."""
        self.display._output_suspended = False
        if exc is not None:
            self.display._record_failure(exc)
        else:
            self.display._output_needs_linebreak = False
            try:
                self.display._draw(force=True)
            except BaseException as error:
                self.display._record_failure(error)
                raise
        return False


@final
class ProgressDisplay:
    """Render interleaved transfers with stable object identities and ordinals.

    Rendering is automatic only on an interactive stderr stream, disabled for
    explicit structured output, structured telemetry, or ``disabled=True``.
    Observations still update invocation-local counts when rendering is off.
    ``clock`` and ``columns`` are deterministic test seams, not CLI options.
    The synchronous context temporarily coordinates existing logging handlers
    bound to this terminal; other output destinations remain untouched.
    Object observations remain caller-serialized; an invocation-local lock
    keeps worker diagnostics from interleaving their frames or row retirement.
    Logging-handler restoration runs outside that lock to avoid lock inversion.
    ``show_counts`` adds unique successful-transfer (``done``) and already-present
    counts when space permits; skipped blobs never contribute transferred bytes.
    By default active rows retain insertion order; terminal rows move to scrollback
    before the remaining active block. Redraw work is proportional to live rows,
    not completed history. Callers deliver serialized, object-level absolute byte
    counts (including range rollups), never per-part deltas.
    The visible block fits stderr's viewport; excess active objects keep their
    ordinals offscreen until space is available. ``sink_failed`` remains true
    after any renderer/diagnostic output failure so callers avoid reusing it.
    Artifact pulls and blob downloads share padded, color-independent columns;
    uploads and standalone manifest commands retain their existing layouts.
    ``validation=True`` opts artifact/local rows into SDK-driven acceptance,
    separate local bar work, phase colors and a rotating view. Finished receipt
    rows scroll into history in numeric order within each kind, independently
    of network completion order. Later finished receipts remain visible when
    space permits, without delaying transfers. Accepted rows retire separately.
    Aggregate context is reserved for
    local phases without active object rows, never repeated after each object.
    ``single_row=True`` requires validation mode and holds receipt rows live
    until SDK acceptance. Only final rows enter ordered history; download-only
    callers keep the existing receipt-history policy by default.
    It does not enable validation or change command success.
    """

    def __init__(
        self, *, disabled: bool = False, structured: bool = False,
        stream: IO[str] | None = None, total_blobs: int | None = 1,
        show_counts: bool = False,
        validation: bool = False,
        single_row: bool = False,
        clock: Callable[[], float] = time.monotonic,
        columns: Callable[[], int] | None = None,
    ) -> None:
        """Borrow output; validation mode retains receipt facts until local acceptance."""
        if single_row and not validation:
            raise ValueError("Single-row progress requires validation mode")
        self.stream = sys.stderr if stream is None else stream
        self.config = get_telemetry_config()
        self.enabled = not disabled and not structured and self.config.output_format != "json" and self.stream.isatty()
        self.total_blobs = total_blobs
        self.show_counts = show_counts
        self.validation = validation
        self.single_row = single_row
        self.clock = clock
        self.columns = columns or self._terminal_columns
        self._event: _Row | None = None
        self._active: dict[_RowKey, _Row] = {}
        self._starts: dict[_RowKey, float | None] = {}
        self._indices: dict[_RowKey, int] = {}
        self._finished: dict[_RowKey, _RowPhase] = {}
        self._completed = 0
        self._skipped = 0
        self._row_counts: dict[str, int] = {}
        self._last_draw = float("-inf")
        self._visible = False
        self._row_advanced = False
        self._render_failed = False
        self.sink_failed = False
        self._rendered_length = 0
        self._rendered_lines: list[int] = []
        self._rendered_columns = 0
        self._field_widths = (18, 22, 23)
        self._compact_byte_width = 9
        self._received_width = 3
        self._ordinal_width = 2
        self._color = not os.environ.get("NO_COLOR")
        self._cells = _progress_cells(self.stream)
        if validation:
            self._cells = (self._cells[0], "-")
        self._retained: dict[_RowKey, _Row] = {}
        self._waiting: dict[_RowKey, _Row] = {}
        self._receipt_queues: dict[str, OrderedDict[_RowKey, _Row | None]] = {}
        self._receipt_groups: dict[_RowKey, str] = {}
        self._unresolved_ordinals: set[int] = set()
        self._receipt_keys: dict[str, _RowKey] = {}
        self._validation_event: ValidationProgress | None = None
        self._validation_passes: dict[tuple[str, str], ValidationProgress] = {}
        self._closed_validations: set[str] = set()
        self._closed_passes: set[tuple[str, str]] = set()
        self._closed_objects: set[tuple[str, str, str]] = set()
        self._viewport_offset = 0
        self._partial_diagnostic = False
        self._output_suspended = False
        self._output_needs_linebreak = False
        self._preparation: str | None = None
        self._old_output = self.config.output
        self._proxy = _TelemetryStream(self)
        self._control_output = _UnflushedStream(self.stream)
        self._log_streams: list[tuple[logging.StreamHandler, IO[str]]] = []
        self._old_last_resort: logging.Handler | None = None
        self._last_resort_proxy: logging.StreamHandler | None = None
        self._output_lock = RLock()

    def __enter__(self) -> "ProgressDisplay":
        """Coordinate telemetry and existing stderr logging without replacing global stderr."""
        if self.enabled:
            try:
                if self.config.output is self.stream:
                    self.config.output = self._proxy
                self._redirect_logging()
            except BaseException:
                self._restore_outputs()
                raise
        return self

    def _redirect_logging(self) -> None:
        """Route handlers bound to this exact terminal through the shared diagnostic writer."""
        _redirect_stderr_handlers(self.stream, self._proxy, self._log_streams)
        fallback = logging.lastResort
        if isinstance(fallback, logging.StreamHandler) and fallback.stream is self.stream:
            self._old_last_resort = fallback
            replacement = logging.StreamHandler(self._proxy)
            replacement.setLevel(fallback.level)
            replacement.setFormatter(fallback.formatter)
            replacement.terminator = fallback.terminator
            for log_filter in fallback.filters:
                replacement.addFilter(log_filter)
            self._last_resort_proxy = replacement
            logging.lastResort = replacement

    def _restore_outputs(self) -> None:
        """Restore only destinations still owned by this display, without fallible I/O."""
        if self.config.output is self._proxy:
            self.config.output = self._old_output
        _restore_stderr_handlers(self._proxy, self._log_streams)
        if self._last_resort_proxy is not None:
            if logging.lastResort is self._last_resort_proxy:
                logging.lastResort = self._old_last_resort
            self._last_resort_proxy.close()
            self._last_resort_proxy = None

    def __exit__(
        self, exc_type: type[BaseException] | None,
        exc: BaseException | None, traceback: TracebackType | None,
    ) -> Literal[False]:
        """Restore output and preserve a primary error if rendering cleanup also fails."""
        cleanup_failure: BaseException | None = None
        try:
            with self._output_lock:
                self._render_failed = False
                self._finish_output_boundary()
                self._finish_diagnostic()
                if self._preparation is not None:
                    self.finish_preparation(
                        success=exc is None,
                        cancelled=isinstance(exc, (KeyboardInterrupt, SystemExit, GeneratorExit)),
                    )
                if exc is not None:
                    if self._validation_event is not None and self._validation_event.validation_id not in self._closed_validations:
                        self._validation_event = replace(
                            self._validation_event, scope=ValidationScope.VALIDATION,
                            state=(
                                ValidationState.CANCELLED if _failure_phase(exc) == TransferPhase.CANCELLED
                                else ValidationState.FAILED
                            ),
                        )
                    for key, event in self._active.items():
                        if event.phase not in _TERMINAL:
                            self._active[key] = replace(event, phase=_failure_phase(exc))
                    if self._event is not None:
                        self._event = self._active.get(self._event.key)
                if self.single_row:
                    for key, row in self._waiting.items():
                        final = replace(row, phase=_failure_phase(exc)) if exc is not None else row
                        group = self._receipt_groups[key]
                        self._receipt_queues[group][key] = final
                        self._finished[key] = final.phase
                    self._waiting.clear()
                self._hold_finished_receipts()
                if self._active or self._receipt_queues:
                    self._draw(force=True)
                    self._finish_transfer_row()
                if self._active:
                    self._end_row()
                elif self.validation and self._visible:
                    self._draw(force=True)
                    self._end_row()
                self._active.clear()
                self._starts.clear()
                self._event = None
        except BaseException as cleanup_error:
            self.sink_failed = True
            cleanup_failure = cleanup_error
            if exc is None:
                raise
        finally:
            self._restore_outputs()
            if cleanup_failure is not None and exc is not None:
                try:
                    logger.error(
                        "Progress cleanup failed (%s); preserving original error",
                        type(cleanup_failure).__name__,
                    )
                except BaseException:  # noqa: BLE001 - preserve the original cleanup owner
                    raise exc
            self._proxy.report_failure(exc if exc is not None else cleanup_failure)
        return False

    @property
    def completed(self) -> int:
        """Count unique successfully transferred blobs, not skipped occurrences."""
        return self._completed

    @property
    def skipped(self) -> int:
        """Count unique already-present blobs without claiming transferred bytes."""
        return self._skipped

    def prepare(self, label: str) -> None:
        """Show an indeterminate preparation row before any transfer becomes active."""
        self._preparation = label
        if self.enabled:
            try:
                self._write_row(self._preparation + " ...")
            except BaseException:
                self._render_failed = True
                self.sink_failed = True
                raise

    def finish_preparation(self, *, success: bool = True, cancelled: bool = False) -> None:
        """Overwrite preparation once with its final state before allocating transfer rows."""
        if self._preparation is not None and self.enabled:
            state = "cancelled" if cancelled else ("done" if success else "failed")
            try:
                self._write_row(self._preparation + " ... " + state)
                self._end_row()
            except BaseException:
                self._render_failed = True
                self.sink_failed = True
                raise
        self._preparation = None

    def observe(self, event: TransferProgress | ManifestProgress | ArtifactProgress) -> None:
        """Adapt all transfer kinds into the same renderer and diagnostic lifecycle.

        Blob deduplication remains digest-based. Manifest identity is opaque and
        independent of advertised kind; callers explicitly process/write/finish
        the active standalone manifest. Artifact identities survive kind/digest
        discovery and finalize only on verified storage, including tiny configs.
        Embedded/local observations never acquire network rate or percentage.
        Attempt changes reset only that object's rate state. Older-attempt
        observations are ignored; a full byte count never finalizes a row.
        Metadata receipts use labeled receipt-only rows, not selected-content
        acceptance rows; reused content retains its SDK transfer identity.
        """
        row = _row(event)
        if isinstance(event, ArtifactProgress) and event.scope == "metadata":
            row = replace(
                row, key=("manifest", event.transfer_id), label=f"Metadata {row.label}",
                phase=_ManifestStage.COMPLETED if row.phase == _ArtifactStage.STORED else row.phase,
            )
        self._observe_row(row)

    def observe_component(self, event: TransferProgress, *, component: Literal["config", "layer"]) -> None:
        """Render selected blob bytes as Config/Layer, preserving transfer identity and lifecycle.

        This opt-in adapter changes only the display label; ordinary blob,
        manifest and complete-artifact observations retain their existing layouts.
        """
        self._observe_row(replace(_row(event), label=component.title()))

    def observe_validation(self, event: ValidationProgress) -> None:
        """Render typed local facts without treating a full count or copy as acceptance.

        Only marked object events drive Validating/Completed. Unmarked copying
        can drive local-only rows; correlated discovery hashing advances the
        existing Verifying bar without accepting the object. Uncorrelated work
        remains summary-only when no object work is active.
        Receipt correlation is invocation-local; standalone keys include the
        validation scope. Repeated terminal and older absolute snapshots do not
        reopen rows or regress byte, verified-object or known expanded counters.

        :raises RuntimeError: If validation mode was not enabled.
        :raises TypeError: If the observation is not ValidationProgress.
        """
        with self._output_lock:
            self._update_validation(event)

    def _update_validation(self, event: ValidationProgress) -> None:
        """Apply local facts and redraw while the caller owns the reentrant output lock."""
        if not self.validation:
            raise RuntimeError("Validation observations require validation mode")
        if not isinstance(event, ValidationProgress):
            raise TypeError("Validation display requires a ValidationProgress observation")
        identity = (event.validation_id, event.pass_id)
        object_identity = (*identity, event.digest) if event.digest is not None else None
        previous = self._validation_passes.get(identity)
        if (
            event.validation_id in self._closed_validations
            or (identity in self._closed_passes and event.scope != ValidationScope.VALIDATION)
            or (
                event.scope == ValidationScope.OBJECT
                and object_identity in self._closed_objects
            )
            or (
                previous is not None and (
                    event.bytes_completed < previous.bytes_completed
                    or event.objects_verified < previous.objects_verified
                    or (
                        event.expanded_bytes_completed is not None
                        and previous.expanded_bytes_completed is not None
                        and event.expanded_bytes_completed < previous.expanded_bytes_completed
                    )
                )
            )
        ):
            return
        self._validation_passes[identity] = event
        self._validation_event = event
        terminal = event.state in (
            ValidationState.PASSED, ValidationState.FAILED, ValidationState.CANCELLED,
        )
        if terminal:
            if event.scope == ValidationScope.VALIDATION:
                self._closed_validations.add(event.validation_id)
            elif event.scope == ValidationScope.PASS:
                self._closed_passes.add(identity)
            elif object_identity is not None:
                self._closed_objects.add(object_identity)
        if event.scope == ValidationScope.OBJECT and event.digest is not None:
            receipt_key = self._receipt_keys.get(event.digest)
            copying = event.phase == ValidationPhase.COPYING and receipt_key is None
            if event.is_acceptance_pass or copying:
                key: _RowKey = receipt_key if receipt_key is not None else (
                    "validation", event.validation_id, event.digest,
                )
                row = self._retained.get(key)
                if row is None or (
                    row.phase not in (
                        _ValidationStage.COMPLETED, TransferPhase.FAILED, TransferPhase.CANCELLED,
                    )
                    and not (
                        row.validation_pass == identity
                        and row.work_completed is not None
                        and event.object_bytes_completed is not None
                        and event.object_bytes_completed < row.work_completed
                    )
                ):
                    phase: _RowPhase = (
                        _ValidationStage.COPYING if copying else _ValidationStage.VALIDATING
                    )
                    if terminal:
                        phase = {
                            ValidationState.PASSED: (
                                _ValidationStage.COPIED if copying else _ValidationStage.COMPLETED
                            ),
                            ValidationState.FAILED: TransferPhase.FAILED,
                            ValidationState.CANCELLED: TransferPhase.CANCELLED,
                        }[event.state]
                    kind = event.kind if (
                        row is None or row.kind is None or row.kind == "unknown"
                    ) else row.kind
                    role = event.role if row is None or row.role is None else row.role
                    count = event.object_bytes_completed
                    if count is None:
                        raise ValueError("Object validation requires a byte count")
                    local = row is None or key[0] == "validation"
                    updated = _Row(
                        key, "Blob" if kind == "unknown" else kind.title(),
                        phase, count, event.object_total_bytes,
                        digest=event.digest, kind=kind, role=role, source="local",
                    ) if row is None else replace(
                        row, phase=phase, kind=kind, role=role,
                        label="Blob" if kind == "unknown" else kind.title(),
                        bytes_completed=count if local else row.bytes_completed,
                        total_bytes=event.object_total_bytes if local else row.total_bytes,
                    )
                    self._observe_row(replace(
                        updated, work_completed=count, work_total=event.object_total_bytes,
                        validation_pass=identity,
                    ), local=True)
                    return
        if event.scope != ValidationScope.OBJECT and event.state in (
            ValidationState.FAILED, ValidationState.CANCELLED,
        ):
            phase = (
                TransferPhase.FAILED if event.state == ValidationState.FAILED
                else TransferPhase.CANCELLED
            )
            for row_key, row in self._active.items():
                if row.work_completed is not None and row.phase not in _TERMINAL:
                    self._active[row_key] = replace(row, phase=phase)
        try:
            self._draw(force=event.state != ValidationState.ADVANCED or previous is None or (
                previous.phase != event.phase or previous.digest != event.digest
            ))
            if not self._partial_diagnostic:
                self._finish_transfer_row()
        except BaseException as exc:
            self._record_failure(exc)
            raise

    def artifact_phase(self, phase: ArtifactPhase) -> None:
        """Announce local packaging/publication separately after all object rows settle.

        A new phase completes the previous local phase; the caller completes the
        final one only after publication and required diagnostics return.
        """
        if self._active or (self.single_row and self._receipt_queues):
            self._finish_diagnostic()
            if (self.single_row and self._waiting) or any(
                row.phase not in _TERMINAL for row in self._active.values()
            ):
                raise RuntimeError("Artifact phase requires all object rows to be stored")
            self._draw(force=True)
            self._finish_transfer_row()
        self.finish_preparation()
        self.prepare({
            ArtifactPhase.PACKAGING: "Packaging OCI archive",
            ArtifactPhase.PUBLISHING: "Finalizing local artifact",
        }[phase])

    def _observe_row(self, event: _Row, *, local: bool = False) -> None:
        """Replace one absolute object snapshot without touching other active attempts.

        Unknown artifact kinds reserve their ordinal across kind groups until
        discovery, so neither identity nor number changes on reclassification.
        Range aggregation belongs to the coordinator; adding absolute snapshots
        would double count. Only the typed local adapter may reactivate a
        retired receipt/copy; stale receipts cannot overwrite local work.
        Blob verifying after same-attempt received means receipt is complete,
        not a still-running receive check. Typed acceptance remains separate.
        Scoped unknown-kind ordinal reservations are updated incrementally.
        """
        with self._output_lock:
            self._update_row(event, local=local)

    def _update_row(self, event: _Row, *, local: bool) -> None:
        """Update and retire one row atomically with respect to worker diagnostic writes."""
        scoped = self.validation and event.key[0] in ("artifact", "validation")
        if scoped:
            retained = self._retained.get(event.key)
            if not local and retained is not None and retained.work_completed is not None:
                return
            if (
                not local and event.key[0] == "artifact" and event.kind == "blob"
                and event.source == "network" and event.phase == TransferPhase.VERIFYING
                and retained is not None and retained.phase == _ManifestStage.RECEIVED
                and retained.attempt == event.attempt
            ):
                event = replace(event, phase=_ArtifactStage.STORED)
            if local and self._finished.get(event.key) in _AWAITING_VALIDATION:
                self._finished.pop(event.key)
        if event.key in self._finished:
            return
        if self._preparation is not None:
            self.finish_preparation()
        previous = self._active.get(event.key)
        if previous is not None and (
            (previous.phase in _TERMINAL and not (local and previous.phase in _AWAITING_VALIDATION))
            or event.attempt < previous.attempt
        ):
            return
        if event.key not in self._indices:
            group = f"artifact:{event.kind}" if event.key[0] in ("artifact", "validation") else event.key[0]
            index = self._row_counts.get(group, 0) + 1
            if event.key[0] in ("artifact", "validation"):
                if event.kind == "unknown":
                    index = max(
                        (count for name, count in self._row_counts.items() if name.startswith("artifact:")),
                        default=0,
                    ) + 1
                else:
                    reserved = self._unresolved_ordinals if scoped else {
                        self._indices[key] for key, row in self._active.items()
                        if key[0] in ("artifact", "validation") and row.kind == "unknown"
                    }
                    while index in reserved:
                        index += 1
            self._row_counts[group] = index
            self._indices[event.key] = index
            self._starts[event.key] = None
        elif event.key[0] in ("artifact", "validation"):
            group = f"artifact:{event.kind}"
            self._row_counts[group] = max(self._row_counts.get(group, 0), self._indices[event.key])
        if event.phase == TransferPhase.TRANSFERRING and self._starts.get(event.key) is None:
            self._starts[event.key] = self.clock()
        if previous is not None and previous.attempt != event.attempt:
            self._starts[event.key] = self.clock()
        force = (
            previous is None or previous.phase != event.phase
            or previous.attempt != event.attempt or previous.label != event.label
            or previous.total_bytes != event.total_bytes or previous.digest != event.digest
            or previous.role != event.role or previous.source != event.source
            or previous.validation_pass != event.validation_pass
        )
        if event.column_layout:
            fields = self._download_fields(event)
            widths = (
                max(self._field_widths[0], len(fields[0])),
                max(self._field_widths[1], len(fields[1])),
                max(self._field_widths[2], len(fields[2])),
            )
            force = force or widths != self._field_widths
            self._field_widths = widths
            self._compact_byte_width = max(self._compact_byte_width, len(fields[2]))
            self._received_width = max(self._received_width, len(_bytes(event.bytes_completed)))
            self._ordinal_width = max(self._ordinal_width, len(str(self._indices[event.key])) + 1)
        self._active[event.key] = event
        if scoped:
            self._waiting.pop(event.key, None)
            self._retained[event.key] = event
            if event.kind == "unknown":
                self._unresolved_ordinals.add(self._indices[event.key])
            else:
                self._unresolved_ordinals.discard(self._indices[event.key])
            if event.key[0] == "artifact" and event.digest is not None:
                self._receipt_keys[event.digest] = event.key
        self._event = event
        if scoped and (not local or self.single_row):
            self._queue_receipt(event)
            if event.phase in _TERMINAL:
                self._hold_finished_receipts()
        try:
            self._draw(force=force or event.phase in _TERMINAL)
            if (event.phase in _TERMINAL or scoped) and not self._partial_diagnostic:
                self._finish_transfer_row()
        except BaseException as exc:
            # Nested scenario telemetry runs before the display context exits.
            self._record_failure(exc)
            raise

    def _queue_receipt(self, event: _Row) -> None:
        """Track per-kind order with constant-time head removal and unknown-root reclassification."""
        group = event.kind or "unknown"
        previous = self._receipt_groups.get(event.key)
        if previous == group:
            return
        if previous is not None:
            self._receipt_queues[previous].pop(event.key)
            if not self._receipt_queues[previous]:
                self._receipt_queues.pop(previous)
        queue = self._receipt_queues.setdefault(group, OrderedDict())
        queue[event.key] = None
        if previous is not None:
            self._receipt_queues[group] = OrderedDict(sorted(
                queue.items(), key=lambda item: self._indices[item[0]],
            ))
        self._receipt_groups[event.key] = group

    def _hold_finished_receipts(self) -> None:
        """Retain immutable terminal receipts until their per-kind predecessors finish.

        Remove them from live work immediately; neither callback delivery nor
        subsequent local acceptance waits for terminal scrollback. In single-row
        mode awaiting receipts do not make a queue slot ready until acceptance.
        """
        for key, row in list(self._active.items()):
            group = self._receipt_groups.get(key)
            if group is None or row.phase not in _TERMINAL or (
                row.work_completed is not None and not self.single_row
            ):
                continue
            pending = self.single_row and row.phase in _AWAITING_VALIDATION
            self._receipt_queues[group][key] = None if pending else row
            if row.phase in _AWAITING_VALIDATION:
                self._waiting[key] = row
            self._finished[key] = row.phase
            self._active.pop(key)
            self._starts.pop(key, None)

    def _terminal_row(self) -> _Row | None:
        """Queue single-row terminal transitions before selecting an ordered outcome.

        Scope-level failure/cancellation can finalize active rows without a
        per-object update; those rows must fill their existing queue slots too.
        Default-mode local acceptance still retires independently of receipts.
        """
        if self.single_row:
            self._hold_finished_receipts()
        for queue in self._receipt_queues.values():
            row = next(iter(queue.values()))
            if row is not None and not any(
                self._indices[key] < self._indices[row.key]
                for key in self._receipt_queues.get("unknown", {})
            ):
                return row
        return next((
            row for row in self._active.values()
            if row.phase in _TERMINAL and not (
                self.validation and row.phase == _ValidationStage.COPIED
            )
        ), None)

    def _record_failure(self, error: BaseException) -> None:
        """Keep failed state pending until outer cleanup, including nested telemetry failures."""
        if self._event is not None:
            self._event = replace(self._event, phase=_failure_phase(error))
            self._active[self._event.key] = self._event
        self._render_failed = True
        self.sink_failed = True

    def _manifest_row(self, *allowed: _ManifestStage) -> _Row:
        """Require one unambiguous standalone manifest at the command-owned stage.

        :raises RuntimeError: If receipt/output is missing, ambiguous or suspended.
        """
        manifests = [row for row in self._active.values() if row.key[0] == "manifest"]
        if len(manifests) != 1 or manifests[0].phase not in allowed:
            raise RuntimeError("Manifest progress is not at the required stage")
        if self._output_suspended:
            raise RuntimeError("Manifest output is already in progress")
        return manifests[0]

    def processing_manifest(self) -> None:
        """Begin optional model parsing/extraction only after library receipt."""
        event = self._manifest_row(_ManifestStage.RECEIVED)
        self._observe_row(replace(event, phase=_ManifestStage.PROCESSING))

    def writing_manifest(self) -> None:
        """Begin output after receipt or processing without claiming successful completion."""
        event = self._manifest_row(_ManifestStage.RECEIVED, _ManifestStage.PROCESSING)
        self._observe_row(replace(event, phase=_ManifestStage.WRITING))

    def finish_manifest(self) -> None:
        """Finalize after output and scenario work return, flushing diagnostics before success."""
        event = self._manifest_row(_ManifestStage.WRITING)
        self._finish_output_boundary()
        self._finish_diagnostic()
        self._observe_row(replace(event, phase=_ManifestStage.COMPLETED))

    def manifest_output(self) -> _ManifestOutput:
        """Borrow a suspension scope for the existing newline-terminated stdout helpers."""
        return _ManifestOutput(self)

    def _begin_output(self) -> None:
        """Erase the active block and forget its footprint before stdout moves the cursor."""
        self._manifest_row(_ManifestStage.WRITING)
        try:
            self._finish_diagnostic()
            if self.enabled and self._visible:
                self._clear_row(max(1, self.columns()))
        except BaseException as error:
            self._record_failure(error)
            raise
        self._visible = self._row_advanced = False
        self._rendered_length = self._rendered_columns = 0
        self._rendered_lines.clear()
        self._output_suspended = True
        self._output_needs_linebreak = True

    def _finish_output_boundary(self) -> None:
        """Protect partial stdout from cursor-up/erase by starting a fresh stderr line."""
        if self._output_needs_linebreak and not self._output_suspended:
            if self.enabled:
                self.stream.write("\n")
                self._output_needs_linebreak = False
                self.stream.flush()
            else:
                self._output_needs_linebreak = False

    def _text(self, event: _Row) -> str:
        """Describe logical bytes and state without treating a full byte count as success."""
        index = self._indices[event.key]
        prefix = f"{event.label} {index}"
        if event.role is not None:
            prefix += f" ({event.role})"
        if event.is_blob and self.total_blobs is not None:
            prefix += f"/{self.total_blobs}"
        if self.show_counts and event.is_blob:
            pending = event.key not in self._finished
            completed = self.completed + (pending and event.phase == TransferPhase.COMPLETED)
            skipped = self.skipped + (pending and event.phase == TransferPhase.SKIPPED)
            prefix += f" [{completed} done/{skipped} skipped]"
        labels: dict[_RowPhase, str] = {
            TransferPhase.PREPARING: "Preparing",
            TransferPhase.TRANSFERRING: (
                f"Storing ({event.source})" if event.source != "network"
                else ("Downloading" if event.direction == TransferDirection.DOWNLOAD else "Uploading")
            ),
            TransferPhase.RETRYING: f"Retrying attempt {event.attempt}",
            TransferPhase.VERIFYING: "Verifying",
            TransferPhase.COMMITTING: "Committing",
            TransferPhase.COMPLETED: "Downloaded" if event.direction == TransferDirection.DOWNLOAD else "Uploaded",
            TransferPhase.SKIPPED: "Already present; skipped",
            TransferPhase.FAILED: "Failed",
            TransferPhase.CANCELLED: "Cancelled",
            _ManifestStage.RECEIVED: "Received",
            _ManifestStage.PROCESSING: "Processing",
            _ManifestStage.WRITING: "Writing",
            _ManifestStage.COMPLETED: (
                "Downloaded" if event.source == "network" else f"Stored ({event.source})"
            ),
            _ArtifactStage.STORED: (
                "Downloaded" if event.source == "network" else f"Stored ({event.source})"
            ),
            _ValidationStage.COPYING: "Copying",
            _ValidationStage.COPIED: "Copying",
            _ValidationStage.VALIDATING: "Validating",
            _ValidationStage.COMPLETED: "Completed",
        }
        state = labels[event.phase]
        if event.column_layout:
            return self._download_text(event, state)
        width = max(0, self.columns() - 1)
        count = "" if event.phase == TransferPhase.SKIPPED else _bytes(event.bytes_completed)
        if count and event.total_bytes is not None:
            count += "/" + _bytes(event.total_bytes)
        if len(f"{prefix} {state} {count}".rstrip()) > width:
            prefix = f"{event.label} {index}"
        if len(f"{prefix} {state} {count}".rstrip()) > width and count:
            count = _bytes(event.bytes_completed)
        if len(f"{prefix} {state} {count}".rstrip()) > width:
            prefix = f"#{index}"
            if event.phase == TransferPhase.SKIPPED:
                state = "Skipped"
        if event.key[0] == "artifact" and len(f"{prefix} {state} {count}".rstrip()) > width:
            state = {
                "Downloading": "Pulling", "Downloaded": "Stored",
                "Verifying": "Verify", "Preparing": "Prepare",
            }.get(state, state)
        text = f"{prefix} {state} {count}".rstrip()
        extras: list[str] = []
        if event.phase == TransferPhase.TRANSFERRING and event.total_bytes and event.source == "network":
            ratio = event.bytes_completed / event.total_bytes
            filled = int(ratio * 12)
            bar = f" [{'#' * filled}{'-' * (12 - filled)}] {ratio:.0%}"
            extras.append(bar if len(text + bar) <= width else f" {ratio:.0%}")
        if event.total_bytes is None and event.phase not in _TERMINAL:
            extras.append(" (total unknown)")
        for extra in extras:
            if len(text + extra) <= width:
                text += extra
        if event.digest is not None:
            algorithm, digest = event.digest.split(":", 1)
            short_digest = f" {algorithm}:{digest[:4]}..."
            if len(text + short_digest) <= width:
                text = prefix + short_digest + text[len(prefix):]
        return self._with_rate(text, event, width)

    def _with_rate(self, text: str, event: _Row, width: int) -> str:
        """Append current-attempt network rate/estimate only when each entire suffix fits."""
        if self.validation and event.key[0] in ("artifact", "validation"):
            return text
        if event.phase != TransferPhase.TRANSFERRING or event.source != "network":
            return text
        started = self._starts.get(event.key)
        elapsed = self.clock() - started if started is not None else 0
        if elapsed > 0 and event.bytes_completed:
            rate = event.bytes_completed / elapsed
            suffix = f" {_bytes(rate)}/s"
            if len(text + suffix) <= width:
                text += suffix
                if event.total_bytes and event.bytes_completed < event.total_bytes:
                    suffix = f" ~{(event.total_bytes - event.bytes_completed) / rate:.0f}s remaining"
                    if len(text + suffix) <= width:
                        text += suffix
        return text

    def _download_fields(self, event: _Row) -> tuple[str, str, str]:
        """Format safe object/digest/byte fields, retaining receipt bytes during local work."""
        label = f"{event.label} {self._indices[event.key]}"
        if event.is_blob and self.total_blobs is not None:
            label += f"/{self.total_blobs}"
        if event.role is not None:
            label += f" ({event.role})"
        digest = "-"
        if event.digest is not None:
            algorithm, value = event.digest.split(":", 1)
            digest = f"{algorithm}:{value[:12]}..."
        total = "?" if event.total_bytes is None else _bytes(event.total_bytes)
        return _safe_label(label), _safe_label(digest), f"{_bytes(event.bytes_completed)} / {total}"

    def _download_text(self, event: _Row, state: str) -> str:
        """Align download fields using invocation-wide widths and a shared compact layout.

        Narrow terminals drop the digest and spare byte padding, then the bar,
        then totals/object names. Compact statuses omit attempt/source details.
        Validation mode reserves eight compact status cells for ``Validate``.
        Extremely narrow fields are explicitly elided, never allowed to shift
        another row's status. Rates/estimates remain optional outside validation mode.
        """
        label, digest, count = self._download_fields(event)
        object_width, digest_width, padded_bytes = self._field_widths
        byte_width = self._compact_byte_width
        width = max(0, self.columns() - 1)
        filled, empty = self._cells
        work = event.bytes_completed if event.work_completed is None else event.work_completed
        total = event.total_bytes if event.work_completed is None else event.work_total
        if event.phase == _ValidationStage.COMPLETED:
            cells = filled * 20
        elif total is None:
            position = int(self.clock() * 10) % 20
            cells = empty * position + filled + empty * (19 - position)
        else:
            completed = (
                min(20, work * 20 // total)
                if total else
                (0 if event.phase in (
                    TransferPhase.PREPARING, TransferPhase.RETRYING,
                    TransferPhase.FAILED, TransferPhase.CANCELLED,
                    _ValidationStage.COPYING, _ValidationStage.VALIDATING,
                ) else 20)
            )
            cells = filled * completed + empty * (20 - completed)
        bar = f"[{cells}]"
        full_layout = width >= object_width + digest_width + padded_bytes + 22 + 8 + 19
        if not full_layout:
            state = {
                TransferPhase.RETRYING: "Retrying",
                TransferPhase.SKIPPED: "Skipped",
                _ArtifactStage.STORED: "Downloaded" if event.source == "network" else "Stored",
            }.get(event.phase, state)
            if event.source != "network" and event.phase == TransferPhase.TRANSFERRING:
                state = "Storing"
        if full_layout:
            text = f"{label:<{object_width}}  {digest:<{digest_width}}  {bar}  {count:>{padded_bytes}}  {state}"
        elif width >= object_width + byte_width + 22 + 6 + 11:
            text = f"{label:<{object_width}}  {bar}  {count:>{byte_width}}  {state}"
        elif width >= object_width + byte_width + 4 + 11:
            text = f"{label:<{object_width}}  {count:>{byte_width}}  {state}"
        else:
            label = f"{event.label[0]}{self._indices[event.key]}"
            ordinal_width, status_width = self._ordinal_width, 11
            if width < 23:
                status_width = 8 if self.validation else 7
                state = {
                    "Downloading": "Pulling", "Downloaded": "Stored",
                    "Preparing": "Prepare", "Verifying": "Verify",
                    "Cancelled": "Cancel", "Retrying": "Retry",
                    "Received": "Rcvd",
                    "Validating": "Validate", "Completed": "Done",
                }.get(state, state)
            available = max(0, width - ordinal_width - 4 - status_width)
            byte_width = min(self._received_width, available)
            if byte_width:
                count = _bytes(event.bytes_completed)
                if len(count) > byte_width:
                    count = count[:max(0, byte_width - 1)] + "~"
                text = f"{label:<{ordinal_width}}  {count:>{byte_width}}  {state}"
            else:
                text = f"{label:<{ordinal_width}}  {state}"
        if self.show_counts and event.is_blob:
            pending = event.key not in self._finished
            completed = self.completed + (pending and event.phase == TransferPhase.COMPLETED)
            skipped = self.skipped + (pending and event.phase == TransferPhase.SKIPPED)
            suffix = f" [{completed} done/{skipped} skipped]"
            if len(text + suffix) <= width:
                text += suffix
        return self._with_rate(text, event, width)

    def _color_download(self, text: str, event: _Row) -> str:
        """Style kind/digest and opt-in work/status after visible-width accounting."""
        if not self._color or not event.column_layout:
            return text
        color = _DOWNLOAD_COLORS[
            "index" if event.label == "Index" else
            "manifest" if event.label == "Manifest" else
            "config" if event.role == "config" else "blob"
        ]
        spans: list[tuple[int, int, str]] = []
        if text.startswith(event.label):
            spans.append((0, len(event.label), color))
            if event.role is not None:
                role = f"({_safe_label(event.role)})"
                start = text.find(role)
                if start >= 0:
                    spans.append((start, start + len(role), color))
        elif text.startswith(f"{event.label[0]}{self._indices[event.key]}"):
            spans.append((0, 1, color))
        digest = self._download_fields(event)[1]
        start = text.find(digest) if event.digest is not None else -1
        if start >= 0:
            spans.append((start, start + len(digest), color))
        if self.validation and event.key[0] in ("artifact", "validation"):
            activity_color = (
                "bright_green" if event.phase == _ValidationStage.COMPLETED else
                "bright_red" if event.phase == TransferPhase.FAILED else
                "bright_yellow" if event.work_completed is not None or event.phase in (
                    _ValidationStage.COPYING, _ValidationStage.COPIED,
                    _ValidationStage.VALIDATING, TransferPhase.CANCELLED,
                ) else "bright_cyan"
            )
            start = text.find("[")
            end = text.find("]", start)
            if start >= 0 and end >= 0:
                spans.append((start, end + 1, activity_color))
            start = text.rfind("  ")
            if start >= 0:
                status = text[start + 2:]
                if status and status[0].isalpha():
                    spans.append((start + 2, len(text), activity_color))
            elif text.split(" ", 1)[0] in (
                "Copying", "Validating", "Validate", "Downloading", "Pulling",
                "Verifying", "Verify", "Preparing", "Prepare",
            ):
                spans.append((0, len(text.split(" ", 1)[0]), activity_color))
        for start, end, color in sorted(spans, reverse=True):
            text = text[:start] + click.style(text[start:end], fg=color) + text[end:]
        return text

    def _validation_summary(
        self, event: ValidationProgress, *, hidden: int, waiting: int,
    ) -> str:
        """Format one pass's units, retaining activity/bytes before width-based elision."""
        counts = (
            f" | {waiting} waiting | {hidden} working hidden"
            if self.columns() >= 140 else f" | W{waiting} H{hidden}"
        )
        activity = {
            ValidationPhase.PREPARING: "preparing",
            ValidationPhase.DECOMPRESSING: "decompressing",
            ValidationPhase.CHECKING_ARCHIVE: "checking archive",
            ValidationPhase.COPYING: "copying",
            ValidationPhase.HASHING: "hashing",
            ValidationPhase.CHECKING_GRAPH: "checking graph",
            ValidationPhase.PACKING: "packing archive",
            ValidationPhase.CLEANING_UP: "cleaning up",
        }[event.phase]
        state = ""
        if event.scope == ValidationScope.PASS and event.state == ValidationState.PASSED:
            activity += " passed"
        elif event.scope != ValidationScope.OBJECT or event.state in (
            ValidationState.FAILED, ValidationState.CANCELLED,
        ):
            state = {
                ValidationState.PASSED: " passed",
                ValidationState.FAILED: " FAILED",
                ValidationState.CANCELLED: " Cancelled",
            }.get(event.state, "")
        title = (
            f"Validation{state} W{waiting} H{hidden} | {activity}"
            if self.columns() < 61 else "Validation" + state + counts + " | " + activity
        )
        unit = (
            "compressed input read" if event.phase == ValidationPhase.DECOMPRESSING else
            "copied" if event.phase == ValidationPhase.COPYING else "read"
        )
        work = _bytes(event.bytes_completed)
        if event.total_bytes:
            work += f" / {_bytes(event.total_bytes)}"
        elif event.total_bytes is None:
            work += " (total unknown)"
        title += f" | {work} {unit}"
        if event.expanded_bytes_completed is not None:
            title += f" | {_bytes(event.expanded_bytes_completed)} expanded (total unknown)"
        if event.phase in (ValidationPhase.HASHING, ValidationPhase.PACKING, ValidationPhase.CHECKING_GRAPH):
            objects = str(event.objects_verified)
            if event.total_objects != 0:
                objects += "/" + (str(event.total_objects) if event.total_objects is not None else "?")
            title += f" | {objects} objects verified"
        if event.digest is not None:
            title += f" | {event.digest[:19]}..."
        if event.total_bytes:
            filled, empty = self._cells
            done = min(20, event.bytes_completed * 20 // event.total_bytes)
            bar = f" [{filled * done}{empty * (20 - done)}]"
            if len(title + bar) < self.columns():
                title += bar
        return title

    def _draw_validation(self) -> None:
        """Prioritize and fairly rotate actual work within the measured viewport.

        Only oversubscribed work rotates; selected rows retain numeric order.
        Receipt and local object rows use the full height without a summary.
        Held completions fill spare lines until their first ordered retirement;
        objects already in history are never replayed.
        Aggregate-only local phases retain one changing activity line.
        Correlated preliminary hashing advances only the live Verifying bar;
        receipt/acceptance state is unchanged.
        """
        event = self._validation_event
        rows = [
            replace(row, work_completed=event.object_bytes_completed,
                    work_total=event.object_total_bytes)
            if (
                event is not None and event.scope == ValidationScope.OBJECT
                and event.phase == ValidationPhase.HASHING and not event.is_acceptance_pass
                and row.phase == TransferPhase.VERIFYING and row.digest == event.digest
                and row.work_completed is None
            ) else row
            for row in self._active.values()
        ]
        working = [row for row in rows if row.phase in (
            TransferPhase.TRANSFERRING, TransferPhase.VERIFYING,
            _ValidationStage.COPYING, _ValidationStage.VALIDATING,
        )]
        waiting = len(self._waiting)
        height = self._terminal_rows()
        if (
            self.single_row and (self._waiting or self._receipt_queues)
            and event is not None
            and event.state not in (ValidationState.FAILED, ValidationState.CANCELLED)
        ) or any(row.phase not in _TERMINAL for row in rows) or (
            event is not None
            and event.scope == ValidationScope.OBJECT
            and event.state not in (ValidationState.FAILED, ValidationState.CANCELLED)
            and (
                event.is_acceptance_pass
                or (
                    event.phase == ValidationPhase.HASHING
                    and event.digest in self._receipt_keys
                )
                or (
                    event.phase == ValidationPhase.COPYING
                    and event.digest not in self._receipt_keys
                )
            )
        ):
            event = None
        capacity = max(1, height - (event is not None))
        if len(working) > capacity:
            start = self._viewport_offset % len(working)
            working = working[start:] + working[:start]
            self._viewport_offset = (start + capacity) % len(working)
        else:
            self._viewport_offset = 0
        selected = working[:capacity]
        hidden = max(0, len(working) - len(selected))
        working_keys = {row.key for row in working}
        selected += [row for row in rows if row.key not in working_keys][:max(0, capacity - len(selected))]
        held = (
            row for queue in self._receipt_queues.values()
            for row in queue.values() if row is not None and row.key not in self._active
        )
        spare = max(0, capacity - len(selected))
        if self.single_row:
            pending = list(islice(self._waiting.values(), spare))
            selected += pending
            spare -= len(pending)
        selected += list(islice(held, spare))
        selected.sort(key=lambda row: (row.kind or "", self._indices[row.key]))
        if event is None:
            self._write_frame(
                [self._text(row) for row in selected], events=selected, literal=True,
            )
            return
        summary = self._validation_summary(event, hidden=hidden, waiting=waiting)
        self._write_frame([summary], literal=True)

    def _draw(self, *, force: bool) -> None:
        """Coalesce routine updates to ten per second while flushing state transitions."""
        if not self.enabled or self._partial_diagnostic or self._render_failed or self._output_suspended:
            return
        if self._event is None and self._preparation is None and not (
            self.validation and (self._retained or self._validation_event is not None)
        ):
            return
        self._finish_output_boundary()
        now = self.clock()
        if not force and self.columns() == self._rendered_columns and now - self._last_draw < 0.1:
            return
        terminal = self._terminal_row()
        if terminal is not None:
            self._event = terminal
            self._write_row(self._text(terminal), event=terminal)
        elif self.validation and (self._retained or self._validation_event is not None):
            self._draw_validation()
        elif self._active:
            events = list(islice(self._active.values(), self._terminal_rows()))
            self._write_frame([self._text(row) for row in events], events=events)
        else:
            self._write_row(f"{self._preparation} ...")
        self._last_draw = now

    def _write_row(self, text: str, *, event: _Row | None = None) -> None:
        """Replace the live block with one preparation or verified terminal row."""
        self._write_frame([text], events=[event] if event is not None else None)

    def _write_frame(
        self, rows: list[str], *, events: Sequence[_Row | None] | None = None,
        literal: bool = False,
    ) -> None:
        """Record visible widths before styling; literal rows must already escape external labels."""
        columns = max(1, self.columns())
        self._clear_row(columns)
        self._visible = bool(rows)
        self._rendered_columns = columns
        self._rendered_lines = []
        for index, row in enumerate(rows):
            if index:
                self.stream.write("\n")
                self._row_advanced = True
            event = events[index] if events is not None else None
            text = row if literal or (event is not None and event.column_layout) else _safe_label(row)
            if self.validation and len(text) > columns - 1:
                text = text[:max(0, columns - 2)] + ("~" if columns > 1 else "")
            else:
                text = text[:columns - 1]
            self._rendered_length = len(text)
            self._rendered_lines.append(len(text))
            self._row_advanced = False
            if event is not None:
                text = self._color_download(text, event)
            click.echo(text, file=self.stream, nl=False, color=True)

    def _terminal_columns(self) -> int:
        """Measure stderr, not possibly redirected stdout; use Click-compatible fallback width."""
        try:
            columns = os.get_terminal_size(self.stream.fileno()).columns
        except OSError:
            return shutil.get_terminal_size((80, 24)).columns
        return columns if columns > 0 else shutil.get_terminal_size((80, 24)).columns

    def _terminal_rows(self) -> int:
        """Use a positive fallback height and reserve a boundary line to avoid scrolling."""
        try:
            lines = os.get_terminal_size(self.stream.fileno()).lines
        except OSError:
            lines = shutil.get_terminal_size((80, 24)).lines
        if lines <= 0:
            lines = shutil.get_terminal_size((80, 24)).lines
        return max(1, lines - 1)

    def _clear_row(self, columns: int) -> None:
        """Erase the live block, including each row's reflow after a terminal shrink."""
        footprint = sum(max(1, (length + columns - 1) // columns) for length in self._rendered_lines)
        wrapped = max(0, footprint - 1) if self._visible else 0
        controls = ("\x1b[1A" if self._row_advanced else "") + "\r\x1b[2K"
        controls += "\x1b[1A\r\x1b[2K" * wrapped
        click.echo(controls, file=self._control_output, nl=False, color=True)
        self._visible = False
        self._row_advanced = False
        self._rendered_lines.clear()
        self.stream.flush()

    def _finish_transfer_row(self) -> None:
        """Scroll ready receipt prefixes once; acceptance/copy retirement stays independent."""
        while True:
            event = self._terminal_row()
            if event is None and self.validation:
                event = next((
                    row for row in self._active.values() if row.phase == _ValidationStage.COPIED
                ), None)
            if event is None:
                return
            group = self._receipt_groups.get(event.key)
            if group is not None and self._receipt_queues[group].get(event.key) is event:
                self._end_row()
                self._receipt_queues[group].pop(event.key)
                self._receipt_groups.pop(event.key)
                if not self._receipt_queues[group]:
                    self._receipt_queues.pop(group)
            else:
                if self.validation and event.phase in _AWAITING_VALIDATION:
                    self._waiting[event.key] = event
                if not (self.validation and event.phase == _ValidationStage.COPIED):
                    self._end_row()
                self._finished[event.key] = event.phase
                if event.is_blob:
                    self._completed += event.phase == TransferPhase.COMPLETED
                    self._skipped += event.phase == TransferPhase.SKIPPED
                self._active.pop(event.key)
                self._starts.pop(event.key, None)
            self._event = next(iter(self._active.values()), None)
            if self._event is not None or self.validation:
                self._draw(force=True)

    def _end_row(self) -> None:
        """Track a written newline before flushing so failed finalization can repaint it."""
        if self.enabled and self._visible:
            self.stream.write("\n")
            self._row_advanced = True
            self.stream.flush()
            self._visible = False
            self._row_advanced = False

    def write_diagnostic(self, text: str) -> None:
        """Write telemetry above the live block without retaining duplicate progress rows."""
        with self._output_lock:
            self._finish_output_boundary()
            if self.enabled and self._visible:
                self._clear_row(max(1, self.columns()))
            self.stream.write(text)
            self._partial_diagnostic = not text.endswith("\n")
            if not self._partial_diagnostic:
                self._draw(force=True)
                if not self._render_failed and (
                    self.validation or (self._event is not None and self._event.phase in _TERMINAL)
                ):
                    self._finish_transfer_row()

    def _finish_diagnostic(self) -> None:
        """Terminate an interrupted diagnostic before rendering a final row or another blob."""
        if self._partial_diagnostic:
            self.stream.write("\n")
            self._partial_diagnostic = False
