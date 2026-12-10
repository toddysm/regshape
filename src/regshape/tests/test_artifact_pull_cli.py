"""Actual artifact command/library/client flows using synthetic HTTP and safe temporary files.

The shared terminal emulator checks visible frames, not control-character counts.
Only HTTP/credential boundaries and terminal/file fault sinks are substituted;
native filesystem functionality is skipped on unsupported hosts, whose fail-closed
command guards remain executable.
"""

import base64
import errno
import io
import json
import logging
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from itertools import product
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import pytest
import requests
from click.testing import CliRunner, Result

from regshape.cli.main import regshape
from regshape.cli.progress import ProgressDisplay
from regshape.libs.artifacts import (
    ArtifactFormat,
    ArtifactLimits,
    ArtifactPhase,
    ArtifactProgress,
    preflight_artifact_pull,
    pull_artifact,
    snapshot_layout,
)
from regshape.libs.artifacts.graph import OCI_INDEX, OCI_MANIFEST
from regshape.libs.artifacts.native import NativeFilesystem
from regshape.libs.artifacts.storage import ContentStore, SafeDirectory, SafeFile
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions, DownloadStats, DownloadStatus
from regshape.libs.errors import ArtifactError
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.libs.transport.download import _DownloadAdapter
from regshape.libs.validation import ValidationPhase, ValidationProgress, ValidationScope, ValidationState
from regshape.tests.artifact_fixtures import (
    StreamResponse,
    address,
    document,
    edge,
    nested_registry,
)
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414 - minimum Click fixture
from regshape.tests.test_artifact_push import ObjectRegistry, _graph
from regshape.tests.test_auth_challenge_origin import (
    BASE,
    CDN,
    TOKEN_ORIGIN,
    WireAdapter,
    WireResponse,
    challenge,
)
from regshape.tests.test_auth_challenge_origin import (
    wire as wire,  # noqa: PLC0414 - real Requests redirect machinery, no sockets
)
from regshape.tests.test_manifest_cli_progress import (
    Console,
    Frames,
)
from regshape.tests.test_manifest_cli_progress import (
    reset_telemetry as reset_telemetry,  # noqa: PLC0414 - isolate shared telemetry
)
from regshape.tests.test_progress_display import _validation

_NATIVE = pytest.mark.skipif(
    sys.platform not in ("linux", "darwin"),
    reason="Artifact publication requires Linux/Darwin native safe storage",
)
_LIMITS = (
    "--max-manifest-bytes", "--max-objects", "--max-depth",
    "--max-total-bytes", "--max-archive-bytes", "--max-archive-input-bytes",
)
_SOURCE = "registry.example/source:moving"


@pytest.mark.parametrize("options", [
    ["--sequential", "--concurrency", "4"],
    ["--sequential", "--ranges-per-blob", "1"],
    ["--legacy-transport", "--sequential"],
    ["--legacy-transport", "--download-retries", "0"],
    ["--legacy-transport", "--scratch-dir", "."],
    ["--concurrency", "1", "--ranges-per-blob", "2"],
    ["--download-retries", "11"],
    ["--range-size", "65535"],
])
def test_download_controls_reject_before_filesystem_or_credentials(runner, tmp_path, options):
    """Conflicting/invalid download policy cannot probe storage or create a credential client."""
    with (
        patch("regshape.cli.artifact.preflight_artifact_pull") as preflight,
        patch("regshape.cli.artifact.RegistryClient") as client,
    ):
        result = runner.invoke(regshape, [
            "artifact", "pull", "-a", _SOURCE, "-o", str(tmp_path / "out"), *options,
        ])
    assert result.exit_code == 2, result.exception
    preflight.assert_not_called()
    client.assert_not_called()
    assert not list(tmp_path.iterdir())


@_NATIVE
@pytest.mark.parametrize("option", ["--sequential", "--legacy-transport"])
def test_serial_cli_backends_retain_output_and_bypass_parallel_planning(runner, tmp_path, option):
    """Both serial policies remain usable, while only genuine legacy bypasses the owned pool."""
    root, objects = _graph("simple", "sha256")
    registry = ObjectRegistry(root, objects)
    console = ArtifactConsole(shared=False)
    with (
        patch("regshape.libs.artifacts.operations.plan_graph") as planning,
        patch("regshape.libs.transport.download._DownloadAdapter", wraps=_DownloadAdapter) as pool,
    ):
        result, _ = _invoke(runner, console, registry, tmp_path / "out", [option, "--json"])
    assert result.exit_code == 0, result.exception
    assert json.loads(console.out.text)["blobs"] == 2
    planning.assert_not_called()
    assert pool.call_count == int(option == "--sequential")


@_NATIVE
@pytest.mark.parametrize("options", [[], ["--sequential"], ["--legacy-transport"]])
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_command_validation_prints_one_lifecycle_row_per_identity(
    runner: CliRunner, tmp_path: Path, options: list[str], output_format: str,
) -> None:
    """All backends update one identity through receipt/acceptance and print exactly one final row."""
    _, root, objects = nested_registry()
    console, registry = ArtifactConsole(shared=False, width=220), ObjectRegistry(root, objects)
    console.out.interactive = False
    with patch.object(
        ProgressDisplay, "observe_validation", autospec=True,
        side_effect=ProgressDisplay.observe_validation,
    ) as observe:
        result, _ = _invoke(
            runner, console, registry, tmp_path / "out", [*options, "--format", output_format],
        )
    assert result.exit_code == 0, result.exception
    events = [call.args[1] for call in observe.call_args_list]
    assert events and events[-1].state is ValidationState.PASSED
    accepted = [event for event in events if event.scope is ValidationScope.OBJECT
                and event.is_acceptance_pass and event.state is ValidationState.PASSED]
    assert {event.digest for event in accepted} == objects.keys()
    completed = _rows(console, status="Completed")
    assert len(completed) == len(objects)
    assert _rows(console) == completed and not _rows(console, status="Downloaded")
    for kind in ("Index", "Manifest", "Blob"):
        ordinals = [int(row.split()[1]) for row in completed if row.startswith(kind)]
        assert ordinals == sorted(ordinals)
    assert any("Downloaded" in row for frame in console.terminal.frames for row in frame)
    assert any("Validating" in row for frame in console.terminal.frames for row in frame)
    assert all(key[0] == "artifact" for key in console.displays[0]._indices)
    assert len(registry.calls) == len(objects)
    assert "\x1b" not in console.out.text and console.out.text.startswith("Downloaded complete artifact.")


@_NATIVE
def test_parallel_pull_accepts_later_blobs_while_earlier_receive_holds_history(
    runner: CliRunner, tmp_path: Path,
) -> None:
    """Later SDK acceptance reaches Completed before a blocked early read; history has one ordered row."""
    config = b'{"opaque":"slow config"}'
    layers = [f"layer-{index}".encode() for index in range(8)]
    root = document(config=edge(config), layers=[edge(raw) for raw in layers])
    objects = {address(raw): raw for raw in (root, config, *layers)}
    console, registry = ArtifactConsole(shared=False, width=220), ObjectRegistry(root, objects)
    slow_started, release = threading.Event(), threading.Event()
    finished: set[str] = set()
    observe, respond = ProgressDisplay.observe_validation, registry.respond

    def receive(method: str, url: str, **kwargs: Any) -> StreamResponse:
        """Block just the config's actual urllib3 read, not scheduler or progress callbacks."""
        response = respond(method, url, **kwargs)
        if "/blobs/" in url and url.endswith(address(config)):
            read = response.raw.read

            def read_chunk(*args: Any, **options: Any) -> bytes:
                """Require two later sources to finish before releasing the early download."""
                slow_started.set()
                assert release.wait(10), "Later downloads were blocked by receipt presentation"
                return read(*args, **options)

            response.raw.read = read_chunk
        elif "/blobs/" in url:
            assert slow_started.wait(10), "Early source never reached its real network read"
        return response

    def observed(display: ProgressDisplay, event: ValidationProgress) -> None:
        """Release the slow read only after two later own-object checks actually pass."""
        observe(display, event)
        if (
            event.kind == "blob" and event.digest is not None and event.digest != address(config)
            and event.scope is ValidationScope.OBJECT and event.is_acceptance_pass
            and event.state is ValidationState.PASSED
        ):
            finished.add(event.digest)
            if len(finished) >= 2 and not release.is_set():
                assert slow_started.is_set()
                start = console.terminal.row - len(display._rendered_lines) + 1
                assert not any(row.startswith("Blob ") for row in console.terminal.rows[:start])
                assert any(
                    row.startswith("Blob 1 ") and row.endswith("Downloading")
                    for row in console.terminal.rows[start:]
                )
                assert any(row.endswith("Completed") for row in console.terminal.rows[start:])
                release.set()

    registry.respond = receive
    with patch.object(ProgressDisplay, "observe_validation", observed):
        try:
            result, _ = _invoke(runner, console, registry, tmp_path / "out", ["--concurrency", "3"])
        finally:
            release.set()
    assert result.exit_code == 0, result.exception
    assert len(finished) == len(layers)
    completed = [row for row in _rows(console, status="Completed") if row.startswith("Blob ")]
    assert [int(row.split()[1]) for row in completed] == list(range(1, len(layers) + 2))
    assert _rows(console) == _rows(console, status="Completed")
    assert len(_rows(console, status="Completed")) == len(objects)
    assert len(registry.calls) == len(objects)
    assert all(response.close_calls == 1 for response in registry.responses)


