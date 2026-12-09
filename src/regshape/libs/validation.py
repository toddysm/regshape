"""Typed, in-process local validation observations and invocation-local recording.

This module performs no I/O, traversal, hashing or rendering. Its dependencies
are standard-library-only. The three public enums are closed within a compatible
release line: expanding or reinterpreting them is a breaking API change.
Observations have no wire-format or serialization-version contract.
"""

import logging
import re
from asyncio import CancelledError as AsyncCancelledError
from collections.abc import Callable
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from enum import Enum
from sys import exc_info
from threading import get_ident
from time import monotonic
from types import TracebackType
from typing import Literal, final
from uuid import uuid4

from regshape.libs._logging import report_secondary_failure

__all__ = [
    "ValidationPhase",
    "ValidationProgress",
    "ValidationProgressCallback",
    "ValidationScope",
    "ValidationState",
]

logger = logging.getLogger(__name__)
_DIGEST_RE = re.compile(r"(?:sha256:[a-f0-9]{64}|sha512:[a-f0-9]{128})")
_Kind = Literal["unknown", "index", "manifest", "blob"]
_Role = Literal["config", "layer"]


class ValidationScope(str, Enum):
    """Closed set of observation lifetimes; parent counters describe one pass."""

    VALIDATION = "validation"
    PASS = "pass"  # nosec B105 # closed scope label, not a credential
    OBJECT = "object"


class ValidationState(str, Enum):
    """Closed set of outcomes; PASSED requires the owner's checks, not full bytes."""

    STARTED = "started"
    ADVANCED = "advanced"
    PASSED = "passed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ValidationPhase(str, Enum):
    """Closed set of activities; byte units and trusted totals belong to that activity."""

    PREPARING = "preparing"
    DECOMPRESSING = "decompressing"
    CHECKING_ARCHIVE = "checking_archive"
    COPYING = "copying"
    HASHING = "hashing"
    CHECKING_GRAPH = "checking_graph"
    PACKING = "packing"
    CLEANING_UP = "cleaning_up"


_NON_VERIFICATION = frozenset({
    ValidationPhase.PREPARING, ValidationPhase.DECOMPRESSING,
    ValidationPhase.CHECKING_ARCHIVE, ValidationPhase.COPYING,
})
_VERIFICATION = frozenset({ValidationPhase.HASHING, ValidationPhase.PACKING})
_TERMINAL = frozenset({
    ValidationState.PASSED, ValidationState.FAILED, ValidationState.CANCELLED,
})


def _count(value: int | None, name: str, *, optional: bool = False) -> None:
    """Reject non-integer/negative counts without echoing caller-supplied values."""
    if value is None and optional:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer" + (" or None" if optional else ""))
    if value < 0:
        raise ValueError(f"{name} must be non-negative")


def _identity(value: str) -> None:
    """Require a nonempty opaque string without interpreting or exposing it."""
    if not isinstance(value, str):
        raise TypeError("Validation identities must be strings")
    if not value:
        raise ValueError("Validation identities must be nonempty")


