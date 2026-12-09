"""Exercise typed validation records, exact recorder lifetimes and observer failures.

All work is synthetic and invocation-thread-local; no filesystem scans,
registry traffic, large fixtures or terminal rendering are needed.
"""

import asyncio
import dataclasses
import os
import subprocess
import sys
import threading
from concurrent.futures import CancelledError, ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from regshape.libs import validation
from regshape.libs.validation import (
    ValidationPhase as Phase,
)
from regshape.libs.validation import (
    ValidationProgress,
    _ValidationProgress,
)
from regshape.libs.validation import (
    ValidationScope as Scope,
)
from regshape.libs.validation import (
    ValidationState as State,
)

DIGEST = "sha256:" + "a" * 64
OTHER = "sha512:" + "b" * 128


def event(**changes: object) -> ValidationProgress:
    """Create an object record with trusted bounds, overriding deliberate test inputs."""
    snapshot = ValidationProgress(
        validation_id="opaque-validation", pass_id="opaque-pass",
        is_acceptance_pass=True, scope=Scope.OBJECT, state=State.ADVANCED,
        phase=Phase.HASHING, digest=DIGEST, kind="blob", role="layer",
        bytes_completed=3, total_bytes=9,
        object_bytes_completed=3, object_total_bytes=9,
        objects_verified=0, total_objects=1,
    )
    return dataclasses.replace(snapshot, **changes)


@pytest.mark.parametrize("field", [
    "bytes_completed", "total_bytes", "object_bytes_completed",
    "object_total_bytes", "objects_verified", "total_objects", "expanded_bytes_completed",
])
@pytest.mark.parametrize("value,error", [
    (True, TypeError), (False, TypeError), (1.5, TypeError), ("2", TypeError), (-1, ValueError),
])
def test_record_rejects_invalid_counts(field: str, value: object, error: type[Exception]) -> None:
    """Every count rejects booleans, non-integers and negatives before bounds checking."""
    with pytest.raises(error):
        event(**{field: value})


@pytest.mark.parametrize("changes,error", [
    ({"validation_id": ""}, ValueError),
    ({"validation_id": None}, TypeError),
    ({"pass_id": ""}, ValueError),
    ({"pass_id": 1}, TypeError),
    ({"is_acceptance_pass": 1}, TypeError),
    ({"is_acceptance_pass": None}, TypeError),
    ({"scope": "object"}, TypeError),
    ({"state": "passed"}, TypeError),
    ({"phase": "hashing"}, TypeError),
    ({"digest": None}, ValueError),
    ({"digest": "sha256:abc"}, ValueError),
    ({"digest": "sha256:" + "A" * 64}, ValueError),
    ({"digest": DIGEST + "\n"}, ValueError),
    ({"digest": "sha1:" + "a" * 40}, ValueError),
    ({"digest": 1}, ValueError),
    ({"object_bytes_completed": None}, TypeError),
    ({"kind": "layer"}, ValueError),
    ({"kind": []}, TypeError),
    ({"role": "secret-label"}, ValueError),
    ({"role": []}, TypeError),
    ({"total_bytes": 2}, ValueError),
    ({"object_total_bytes": 2}, ValueError),
    ({"objects_verified": 2}, ValueError),
    ({"expanded_bytes_completed": 1}, ValueError),
])
def test_record_rejects_invalid_identity_labels_and_bounds(
    changes: dict[str, object], error: type[Exception],
) -> None:
    """Public records require typed closed enums, full digests and trusted bounds."""
    with pytest.raises(error):
        event(**changes)


@pytest.mark.parametrize("phase", [Phase.COPYING, Phase.DECOMPRESSING, Phase.CHECKING_ARCHIVE, Phase.PREPARING])
def test_non_verification_counts_and_purpose(phase: Phase) -> None:
    """Non-verification work has zero/unknown objects and cannot claim acceptance purpose."""
    values = {"phase": phase, "is_acceptance_pass": False, "total_objects": None}
    assert event(**values).objects_verified == 0
    with pytest.raises(ValueError):
        event(**(values | {"objects_verified": 1}))
    with pytest.raises(ValueError):
        event(**(values | {"total_objects": 0}))
    with pytest.raises(ValueError):
        event(**(values | {"is_acceptance_pass": True}))
    with pytest.raises(ValueError):
        event(phase=Phase.PACKING)