@_NATIVE
@pytest.mark.parametrize("error_type", [OSError, ArtifactError, KeyboardInterrupt])
def test_validation_sink_failure_preserves_primary_and_never_redraws(
    runner: CliRunner, tmp_path: Path, error_type: type[BaseException],
) -> None:
    """A local-validation sink failure is not an operation error or a safe cancellation notification."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = error_type("synthetic validation sink failure")
    console.err.failure = primary
    console.err.failure_when = lambda text: "Validating" in text
    failed_writes: list[int] = []
    console.err.before_failure = lambda: failed_writes.append(len(console.err.writes))
    result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 1
    if error_type is KeyboardInterrupt:
        assert isinstance(result.exception, SystemExit)
    else:
        assert result.exception is primary
    assert failed_writes == [len(console.err.writes)]
    assert console.displays[0].sink_failed
    assert console.out.text == "" and not list(tmp_path.iterdir())
    assert all(response.close_calls == 1 for response in registry.responses)


@_NATIVE
@pytest.mark.parametrize("fault", ["notification", "teardown"])
def test_validation_error_survives_failed_notification(
    runner: CliRunner, tmp_path: Path, fault: str,
) -> None:
    """Pull preserves an operation error when its notification or display teardown fails."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = ArtifactError("synthetic validation operation failure")
    secondary = OSError("synthetic secondary validation sink")
    if fault == "notification":
        console.err.failure = secondary
        console.err.failure_when = lambda text: "FAILED" in text
    failed_writes: list[int] = []
    console.err.before_failure = lambda: failed_writes.append(len(console.err.writes))
    close = ProgressDisplay.__exit__

    def close_display(display: ProgressDisplay, *args: Any) -> Any:
        """Fail teardown only after the operation's failure notification completed."""
        if fault == "teardown":
            assert not display.sink_failed
            assert display._validation_event.state is ValidationState.FAILED
            console.err.failure = secondary
        return close(display, *args)

    with (
        patch.object(ContentStore, "verify", side_effect=primary),
        patch.object(ProgressDisplay, "__exit__", close_display),
    ):
        result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 1 and result.exception is primary
    assert console.displays[0].sink_failed
    assert failed_writes == [len(console.err.writes)]
    assert "Error [" not in console.err.text and console.out.text == ""
    assert not list(tmp_path.iterdir())
    assert all(response.close_calls == 1 for response in registry.responses)


class ArtifactConsole(Console):
    """Use the existing emulator with complete-command stream lifetimes, including final stdout."""

    def artifact_display(self, **kwargs: Any) -> ProgressDisplay:
        """Construct the real normalized renderer after telemetry config is installed."""
        display = ProgressDisplay(
            **kwargs, stream=sys.stderr, columns=lambda: self.terminal.width, clock=self.clock,
        )
        self.displays.append(display)
        return display


@contextmanager
def _console_streams(runner: CliRunner, console: ArtifactConsole) -> Iterator[None]:
    """Borrow terminal channels for the whole Click isolation, including telemetry close/result."""
    original = runner.isolation

    @contextmanager
    def isolate(*args: Any, **kwargs: Any) -> Iterator[Any]:
        """Nest stream substitution inside Click's own setup/restore on all supported versions."""
        with (
            original(*args, **kwargs) as streams,
            patch("sys.stdout", console.out),
            patch("sys.stderr", console.err),
        ):
            yield streams

    with patch.object(runner, "isolation", side_effect=isolate):
        yield


def _invoke(
    runner: CliRunner, console: ArtifactConsole, registry: ObjectRegistry,
    output: Path, options: list[str] | None = None, *,
    source: str = _SOURCE, global_options: list[str] | None = None,
) -> tuple[Result, MagicMock]:
    """Run the actual registered command and clients, replacing HTTP/credentials and console only."""
    with (
        _console_streams(runner, console),
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request", side_effect=registry.respond) as send,
        patch("requests.Session.request", side_effect=send),
        patch("regshape.cli.artifact.ProgressDisplay", side_effect=console.artifact_display),
    ):
        result = runner.invoke(regshape, [
            *(global_options or []), "artifact", "pull", "-a", source,
            "-o", str(output), *(options or []),
        ])
    return result, send


def _rows(console: ArtifactConsole, *, status: str | None = None) -> list[str]:
    """Select object history/live rows, optionally filtering a lifecycle outcome, never deduplicating."""
    return [row for row in console.terminal.rows
            if row.startswith(("Index ", "Manifest ", "Blob "))
            and (status is None or row.endswith(status))]


def _origin(url: str | None) -> tuple[str, str | None, int | None]:
    """Compare synthetic request origins by parsed scheme/host/port, never URL prefixes."""
    parsed = urlsplit(url or "")
    return parsed.scheme, parsed.hostname, parsed.port


def _observation(
    *, identity: str = "root", kind: str = "unknown", phase: str = "preparing",
    digest: str | None = None, role: str | None = None, count: int = 0,
    total: int | None = None, source: str = "network", attempt: int = 1,
) -> ArtifactProgress:
    """Build validated observations for deterministic renderer-only tests."""
    return ArtifactProgress(identity, kind, phase, digest, role, count, total, attempt, source)


@pytest.mark.parametrize("source", ["network", "embedded", "local"])
@pytest.mark.parametrize("kind", ["index", "manifest", "blob"])
def test_validation_frames_bind_retired_receipts_and_ignore_discovery_packing_and_stale_events(
    source: str, kind: str,
) -> None:
    """Only marked SDK object facts accept; opaque IDs, receipt states and identical phases do not."""
    terminal, now = Frames(), [0.0]
    terminal.width = 220
    digest = address(b"opaque-root")
    with ProgressDisplay(
        stream=terminal, validation=True, columns=lambda: terminal.width, clock=lambda: now[0],
    ) as display:
        receipt = _observation(identity="root\x1b[2J\n", source=source)
        display.observe(receipt)
        ordinal = display._indices[("artifact", receipt.transfer_id)]
        for state, count in (("transferring", 25), ("received", 100), ("verifying", 100), ("stored", 100)):
            now[0] += 1
            receipt = replace(receipt, kind=kind, digest=digest, phase=state,
                              bytes_completed=count, total_bytes=100,
                              role="config" if kind == "blob" else None)
            display.observe(receipt)
            assert not any(row.endswith(("Validating", "Completed")) for row in terminal.rows)
        expected = "Downloaded" if source == "network" else f"Stored ({source})"
        assert any(row.endswith(expected) for row in terminal.rows)
        receipt_row = next(row for row in terminal.rows if row.startswith(kind.title()))
        preliminary = _validation(
            ValidationState.PASSED, count=100, digest=digest, acceptance=False,
            pass_id="final-looking\x1b[2J\n", verified=1,
        )
        display.observe_validation(preliminary)
        assert next(row for row in terminal.rows if row.startswith(kind.title())) == receipt_row
        assert "root\x1b[2J\n" not in terminal.getvalue()
        assert "final-looking" not in terminal.getvalue()
        accepted = _validation(
            ValidationState.STARTED, digest=digest, pass_id="unrelated-copy-label",
        )
        display.observe_validation(accepted)
        row = next(row for row in reversed(terminal.rows) if row.startswith(kind.title()))
        assert row.endswith("Validating") and "[--------------------]" in row
        assert "100 B / 100 B" in row
        display.observe(replace(receipt, phase="verifying", bytes_completed=20))
        assert next(row for row in reversed(terminal.rows) if row.startswith(kind.title())) == row
        assert next(row for row in terminal.rows if row.startswith(kind.title())) == receipt_row
        now[0] += 1
        advanced = replace(accepted, state=ValidationState.ADVANCED,
                           bytes_completed=80, object_bytes_completed=80)
        display.observe_validation(advanced)
        before_stale = terminal.getvalue()
        display.observe_validation(replace(advanced, bytes_completed=40, object_bytes_completed=40))
        assert terminal.getvalue() == before_stale
        passed = replace(advanced, state=ValidationState.PASSED, bytes_completed=100,
                         object_bytes_completed=100, objects_verified=1)
        display.observe_validation(passed)
        completed_row = next(row for row in reversed(terminal.rows) if row.startswith(kind.title()))
        assert completed_row.endswith("Completed")
        for repeated in (passed, accepted, preliminary):
            display.observe_validation(repeated)
        packing = replace(
            preliminary, validation_id="packing-scope", pass_id="not-a-name-heuristic",
            phase=ValidationPhase.PACKING, state=ValidationState.STARTED,
            bytes_completed=0, object_bytes_completed=0, objects_verified=0,
        )
        display.observe_validation(packing)
        assert "packing archive" in terminal.rows[-1] and digest[:19] in terminal.rows[-1]
        rows = [row for row in terminal.rows if row.startswith(kind.title())]
        assert rows == [receipt_row, completed_row]
        assert display._indices[("artifact", receipt.transfer_id)] == ordinal
        assert len(display._indices) == 1 and not display._active
        assert "/s" not in completed_row


def test_validation_frames_coordinate_partial_diagnostics_and_receipt_substates() -> None:
    """A partial diagnostic delays repaint, not facts; retry/skip semantics survive local activation."""
    terminal, now = Frames(), [0.0]
    with ProgressDisplay(
        stream=terminal, validation=True, columns=lambda: 160, clock=lambda: now[0],
    ) as display:
        receipt = _observation(kind="blob", digest=address(b"layer"), role="layer", total=100)
        display.observe(receipt)
        assert terminal.rows[0].endswith("Preparing")
        assert len([row for row in terminal.rows if row]) == 1
        receipt = replace(receipt, phase="transferring", bytes_completed=75)
        display.observe(receipt)
        retry = replace(receipt, phase="preparing", attempt=2, bytes_completed=0)
        display.observe(retry)
        display.observe(receipt)
        assert "0 B / 100 B" in terminal.rows[0]
        display.observe(replace(retry, phase="skipped"))
        assert terminal.rows[0].endswith("Already present; skipped")
        start = _validation(ValidationState.STARTED, digest=receipt.digest or "")
        display.write_diagnostic("diagnostic in progress")
        display.observe_validation(start)
        display.observe_validation(replace(start, state=ValidationState.PASSED,
                                          bytes_completed=100, object_bytes_completed=100))
        assert terminal.rows[-1] == "diagnostic in progress"
        display.write_diagnostic(" finished\n")
        rows = [row for row in terminal.rows if row]
        assert rows[0].endswith("Already present; skipped")
        assert rows[1] == "diagnostic in progress finished"
        assert len([row for row in rows if row.endswith("Completed")]) == 1
        assert not display._active
        final = replace(start, scope=ValidationScope.VALIDATION, state=ValidationState.FAILED,
                        bytes_completed=100, object_bytes_completed=100)
        display.observe_validation(final)
        assert "Validation FAILED" in terminal.rows[-1]
        assert any(row.endswith("Completed") for row in terminal.rows)