@dataclass(frozen=True)
class ValidationProgress:
    """Immutable metadata for one validation scope, pass or object.

    :param validation_id: Nonempty opaque identity for one validation lifetime.
    :param pass_id: Nonempty opaque identity for one comparable activity.
    :param is_acceptance_pass: Required SDK-owned purpose, not success; stable
        per pass. Discovery and packing are not object-acceptance graph passes.
    :param scope: Lifetime whose state is being reported.
    :param state: Owner-established lifecycle state; counts do not prove success.
    :param phase: Activity defining the byte unit, independent of receipt bytes.
    :param digest: Full SHA-256/SHA-512 digest; required for object scope.
    :param kind: Artifact classification, or unknown before classification.
    :param role: First encountered blob role, not a separate object identity.
    :param bytes_completed: Absolute actual work in this pass, never a delta.
    :param total_bytes: Trusted comparable pass total, or None when unknown.
    :param object_bytes_completed: Absolute current-object work; required for
        object scope, otherwise optional current/last-object context.
    :param object_total_bytes: Trusted current-object total, or None.
    :param objects_verified: Distinct objects checked in this verification pass,
        including packing integrity checks; zero for non-verification work.
    :param total_objects: Trusted distinct verification total; None otherwise.
    :param expanded_bytes_completed: Expanded bytes written during decompression
        only; bytes_completed then counts compressed input.
    :raises TypeError: For invalid types, including booleans used as counts.
    :raises ValueError: For invalid identities, digests, labels or count bounds.
    """

    validation_id: str
    pass_id: str
    is_acceptance_pass: bool
    scope: ValidationScope
    state: ValidationState
    phase: ValidationPhase
    digest: str | None = None
    kind: _Kind = "unknown"
    role: _Role | None = None
    bytes_completed: int = 0
    total_bytes: int | None = None
    object_bytes_completed: int | None = None
    object_total_bytes: int | None = None
    objects_verified: int = 0
    total_objects: int | None = None
    expanded_bytes_completed: int | None = None

    def __post_init__(self) -> None:
        """Validate fields without interpreting scope success or persisting metadata."""
        _identity(self.validation_id)
        _identity(self.pass_id)
        if not isinstance(self.is_acceptance_pass, bool):
            raise TypeError("Validation pass purpose must be a boolean")
        if (
            not isinstance(self.scope, ValidationScope)
            or not isinstance(self.state, ValidationState)
            or not isinstance(self.phase, ValidationPhase)
        ):
            raise TypeError("Validation requires typed scope, state and phase")
        if self.digest is not None and (
            not isinstance(self.digest, str) or not _DIGEST_RE.fullmatch(self.digest)
        ):
            raise ValueError("Validation requires a full SHA-256 or SHA-512 digest")
        if self.scope is ValidationScope.OBJECT and self.digest is None:
            raise ValueError("Object validation requires a digest")
        if not isinstance(self.kind, str) or not isinstance(self.role, (str, type(None))):
            raise TypeError("Validation kind and role must be string labels")
        if self.kind not in ("unknown", "index", "manifest", "blob"):
            raise ValueError("Validation kind is not recognized")
        if self.role not in (None, "config", "layer"):
            raise ValueError("Validation role is not recognized")
        _count(self.bytes_completed, "bytes_completed")
        _count(self.total_bytes, "total_bytes", optional=True)
        _count(
            self.object_bytes_completed, "object_bytes_completed",
            optional=self.scope is not ValidationScope.OBJECT,
        )
        _count(self.object_total_bytes, "object_total_bytes", optional=True)
        _count(self.objects_verified, "objects_verified")
        _count(self.total_objects, "total_objects", optional=True)
        _count(self.expanded_bytes_completed, "expanded_bytes_completed", optional=True)
        for completed, total in (
            (self.bytes_completed, self.total_bytes),
            (self.object_bytes_completed, self.object_total_bytes),
            (self.objects_verified, self.total_objects),
        ):
            if completed is not None and total is not None and completed > total:
                raise ValueError("Validation counts cannot exceed their trusted totals")
        if self.phase in _NON_VERIFICATION and (
            self.objects_verified != 0 or self.total_objects is not None
        ):
            raise ValueError("Non-verification activities have zero/unknown object counts")
        if self.is_acceptance_pass and (
            self.phase in _NON_VERIFICATION or self.phase is ValidationPhase.PACKING
        ):
            raise ValueError("This activity is not an object-acceptance graph pass")
        if self.expanded_bytes_completed is not None and self.phase is not ValidationPhase.DECOMPRESSING:
            raise ValueError("Expanded bytes belong only to decompression")


ValidationProgressCallback = Callable[[ValidationProgress], None]


@dataclass
class _ObjectProgress:
    """Current pass's first-seen object metadata and absolute byte/check state."""

    kind: _Kind
    role: _Role | None
    total_bytes: int | None
    bytes_completed: int = 0
    passed: bool = False


@dataclass
class _PassProgress:
    """Retain one pass's purpose, counters and deduplication while another pass runs.

    Only the selected pass emits snapshots. Terminal passes cannot be selected
    again; the initial preparation identity is not an explicitly started pass.
    Pending emissions track coalesced work until a later snapshot delivers it.
    """

    pass_id: str
    is_acceptance_pass: bool
    phase: ValidationPhase
    bytes_completed: int = 0
    total_bytes: int | None = None
    objects_verified: int = 0
    total_objects: int | None = None
    expanded_bytes_completed: int | None = None
    digest: str | None = None
    objects: dict[str, _ObjectProgress] = field(default_factory=dict)
    started: bool = False
    terminal: bool = False
    verification: bool = False
    partial_emitted: bool = False
    emission_pending: bool = False
    last_emitted: float = 0.0