def test_record_is_frozen_and_has_only_reviewed_metadata() -> None:
    """The record's exact public shape excludes payload, path, URL and error fields."""
    snapshot = event(digest=OTHER)
    assert [field.name for field in dataclasses.fields(snapshot)] == [
        "validation_id", "pass_id", "is_acceptance_pass", "scope", "state", "phase",
        "digest", "kind", "role", "bytes_completed", "total_bytes",
        "object_bytes_completed", "object_total_bytes", "objects_verified",
        "total_objects", "expanded_bytes_completed",
    ]
    with pytest.raises(dataclasses.FrozenInstanceError):
        snapshot.bytes_completed = 4
    assert event(state=State.PASSED, bytes_completed=0).state is State.PASSED


def test_no_callback_allocates_no_progress_records_ids_clocks_or_thread_hooks() -> None:
    """Disabled recording remains inert, including pass/object and exception paths."""
    with (
        patch.object(validation, "ValidationProgress", side_effect=AssertionError("record")),
        patch.object(validation, "_ObjectProgress", side_effect=AssertionError("object")),
        patch.object(validation, "_PassProgress", side_effect=AssertionError("pass")),
        patch.object(validation, "uuid4", side_effect=AssertionError("identity")),
        patch.object(validation, "monotonic", side_effect=AssertionError("clock")),
        patch.object(validation, "get_ident", side_effect=AssertionError("thread hook")),
    ):
        with _ValidationProgress(None) as recorder:
            assert recorder.start_pass(Phase.HASHING, is_acceptance_pass=True) is None
            recorder.resume_pass("not-recorded")
            assert not recorder.start_object(DIGEST)
            recorder.advance(4, digest=DIGEST)
            recorder.set_phase(Phase.CLEANING_UP)
            recorder.set_totals(4, 1)
            recorder.finish_object(DIGEST)
            recorder.finish_pass()
            recorder.finish()
            recorder.fail(KeyboardInterrupt())
        assert "_pass" not in vars(recorder)
        assert "_passes" not in vars(recorder)


def test_callback_validation_precedes_invocation_side_effects() -> None:
    """Non-callables fail before entering the operation or allocating progress identity."""
    side_effects = []
    with (
        patch.object(validation, "uuid4", side_effect=AssertionError("identity")),
        pytest.raises(TypeError),
        _ValidationProgress(42),
    ):
        side_effects.append("operation")
    assert side_effects == []


def test_absolute_counts_deduplicate_only_within_a_pass_and_keep_first_role() -> None:
    """Discovery/final/packing each start at zero; repeated edges never add object work."""
    events = []
    for passes in [
        [("opaque-a", Phase.HASHING, False), ("opaque-b", Phase.HASHING, True)],
        [("opaque-c", Phase.PACKING, False)],
    ]:
        with _ValidationProgress(events.append) as recorder:
            for pass_id, phase, acceptance in passes:
                recorder.start_pass(
                    phase, pass_id=pass_id, is_acceptance_pass=acceptance,
                    total_bytes=9, total_objects=2,
                )
                assert recorder.start_object(DIGEST, kind="blob", role="config", total_bytes=9)
                recorder.advance(3, digest=DIGEST)
                recorder.advance(9, digest=DIGEST)
                assert recorder.objects_verified == 0
                recorder.finish_object(DIGEST)
                assert not recorder.start_object(DIGEST, kind="blob", role="layer", total_bytes=9)
                recorder.finish_object(DIGEST)
                assert recorder.start_object(OTHER, total_bytes=0)
                recorder.finish_object(OTHER)
                recorder.set_phase(Phase.CHECKING_GRAPH)
                recorder.finish_pass()
            recorder.set_phase(Phase.CLEANING_UP)
            recorder.finish()
    starts = [e for e in events if e.scope is Scope.PASS and e.state is State.STARTED]
    assert [(e.bytes_completed, e.objects_verified, e.is_acceptance_pass) for e in starts] == [
        (0, 0, False), (0, 0, True), (0, 0, False),
    ]
    for pass_id in ("opaque-a", "opaque-b", "opaque-c"):
        snapshots = [e for e in events if e.pass_id == pass_id]
        assert [e.bytes_completed for e in snapshots] == sorted(e.bytes_completed for e in snapshots)
        assert [e.objects_verified for e in snapshots] == sorted(e.objects_verified for e in snapshots)
        assert {e.role for e in snapshots if e.digest == DIGEST} == {"config"}
    assert events[-1].scope is Scope.VALIDATION and events[-1].state is State.PASSED
    assert (events[-1].pass_id, events[-1].bytes_completed, events[-1].objects_verified) == ("opaque-c", 9, 2)
    assert events[-1].is_acceptance_pass is False
    results = [e for e in events if e.scope is Scope.VALIDATION and e.state is State.PASSED]
    assert len({e.validation_id for e in results}) == 2
    assert [(e.pass_id, e.bytes_completed, e.objects_verified) for e in results] == [
        ("opaque-b", 9, 2), ("opaque-c", 9, 2),
    ]