def test_validation_frames_discover_kind_and_role_after_receipt_retirement() -> None:
    """Retired unresolved roots reserve ordinals; SDK role discovery enriches, rather than replaces, rows."""
    terminal = Frames()
    root, other, blob = address(b"root"), address(b"other"), address(b"blob")
    with ProgressDisplay(stream=terminal, validation=True, columns=lambda: 160) as display:
        display.observe(_observation(
            identity="unknown", phase="stored", digest=root, count=2, total=2, source="embedded",
        ))
        display.observe(_observation(
            identity="index", kind="index", phase="stored", digest=other, count=100, total=100,
        ))
        assert any(row.startswith("Index 2 ") for row in terminal.rows)
        display.observe_validation(_validation(
            ValidationState.PASSED, count=2, size=2, total=2, digest=root, kind="index",
        ))
        assert any(row.startswith("Index 1 ") and row.endswith("Completed") for row in terminal.rows)
        display.observe(_observation(
            identity="blob", kind="blob", phase="stored", digest=blob, count=100, total=100,
        ))
        display.observe_validation(_validation(
            ValidationState.STARTED, digest=blob, role="layer", aggregate=2, total=102,
        ))
        assert any(row.startswith("Blob 1 (layer)") and row.endswith("Validating") for row in terminal.rows)
        assert len(display._indices) == 3


@_NATIVE
@pytest.mark.parametrize("kind", ["simple", "index"])
@pytest.mark.parametrize("pinned", [False, True])
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
@pytest.mark.parametrize("structured", [False, True])
def test_four_roots_exact_results_and_push_roundtrip(
    runner: CliRunner, tmp_path: Path, kind: str, pinned: bool,
    output_format: str, structured: bool,
) -> None:
    """Each tag/digest x manifest/index root downloads and republishes byte-identical complete output."""
    root, objects = _graph(kind, "sha256")
    registry = ObjectRegistry(root, objects)
    console = ArtifactConsole(shared=False)
    source = f"registry.example/source@{address(root)}" if pinned else _SOURCE
    output = tmp_path / "artifact.any-suffix"
    options = ["--format", output_format, *(["--json"] if structured else [])]
    result, send = _invoke(runner, console, registry, output, options, source=source)
    assert result.exit_code == 0, result.exception
    assert all(call.args[0] == "GET" and call.kwargs["stream"] for call in send.call_args_list)
    assert len(registry.calls) == len(objects)
    assert len(set(registry.calls)) == len(objects)
    assert all(response.close_calls == 1 for response in registry.responses)
    with snapshot_layout(output) as snapshot:
        assert snapshot.graph.roots[0].digest == address(root)
        assert {obj.digest for obj in snapshot.graph.objects} == objects.keys()
        for obj in snapshot.graph.objects:
            algorithm, encoded = obj.digest.split(":")
            with snapshot.store.algorithms[algorithm].read_file(encoded) as stream:
                assert stream.read() == objects[obj.digest]
        wrapper = json.loads(snapshot.wrapper_bytes)
        assert ("annotations" in wrapper["manifests"][0]) is not pinned
    if structured:
        data = json.loads(console.out.text)
        assert data == {
            "source": source, "resolved_reference": f"registry.example/source@{address(root)}",
            "root": wrapper["manifests"][0], "output_path": str(output), "output_format": output_format,
            "indexes": int(kind == "index"), "manifests": 1, "blobs": 2,
            "downloaded_objects": len(objects), "embedded_objects": 0, "reused_references": 0,
            "bytes_downloaded": sum(map(len, objects.values())), "bytes_stored": sum(map(len, objects.values())),
        }
        assert console.err.text.startswith("Pull request report\n")
    else:
        assert console.out.text == (
            "Downloaded complete artifact.\n"
            f"Source: {source}\nResolved: registry.example/source@{address(root)}\n"
            f"Output: {output}\nFormat: {output_format}\n"
            f"Objects: {int(kind == 'index')} indexes, 1 manifests, 2 blobs\n"
            "Shared references reused: 0\n"
        )
        assert len(_rows(console, status="Completed")) == len(objects)
        assert "Finalizing local artifact ... done" in console.err.text
        assert "Publishing artifact" not in console.err.text
        assert ("Packaging OCI archive ... done" in console.err.text) == (output_format == "oci-tar-gzip")
    assert "\x1b" not in console.out.text
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request", side_effect=registry.respond),
    ):
        pushed = runner.invoke(regshape, [
            "layout", "push", "--path", str(output), "--dest", "registry.example/dest:copy", "--json",
            "--telemetry-verbosity", "0",
        ])
    assert pushed.exit_code == 0, pushed.exception
    assert registry.references["copy"] == address(root)
    assert registry.objects == objects
    restored = tmp_path / "restored"
    registry.source = registry.objects
    restored_console = ArtifactConsole()
    result, _ = _invoke(runner, restored_console, registry, restored, ["--json"], source=f"registry.example/dest@{address(root)}")
    assert result.exit_code == 0, result.exception
    with snapshot_layout(restored) as snapshot:
        assert {obj.digest for obj in snapshot.graph.objects} == objects.keys()


@_NATIVE
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_nested_shared_tiny_config_has_real_intermediate_and_one_final_row(
    runner: CliRunner, tmp_path: Path, output_format: str,
) -> None:
    """Every unique object, even a one-read config, has exactly one final acceptance row."""
    _, root, objects = nested_registry()
    registry, console = ObjectRegistry(root, objects), ArtifactConsole(width=200)
    result, _ = _invoke(runner, console, registry, tmp_path / "out", ["--format", output_format])
    assert result.exit_code == 0, result.exception
    frames = ["\n".join(frame) for frame in console.terminal.frames]
    assert any("Manifest 1" in frame and "Preparing" in frame and "0 B / ?" in frame for frame in frames)
    completed = _rows(console, status="Completed")
    assert len(completed) == len(objects) == 7
    assert len([row for row in completed if row.startswith("Index ")]) == 3
    assert len([row for row in completed if row.startswith("Manifest ")]) == 2
    assert len([row for row in completed if "(config)" in row]) == 1
    for digest, raw in objects.items():
        short = digest[:19] + "..."
        matching = [row for row in completed if short in row]
        assert len(matching) == 1 and matching[0].endswith("Completed")
        assert f"{len(raw)} B / {len(raw)} B" in matching[0] or len(raw) >= 1024
        assert any(short in row and ("Verifying" in row or "Downloading" in row)
                   for frame in console.terminal.frames for row in frame)
    assert any("(config)" in row and "Downloading" in row
               for frame in console.terminal.frames for row in frame)
    assert "Shared references reused: 5" in console.out.text
    assert len(registry.calls) == 7 and all("referrers" not in path for _, path in registry.calls)
    assert len(console.displays[0]._indices) == 7
    assert not any("overall" in frame.lower() for frame in frames)


@_NATIVE
@pytest.mark.parametrize("embedded_role", ["config", "layer"])
def test_embedded_objects_are_stored_without_fictitious_network(
    runner: CliRunner, tmp_path: Path, embedded_role: str,
) -> None:
    """Inline content has one accepted row without network fiction or inflated reuse counts."""
    config, layer = b"{}", b"local inline layer"
    config_edge, layer_edge = edge(config), edge(layer)
    selected, raw = (config_edge, config) if embedded_role == "config" else (layer_edge, layer)
    selected["data"] = base64.b64encode(raw).decode("ascii")
    root = document(config=config_edge, layers=[layer_edge, selected])
    objects = {address(value): value for value in (root, config, layer)}
    registry, console = ObjectRegistry(root, objects), ArtifactConsole(width=200)
    result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 0, result.exception
    short = address(raw)[:19] + "..."
    rows = [row for row in _rows(console, status="Completed") if short in row]
    assert len(rows) == 1 and rows[0].endswith("Completed")
    relevant = [row for frame in console.terminal.frames for row in frame if short in row]
    assert any(row.endswith("Validating") for row in relevant)
    assert not any("Downloading" in row or "/s" in row or "%" in row for row in relevant)
    assert len(registry.calls) == 2 and len(_rows(console, status="Completed")) == 3
    assert all(address(raw) not in path for _, path in registry.calls)
    second_console = ArtifactConsole()
    result, _ = _invoke(runner, second_console, registry, tmp_path / "json", ["--json"])
    data = json.loads(second_console.out.text)
    assert result.exit_code == 0 and data["embedded_objects"] == 1
    assert data["downloaded_objects"] == 2 and data["reused_references"] == 1
    assert data["bytes_stored"] == sum(map(len, objects.values()))
    assert data["bytes_downloaded"] == data["bytes_stored"] - len(raw)