@final
class _ValidationProgress:
    """Record owner-established outcomes synchronously on the invoking thread.

    One selected pass owns each snapshot's counters and per-digest deduplication.
    Distinct passes start at zero; unfinished passes can be explicitly resumed
    without losing their state. Hooks naming an unselected pass are ignored.
    Callers still perform every edge check when start_object returns False.
    No callback means no IDs, object records, clocks or progress-only scans.
    Successful completion is explicit, after required checks and cleanup.
    """

    def __init__(self, callback: ValidationProgressCallback | None) -> None:
        """Reject a non-callable before effects; allocate recording state only if enabled."""
        if callback is not None and not callable(callback):
            raise TypeError("Validation progress callback must be callable")
        self.callback = callback
        self.callback_failed = False
        self._terminal = False
        self._notifying = False
        self._cleanup_failure: BaseException | None = None
        if callback is None:
            return
        self._thread = get_ident()
        self.validation_id = uuid4().hex
        self._pass = _PassProgress(uuid4().hex, False, ValidationPhase.PREPARING)
        self._passes = {self._pass.pass_id: self._pass}

    @property
    def bytes_completed(self) -> int:
        """Absolute bytes of the selected pass, never summed across activities."""
        return self._pass.bytes_completed

    @property
    def objects_verified(self) -> int:
        """Distinct objects verified by the selected pass only."""
        return self._pass.objects_verified

    def __enter__(self) -> "_ValidationProgress":
        """Emit validation start, before any operation-owned work is attempted."""
        if self._ready():
            self._emit(ValidationScope.VALIDATION, ValidationState.STARTED)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Report cleanup-observer failure as secondary only to an actually exiting error."""
        if self._cleanup_failure is not None:
            secondary = self._cleanup_failure
            self._cleanup_failure = None
            if exc is None:
                raise secondary
            report_secondary_failure(
                exc, secondary, "Validation cleanup observer", logger=logger,
            )
        if exc is not None:
            self.fail(exc)
        return False

    def _ready(self, pass_id: str | None = None) -> bool:
        """Skip disabled/terminal/stale work; reject worker-thread or observer reentry."""
        if self.callback is None or self.callback_failed or self._terminal:
            return False
        if get_ident() != self._thread:
            raise RuntimeError("Validation recording belongs to the invoking thread")
        if self._notifying:
            raise RuntimeError("Validation observers must not reenter their recorder")
        return pass_id is None or pass_id == self._pass.pass_id

    def _snapshot(self, scope: ValidationScope, state: ValidationState) -> ValidationProgress:
        """Build a payload-free snapshot using only the active/last pass and object."""
        current = self._pass
        obj = current.objects.get(current.digest) if current.digest is not None else None
        return ValidationProgress(
            validation_id=self.validation_id, pass_id=current.pass_id,
            is_acceptance_pass=current.is_acceptance_pass, scope=scope, state=state,
            phase=current.phase, digest=current.digest,
            kind=obj.kind if obj is not None else "unknown",
            role=obj.role if obj is not None else None,
            bytes_completed=current.bytes_completed, total_bytes=current.total_bytes,
            object_bytes_completed=obj.bytes_completed if obj is not None else None,
            object_total_bytes=obj.total_bytes if obj is not None else None,
            objects_verified=current.objects_verified, total_objects=current.total_objects,
            expanded_bytes_completed=current.expanded_bytes_completed,
        )

    def _emit(self, scope: ValidationScope, state: ValidationState, *, routine: bool = False) -> None:
        """Force boundaries/first partials; coalesce later routine events to 100 ms.

        A failed or interrupted callback is disabled before unwinding and never
        reentered. Terminal validation state is recorded before calling it.
        Coalesced work remains pending until a snapshot is successfully delivered.
        """
        now = monotonic()
        if routine and self._pass.partial_emitted and now - self._pass.last_emitted < 0.1:
            self._pass.emission_pending = True
            return
        event = self._snapshot(scope, state)
        if scope is ValidationScope.VALIDATION and state in _TERMINAL:
            self._terminal = True
        self._notifying = True
        delivered = False
        try:
            if self.callback is not None:
                self.callback(event)
            delivered = True
        finally:
            self._notifying = False
            if not delivered:
                self.callback_failed = True
        self._pass.last_emitted = now
        self._pass.partial_emitted = routine
        self._pass.emission_pending = False

    def start_pass(
        self,
        phase: ValidationPhase,
        *,
        is_acceptance_pass: bool,
        pass_id: str | None = None,
        total_bytes: int | None = None,
        total_objects: int | None = None,
    ) -> str | None:
        """Start a distinct pass at zero, retaining other unfinished passes for resume.

        :param pass_id: Optional opaque owner identity; reuse is rejected, including
            any change of purpose. Omit to generate an independent identity.
        :returns: The active ID, or None when recording is disabled/terminal.
        :raises TypeError: For invalid types, notably a non-boolean purpose.
        :raises ValueError: For invalid totals, purpose or reused IDs. Existing
            unfinished IDs must be selected through resume_pass, not restarted.
        """
        if not self._ready():
            return None
        identity = uuid4().hex if pass_id is None else pass_id
        ValidationProgress(
            self.validation_id, identity, is_acceptance_pass,
            ValidationScope.PASS, ValidationState.STARTED, phase,
            total_bytes=total_bytes, total_objects=total_objects,
        )
        verification = phase in _VERIFICATION
        if not verification and (total_objects is not None or is_acceptance_pass):
            raise ValueError("Non-verification passes have unknown object totals and no acceptance purpose")
        if identity in self._passes:
            if self._passes[identity].is_acceptance_pass != is_acceptance_pass:
                raise ValueError("Validation pass purpose cannot change under one identity")
            raise ValueError("Validation pass identity has already been used")
        self._pass = _PassProgress(
            identity, is_acceptance_pass, phase,
            total_bytes=total_bytes, total_objects=total_objects,
            expanded_bytes_completed=0 if phase is ValidationPhase.DECOMPRESSING else None,
            started=True, verification=verification,
        )
        self._passes[identity] = self._pass
        self._emit(ValidationScope.PASS, ValidationState.STARTED)
        return identity

    def resume_pass(self, pass_id: str) -> None:
        """Select an unfinished pass and force its retained counts/purpose snapshot.

        Suspended object state and deduplication remain pass-local. Hooks do not
        implicitly switch passes, and terminal or unknown IDs cannot be resumed.
        """
        if not self._ready():
            return
        _identity(pass_id)
        current = self._passes.get(pass_id)
        if current is None or not current.started or current.terminal:
            raise ValueError("Only an unfinished validation pass can be resumed")
        self._pass = current
        self._emit(ValidationScope.PASS, ValidationState.ADVANCED)

    def _active_pass(self) -> None:
        """Reject work outside an explicitly started, nonterminal pass."""
        if not self._pass.started or self._pass.terminal:
            raise ValueError("Validation work requires an active pass")

    def set_phase(
        self, phase: ValidationPhase, *, primary_error: BaseException | None = None,
    ) -> None:
        """Force an activity boundary without changing the pass's purpose or counts.

        Changing byte units requires a new pass, not this method. Graph checks
        and cleanup may retain the last verification pass's counters. Cleanup is
        also allowed while unwinding decompression; expanded-byte context is
        flushed only for unreported coalesced work, then cleared so it cannot
        mask an operation error or disappear behind coalescing.

        :param primary_error: Existing cleanup primary, or the active exception
            when omitted. Applies only to CLEANING_UP. A failing cleanup observer
            is disabled immediately and reported at recorder context exit, after
            the owner's remaining cleanup. It is secondary only if an operation
            error actually exits the context; otherwise it is rethrown unchanged.
        """
        if not self._ready():
            return
        if not isinstance(phase, ValidationPhase):
            raise TypeError("Validation requires a typed phase")
        if primary_error is not None and phase is not ValidationPhase.CLEANING_UP:
            raise ValueError("A primary cleanup error requires the cleanup phase")
        if phase is self._pass.phase:
            return
        if phase not in (ValidationPhase.CHECKING_GRAPH, ValidationPhase.CLEANING_UP):
            raise ValueError("A different byte activity requires a new validation pass")
        if (
            self._pass.expanded_bytes_completed is not None
            and not self._pass.terminal and phase is not ValidationPhase.CLEANING_UP
        ):
            raise ValueError("End decompression and start a distinct activity pass")
        scope = (
            ValidationScope.PASS
            if self._pass.started and not self._pass.terminal
            else ValidationScope.VALIDATION
        )
        primary = (
            primary_error if primary_error is not None else exc_info()[1]
        ) if phase is ValidationPhase.CLEANING_UP else None
        try:
            if (
                self._pass.expanded_bytes_completed is not None
                and self._pass.emission_pending and not self._pass.terminal
            ):
                self._emit(scope, ValidationState.ADVANCED)
            self._pass.expanded_bytes_completed = None
            self._pass.phase = phase
            self._emit(scope, ValidationState.ADVANCED)
        except BaseException as secondary:
            if primary is None:
                raise
            self._cleanup_failure = secondary

    def set_totals(self, total_bytes: int | None, total_objects: int | None) -> None:
        """Publish newly trusted totals without scanning; known totals cannot change.

        Call before finishing the pass, once its exact inventory is available.
        Non-verification activities always keep total_objects unknown.
        """
        if not self._ready():
            return
        self._active_pass()
        current = self._pass
        if not current.verification and total_objects is not None:
            raise ValueError("Non-verification passes have unknown object totals")
        ValidationProgress(
            self.validation_id, current.pass_id, current.is_acceptance_pass,
            ValidationScope.PASS, ValidationState.ADVANCED, current.phase,
            bytes_completed=current.bytes_completed, total_bytes=total_bytes,
            objects_verified=current.objects_verified, total_objects=total_objects,
        )
        if (
            current.total_bytes is not None and total_bytes != current.total_bytes
            or current.total_objects is not None and total_objects != current.total_objects
        ):
            raise ValueError("Trusted validation totals cannot change within a pass")
        current.total_bytes = total_bytes
        current.total_objects = total_objects
        self._emit(ValidationScope.PASS, ValidationState.ADVANCED)

    def start_object(
        self,
        digest: str,
        *,
        kind: _Kind = "unknown",
        role: _Role | None = None,
        total_bytes: int | None = None,
        pass_id: str | None = None,
    ) -> bool:
        """Start a first-seen object; False means disabled, stale or already counted.

        The caller must still check repeated references. Only one object may
        be active at a time; retained first-role metadata is never overwritten.
        """
        if not self._ready(pass_id):
            return False
        self._active_pass()
        current = self._pass
        ValidationProgress(
            self.validation_id, current.pass_id, current.is_acceptance_pass,
            ValidationScope.OBJECT, ValidationState.STARTED, current.phase,
            digest=digest, kind=kind, role=role,
            object_bytes_completed=0, object_total_bytes=total_bytes,
        )
        if digest in current.objects:
            return False
        if current.digest is not None and not current.objects[current.digest].passed:
            raise ValueError("The active validation object has not ended")
        current.digest = digest
        current.objects[digest] = _ObjectProgress(kind, role, total_bytes)
        self._emit(ValidationScope.OBJECT, ValidationState.STARTED)
        return True

    def advance(
        self,
        bytes_completed: int,
        *,
        digest: str | None = None,
        expanded_bytes_completed: int | None = None,
        pass_id: str | None = None,
    ) -> None:
        """Record absolute accepted work, emitting exact snapshots at a bounded rate.

        :param bytes_completed: Current-object bytes when digest is supplied,
            otherwise aggregate pass bytes. Call only after successful hash/write.
        :param expanded_bytes_completed: Absolute output bytes for decompression.
        :param pass_id: Stale hooks from other passes are ignored.
        :raises ValueError: For regression, unstarted/ended objects or total overrun.
        """
        if not self._ready(pass_id):
            return
        self._active_pass()
        current = self._pass
        _count(bytes_completed, "bytes_completed")
        _count(expanded_bytes_completed, "expanded_bytes_completed", optional=True)
        if expanded_bytes_completed is not None and current.phase is not ValidationPhase.DECOMPRESSING:
            raise ValueError("Expanded bytes belong only to decompression")
        if (
            expanded_bytes_completed is not None and current.expanded_bytes_completed is not None
            and expanded_bytes_completed < current.expanded_bytes_completed
        ):
            raise ValueError("Expanded validation bytes cannot move backwards")
        obj = None
        previous = current.bytes_completed
        if digest is not None:
            if digest != current.digest or digest not in current.objects:
                raise ValueError("Validation bytes require the active object")
            obj = current.objects[digest]
            if obj.passed:
                raise ValueError("The validation object has already ended")
            previous = obj.bytes_completed
            if obj.total_bytes is not None and bytes_completed > obj.total_bytes:
                raise ValueError("Object bytes cannot exceed their trusted total")
        elif current.digest is not None and not current.objects[current.digest].passed:
            raise ValueError("Active object work must identify its digest")
        if bytes_completed < previous:
            raise ValueError("Validation bytes cannot move backwards")
        aggregate = current.bytes_completed + bytes_completed - previous
        if current.total_bytes is not None and aggregate > current.total_bytes:
            raise ValueError("Validation bytes cannot exceed their trusted total")
        if aggregate == current.bytes_completed and (
            expanded_bytes_completed is None
            or expanded_bytes_completed == current.expanded_bytes_completed
        ):
            return
        current.bytes_completed = aggregate
        if obj is not None:
            obj.bytes_completed = bytes_completed
        if expanded_bytes_completed is not None:
            current.expanded_bytes_completed = expanded_bytes_completed
        self._emit(
            ValidationScope.OBJECT if obj is not None else ValidationScope.PASS,
            ValidationState.ADVANCED, routine=True,
        )

    def finish_object(self, digest: str, *, pass_id: str | None = None) -> None:
        """Force object outcome after own-object checks; count it once in verification passes."""
        if not self._ready(pass_id):
            return
        self._active_pass()
        current = self._pass
        if digest not in current.objects:
            raise ValueError("Validation object has not started")
        obj = current.objects[digest]
        if obj.passed:
            return
        if digest != current.digest:
            raise ValueError("Only the active validation object can end")
        if current.verification:
            if current.total_objects is not None and current.objects_verified >= current.total_objects:
                raise ValueError("Verified objects cannot exceed their trusted total")
            current.objects_verified += 1
        obj.passed = True
        self._emit(ValidationScope.OBJECT, ValidationState.PASSED)

    def finish_pass(self) -> None:
        """Force pass success after its owner checks; leave validation success to the owner."""
        if not self._ready():
            return
        self._active_pass()
        if self._pass.digest is not None and not self._pass.objects[self._pass.digest].passed:
            raise ValueError("The active validation object has not ended")
        self._pass.terminal = True
        self._emit(ValidationScope.PASS, ValidationState.PASSED)

    def finish(self) -> None:
        """Force overall success once, only after owner checks and required cleanup.

        Counters describe the last pass, not accumulated work across passes.
        Calling this after a terminal notification is harmless and emits nothing.
        """
        if not self._ready():
            return
        if any(current.started and not current.terminal for current in self._passes.values()):
            raise ValueError("An unfinished validation pass has not ended")
        self._emit(ValidationScope.VALIDATION, ValidationState.PASSED)

    def fail(self, primary: BaseException) -> None:
        """Attempt one terminal notification without replacing a primary failure.

        Cancellation is notified only after invoking-thread control returns,
        outside an observer, with an enabled sink and nonterminal validation.
        Interrupted/failed sinks, prior terminal events and unavailable control
        receive no final-frame guarantee. Notification errors are secondary.
        """
        if (
            self._notifying or self.callback is None or self.callback_failed or self._terminal
            or get_ident() != self._thread
        ):
            return
        state = (
            ValidationState.CANCELLED
            if isinstance(primary, (
                KeyboardInterrupt, SystemExit, GeneratorExit, CancelledError, AsyncCancelledError,
            ))
            else ValidationState.FAILED
        )
        try:
            self._emit(ValidationScope.VALIDATION, state)
        except BaseException as secondary:  # noqa: BLE001 - preserve operation/cancellation error
            report_secondary_failure(primary, secondary, "Validation failure observer", logger=logger)
