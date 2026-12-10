"""Verify real SDK work, rendered observations and W7 measurement gates together.

Focused modules own individual integrity/cancellation faults. These tests cover
observer-mode I/O equivalence and a frozen real hash with offscreen receipts.
Only bounded synthetic content, native temporary storage and loopback are used.
"""

from __future__ import annotations

import json
import os
import threading
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from regshape.cli.progress import ProgressDisplay
from regshape.libs.artifacts import pull_artifact
from regshape.libs.artifacts.storage import CHUNK_SIZE, SafeDirectory
from regshape.libs.blobs import DownloadOptions
from regshape.libs.transport import RegistryClient
from regshape.libs.validation import (
    ValidationPhase,
    ValidationProgress,
    ValidationScope,
    ValidationState,
)
from regshape.tests import benchmark_validation_progress as profiling
from regshape.tests.artifact_fixtures import Registry, address, document, edge
from regshape.tests.benchmark_validation_progress import (
    PAIRED_CASES,
    paired_gate,
    sample,
    work_signature,
)
from regshape.tests.test_blob_batch import _client
from regshape.tests.test_manifest_cli_progress import (
    reset_telemetry as reset_telemetry,  # noqa: PLC0414 - isolate shared telemetry
)
from regshape.tests.test_progress_display import Terminal

NATIVE = pytest.mark.skipif(os.name == "nt", reason="Native artifact storage requires POSIX")