@pytest.mark.parametrize("known", [False, True])
def test_normalized_rows_upgrade_identity_rate_and_throttle(known: bool) -> None:
    """Unknown roots upgrade in place; only known totals permit determinate bars and estimates."""
    terminal, now = Frames(), [0.0]
    terminal.width = 200
    digest = address(b"root")
    total = 100 if known else None
    with ProgressDisplay(stream=terminal, columns=lambda: terminal.width, clock=lambda: now[0]) as display:
        display.observe(_observation())
        assert len(terminal.rows) == 1 and terminal.rows[0].startswith("Manifest 1 ")
        assert "0 B / ?" in terminal.rows[0] and terminal.rows[0].endswith("Preparing")
        display.observe(_observation(kind="index", phase="transferring", total=total))
        initial_frame = terminal.rows
        for count in range(1, 21):
            now[0] += 0.001
            display.observe(_observation(kind="index", phase="transferring", count=count, total=total))
        assert terminal.rows == initial_frame
        assert ("0 B / 100 B" if known else "0 B / ?") in terminal.rows[0]
        assert terminal.rows[0].startswith("Index 1 ") and terminal.rows[0].endswith("Downloading")
        now[0] = 2
        display.observe(_observation(kind="index", phase="transferring", count=50, total=total))
        assert "25 B/s" in terminal.rows[-1]
        assert any(cell * 10 in terminal.rows[-1] for cell in ("\u25a0", "=")) is known
        assert "%" not in terminal.rows[-1]
        assert ("~2s remaining" in terminal.rows[-1]) is known
        display.observe(_observation(kind="index", phase="verifying", digest=digest, count=100, total=100))
        display.observe(_observation(kind="index", phase="stored", digest=digest, count=100, total=100))
        display.observe(_observation(kind="index", phase="stored", digest=digest, count=100, total=100))
        assert len(display._indices) == 1
    rows = [row for row in terminal.rows if row]
    assert len(rows) == 1 and rows[0].startswith("Index 1 ")
    assert f"{digest[:19]}..." in rows[0] and "100 B / 100 B" in rows[0]
    assert rows[0].endswith("Downloaded")
    assert not any("Manifest 1" in row for row in terminal.rows)


@pytest.mark.parametrize("kind", ["manifest", "index"])
@pytest.mark.parametrize("known_first", [False, True])
def test_interleaved_kind_discovery_preserves_unique_ordinals_and_rates(
    kind: str, known_first: bool,
) -> None:
    """Reserve unknown-kind ordinals without renumbering either live object or resetting its clock."""
    terminal, now = Frames(), [0.0]
    root = _observation(phase="transferring", count=10, total=100)
    other = _observation(
        identity="other", kind=kind, phase="transferring",
        digest=address(b"other"), count=20, total=100,
    )
    root_index, other_index = (2, 1) if known_first else (1, 2)
    with ProgressDisplay(stream=terminal, columns=lambda: 200, clock=lambda: now[0]) as display:
        for event in (other, root) if known_first else (root, other):
            display.observe(event)
        assert any(row.startswith(f"Manifest {root_index} ") for row in terminal.rows)
        assert any(row.startswith(f"{kind.title()} {other_index} ") for row in terminal.rows)
        now[0] = 1
        root = replace(root, kind=kind, digest=address(b"root"), bytes_completed=50)
        display.observe(root)
        root_row = next(row for row in terminal.rows if row.startswith(f"{kind.title()} {root_index} "))
        assert "50 B/s" in root_row
        assert any(
            row.startswith(f"{kind.title()} {other_index} ") and "20 B/s" in row
            for row in terminal.rows
        )
        for event in (other, root):
            display.observe(replace(event, phase="stored", bytes_completed=100))
        display.observe(_observation(
            identity="last", kind=kind, phase="stored", digest=address(b"last"), count=100, total=100,
        ))
    rows = [row for row in terminal.rows if row]
    assert len(rows) == 3 and all("Downloaded" in row for row in rows)
    assert {row.split()[1] for row in rows} == {"1", "2", "3"}


@pytest.mark.parametrize("source", ["embedded", "local"])
def test_local_source_has_no_network_percentage_or_rate(source: str) -> None:
    """The normalized adapter distinguishes local storage even for caller-supplied transferring states."""
    terminal = Frames()
    with ProgressDisplay(stream=terminal, columns=lambda: 180, clock=lambda: 2) as display:
        event = _observation(identity="config", kind="blob", role="config", source=source,
                             digest=address(b"{}"), total=2)
        display.observe(event)
        display.observe(replace(event, phase="transferring", bytes_completed=2))
        display.observe(replace(event, phase="stored", bytes_completed=2))
    assert "Stored (" + source + ")" in terminal.rows[-2]
    assert not any("%" in row or "/s" in row or "Downloading" in row
                   for frame in terminal.frames for row in frame)


@pytest.mark.parametrize("width", [18, 24, 40, 80, 160])
def test_artifact_rows_preserve_state_on_reflow(width: int) -> None:
    """Geometry changes reflow the existing shared active row rather than leaving stale root/config copies."""
    terminal = Frames()
    terminal.width = 200
    with ProgressDisplay(stream=terminal, columns=lambda: terminal.width, clock=lambda: 0) as display:
        event = _observation(identity="config", kind="blob", role="config",
                             digest=address(b"config"), phase="transferring", count=20, total=100)
        display.observe(event)
        terminal.resize(width)
        display.observe(replace(event, bytes_completed=30))
        assert len([row for row in terminal.rows if row]) == 1
        assert len(terminal.rows[-1]) < width and "30 B" in terminal.rows[-1]
        display.observe(replace(event, phase="stored", bytes_completed=100))
    assert len([row for row in terminal.rows if row]) == 1
    assert ("Stored" if width == 18 else "Downloaded") in terminal.rows[-2]


@_NATIVE
@pytest.mark.parametrize(
    "json_output,disabled,structured,interactive", list(product([False, True], repeat=4)),
)
def test_all_object_kinds_respect_suppression(
    runner: CliRunner, tmp_path: Path, json_output: bool, disabled: bool,
    structured: bool, interactive: bool,
) -> None:
    """Every suppression combination retains results/reports without local or transfer progress."""
    root, objects = _graph("nested", "sha256")
    registry, console = ObjectRegistry(root, objects), ArtifactConsole(interactive=interactive)
    options = [
        *(["--json"] if json_output else []), *(["--no-progress"] if disabled else []),
        *(["--telemetry-format", "json"] if structured else []),
    ]
    result, _ = _invoke(runner, console, registry, tmp_path / "out", options)
    assert result.exit_code == 0, result.exception
    assert "request_report" in console.err.text if "--telemetry-format" in options else (
        "Pull request report\n" in console.err.text
    )
    if json_output or disabled or structured or not interactive:
        assert "\x1b" not in console.err.text
        assert not any(label in console.err.text for label in (
            "Validating", "Downloaded", "Copying", "Finalizing local artifact",
        ))
    else:
        assert len(_rows(console, status="Completed")) == len(objects)
    if json_output:
        assert json.loads(console.out.text)["downloaded_objects"] == len(objects)
    assert len(registry.calls) == len(objects)
    assert "\x1b" not in console.out.text


@pytest.mark.parametrize("limit", _LIMITS)
@pytest.mark.parametrize("value", ["0", "-1", "1.5", "not-an-int"])
def test_limits_reject_bad_choices_before_credentials(
    runner: CliRunner, tmp_path: Path, limit: str, value: str,
) -> None:
    """Every exposed budget is a positive integer parsed before command, credentials or filesystem work."""
    with patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials, patch("requests.request") as send:
        result = runner.invoke(regshape, ["artifact", "pull", "-a", _SOURCE, "-o", str(tmp_path / "out"), limit, value])
    assert result.exit_code == 2
    credentials.assert_not_called()
    send.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("source", [
    "repo:tag", "registry.example/repo@tag", "registry.example/repo@sha256:nope",
    "registry.example/../repo:tag", "registry.example/repo:bad tag",
    "registry.example/repo:bad#fragment", "registry.example/repo:bad?query",
    "registry.example/repo:bad%2ftag", "registry.example/repo@sha1:" + "a" * 40,
    "https://synthetic-user:synthetic-secret@registry.example/repo:tag",
    "//synthetic-user:synthetic-secret@registry.example:5000",
    "https:/registry.example/repo:tag",
    "registry.example/repo\u202e:tag", "registry.example/repo\u200b",
    "registry.example/repo\ufeff:tag",
    "synthetic-user@registry.example/repo:tag", "registry.example:badport/repo:tag",
])
def test_source_preflight_rejects_before_credentials(
    runner: CliRunner, tmp_path: Path, source: str,
) -> None:
    """Strict complete-pull grammar rejects unsafe/unsupported selectors without echoing URL credentials."""
    with patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials, patch("requests.request") as send:
        result = runner.invoke(regshape, ["artifact", "pull", "-a", source, "-o", str(tmp_path / "out")])
    assert result.exit_code == 2, result.exception
    assert "synthetic-secret" not in result.output
    credentials.assert_not_called()
    send.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("options", [[], ["-a", _SOURCE], ["-o", "out"], ["-a", _SOURCE, "-o", "out", "--format", "tar"]])
def test_required_arguments_and_format_choices(runner: CliRunner, options: list[str]) -> None:
    """Missing required flags and unsupported formats are usage errors before credentials."""
    with patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials, patch("requests.request") as send:
        result = runner.invoke(regshape, ["artifact", "pull", *options])
    assert result.exit_code == 2
    credentials.assert_not_called()
    send.assert_not_called()