def test_known_unknown_empty_totals_and_final_counts() -> None:
    """Unknown totals stay unknown until owner inventory is trusted; zero-byte checks are explicit."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        recorder.start_object(DIGEST, total_bytes=None)
        recorder.advance(5, digest=DIGEST)
        recorder.finish_object(DIGEST)
        assert events[-1].total_bytes is None and events[-1].total_objects is None
        recorder.set_totals(5, 1)
        recorder.finish_pass()
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, total_bytes=0, total_objects=1)
        recorder.start_object(OTHER, total_bytes=0)
        assert events[-1].state is State.STARTED and events[-1].objects_verified == 0
        recorder.finish_object(OTHER)
        recorder.finish_pass()
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, total_bytes=0, total_objects=0)
        recorder.finish_pass()
        recorder.finish()
    assert (events[-1].bytes_completed, events[-1].objects_verified, events[-1].total_objects) == (0, 0, 0)


def test_copy_and_decompression_use_separate_units_not_verified_counts() -> None:
    """Copy counts bytes, decompression separates compressed/expanded bytes, neither verifies objects."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.COPYING, is_acceptance_pass=False, total_bytes=4)
        recorder.start_object(DIGEST, total_bytes=4)
        recorder.advance(4, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.set_phase(Phase.CHECKING_GRAPH)
        with pytest.raises(ValueError):
            recorder.set_totals(4, 1)
        recorder.finish_pass()
        recorder.start_pass(Phase.DECOMPRESSING, is_acceptance_pass=False)
        recorder.advance(2, expanded_bytes_completed=7)
        recorder.advance(3, expanded_bytes_completed=11)
        recorder.finish_pass()
        recorder.finish()
    assert all(e.objects_verified == 0 and e.total_objects is None for e in events)
    assert (events[-1].bytes_completed, events[-1].expanded_bytes_completed) == (3, 11)
    assert all(e.expanded_bytes_completed is None for e in events if e.phase is not Phase.DECOMPRESSING)


def test_interleaved_copy_hash_passes_retain_counts_purpose_and_deduplication() -> None:
    """Copy A/hash A/copy B/hash B resumes each pass without resetting or summing its work."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(
            Phase.COPYING, is_acceptance_pass=False, pass_id="copy", total_bytes=8,
        )
        recorder.start_object(DIGEST, kind="blob", role="config", total_bytes=3)
        recorder.advance(3, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.start_pass(
            Phase.HASHING, is_acceptance_pass=True, pass_id="hash",
            total_bytes=8, total_objects=2,
        )
        recorder.start_object(DIGEST, kind="blob", role="config", total_bytes=3)
        recorder.advance(3, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.resume_pass("copy")
        assert (events[-1].bytes_completed, events[-1].objects_verified) == (3, 0)
        assert not events[-1].is_acceptance_pass
        assert not recorder.start_object(DIGEST, role="layer")
        recorder.start_object(OTHER, total_bytes=5)
        recorder.advance(5, digest=OTHER)
        recorder.finish_object(OTHER)
        recorder.finish_pass()
        with pytest.raises(ValueError, match="unfinished"):
            recorder.finish()
        recorder.resume_pass("hash")
        assert (events[-1].bytes_completed, events[-1].objects_verified) == (3, 1)
        assert events[-1].is_acceptance_pass and events[-1].role == "config"
        assert not recorder.start_object(DIGEST, role="layer")
        recorder.start_object(OTHER, total_bytes=5)
        recorder.advance(5, digest=OTHER)
        recorder.finish_object(OTHER)
        recorder.finish_pass()
        for identity in ("copy", "hash", "unknown"):
            with pytest.raises(ValueError, match="unfinished"):
                recorder.resume_pass(identity)
        recorder.finish()
    for identity, acceptance, verified in [("copy", False, 0), ("hash", True, 2)]:
        snapshots = [e for e in events if e.pass_id == identity]
        assert len([e for e in snapshots if e.scope is Scope.PASS and e.state is State.STARTED]) == 1
        assert all(e.is_acceptance_pass is acceptance for e in snapshots)
        assert [e.bytes_completed for e in snapshots] == sorted(e.bytes_completed for e in snapshots)
        assert (snapshots[-1].bytes_completed, snapshots[-1].objects_verified) == (8, verified)
    assert (events[-1].pass_id, events[-1].bytes_completed, events[-1].objects_verified) == ("hash", 8, 2)


def test_resuming_partial_object_preserves_its_absolute_bytes_and_bounds() -> None:
    """An unfinished object's counters survive suspension without accepting delayed unselected hooks."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.COPYING, is_acceptance_pass=False, pass_id="copy")
        recorder.start_object(DIGEST, total_bytes=4)
        recorder.advance(2, digest=DIGEST)
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, pass_id="hash")
        count = len(events)
        recorder.advance(4, digest=DIGEST, pass_id="copy")
        assert len(events) == count
        recorder.finish_pass()
        recorder.resume_pass("copy")
        assert (events[-1].bytes_completed, events[-1].object_bytes_completed) == (2, 2)
        assert events[-1].object_total_bytes == 4
        with pytest.raises(ValueError):
            recorder.start_pass(Phase.COPYING, is_acceptance_pass=False, pass_id="copy")
        with pytest.raises(ValueError):
            recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, pass_id="copy")
        recorder.advance(4, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.finish_pass()
        recorder.finish()
    assert (events[-1].bytes_completed, events[-1].objects_verified) == (4, 0)


@pytest.mark.parametrize("phase", [Phase.CHECKING_GRAPH, Phase.CLEANING_UP])
@pytest.mark.parametrize("acceptance,total_objects", [(False, 0), (False, 1), (True, None)])
def test_non_verification_pass_start_rejects_verification_inputs(
    phase: Phase, acceptance: bool, total_objects: int | None,
) -> None:
    """New non-verification passes cannot claim totals or acceptance through either entry point."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        count = len(events)
        with pytest.raises(ValueError, match="Non-verification"):
            recorder.start_pass(
                phase, is_acceptance_pass=acceptance, total_objects=total_objects,
            )
        assert len(events) == count
        recorder.start_pass(phase, is_acceptance_pass=False)
        with pytest.raises(ValueError, match="Non-verification"):
            recorder.set_totals(None, 1)
        recorder.finish_pass()
        recorder.finish()
    assert (events[-1].objects_verified, events[-1].total_objects) == (0, None)


@pytest.mark.parametrize("work", ["emitted", "coalesced", "forced"])
def test_decompression_cleanup_flushes_only_unreported_work(work: str) -> None:
    """Cleanup flushes coalesced counters once, never duplicating an already delivered snapshot."""
    events = []
    primary = OSError("decompression failed")
    with (
        patch("regshape.libs.validation.monotonic", return_value=0),
        pytest.raises(OSError) as caught,
        _ValidationProgress(events.append) as recorder,
    ):
        recorder.start_pass(Phase.DECOMPRESSING, is_acceptance_pass=False)
        recorder.advance(10, expanded_bytes_completed=40)
        if work != "emitted":
            recorder.advance(20, expanded_bytes_completed=80)
        if work == "forced":
            recorder.set_totals(None, None)
        try:
            raise primary
        finally:
            recorder.set_phase(Phase.CLEANING_UP)
    assert caught.value is primary
    counts = [
        (e.bytes_completed, e.expanded_bytes_completed)
        for e in events if e.scope is Scope.PASS and e.state is State.ADVANCED
        and e.phase is Phase.DECOMPRESSING
    ]
    assert counts == ([(10, 40)] if work == "emitted" else [(10, 40), (20, 80)])
    assert events[-1].state is State.FAILED
    assert events[-1].phase is Phase.CLEANING_UP
    assert events[-1].expanded_bytes_completed is None


def test_cleanup_after_finished_decompression_clears_expanded_context() -> None:
    """A completed decompression pass allows cleanup and overall success without invalid fields."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.DECOMPRESSING, is_acceptance_pass=False)
        recorder.advance(3, expanded_bytes_completed=10)
        recorder.finish_pass()
        recorder.set_phase(Phase.CLEANING_UP)
        recorder.finish()
    assert events[-1].state is State.PASSED and events[-1].phase is Phase.CLEANING_UP
    assert (events[-1].bytes_completed, events[-1].expanded_bytes_completed) == (3, None)
    passed = [e for e in events if e.scope is Scope.PASS and e.state is State.PASSED]
    assert passed[0].expanded_bytes_completed == 10


@pytest.mark.parametrize("primary", [OSError("decompression failed"), KeyboardInterrupt()])
@pytest.mark.parametrize("observer_fails", [False, True])
@pytest.mark.parametrize("logging_fails", [False, True])
def test_cleanup_during_failed_decompression_preserves_primary(
    primary: BaseException, observer_fails: bool, logging_fails: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Even failed cleanup notification/diagnostics preserve the primary and allow required cleanup."""
    events = []
    cleanup = []

    def observe(snapshot: ValidationProgress) -> None:
        """Fail on the cleanup boundary only, not the preexisting decompression work."""
        events.append(snapshot)
        if observer_fails and snapshot.phase is Phase.CLEANING_UP:
            raise ValueError("private cleanup sink failure")

    with (
        patch.object(validation.logger, "error", side_effect=RuntimeError("diagnostic"))
        if logging_fails else caplog.at_level("ERROR"),
        pytest.raises(type(primary)) as caught,
        _ValidationProgress(observe) as recorder,
    ):
        recorder.start_pass(Phase.DECOMPRESSING, is_acceptance_pass=False)
        recorder.advance(3, expanded_bytes_completed=10)
        try:
            raise primary
        finally:
            recorder.set_phase(Phase.CLEANING_UP)
            cleanup.append("required cleanup ran")
    assert caught.value is primary
    assert cleanup == ["required cleanup ran"]
    if observer_fails:
        assert events[-1].state is State.ADVANCED and recorder.callback_failed
        if not logging_fails:
            assert "Validation cleanup observer failed (ValueError)" in caplog.text
            assert "private cleanup sink failure" not in caplog.text
    else:
        assert events[-1].state is (State.CANCELLED if isinstance(primary, KeyboardInterrupt) else State.FAILED)
    assert events[-1].phase is Phase.CLEANING_UP and events[-1].expanded_bytes_completed is None
    assert not any(e.state is State.PASSED for e in events)


def test_cleanup_observer_without_primary_propagates_unchanged() -> None:
    """A cleanup callback's sole exception is not deferred or turned into successful exit."""
    primary = OSError("cleanup observer")

    def observe(snapshot: ValidationProgress) -> None:
        """Reject only the cleanup phase boundary."""
        if snapshot.phase is Phase.CLEANING_UP:
            raise primary

    with pytest.raises(OSError) as caught, _ValidationProgress(observe) as recorder:
        recorder.set_phase(Phase.CLEANING_UP)
    assert caught.value is primary and recorder.callback_failed


def test_explicit_cleanup_primary_is_reported_after_owner_cleanup(caplog: pytest.LogCaptureFixture) -> None:
    """Owners can supply their existing error outside its handler without interrupting cleanup."""
    primary = OSError("operation")
    cleanup = []

    def observe(snapshot: ValidationProgress) -> None:
        """Fail only after a primary error already exists."""
        if snapshot.phase is Phase.CLEANING_UP:
            raise ValueError("sink")

    with (
        caplog.at_level("ERROR"),
        pytest.raises(OSError) as caught,
        _ValidationProgress(observe) as recorder,
    ):
        recorder.set_phase(Phase.CLEANING_UP, primary_error=primary)
        assert not caplog.records
        cleanup.append("done")
        raise primary
    assert caught.value is primary and cleanup == ["done"]
    assert "Validation cleanup observer failed (ValueError)" in caplog.text


@pytest.mark.parametrize("explicit_primary", [False, True])
def test_handled_caller_exception_does_not_swallow_sole_cleanup_failure(explicit_primary: bool) -> None:
    """A handled caller error is not an escaping operation primary; the observer error must escape."""
    observer_error = OSError("cleanup observer")
    cleanup = []
    events = []

    def observe(snapshot: ValidationProgress) -> None:
        """Fail only at cleanup after otherwise successful verification."""
        events.append(snapshot)
        if snapshot.phase is Phase.CLEANING_UP:
            raise observer_error

    try:
        raise LookupError("unrelated caller handler")
    except LookupError as handled:
        with pytest.raises(OSError) as caught, _ValidationProgress(observe) as recorder:
            recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
            recorder.finish_pass()
            recorder.set_phase(
                Phase.CLEANING_UP, primary_error=handled if explicit_primary else None,
            )
            cleanup.append("owner cleanup ran")
            recorder.finish()
    assert caught.value is observer_error and cleanup == ["owner cleanup ran"]
    assert recorder.callback_failed
    assert not any(e.scope is Scope.VALIDATION and e.state is State.PASSED for e in events)


def test_first_partial_and_forced_boundaries_bypass_100ms_coalescing() -> None:
    """First partial is immediate; later routine updates wait 100 ms without losing exact work."""
    events = []
    with (
        patch.object(validation, "monotonic", return_value=0.0) as clock,
        _ValidationProgress(events.append) as recorder,
    ):
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        recorder.start_object(DIGEST)
        recorder.advance(1, digest=DIGEST)
        assert events[-1].object_bytes_completed == 1
        recorder.advance(2, digest=DIGEST)
        clock.return_value = 0.099
        recorder.advance(3, digest=DIGEST)
        assert events[-1].object_bytes_completed == 1
        clock.return_value = 0.1
        recorder.advance(4, digest=DIGEST)
        assert events[-1].object_bytes_completed == 4
        clock.return_value = 0.101
        recorder.advance(5, digest=DIGEST)
        recorder.finish_object(DIGEST)
        assert events[-1].object_bytes_completed == 5
        recorder.start_object(OTHER)
        recorder.advance(1, digest=OTHER)
        assert events[-1].object_bytes_completed == 1
        recorder.finish_object(OTHER)
        recorder.set_phase(Phase.CHECKING_GRAPH)
        recorder.finish_pass()
        recorder.set_phase(Phase.CLEANING_UP)
        recorder.finish()
    partials = [e.object_bytes_completed for e in events if e.scope is Scope.OBJECT and e.state is State.ADVANCED]
    assert partials == [1, 4, 1]
    assert events[-1].bytes_completed == 6
    assert [e.phase for e in events[-4:]] == [
        Phase.CHECKING_GRAPH, Phase.CHECKING_GRAPH, Phase.CLEANING_UP, Phase.CLEANING_UP,
    ]


def test_invalid_updates_do_not_mutate_valid_counts_or_notify() -> None:
    """Regressions/overruns and invalid totals fail explicitly, preserving the last good state."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, total_bytes=4, total_objects=1)
        recorder.start_object(DIGEST, total_bytes=3)
        recorder.advance(2, digest=DIGEST)
        for value in (1, 4, True):
            with pytest.raises((TypeError, ValueError)):
                recorder.advance(value, digest=DIGEST)
        with pytest.raises(ValueError):
            recorder.set_totals(1, 1)
        with pytest.raises(ValueError):
            recorder.set_totals(5, 1)
        assert recorder.bytes_completed == 2 and events[-1].bytes_completed == 2
        recorder.advance(3, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.start_object(OTHER)
        with pytest.raises(ValueError):
            recorder.advance(2, digest=OTHER)
        with pytest.raises(ValueError):
            recorder.finish_object(OTHER)
        assert recorder.bytes_completed == 3 and recorder.objects_verified == 1


def test_pass_purpose_is_required_stable_and_not_derived_from_id_or_phase() -> None:
    """Opaque hashing passes can have opposite purpose; IDs cannot be repurposed or reopened."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        with pytest.raises(TypeError):
            recorder.start_pass(Phase.HASHING)
        with pytest.raises(TypeError):
            recorder.start_pass(Phase.HASHING, is_acceptance_pass=1)
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=False, pass_id="not-a-purpose")
        recorder.finish_pass()
        for marker in (True, False):
            with pytest.raises(ValueError):
                recorder.start_pass(Phase.HASHING, is_acceptance_pass=marker, pass_id="not-a-purpose")
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True, pass_id="also-not-a-purpose")
        recorder.finish_pass()
        recorder.finish()
    purposes = {e.pass_id: e.is_acceptance_pass for e in events}
    assert purposes["not-a-purpose"] is False and purposes["also-not-a-purpose"] is True
    assert events[-1].is_acceptance_pass is True