@NATIVE
@pytest.mark.parametrize("case", PAIRED_CASES)
@pytest.mark.parametrize("shape", ["chunk-boundary", "shared"])
def test_observer_modes_preserve_real_work(
    case: str, shape: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Work stays identical even when observer modes cross different coalescing intervals."""
    measurements = []
    for mode in ("none", "no-op", "rendered"):
        clock = count(step=1.0) if mode == "rendered" else count(step=0.0)
        with monkeypatch.context() as timing:
            timing.setattr("regshape.libs.validation.monotonic", clock.__next__)
            measurements.append(sample(case, shape, observer=mode))
    assert all(value["cleanup_verified"] for value in measurements)
    assert all(work_signature(value) == work_signature(measurements[0]) for value in measurements)
    disabled, noop, rendered = measurements
    assert disabled["validation_callback_count"] == disabled["rendered_frames"] == 0
    if case == "directory-publication":
        assert not noop["validation_observer_applicable"]
        assert noop["validation_callback_count"] == rendered["validation_callback_count"] == 0
    else:
        assert noop["validation_callback_count"] > 0
        assert rendered["validation_callback_count"] > 0
        assert noop["rendered_frames"] == 0
        assert rendered["rendered_frames"] > 0
        assert rendered["rendered_characters"] > 0


@pytest.mark.parametrize("ratio,status", [
    (1.04, "passed"), (1.05, "passed"), (1.050001, "over-budget"), (1.06, "over-budget"),
])
def test_paired_gate_enforces_fixed_budget(ratio: float, status: str) -> None:
    """All pairs contribute to the exact median-ratio gate, including floating-point boundaries."""
    result = paired_gate([{"none": 1.0, "no-op": ratio} for _ in range(7)])
    assert result["status"] == status
    assert result["no_op_overhead_percent"] == pytest.approx(100 * (ratio - 1))


def test_paired_gate_keeps_uncertain_or_missing_evidence_pending() -> None:
    """A favorable median is insufficient when the retained paired distribution is noisy."""
    pairs = [{"none": 1.0, "no-op": value} for value in (0.8, 0.9, 0.99, 1.0, 1.01, 1.2, 1.3)]
    result = paired_gate(pairs)
    assert result["no_op_overhead_percent"] == 0
    assert result["status"] == "inconclusive"
    with pytest.raises(ValueError, match="seven"):
        paired_gate(pairs[:6])
    with pytest.raises(ValueError, match="positive"):
        paired_gate([{"none": 0.0, "no-op": 1.0}] * 7)


@NATIVE
def test_timing_samples_exclude_tracing_and_io_probes() -> None:
    """The overhead denominator/numerator never contain W1 instrumentation or traced allocations."""
    with (
        patch("regshape.tests.benchmark_validation_progress.Meter.observe", side_effect=AssertionError("probe")),
        patch("tracemalloc.start", side_effect=AssertionError("trace")),
    ):
        measured = sample("directory-snapshot", "chunk-boundary", observer="no-op", probes=False)
    assert measured["observed"] == {} and measured["spans"] == []
    assert measured["peak_python_traced_bytes"] is None
    assert measured["validation_callback_count"] is None
    assert measured["wall_seconds"] > 0 and measured["process_cpu_seconds"] > 0


def test_unknown_observer_diagnostic_lists_value_and_supported_modes() -> None:
    """Direct helper failures identify the rejected mode and actionable alternatives."""
    with pytest.raises(ValueError, match="typo") as caught:
        with profiling.observer_scope("typo", counted=False):
            pytest.fail("An unsupported observer entered its resource scope")
    assert all(mode in str(caught.value) for mode in profiling.OBSERVERS)


@NATIVE
def test_rendered_metrics_include_observer_teardown(monkeypatch: pytest.MonkeyPatch) -> None:
    """Final display time, traced allocations, output counts and I/O share the same boundary."""
    original = ProgressDisplay.__exit__
    clocks = [0.0, 0.0]
    finished = False
    io_calls = 0

    def finish(display: ProgressDisplay, *args):
        """Charge controlled teardown-only time and memory before the actual final draw."""
        nonlocal finished
        assert tracemalloc.is_tracing()
        allocation = bytearray(2 * 1024 * 1024)
        clocks[0] += 3.0
        clocks[1] += 2.0
        result = original(display, *args)
        display.stream.write("final diagnostic")
        assert len(allocation) == 2 * 1024 * 1024
        finished = True
        return result

    def disk_io() -> dict[str, int]:
        """Require post-operation I/O collection to occur after display finalization."""
        nonlocal io_calls
        io_calls += 1
        if io_calls == 2:
            assert finished
        return {"read_bytes": 0, "write_bytes": int(finished)}

    monkeypatch.setattr(ProgressDisplay, "__exit__", finish)
    monkeypatch.setattr(profiling, "physical_io", disk_io)
    monkeypatch.setattr(profiling, "time", SimpleNamespace(
        perf_counter=lambda: clocks[0], process_time=lambda: clocks[1],
        perf_counter_ns=lambda: int(clocks[0] * 1e9),
        process_time_ns=lambda: int(clocks[1] * 1e9),
    ))
    result = sample("directory-snapshot", "chunk-boundary", observer="rendered")
    assert result["wall_seconds"] == 3.0 and result["process_cpu_seconds"] == 2.0
    assert result["peak_python_traced_bytes"] >= 2 * 1024 * 1024
    assert result["rendered_frames"] > 0 and result["rendered_characters"] > 0
    assert result["kernel_storage_io_bytes"]["write_bytes"] == 1


@NATIVE
@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("changed", [False, True])
def test_reports_capture_identity_before_workers_outside_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paired: bool, changed: bool,
) -> None:
    """Both CLI modes retain pre-run provenance and invalidate changed-source data from any cwd."""
    monkeypatch.chdir(tmp_path)
    snapshots = []
    fingerprint = {"driver": "initial"}

    def hashes() -> dict[str, str]:
        """Return synthetic source digests and record whether a worker already changed them."""
        snapshots.append(dict(fingerprint))
        return dict(fingerprint)

    def worker(command: list[str]) -> str:
        """Return bounded synthetic timings while simulating source edits after capture."""
        assert snapshots, "Sampling began without source provenance"
        if changed:
            fingerprint["driver"] = "changed"
        if "--timing" in command:
            repetitions = int(command[command.index("--repetitions") + 1])
            return json.dumps([{"wall_seconds": 1.0} for _ in range(repetitions)])
        return json.dumps({"observed": {}})

    output = tmp_path / "report.json"
    args = ["profiling", "--output", str(output), "--samples", "7" if paired else "1"]
    if paired:
        args.append("--paired")
    monkeypatch.setattr(profiling, "SHAPES", {"chunk-boundary": 65_537})
    monkeypatch.setattr(profiling, "CASES", ("directory-publication",))
    monkeypatch.setattr(profiling, "PAIRED_CASES", ("directory-publication",))
    monkeypatch.setattr(profiling, "source_identity", hashes)
    monkeypatch.setattr(profiling, "_run_sample", worker)
    monkeypatch.setattr("sys.argv", args)
    if changed:
        with pytest.raises(SystemExit) as caught:
            profiling.main()
        assert caught.value.code == 1
    else:
        profiling.main()
    result = json.loads(output.read_text())
    assert result["source_sha256"] == {"driver": "initial"}
    assert result["final_candidate"]["source_sha256"] == fingerprint
    assert result["source_consistent"] is not changed
    assert len(result["candidate_revision"]) == 40
    assert snapshots[0] == {"driver": "initial"} and len(snapshots) == 2
    if paired:
        assert result["gates"][0]["status"] == ("source-changed" if changed else "passed")
        for group in result["timing_samples"]:
            assert group["repetitions"] == len(group["repetition_samples"]) == 5
            assert ",".join(group["order"]) in result["protocol"]["pair_order"]


@NATIVE
@pytest.mark.parametrize("monochrome", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_real_paused_hash_freezes_short_viewport_without_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, monochrome: bool, cancel: bool,
) -> None:
    """A late incremental hash stays visible over prior accepted history, without invented progress."""
    if monochrome:
        monkeypatch.setenv("NO_COLOR", "1")
    else:
        monkeypatch.delenv("NO_COLOR", raising=False)
    small = [str(index).encode().ljust(8, b"x") for index in range(119)]
    content = b"z" * (3 * CHUNK_SIZE + 1)
    root = document(config=edge(b""), layers=[*(edge(raw) for raw in small), edge(content)])
    objects = {address(raw): raw for raw in (root, b"", *small, content)}
    registry = Registry(root, objects)
    paused, release = threading.Event(), threading.Event()
    events: list[ValidationProgress] = []
    terminal = Terminal()
    now = [0.0]
    original = SafeDirectory.read_file
    failure = KeyboardInterrupt("paused real hash")
    destination = tmp_path / "out"

    def observe(event: ValidationProgress) -> None:
        """Forward actual SDK facts; a fake clock makes partial redraws deterministic."""
        events.append(event)
        now[0] += 0.2
        display.observe_validation(event)

    def read_file(directory: SafeDirectory, name: str):
        """Pause the second hash read, not receipt/copy, after an actual partial observation."""
        handle = original(directory, name)
        if (
            name == address(content).split(":")[1] and events
            and events[-1].phase is ValidationPhase.HASHING and events[-1].is_acceptance_pass
        ):
            read = handle.file.read
            calls = 0

            def read_chunk(size: int = -1) -> bytes:
                """Return real bytes unless the controlled second read is awaiting release."""
                nonlocal calls
                calls += 1
                if calls == 2:
                    paused.set()
                    assert release.wait(10), "Paused fixture was not released"
                    if cancel:
                        raise failure
                return read(size)

            monkeypatch.setattr(handle.file, "read", read_chunk)
        return handle

    def pull() -> None:
        """Run production SDK/renderer on one invoking thread and propagate exact failures."""
        with display:
            pull_artifact(
                _client(), "repo", "moving", destination,
                download_options=DownloadOptions(concurrency=3),
                progress_callback=display.observe, validation_callback=observe,
            )

    display = ProgressDisplay(
        stream=terminal, validation=True, single_row=True, columns=lambda: 160, clock=lambda: now[0],
        total_blobs=None,
    )
    with (
        patch.object(ProgressDisplay, "_terminal_rows", return_value=5),
        patch.object(RegistryClient, "get", side_effect=registry.get),
        patch.object(SafeDirectory, "read_file", read_file),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        future = pool.submit(pull)
        try:
            assert paused.wait(10), "Hash never reached its real second read"
            frozen = list(events), terminal.getvalue(), list(terminal.rows)
            assert not release.wait(0.2)
            assert (events, terminal.getvalue(), terminal.rows) == frozen
            assert not destination.exists()
            assert not future.done()
            assert events[-1].digest == address(content)
            count = events[-1].object_bytes_completed
            assert count is not None and 0 < count < len(content)
            visible = [row for row in terminal.rows[-5:] if row]
            assert any(row.endswith("Validating") for row in visible)
            assert "Validation passed" not in "\n".join(visible)
            assert not any(
                event.scope is ValidationScope.VALIDATION and event.state is ValidationState.PASSED
                for event in events
            )
            assert len(display._indices) == len(objects)
            accepted = [
                event for event in events if event.scope is ValidationScope.OBJECT
                and event.is_acceptance_pass and event.state is ValidationState.PASSED
            ]
            assert len(accepted) >= 119
            assert len([row for row in terminal.rows if row.endswith("Completed")]) == len(accepted)
            assert ("\x1b[93m" in terminal.getvalue()) != monochrome
        finally:
            release.set()
        if cancel:
            with pytest.raises(KeyboardInterrupt) as caught:
                future.result(timeout=10)
            assert caught.value is failure
            assert events[-1].state is ValidationState.CANCELLED
            assert not destination.exists()
        else:
            future.result(timeout=10)
            assert destination.is_dir()
            assert events[-1].state is ValidationState.PASSED
    assert {path.name for path in tmp_path.iterdir()} == (set() if cancel else {"out"})