@_NATIVE
@pytest.mark.parametrize("destination", ["existing-file", "existing-directory", "symlink", "missing-parent", "untrusted-parent", "parent-component"])
def test_destination_preflight_before_credentials(
    runner: CliRunner, tmp_path: Path, destination: str,
) -> None:
    """Unsafe/non-new destinations are rejected without credential lookup and without damaging existing bytes."""
    output = tmp_path / "out"
    if destination == "existing-file":
        output.write_bytes(b"keep")
    elif destination == "existing-directory":
        output.mkdir()
    elif destination == "symlink":
        output.symlink_to(tmp_path / "absent")
    elif destination == "missing-parent":
        output = tmp_path / "missing" / "out"
    elif destination == "untrusted-parent":
        parent = tmp_path / "unsafe"
        parent.mkdir(mode=0o777)
        parent.chmod(0o777)
        output = parent / "out"
    else:
        output = tmp_path / "missing" / ".." / "out"
    with patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials, patch("requests.request") as send:
        result = runner.invoke(regshape, ["artifact", "pull", "-a", _SOURCE, "-o", str(output)])
    assert result.exit_code == 1, result.exception
    credentials.assert_not_called()
    send.assert_not_called()
    if destination == "existing-file":
        assert output.read_bytes() == b"keep"
    if destination in ("existing-file", "existing-directory", "symlink"):
        assert result.stderr == (
            f"Error: Artifact destination already exists: {str(output)!r}\n"
            "Existing content was not modified. Choose a new --output path.\n"
            "Artifact pulls do not support overwrite or resume.\n"
        )
    if destination == "existing-directory":
        assert output.is_dir() and not list(output.iterdir())
    if destination == "symlink":
        assert output.is_symlink() and output.readlink() == tmp_path / "absent"
        assert not output.exists()
    assert not list(tmp_path.glob(".regshape-*"))


@_NATIVE
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
@pytest.mark.parametrize("structured", [False, True])
def test_repeated_pull_preserves_existing_output_and_reports_recovery(
    runner: CliRunner, tmp_path: Path, output_format: str, structured: bool,
) -> None:
    """A repeated successful pull fails before credentials or HTTP and leaves all output intact."""
    root, objects = _graph("simple", "sha256")
    registry = ObjectRegistry(root, objects)
    output = tmp_path / "out"
    options = ["--format", output_format, *(["--json"] if structured else [])]
    result, _ = _invoke(runner, ArtifactConsole(shared=False), registry, output, options)
    assert result.exit_code == 0, result.exception
    files = sorted(path for path in output.rglob("*") if path.is_file()) if output.is_dir() else [output]
    contents = {path.relative_to(tmp_path): path.read_bytes() for path in files}
    original = output.stat()
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials,
        patch("requests.request") as send,
        patch("requests.Session.request") as pooled_send,
        patch("regshape.cli.artifact.RegistryClient") as client,
    ):
        repeated = runner.invoke(regshape, [
            "artifact", "pull", "-a", _SOURCE, "-o", str(output), *options,
        ])
    assert repeated.exit_code == 1, repeated.exception
    assert repeated.stdout == ""
    assert repeated.stderr == (
        f"Error: Artifact destination already exists: {str(output)!r}\n"
        "Existing content was not modified. Choose a new --output path.\n"
        "Artifact pulls do not support overwrite or resume.\n"
    )
    credentials.assert_not_called()
    client.assert_not_called()
    send.assert_not_called()
    pooled_send.assert_not_called()
    retained = sorted(path for path in output.rglob("*") if path.is_file()) if output.is_dir() else [output]
    assert {path.relative_to(tmp_path): path.read_bytes() for path in retained} == contents
    assert output.stat().st_ino == original.st_ino
    assert output.stat().st_mtime_ns == original.st_mtime_ns
    assert set(tmp_path.iterdir()) == {output}


@_NATIVE
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
@pytest.mark.parametrize("log_name", ["out", "./out"])
def test_absent_log_output_alias_is_rejected_without_creating_either(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    output_format: str, log_name: str,
) -> None:
    """Telemetry cannot occupy an absent directory/archive destination and then report it unchanged."""
    monkeypatch.chdir(tmp_path)
    with (
        patch("regshape.cli.artifact.RegistryClient", wraps=RegistryClient) as client,
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request") as send,
    ):
        result = runner.invoke(regshape, [
            "--log-file", log_name, "artifact", "pull",
            "-a", _SOURCE, "-o", "out", "--format", output_format, "--time-scenarios",
        ])
    assert result.exit_code == 2, result.exception
    assert result.stdout == "" and "--log-file" in result.stderr
    assert "must name different paths" in result.stderr
    client.assert_not_called()
    send.assert_not_called()
    assert not list(tmp_path.iterdir())


@_NATIVE
@pytest.mark.parametrize("existing_log", [False, True])
def test_existing_destination_rejected_before_telemetry_opens_log(
    runner: CliRunner, tmp_path: Path, existing_log: bool,
) -> None:
    """Preflight cannot create or append a telemetry log inside an existing destination."""
    output = tmp_path / "out"
    output.mkdir()
    retained = output / "keep"
    retained.write_bytes(b"caller owned")
    log_path = output / "pull.log"
    if existing_log:
        log_path.write_bytes(b"earlier diagnostics\n")
    contents = {path.name: path.read_bytes() for path in output.iterdir()}
    original = output.stat()
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials,
        patch("requests.request") as send,
    ):
        result = runner.invoke(regshape, [
            "--log-file", str(log_path), "artifact", "pull",
            "-a", _SOURCE, "-o", str(output), "--time-methods", "--time-scenarios",
        ])
    assert result.exit_code == 1, result.exception
    assert result.stdout == ""
    assert result.stderr == (
        f"Error: Artifact destination already exists: {str(output)!r}\n"
        "Existing content was not modified. Choose a new --output path.\n"
        "Artifact pulls do not support overwrite or resume.\n"
    )
    credentials.assert_not_called()
    send.assert_not_called()
    assert {path.name: path.read_bytes() for path in output.iterdir()} == contents
    assert output.stat().st_ino == original.st_ino
    assert output.stat().st_mtime_ns == original.st_mtime_ns
    assert set(tmp_path.iterdir()) == {output}


@_NATIVE
@pytest.mark.parametrize("name", ["out\nInjected", "out\rInjected", "out\x1b[31m", "out\u009b31m", "out\u202e"])
def test_existing_destination_diagnostic_escapes_control_characters(
    runner: CliRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str,
) -> None:
    """Relative output paths retain their absolute identity without forging lines or terminal controls."""
    monkeypatch.chdir(tmp_path)
    output = tmp_path / name
    output.write_bytes(b"keep")
    with (
        patch("regshape.cli.artifact.RegistryClient") as client,
        patch("requests.request") as send,
    ):
        result = runner.invoke(regshape, ["artifact", "pull", "-a", _SOURCE, "-o", name])
    assert result.exit_code == 1, result.exception
    assert result.stdout == ""
    assert result.stderr == (
        f"Error: Artifact destination already exists: {str(output)!r}\n"
        "Existing content was not modified. Choose a new --output path.\n"
        "Artifact pulls do not support overwrite or resume.\n"
    )
    assert len(result.stderr.splitlines()) == 3
    client.assert_not_called()
    send.assert_not_called()
    assert output.read_bytes() == b"keep"
    assert set(tmp_path.iterdir()) == {output}


@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_unsupported_platform_fails_closed_before_credentials(
    runner: CliRunner, tmp_path: Path, output_format: str,
) -> None:
    """Windows is not presented as a supported native backend; real and simulated hosts reject before auth."""
    with (
        patch("sys.platform", "win32"),
        patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials,
        patch("requests.request") as send,
    ):
        result = runner.invoke(regshape, [
            "artifact", "pull", "-a", _SOURCE, "-o", str(tmp_path / "out"), "--format", output_format,
        ])
    assert result.exit_code == 1 and "unsupported" in result.stderr.lower()
    credentials.assert_not_called()
    send.assert_not_called()
    assert not list(tmp_path.iterdir())


def test_registered_help_exposes_limits_and_honest_platform_boundary(runner: CliRunner) -> None:
    """Help names required selectors, all policy defaults and unsupported native platforms without #112 options."""
    result = runner.invoke(regshape, ["artifact", "pull", "--help"])
    assert result.exit_code == 0
    for option in (*_LIMITS, "--artifact", "--image-ref", "--output", "--format", "--no-progress", "--json"):
        assert option in result.stdout
    help_text = " ".join(result.stdout.split())
    assert "Deprecated in 0.2" in help_text and "Windows" in help_text and "fails closed" in help_text
    assert "--part" not in result.stdout and "--platform" not in result.stdout and "--raw" not in result.stdout
    assert ":returns:" not in result.stdout
    assert "artifact" in runner.invoke(regshape, ["--help"]).stdout


@_NATIVE
def test_multichunk_frames_for_every_kind_and_unknown_root(runner: CliRunner, tmp_path: Path) -> None:
    """Observe actual 64-KiB reads for every kind, without turning unknown lengths into percentages."""
    config, layer = b'{"padding":"' + b"x" * 140000 + b'"}', b"y" * 140000

    def padded(**kwargs: Any) -> bytes:
        """Pad valid fixture documents without changing their declared edges."""
        body = json.loads(document(**kwargs))
        body["padding"] = "z" * 140000
        return json.dumps(body).encode()

    manifest = padded(config=edge(config), layers=[edge(layer)])
    nested = padded(children=[edge(manifest, OCI_MANIFEST)])
    root = padded(children=[edge(nested, OCI_INDEX)])
    objects = {address(raw): raw for raw in (config, layer, manifest, nested, root)}
    console, registry = ArtifactConsole(width=200), ObjectRegistry(root, objects)
    result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 0, result.exception
    for raw in (config, layer, manifest, nested):
        short = address(raw)[:19] + "..."
        for size in ("64.0 KiB", "128.0 KiB"):
            assert any(short in row and "Downloading" in row and size in row
                       for frame in console.terminal.frames for row in frame)
    root_receives = [
        row for frame in console.terminal.frames for row in frame
        if row.startswith("Manifest 1 ") and "Downloading" in row and "sha256:" not in row
    ]
    assert any("128.0 KiB / ?" in row for row in root_receives)
    assert not any("%" in row or "remaining" in row for row in root_receives)
    assert len(_rows(console, status="Completed")) == len(objects)