def test_stale_hooks_do_not_corrupt_active_pass_or_reopen_terminal_validation() -> None:
    """A previous pass's delayed hooks are ignored; validation terminal notifications are once-only."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        old = recorder.start_pass(Phase.HASHING, is_acceptance_pass=False)
        recorder.finish_pass()
        current = recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        count = len(events)
        assert not recorder.start_object(DIGEST, pass_id=old)
        recorder.advance(99, digest=DIGEST, pass_id=old)
        recorder.finish_object(DIGEST, pass_id=old)
        assert len(events) == count and recorder.bytes_completed == 0
        recorder.finish_pass()
        recorder.finish()
        count = len(events)
        recorder.finish()
        recorder.fail(KeyboardInterrupt())
        recorder.advance(99, pass_id=current)
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        assert len(events) == count
    assert events[-1].state is State.PASSED


@pytest.mark.parametrize("primary", [
    ValueError("operation-private-text"), KeyboardInterrupt(), SystemExit(4),
    GeneratorExit(), CancelledError(), asyncio.CancelledError(),
])
def test_operation_and_cancellation_errors_keep_identity_and_notify_once(primary: BaseException) -> None:
    """An eligible invoking-thread exit emits one terminal result and preserves the exact primary."""
    events = []
    recorder = _ValidationProgress(events.append)
    with pytest.raises(type(primary)) as caught, recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        raise primary
    assert caught.value is primary
    expected = State.FAILED if type(primary) is ValueError else State.CANCELLED
    assert events[-1].scope is Scope.VALIDATION and events[-1].state is expected
    count = len(events)
    recorder.fail(primary)
    assert len(events) == count


@pytest.mark.parametrize("primary", [RuntimeError("private-observer-text"), KeyboardInterrupt(), SystemExit(3)])
@pytest.mark.parametrize("boundary", ["start", "partial", "object", "pass", "final"])
def test_sole_observer_error_is_never_reentered_or_wrapped(primary: BaseException, boundary: str) -> None:
    """Failed or interrupted callbacks propagate unchanged even on forced/final boundaries."""
    events = []

    def observe(snapshot: ValidationProgress) -> None:
        """Fail at the chosen boundary, retaining prior successful observations."""
        events.append(snapshot)
        matches = {
            "start": snapshot.scope is Scope.VALIDATION and snapshot.state is State.STARTED,
            "partial": snapshot.scope is Scope.OBJECT and snapshot.state is State.ADVANCED,
            "object": snapshot.scope is Scope.OBJECT and snapshot.state is State.PASSED,
            "pass": snapshot.scope is Scope.PASS and snapshot.state is State.PASSED,
            "final": snapshot.scope is Scope.VALIDATION and snapshot.state is State.PASSED,
        }
        if matches[boundary]:
            raise primary

    recorder = _ValidationProgress(observe)
    with pytest.raises(type(primary)) as caught, recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        recorder.start_object(DIGEST)
        recorder.advance(2, digest=DIGEST)
        recorder.finish_object(DIGEST)
        recorder.finish_pass()
        recorder.finish()
    assert caught.value is primary and recorder.callback_failed
    count = len(events)
    recorder.fail(KeyboardInterrupt())
    recorder.advance(3, digest=DIGEST)
    assert len(events) == count
    assert not any(e.state in (State.FAILED, State.CANCELLED) for e in events)


@pytest.mark.parametrize("primary", [ValueError("private-primary"), KeyboardInterrupt()])
@pytest.mark.parametrize("logging_fails", [False, True])
def test_failure_notification_errors_are_secondary_and_redacted(
    primary: BaseException, logging_fails: bool, caplog: pytest.LogCaptureFixture,
) -> None:
    """The shared helper reports only secondary type; even a logging failure preserves the primary."""
    events = []

    def observe(snapshot: ValidationProgress) -> None:
        """Reject only the terminal notification for the already-active failure."""
        events.append(snapshot)
        if snapshot.state in (State.FAILED, State.CANCELLED):
            raise OSError("private-sink-text")

    recorder = _ValidationProgress(observe)
    with (
        patch.object(validation.logger, "error", side_effect=RuntimeError("diagnostic"))
        if logging_fails else caplog.at_level("ERROR"),
        pytest.raises(type(primary)) as caught,
        recorder,
    ):
        raise primary
    assert caught.value is primary and recorder.callback_failed
    assert len(events) == 2
    if not logging_fails:
        assert "OSError" in caplog.text
        assert "private-primary" not in caplog.text and "private-sink-text" not in caplog.text


def test_pass_success_does_not_preempt_validation_cleanup_failure() -> None:
    """A passed graph remains distinct from overall validation and required cleanup."""
    events = []
    primary = OSError("cleanup")
    with pytest.raises(OSError) as caught, _ValidationProgress(events.append) as recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        recorder.finish_pass()
        recorder.set_phase(Phase.CLEANING_UP)
        raise primary
    assert caught.value is primary
    assert any(e.scope is Scope.PASS and e.state is State.PASSED for e in events)
    assert not any(e.scope is Scope.VALIDATION and e.state is State.PASSED for e in events)
    assert events[-1].state is State.FAILED and events[-1].is_acceptance_pass


def test_callbacks_stay_on_invoking_thread_and_blocked_work_has_no_synthetic_final() -> None:
    """Worker hooks fail explicitly; no notification appears while invocation control is blocked."""
    events = []
    callback_threads = []
    entered = threading.Event()
    release = threading.Event()

    def observe(snapshot: ValidationProgress) -> None:
        """Capture the real delivery thread without any asynchronous rendering."""
        events.append(snapshot)
        callback_threads.append(threading.get_ident())

    def blocked() -> None:
        """Hold the invoking thread in existing work until the controlling test releases it."""
        with _ValidationProgress(observe):
            entered.set()
            assert release.wait(5)
            raise KeyboardInterrupt()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(blocked)
        assert entered.wait(5)
        assert len(events) == 1 and events[0].state is State.STARTED
        release.set()
        with pytest.raises(KeyboardInterrupt):
            future.result(timeout=5)
    assert events[-1].state is State.CANCELLED
    assert len(set(callback_threads)) == 1 and callback_threads[0] != threading.get_ident()
    with _ValidationProgress(events.append) as recorder, ThreadPoolExecutor(max_workers=1) as pool:
        with pytest.raises(RuntimeError, match="invoking thread"):
            pool.submit(recorder.advance, 1).result(timeout=5)
        count = len(events)
        pool.submit(recorder.fail, KeyboardInterrupt()).result(timeout=5)
        assert len(events) == count


def test_observer_reentry_is_rejected_without_recursive_notification() -> None:
    """A callback cannot recursively mutate the recorder or trigger its own cancellation frame."""
    events = []

    def observe(snapshot: ValidationProgress) -> None:
        """Try to reenter once the recorder has become available to the callback."""
        events.append(snapshot)
        if snapshot.scope is Scope.PASS:
            recorder.fail(KeyboardInterrupt())
            recorder.advance(1)

    with pytest.raises(RuntimeError, match="reenter"), _ValidationProgress(observe) as recorder:
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
    assert len(events) == 2 and recorder.callback_failed


def test_unfinished_and_ended_lifetimes_reject_new_work() -> None:
    """Only explicit owner completion ends a pass/object; ended lifetimes cannot receive work."""
    events = []
    with _ValidationProgress(events.append) as recorder:
        with pytest.raises(ValueError):
            recorder.advance(1)
        recorder.start_pass(Phase.HASHING, is_acceptance_pass=True)
        recorder.start_object(DIGEST, total_bytes=1)
        recorder.advance(1, digest=DIGEST)
        assert events[-1].state is State.ADVANCED and events[-1].objects_verified == 0
        with pytest.raises(ValueError):
            recorder.start_object(OTHER)
        with pytest.raises(ValueError):
            recorder.finish_pass()
        with pytest.raises(ValueError):
            recorder.finish()
        recorder.finish_object(DIGEST)
        with pytest.raises(ValueError):
            recorder.advance(1, digest=DIGEST)
        recorder.finish_pass()
        with pytest.raises(ValueError):
            recorder.advance(2)
    assert not any(e.scope is Scope.VALIDATION and e.state is State.PASSED for e in events)


@pytest.mark.parametrize("terminal", [State.PASSED, State.FAILED])
def test_prior_terminal_validation_skips_later_cancellation(terminal: State) -> None:
    """A later interrupt preserves its identity without notifying an already-terminal scope."""
    events = []
    primary = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt) as caught, _ValidationProgress(events.append) as recorder:
        if terminal is State.PASSED:
            recorder.finish()
        else:
            recorder.fail(ValueError("earlier"))
        count = len(events)
        raise primary
    assert caught.value is primary and len(events) == count
    assert events[-1].state is terminal


def test_fresh_validation_import_needs_only_standard_library() -> None:
    """Block third-party/domain/CLI imports in a clean process before loading the public API."""
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    if "SystemRoot" in os.environ:
        env["SystemRoot"] = os.environ["SystemRoot"]
    script = """