@_NATIVE
@pytest.mark.parametrize("failure", ["missing", "corrupt", "unsupported"])
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_graph_failures_keep_no_complete_output_or_success_record(
    runner: CliRunner, tmp_path: Path, failure: str, output_format: str,
) -> None:
    """Missing/corrupt required content and unsupported documents fail closed through the actual graph."""
    root, objects = _graph("nested", "sha256")
    registry, console = ObjectRegistry(root, objects), ArtifactConsole(width=200)
    original = registry.respond
    config_digest = next(digest for digest, raw in objects.items() if raw == b'{"opaque":"config"}')

    def respond(method: str, url: str, **kwargs: Any) -> StreamResponse:
        """Inject one bad HTTP body/status, not a mocked graph or storage result."""
        if failure == "unsupported" and url.endswith("/moving"):
            return registry.response(200, document(children=[], media_type="application/vnd.unsupported"))
        if url.endswith("/" + config_digest):
            return registry.response(404) if failure == "missing" else registry.response(200, b"x" * len(objects[config_digest]))
        return original(method, url, **kwargs)

    with patch.object(registry, "respond", side_effect=respond):
        result, _ = _invoke(runner, console, registry, tmp_path / "out", ["--format", output_format])
    assert result.exit_code == 1
    assert console.out.text == "" and "Error [" in console.err.text
    assert any("Failed" in row for row in _rows(console))
    assert not list(tmp_path.iterdir())
    assert all(response.close_calls == 1 for response in registry.responses)