import importlib.abc
import importlib.machinery
from pathlib import Path
import sys
import sysconfig

stdlib = Path(sysconfig.get_path('stdlib')).resolve()

class ForbidDependencies(importlib.abc.MetaPathFinder):
    \"\"\"Reject every non-standard dependency except the lightweight library modules.\"\"\"

    def find_spec(self, fullname, path=None, target=None):
        \"\"\"Fail before importing a transport, graph, archive, CLI or third-party module.\"\"\"
        root = fullname.split('.')[0]
        if root == 'regshape':
            if fullname not in {
                'regshape', 'regshape.libs', 'regshape.libs.validation', 'regshape.libs._logging',
            }:
                raise AssertionError(fullname)
        elif root not in sys.stdlib_module_names and root not in sys.builtin_module_names:
            spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            if spec is None:
                return None
            if spec.origin is None:
                raise AssertionError(fullname)
            origin = Path(spec.origin).resolve()
            if not origin.is_relative_to(stdlib) or 'site-packages' in origin.parts:
                raise AssertionError(fullname)

sys.meta_path.insert(0, ForbidDependencies())
try:
    import regshape.libs.artifacts
except AssertionError:
    pass
else:
    raise AssertionError('domain dependency guard is not active')
from regshape.libs.validation import ValidationProgress, ValidationProgressCallback
assert 'requests' not in sys.modules and 'click' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-S", "-c", script],
        env=env, check=False, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