@_NATIVE
@pytest.mark.parametrize("limit", _LIMITS)
def test_command_forwards_each_budget_to_the_real_operation(
    runner: CliRunner, tmp_path: Path, limit: str,
) -> None:
    """A positive but insufficient budget fails at its real read/graph/packaging boundary."""
    root, objects = _graph("nested", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    result, _ = _invoke(runner, console, registry, tmp_path / "out", [
        "--format", "oci-tar-gzip", limit, "1",
    ])
    assert result.exit_code == 1 and console.out.text == ""
    assert not list(tmp_path.iterdir())
    assert "Error [" in console.err.text
    if limit in ("--max-archive-bytes", "--max-archive-input-bytes"):
        assert len(_rows(console, status="Completed")) == len(objects)
        assert "Packaging OCI archive ... failed" in console.err.text
        assert "Finalizing local artifact" not in console.err.text


@_NATIVE
@pytest.mark.parametrize("fault", ["cancel", "timeout", "rate-limit", "terminal"])
def test_network_cancel_and_terminal_failures_preserve_error_and_cleanup(
    runner: CliRunner, tmp_path: Path, fault: str,
) -> None:
    """Healthy sinks show failed/cancelled rows; failed terminals retain errors without cleanup retries."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    original = registry.respond
    primary = OSError("synthetic terminal sink fault")
    failed_sink_calls: list[tuple[int, int]] = []
    if fault == "terminal":
        console.err.failure = primary
        console.err.failure_when = lambda text: "Downloading" in text
        console.err.before_failure = lambda: failed_sink_calls.append(
            (len(console.err.writes), terminal_flush.call_count)
        )

    def respond(method: str, url: str, **kwargs: Any) -> StreamResponse:
        """Fail after a root was stored, so completed rows and an active blob exercise different states."""
        if "/blobs/" in url and fault != "terminal":
            if fault == "cancel":
                raise KeyboardInterrupt
            if fault == "timeout":
                raise requests.Timeout("synthetic timeout")
            return registry.response(429)
        return original(method, url, **kwargs)

    with (
        patch.object(registry, "respond", side_effect=respond),
        patch.object(console.err, "flush", wraps=console.err.flush) as terminal_flush,
    ):
        result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 1
    if fault == "terminal":
        assert result.exception is primary
        assert len(failed_sink_calls) == 1
        assert (len(console.err.writes), terminal_flush.call_count) == failed_sink_calls[0]
    else:
        assert any(("Cancelled" if fault == "cancel" else "Failed") in row for row in _rows(console))
    if fault == "cancel":
        assert isinstance(result.exception, SystemExit)
        assert "Aborted!" in console.err.text
    assert console.out.text == "" and not list(tmp_path.iterdir())
    assert not console.out.closed and not console.err.closed
    assert all(response.close_calls == 1 for response in registry.responses)


@_NATIVE
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
@pytest.mark.parametrize("fault", ["stdout", "diagnostic", "final-terminal"])
def test_failure_after_publication_retains_complete_output(
    runner: CliRunner, tmp_path: Path, output_format: str, fault: str,
) -> None:
    """A failing result/diagnostic/phase sink is nonzero but cannot delete the committed artifact."""
    root, objects = _graph("nested", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = OSError("synthetic post-publication output failure")
    options = ["--format", output_format]
    if fault == "stdout":
        console.out.failure = primary
    else:
        console.err.failure = primary
        if fault == "diagnostic":
            console.err.failure_when = lambda text: "telemetry" in text
            options.append("--time-scenarios")
        else:
            console.err.failure_when = lambda text: "Finalizing local artifact ... done" in text
    output = tmp_path / "out"
    result, _ = _invoke(runner, console, registry, output, options)
    assert result.exit_code == 1 and result.exception is primary
    assert console.out.text == ""
    assert "Publishing artifact" not in console.err.text
    with snapshot_layout(output) as snapshot:
        assert snapshot.graph.roots[0].digest == address(root)
        assert {obj.digest for obj in snapshot.graph.objects} == objects.keys()
    assert not list(tmp_path.glob(".regshape-*"))


class FaultLog(io.StringIO):
    """A synthetic owned telemetry file that can fail writes, flushes or close after publication."""

    def __init__(self, fault: str, error: BaseException) -> None:
        """Choose one sink boundary while preserving error identity and real string buffering."""
        super().__init__()
        self.fault, self.error = fault, error
        self.close_attempted = False

    def write(self, text: str) -> int:
        """Raise the configured write failure; otherwise retain diagnostic bytes."""
        if self.fault == "write":
            raise self.error
        return super().write(text)

    def flush(self) -> None:
        """Raise a configured flush failure instead of claiming buffered diagnostics reached storage."""
        if self.fault == "flush":
            raise self.error
        super().flush()

    def close(self) -> None:
        """Record ownership cleanup, raising the configured close error only once."""
        self.close_attempted = True
        if self.fault == "close":
            self.fault = ""
            raise self.error
        if self.fault == "flush":
            self.fault = ""
            raise self.error
        super().close()


@_NATIVE
@pytest.mark.parametrize("fault", ["write", "flush", "close"])
def test_log_failure_after_publication_precedes_success_json(
    runner: CliRunner, tmp_path: Path, fault: str,
) -> None:
    """Owned telemetry file errors are not hidden by the result writer, even with progress disabled."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = OSError("synthetic log failure")
    log = FaultLog(fault, primary)
    real_open = open
    log_path, output = tmp_path / "log", tmp_path / "out"

    def open_log(path: Any, *args: Any, **kwargs: Any) -> Any:
        """Replace only the selected diagnostic sink, leaving all actual storage operations intact."""
        return log if path == str(log_path) else real_open(path, *args, **kwargs)

    with patch("builtins.open", side_effect=open_log):
        result, _ = _invoke(runner, console, registry, output, ["--json", "--time-scenarios"],
                            global_options=["--log-file", str(log_path)])
    assert result.exit_code == 1 and result.exception is primary
    assert console.out.text == "" and log.close_attempted
    with snapshot_layout(output) as snapshot:
        assert snapshot.graph.roots[0].digest == address(root)
    log.close()


@_NATIVE
def test_secondary_diagnostics_do_not_replace_primary_http_callback_error(
    runner: CliRunner, tmp_path: Path,
) -> None:
    """A transport-boundary caller exception survives scenario diagnostics and display cleanup failures."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = RuntimeError("synthetic primary callback failure")
    console.err.failure = OSError("synthetic secondary diagnostic failure")
    console.err.failure_when = lambda text: "telemetry" in text
    with patch.object(registry, "respond", side_effect=primary):
        result, _ = _invoke(runner, console, registry, tmp_path / "out", ["--time-scenarios"])
    assert result.exception is primary and result.exit_code == 1
    assert console.out.text == "" and not list(tmp_path.iterdir())
    assert any("Failed" in row for row in _rows(console))


@_NATIVE
@pytest.mark.parametrize("structured_telemetry", [False, True])
def test_diagnostics_and_log_never_contain_progress_controls(
    runner: CliRunner, tmp_path: Path, structured_telemetry: bool,
) -> None:
    """Diagnostics and existing logging coordinate around rows; JSON/file channels contain no control sequences."""
    root, objects = _graph("nested", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    handler = logging.StreamHandler(console.err)
    test_logger = logging.getLogger("artifact-command-fixture")
    old_level = test_logger.level
    test_logger.setLevel(logging.WARNING)
    test_logger.addHandler(handler)
    original = registry.respond

    def respond(method: str, url: str, **kwargs: Any) -> StreamResponse:
        """Write an ordinary warning during transfer to exercise the production logging redirection."""
        test_logger.warning("synthetic registry warning")
        return original(method, url, **kwargs)

    log_path = tmp_path / "telemetry.log"
    options = ["--debug-calls", "--time-scenarios", "--time-methods", "--metrics"]
    if structured_telemetry:
        options += ["--telemetry-format", "json"]
    try:
        with patch.object(registry, "respond", side_effect=respond):
            result, _ = _invoke(runner, console, registry, tmp_path / "out", options,
                                global_options=["--log-file", str(log_path)])
    finally:
        test_logger.removeHandler(handler)
        test_logger.setLevel(old_level)
    assert result.exit_code == 0, result.exception
    assert "\x1b" not in log_path.read_text() and "\x1b" not in console.out.text
    assert "synthetic registry warning" in console.err.text
    if structured_telemetry:
        assert "\x1b" not in console.err.text and not _rows(console)
    else:
        assert len(_rows(console, status="Completed")) == len(objects)
    assert handler.stream is console.err


@_NATIVE
@pytest.mark.parametrize("foreign", [False, True])
def test_registry_external_token_realm_and_foreign_challenge_guard(
    runner: CliRunner, tmp_path: Path, wire: WireAdapter, foreign: bool,
) -> None:
    """Real Requests redirects allow registry-issued external realms but reject foreign-origin challenges."""
    config = b"{}"
    root = document(config=edge(config))
    root_url = BASE + "/v2/source/manifests/moving"
    blob_url = BASE + "/v2/source/blobs/" + address(config)

    def registry_request(request: requests.PreparedRequest) -> WireResponse:
        """Issue the challenge only from the actual registry, then serve the root after authentication."""
        if "Authorization" not in request.headers:
            return WireResponse(request, 401, headers={"WWW-Authenticate": challenge(TOKEN_ORIGIN)})
        return WireResponse(request, 200, root)

    wire.routes[root_url] = registry_request
    wire.reply(TOKEN_ORIGIN + "/token", 200, b'{"token":"synthetic-token"}')
    wire.reply(blob_url, 307, headers={"Location": CDN + "/config?signature=synthetic"})
    wire.reply(CDN + "/config", 401 if foreign else 200, b"" if foreign else config,
               {"WWW-Authenticate": challenge("https://foreign.example")} if foreign else {})
    console, output = ArtifactConsole(), tmp_path / "out"
    with (
        _console_streams(runner, console),
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials("synthetic-user", "synthetic-pass")),
        patch("regshape.cli.telemetry.activate_reporting"),  # Legacy BaseAdapter fixture cannot observe reports.
        patch("regshape.cli.artifact.ProgressDisplay", side_effect=console.artifact_display),
    ):
        result = runner.invoke(regshape, ["artifact", "pull", "-a", _SOURCE, "-o", str(output)])
    assert result.exit_code == int(foreign), result.exception
    assert len([item for item in wire.sent if _origin(item.url) == _origin(TOKEN_ORIGIN)]) == 1
    assert all("Authorization" not in item.headers for item in wire.sent if _origin(item.url) == _origin(CDN))
    assert all(_origin(item.url) != _origin("https://foreign.example") for item in wire.sent)
    assert "synthetic-pass" not in console.err.text + console.out.text
    if foreign:
        assert "response origin" in console.err.text and not list(tmp_path.iterdir())
        assert console.out.text == ""
    else:
        assert output.is_dir() and len(_rows(console, status="Completed")) == 2


@_NATIVE
@pytest.mark.parametrize("output_format", list(ArtifactFormat))
@pytest.mark.parametrize("fail_at", [None, ArtifactPhase.PACKAGING, ArtifactPhase.PUBLISHING])
def test_phase_callback_announces_actual_local_work_and_preserves_errors(
    tmp_path: Path, output_format: ArtifactFormat, fail_at: ArtifactPhase | None,
) -> None:
    """The additive terminal-free phase hook reports no fake byte progress and aborts before announced work."""
    root, objects = _graph("simple", "sha256")
    registry, seen = ObjectRegistry(root, objects), []
    primary = RuntimeError("synthetic phase observer failure")
    output = tmp_path / "out"

    def phase(event: ArtifactPhase) -> None:
        """Check that the namespace is still private at each phase boundary and optionally fail."""
        seen.append(event)
        assert not output.exists()
        if event == fail_at:
            raise primary

    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request", side_effect=registry.respond) as send,
        patch("requests.Session.request", side_effect=send),
    ):
        client = RegistryClient(TransportConfig(registry="registry.example"))
        fails = fail_at == ArtifactPhase.PUBLISHING or (
            fail_at == ArtifactPhase.PACKAGING and output_format == ArtifactFormat.OCI_TAR_GZIP
        )
        if fails:
            with pytest.raises(RuntimeError) as caught:
                pull_artifact(client, "source", "moving", output, output_format=output_format, phase_callback=phase)
            assert caught.value is primary and not list(tmp_path.iterdir())
        else:
            result = pull_artifact(client, "source", "moving", output, output_format=output_format, phase_callback=phase)
            assert result.root.digest == address(root)
    expected = [ArtifactPhase.PUBLISHING] if output_format == ArtifactFormat.OCI else [
        ArtifactPhase.PACKAGING, ArtifactPhase.PUBLISHING,
    ]
    assert seen == (expected[:1] if fail_at == ArtifactPhase.PACKAGING else expected)


@_NATIVE
@pytest.mark.parametrize("output_format", list(ArtifactFormat))
@pytest.mark.parametrize("options", [DownloadOptions(), DownloadOptions.legacy()])
def test_preflight_validates_without_reserving_and_race_is_rejected(
    tmp_path: Path, output_format: ArtifactFormat, options: DownloadOptions,
) -> None:
    """Both transports reject a newly occupied name with guidance and no downloads or changes."""
    output = tmp_path / "out"
    preflight_artifact_pull("registry.example", "source", "moving", output, output_format=output_format)
    assert not list(tmp_path.iterdir())
    output.write_bytes(b"racing owner")
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request") as send,
        patch("requests.Session.request") as pooled_send,
    ):
        client = RegistryClient(TransportConfig(registry="registry.example"))
        with pytest.raises(ArtifactError, match="already exists") as caught:
            pull_artifact(
                client, "source", "moving", output,
                output_format=output_format, download_options=options,
            )
    assert str(caught.value) == (
        f"Artifact destination already exists: {str(output)!r}\n"
        "Existing content was not modified. Choose a new --output path.\n"
        "Artifact pulls do not support overwrite or resume."
    )
    send.assert_not_called()
    pooled_send.assert_not_called()
    assert output.read_bytes() == b"racing owner"
    assert set(tmp_path.iterdir()) == {output}


@pytest.mark.parametrize("value", [0, -1, True, 1.5, None])
def test_library_preflight_policy_values_are_strict(value: Any, tmp_path: Path) -> None:
    """CLI positivity does not weaken the underlying non-boolean integer policy contract."""
    with pytest.raises(ValueError, match="positive integer"):
        ArtifactLimits(max_total_bytes=value)
    assert not list(tmp_path.iterdir())


def test_artifact_attempt_restart_has_no_stale_rate_or_double_completion() -> None:
    """Absolute per-attempt counters reset the clock, while skipped/duplicate observations add no rows."""
    terminal, now = Frames(), [0.0]
    with ProgressDisplay(stream=terminal, columns=lambda: 200, clock=lambda: now[0]) as display:
        initial = _observation(kind="blob", identity="blob", digest=address(b"blob"),
                               phase="transferring", total=100)
        display.observe(initial)
        now[0] = 2
        display.observe(replace(initial, bytes_completed=40))
        assert "20 B/s" in terminal.rows[-1]
        now[0] = 3
        retry = replace(initial, attempt=2)
        display.observe(retry)
        assert "0 B / 100 B" in terminal.rows[-1] and "/s" not in terminal.rows[-1]
        now[0] = 5
        display.observe(replace(retry, bytes_completed=10))
        assert "5 B/s" in terminal.rows[-1]
        display.observe(replace(retry, phase="stored", bytes_completed=100))
        display.observe(replace(retry, phase="skipped"))
        assert len(display._finished) == 1
    assert len([row for row in terminal.rows if row]) == 1
    assert "100 B / 100 B" in terminal.rows[-2] and terminal.rows[-2].endswith("Downloaded")


@_NATIVE
@pytest.mark.parametrize(("mode", "outcome"), [
    (mode, outcome) for mode in ("terminal", "no-progress", "json", "nonterminal")
    for outcome in ("success", "failure")
] + [("terminal", "failed-sink"), ("terminal", "shared-result-error")])
def test_changed_etag_artifact_warning_is_coalesced_after_cleanup_and_output(
    runner: CliRunner, tmp_path: Path, mode: str, outcome: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fixed status fixtures exercise deferred command warnings, not the pending ranged engine."""
    monkeypatch.setenv("NO_COLOR", "1")
    root, objects = _graph("simple", "sha256")
    console = ArtifactConsole(shared=False, interactive=mode != "nonterminal")
    if outcome == "shared-result-error":
        console = ArtifactConsole(shared=True)
        console.err = console.out
    registry = ObjectRegistry(root, objects)
    digests = [digest for digest in objects if digest != address(root)]
    output = tmp_path / "out"
    primary = OSError("synthetic progress sink failure")
    if outcome == "failed-sink" and mode == "terminal":
        console.err.failure = primary
        console.err.failure_when = lambda text: "Downloading" in text
    elif outcome == "shared-result-error":
        console.out.failure = primary
        console.out.failure_when = lambda text: "Downloaded complete artifact." in text
    stdout_flushes: list[str] = []
    original_flush, original_write = console.out.flush, console.err.write

    def receive(*args: Any, download_status_callback: Any, **kwargs: Any) -> Any:
        """Inject repeated valid reasons around real verification/publication and resource cleanup."""
        for digest in [*digests, digests[0]]:
            download_status_callback(DownloadStatus(
                digest, digest, "fallback", "full", "etag_changed", None, 2, DownloadStats(),
            ))
        assert "ETag changed" not in console.err.text
        result = pull_artifact(
            *args, **kwargs, download_status_callback=download_status_callback,
        )
        for digest in digests:
            download_status_callback(DownloadStatus(
                digest, digest, "completed", "full", "etag_changed", None, 2, DownloadStats(),
            ))
        assert "ETag changed" not in console.err.text
        if outcome == "failure":
            raise ArtifactError("synthetic post-publication failure")
        return result

    def flush() -> None:
        """Record successful stdout flushes, not a result writer merely returning."""
        original_flush()
        if console.out.text:
            stdout_flushes.append(console.out.text)

    def write(text: str) -> int:
        """Require complete command/telemetry cleanup and successful-output flush before warning."""
        if "Warning: ETag changed" in text:
            display = console.displays[0]
            assert not display._active
            assert display.config.log_file is not None and display.config.log_file.closed
            if outcome == "success":
                assert stdout_flushes and output.exists()
            else:
                assert "Error [" in console.err.text
        return original_write(text)

    with (
        patch("regshape.cli.artifact.pull_artifact", side_effect=receive),
        patch.object(console.out, "flush", side_effect=flush),
        patch.object(console.err, "write", side_effect=write),
    ):
        result, _ = _invoke(
            runner, console, registry, output,
            ["--json"] if mode == "json" else ["--no-progress"] if mode == "no-progress" else [],
            global_options=["--log-file", str(tmp_path / "telemetry.log")],
        )
    if outcome == "failed-sink":
        assert result.exception is primary
        assert "Warning: ETag" not in console.err.text and not console.out.text
        return
    if outcome == "shared-result-error":
        assert result.exception is primary and output.exists()
        assert "Warning:" not in console.err.text
        assert "Error: Download did not complete" not in console.err.text
        return
    assert console.err.text.count("Warning: ETag changed") == 1
    assert "ETag changed for 2 blobs;" in console.err.text
    assert "\x1b" not in console.out.text and "ETag" not in console.out.text
    if outcome == "success":
        assert result.exit_code == 0, result.exception
        assert console.err.text.split("Pull request report", 1)[0].endswith(
            "Warning: ETag changed for 2 blobs; restarted them as full-stream downloads "
            "and verified their digests.\n"
        )
        if mode == "json":
            assert json.loads(console.out.text)["blobs"] == 2
    else:
        assert result.exit_code == 1 and not console.out.text
        assert "verified their digests" not in console.err.text
        assert console.err.text.split("Pull request report", 1)[0].endswith(
            "Warning: ETag changed for 2 blobs; full-stream fallbacks were attempted, "
            "but the operation did not complete.\n"
        )


@_NATIVE
@pytest.mark.parametrize("structured", [False, True])
def test_partial_summary_error_preserves_bytes_and_complete_artifact(
    runner: CliRunner, tmp_path: Path, structured: bool,
) -> None:
    """A partially written final result is never erased by a late progress repaint or output rollback."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = OSError("synthetic partial stdout failure")
    console.out.failure, console.out.partial = primary, 12
    output = tmp_path / "out"
    result, _ = _invoke(
        runner, console, registry, output,
        [*(["--json"] if structured else []), "--telemetry-verbosity", "0"],
    )
    assert result.exception is primary and result.exit_code == 1
    assert len(console.out.text) == 12 and "\x1b" not in console.out.text
    assert console.terminal.rows[-1].endswith(console.out.text.split("\n")[-1])
    assert len(_rows(console, status="Completed")) == (0 if structured else len(objects))
    with snapshot_layout(output) as snapshot:
        assert snapshot.graph.roots[0].digest == address(root)


@_NATIVE
@pytest.mark.parametrize("alias", ["--artifact", "-a", "--image-ref", "-i"])
def test_alias_and_sha512_insecure_command_contract(
    runner: CliRunner, tmp_path: Path, alias: str,
) -> None:
    """The registered command retains shared aliases, strict SHA-512 sources and the global HTTP option."""
    root, objects = _graph("simple", "sha512")
    registry = ObjectRegistry(root, objects, "sha512")
    output = tmp_path / "out"
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("requests.request", side_effect=registry.respond) as send,
        patch("requests.Session.request", side_effect=send),
    ):
        result = runner.invoke(regshape, [
            "--insecure", "artifact", "pull", alias,
            "registry.example/source@" + address(root, "sha512"), "-o", str(output), "--json",
        ])
    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout)["root"]["digest"] == address(root, "sha512")
    assert all(_origin(call.args[1]) == _origin("http://registry.example") for call in send.call_args_list)


def test_conflicting_aliases_do_not_construct_a_client(runner: CliRunner, tmp_path: Path) -> None:
    """A conflicting legacy/preferred selector fails before auth rather than choosing an arbitrary source."""
    with patch("regshape.libs.transport.client.resolve_auth_credentials") as credentials:
        result = runner.invoke(regshape, [
            "artifact", "pull", "-a", _SOURCE, "-i", _SOURCE + "different",
            "-o", str(tmp_path / "out"),
        ])
    assert result.exit_code == 2 and "Conflicting reference options" in result.stderr
    credentials.assert_not_called()
    assert not list(tmp_path.iterdir())


class StorageWriteFault:
    """Borrow a real binary file and fail only its write boundary; delegate cleanup unchanged."""

    def __init__(self, stream: Any, error: OSError) -> None:
        """Retain the real opened file and exact simulated disk failure."""
        self.stream, self.error = stream, error

    def write(self, data: bytes) -> int:
        """Simulate a full disk without accepting any payload bytes."""
        raise self.error

    def __getattr__(self, name: str) -> Any:
        """Expose the real file's identity, flush and close for production cleanup."""
        return getattr(self.stream, name)


@_NATIVE
@pytest.mark.parametrize("stage", ["receive", "metadata", "packaging", "publication"])
@pytest.mark.parametrize("structured", [False, True])
def test_operation_owned_filesystem_errors_use_command_diagnostics(
    runner: CliRunner, tmp_path: Path, stage: str, structured: bool,
) -> None:
    """Real command execution formats disk faults while owned cleanup removes incomplete output."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = OSError(errno.ENOSPC, "synthetic disk full")
    real_fdopen = os.fdopen
    real_create = SafeDirectory.create_file
    real_move = NativeFilesystem.move

    def fdopen(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        """Keep real file acquisition/identity, injecting failure only at received-body writes."""
        stream = real_fdopen(fd, mode, *args, **kwargs)
        return StorageWriteFault(stream, primary) if stage == "receive" and mode == "wb" else stream

    def create_file(directory: SafeDirectory, name: str) -> SafeFile:
        """Fail selected metadata/archive file creation without replacing the graph or publication operation."""
        if (stage == "metadata" and name == "oci-layout") or (stage == "packaging" and name == "output.tar.gz"):
            raise primary
        return real_create(directory, name)

    def move(native: NativeFilesystem, source_fd: int, source: str, target_fd: int, target: str) -> None:
        """Leave native probes intact and fail only installation of the final caller-selected name."""
        if stage == "publication" and target == "out":
            raise primary
        real_move(native, source_fd, source, target_fd, target)

    options = ["--json"] if structured else []
    if stage == "packaging":
        options += ["--format", "oci-tar-gzip"]
    with (
        patch("os.fdopen", side_effect=fdopen),
        patch.object(SafeDirectory, "create_file", new=create_file),
        patch.object(NativeFilesystem, "move", new=move),
    ):
        result, send = _invoke(runner, console, registry, tmp_path / "out", options)
    assert send.called and result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert f"Error [{_SOURCE}]: [Errno {errno.ENOSPC}] synthetic disk full" in console.err.text
    assert "Traceback" not in console.err.text and console.out.text == ""
    assert not list(tmp_path.iterdir())


@_NATIVE
@pytest.mark.parametrize("options", [[], ["--json"], ["--no-progress"], ["--telemetry-format", "json"]])
def test_signed_redirect_transport_failure_never_prints_query_credentials(
    runner: CliRunner, tmp_path: Path, wire: WireAdapter, options: list[str],
) -> None:
    """Requests failures from an actual signed redirect emit only a safe type, never their raw URL message."""
    config = b"{}"
    root = document(config=edge(config))
    signed_url = CDN + "/config?signature=synthetic-signed-secret"
    wire.reply(BASE + "/v2/source/manifests/moving", 200, root)
    wire.reply(BASE + "/v2/source/blobs/" + address(config), 307, headers={"Location": signed_url})

    def failed_connection(request: requests.PreparedRequest) -> WireResponse:
        """Fail at the HTTP adapter boundary with the sensitive URL Requests exceptions can carry."""
        raise requests.exceptions.SSLError(f"synthetic TLS connection failure for {request.url}")

    wire.routes[CDN + "/config"] = failed_connection
    console, output, log_path = ArtifactConsole(), tmp_path / "out", tmp_path / "telemetry.log"
    with (
        _console_streams(runner, console),
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("regshape.cli.telemetry.activate_reporting"),  # Keep timing/security checks on the legacy BaseAdapter.
        patch("regshape.cli.artifact.ProgressDisplay", side_effect=console.artifact_display),
    ):
        result = runner.invoke(regshape, [
            "--log-file", str(log_path), "artifact", "pull", "-a", _SOURCE,
            "-o", str(output), "--time-scenarios", *options,
        ])
    assert result.exit_code == 1 and isinstance(result.exception, SystemExit)
    assert f"Error [{_SOURCE}]: Transport failed (SSLError)" in console.err.text
    assert console.out.text == "" and not output.exists()
    diagnostics = console.err.text + log_path.read_text()
    assert "synthetic-signed-secret" not in diagnostics and signed_url not in diagnostics
    assert "Traceback" not in diagnostics
    assert any(_origin(item.url) == _origin(CDN) for item in wire.sent)
    assert not list(tmp_path.glob(".regshape-*"))


@_NATIVE
def test_request_exception_from_progress_sink_preserves_identity(runner: CliRunner, tmp_path: Path) -> None:
    """The operation error formatter must not capture a same-typed error raised by the observer sink."""
    root, objects = _graph("simple", "sha256")
    console, registry = ArtifactConsole(), ObjectRegistry(root, objects)
    primary = requests.ConnectionError("synthetic observer sink failure")
    console.err.failure = primary
    console.err.failure_when = lambda text: "Downloading" in text
    result, _ = _invoke(runner, console, registry, tmp_path / "out")
    assert result.exit_code == 1 and result.exception is primary
    assert console.out.text == "" and not list(tmp_path.iterdir())
