"""Profile six real artifact paths using bounded, deterministic offline fixtures.

Run as a module with --output for fresh-process raw samples. Test-only wrappers
count successful binary stream reads/writes and hashlib input, NOT physical
device traffic. Timings include instrumentation; nested process-CPU spans overlap.
Paired timing excludes these probes; rendered/resource samples run separately.
No existing benchmark fixture, threshold or approval is reused or modified.
"""

from __future__ import annotations

import argparse
import base64
import ctypes
import gzip
import hashlib
import io
import json
import math
import os
import platform
import random
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tracemalloc
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path
from typing import BinaryIO
from unittest.mock import patch

from requests.sessions import Session
from urllib3.response import HTTPResponse

from regshape.libs.artifacts import archive, download, operations
from regshape.libs.artifacts.graph import (
    OCI_INDEX,
    OCI_MANIFEST,
    GraphPlan,
    VerifiedGraph,
)
from regshape.libs.artifacts.models import ArtifactLimits
from regshape.libs.artifacts.storage import ContentStore, SafeDirectory
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions
from regshape.libs.manifests.download import _DownloadFile
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.libs.validation import ValidationProgress
from regshape.tests.artifact_fixtures import address, document, edge, write_layout

CASES = (
    "parallel-pull", "legacy-pull", "directory-publication", "archive-packing",
    "directory-snapshot", "archive-snapshot",
)
PAIRED_CASES = (*CASES, "sequential-pull")
OBSERVERS = ("none", "no-op", "rendered")
SHAPES = {"chunk-boundary": 65_537, "shared": 1_048_593}
PROTOCOL = {
    "status": "measured-only-with-paired-option",
    "minimum_pairs_per_fixture_path": 7,
    "pair_order": ["none,no-op", "no-op,none"],
    "median_no_op_overhead_limit_percent": 5,
    "formula": "100 * (median(no_op_seconds) / median(no_callback_seconds) - 1)",
    "progress_only_content_reads_scans": 0,
    "rendering": "measure separately; no rendered 5% guarantee",
    "noise_policy": "inconclusive blocks W7; increase bounded repetitions only within approval",
}


class _Terminal(io.StringIO):
    """Count rendered output without retaining text, frames or content-sized history."""

    encoding = "utf-8"

    def __init__(self) -> None:
        """Start bounded scalar counters; this borrowed sink has no operating-system handle."""
        super().__init__()
        self.writes = self.characters = self.frames = 0

    def isatty(self) -> bool:
        """Enable production rendering explicitly for this synthetic terminal."""
        return True

    def write(self, text: str) -> int:
        """Count accepted output, never buffer the rendered transcript."""
        self.writes += 1
        self.characters += len(text)
        return len(text)


def _noop(event: ValidationProgress) -> None:
    """Accept an SDK observation without counting, retaining or rendering it."""


@contextmanager
def observer_scope(mode: str, *, counted: bool):
    """Yield callback/display and scalar counts; import the CLI only in rendered mode.

    Timing no-op callbacks do no additional work. Resource samples count actual
    invocations separately, and rendered frames count draws that write output.
    No callback or content/event history is installed for disabled observations.

    :raises ValueError: For an unsupported mode, naming the value and allowed modes.
    """
    if mode not in OBSERVERS:
        raise ValueError(
            f"Unknown validation observer {mode!r}; expected one of: {', '.join(OBSERVERS)}",
        )
    counts = {"validation": 0, "receipt": 0}
    sink = _Terminal()
    with ExitStack() as stack:
        display = None
        if mode == "rendered":
            from regshape.cli.progress import ProgressDisplay

            display = ProgressDisplay(
                stream=sink, validation=True, columns=lambda: 120, total_blobs=None,
            )
            draw = display._draw

            def drawing(*, force=False):
                """Count actual frame writes, excluding coalesced draw attempts."""
                before = sink.writes
                result = draw(force=force)
                sink.frames += int(sink.writes != before)
                return result

            stack.enter_context(patch.object(display, "_draw", drawing))
            stack.enter_context(patch.object(display, "_terminal_rows", return_value=8))
            stack.enter_context(display)

        def validation(event):
            """Count resource-only callback invocations and forward real SDK facts."""
            if counted:
                counts["validation"] += 1
            if display is not None:
                display.observe_validation(event)

        def receipt(event):
            """Forward receipt facts only for the separately measured rendered mode."""
            counts["receipt"] += 1
            if display is not None:
                display.observe(event)

        callback = None if mode == "none" else (
            validation if counted or display is not None else _noop
        )
        yield callback, receipt if display is not None else None, counts, sink


class _RusageV2(ctypes.Structure):
    """Match Darwin's stable rusage_info_v2 ABI for this process's disk I/O counters.

    The UUID and sixteen accounting fields precede the two disk counters.
    Field order/types follow sys/resource.h, RUSAGE_INFO_V2 (flavor 2).
    """

    _fields_ = [("uuid", ctypes.c_uint8 * 16)] + [
        (name, ctypes.c_uint64) for name in (
            "user_time", "system_time", "pkg_idle_wkups", "interrupt_wkups",
            "pageins", "wired_size", "resident_size", "phys_footprint",
            "proc_start_abstime", "proc_exit_abstime", "child_user_time",
            "child_system_time", "child_pkg_idle_wkups", "child_interrupt_wkups",
            "child_pageins", "child_elapsed_abstime", "disk_read_bytes", "disk_write_bytes",
        )
    ]


def physical_io() -> dict[str, int]:
    """Read kernel-accounted process storage bytes, not application stream bytes.

    Darwin uses proc_pid_rusage v2; Linux uses /proc/self/io read_bytes/write_bytes.
    Cache hits and delayed writeback affect these process-wide counters; they are
    not hardware-bus traffic or a per-file attribution. Unsupported/unavailable
    counters fail explicitly rather than being replaced with zero.
    """
    if sys.platform == "darwin":
        library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        read_usage = library.proc_pid_rusage
        read_usage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.POINTER(_RusageV2)]
        read_usage.restype = ctypes.c_int
        usage = _RusageV2()
        if read_usage(os.getpid(), 2, ctypes.byref(usage)) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error))
        return {"read_bytes": usage.disk_read_bytes, "write_bytes": usage.disk_write_bytes}
    if sys.platform == "linux":
        counters = dict(line.split(": ", 1) for line in Path("/proc/self/io").read_text().splitlines())
        return {"read_bytes": int(counters["read_bytes"]),
                "write_bytes": int(counters["write_bytes"])}
    raise ValueError("Kernel I/O profiling requires Linux/macOS")


def build_fixture(root: Path, shape: str) -> dict:
    """Write at most ~1 MiB unique content, with shared edges, inline config and an empty blob.

    :returns: Source-derived byte/edge expectations, not measured operation I/O.
    :raises KeyError: For an unknown fixed shape; arbitrary sizes are unsupported.
    """
    payload = random.Random(307).randbytes(SHAPES[shape])
    config = b"{}"
    manifest = document(
        config=edge(config, data=base64.b64encode(config).decode("ascii")),
        layers=[edge(b""), edge(payload), edge(payload)],
    )
    index = document(children=[edge(manifest, OCI_MANIFEST)] * 2)
    objects = {address(raw): raw for raw in (index, manifest, config, b"", payload)}
    layout = root / "layout"
    write_layout(layout, index, objects)
    files = {"oci-layout": (layout / "oci-layout").read_bytes(),
             "index.json": (layout / "index.json").read_bytes()}
    files.update({"blobs/" + digest.replace(":", "/"): raw for digest, raw in objects.items()})
    with (root / "fixture.tar.gz").open("xb") as target:
        with gzip.GzipFile(fileobj=target, mode="wb", mtime=0, filename="") as zipped:
            with tarfile.open(fileobj=zipped, mode="w|", format=tarfile.USTAR_FORMAT) as tar:
                for name, raw in sorted(files.items()):
                    member = tarfile.TarInfo(name)
                    member.size = len(raw)
                    member.mode = 0o600
                    tar.addfile(member, io.BytesIO(raw))
    return {
        "root": index, "objects": objects,
        "source_expectations": {
            "unique_objects": len(objects), "descriptor_occurrences": 7,
            "reused_references": 2, "unique_content_bytes": sum(map(len, objects.values())),
            "document_bytes": len(index) + len(manifest), "inline_bytes": len(config),
            "wrapper_bytes": sum(len(files[name]) for name in ("oci-layout", "index.json")),
            "compressed_input_bytes": (root / "fixture.tar.gz").stat().st_size,
            "expanded_tar_bytes": (sum(512 + len(raw) + (-len(raw) % 512)
                                       for raw in files.values()) + 1024 + 10239) // 10240 * 10240,
        },
    }


class _Stream:
    """Borrow a binary stream; charge only completed calls without buffering or draining."""

    def __init__(self, source: BinaryIO, meter: "Meter", category: str) -> None:
        """Retain the real stream and a content/metadata/spool classification."""
        self.source, self.meter, self.category = source, meter, category

    def __getattr__(self, name):
        """Forward handle, position and lifetime operations to the original stream."""
        return getattr(self.source, name)

    def read(self, size=-1):
        """Count returned bytes, including zero-byte EOF calls, without additional reads."""
        start = time.perf_counter_ns()
        data = self.source.read(size)
        self.meter.add("file_read_wall_ns", time.perf_counter_ns() - start)
        self.meter.add("read_calls", 1)
        self.meter.add(self.category + "_read_bytes", len(data))
        return data

    def write(self, data):
        """Count actual accepted bytes, preserving short writes and raised failures."""
        start = time.perf_counter_ns()
        count = self.source.write(data)
        self.meter.add("file_write_wall_ns", time.perf_counter_ns() - start)
        if not isinstance(count, int):
            raise RuntimeError("Profiling requires a byte-counting binary sink")
        self.meter.add("write_calls", 1)
        self.meter.add(self.category + "_write_bytes", count)
        return count

    def seek(self, offset, whence=0):
        """Record cursor movement separately from reads; seeking is never payload I/O."""
        before = self.source.tell()
        after = self.source.seek(offset, whence)
        self.meter.add("seek_calls", 1)
        self.meter.add("seek_forward_bytes" if after >= before else "seek_backward_bytes",
                       abs(after - before))
        return after


class _Hash:
    """Borrow a real hasher and count its input bytes, not digest output or CRC work."""

    def __init__(self, source, meter: "Meter") -> None:
        """Retain the already-created algorithm instance without adding hashing."""
        self.source, self.meter = source, meter

    def __getattr__(self, name):
        """Preserve digest/hexdigest and algorithm properties."""
        return getattr(self.source, name)

    def update(self, data):
        """Charge successful hash updates only; errors retain their original type."""
        start = time.perf_counter_ns()
        result = self.source.update(data)
        self.meter.add("hash_wall_ns", time.perf_counter_ns() - start)
        self.meter.add("hash_bytes", len(data))
        return result


class Meter:
    """Own process-local, thread-safe counters and inclusive labeled timing spans.

    Counter attribution uses the innermost active phase. Worker threads without
    a caller phase perform acquisition. CPU spans are process-wide, not per-thread,
    and must not be summed. Monkeypatches are test-only and restored on failure.
    """

    def __init__(self, objects: dict[str, bytes]) -> None:
        """Recognize only fixture content addresses; retain no content/event history."""
        self.names = {digest.split(":")[1] for digest in objects}
        self.local = threading.local()
        self.thread = threading.get_ident()
        self.lock = threading.Lock()
        self.counts: dict[str, Counter[str]] = defaultdict(Counter)
        self.spans: list[dict[str, str | int | float]] = []

    def add(self, key: str, amount: int) -> None:
        """Increment the current phase atomically, including downloader worker activity."""
        phase = getattr(self.local, "phase", (
            "orchestration" if threading.get_ident() == self.thread else "acquisition"
        ))
        with self.lock:
            self.counts[phase][key] += amount

    @contextmanager
    def phase(self, name: str):
        """Record start/end monotonic and process CPU times, restoring nested attribution."""
        old = getattr(self.local, "phase", None)
        self.local.phase = name
        start, cpu = time.perf_counter_ns(), time.process_time_ns()
        try:
            yield
        finally:
            end, cpu_end = time.perf_counter_ns(), time.process_time_ns()
            with self.lock:
                self.spans.append({
                    "phase": name, "start_monotonic_ns": start, "end_monotonic_ns": end,
                    "wall_seconds": (end - start) / 1e9,
                    "process_cpu_seconds": (cpu_end - cpu) / 1e9,
                })
            if old is None:
                del self.local.phase
            else:
                self.local.phase = old

    def timed(self, function, phase: str):
        """Wrap an existing call without changing its inputs, return value or exception."""
        @wraps(function)
        def measured(*args, **kwargs):
            """Attribute the borrowed invocation and its nested work to a labeled span."""
            with self.phase(phase):
                result = function(*args, **kwargs)
                if isinstance(result, (GraphPlan, VerifiedGraph)):
                    self.add("unique_objects", len(result.objects))
                    self.add("descriptor_occurrences",
                             len(result.roots) + sum(len(item.children) for item in result.objects))
                    self.add("reused_references", result.reused_references)
                return result
        return measured

    @contextmanager
    def observe(self):
        """Install binary I/O, hashing and phase probes only for this measured invocation."""
        read_file, create_file = SafeDirectory.read_file, SafeDirectory.create_file
        download_enter = _DownloadFile.__enter__
        new_hash = hashlib.new
        raw_read = HTTPResponse.read
        emit = operations._Observation.emit

        def safe_file(function):
            """Classify safe handle streams once, retaining original close/error ownership."""
            @wraps(function)
            def opened(directory, name):
                """Return the production SafeFile with a transparent counted borrowed stream."""
                result = function(directory, name)
                category = ("content" if name in self.names else
                            "spool" if name == "archive.tar" else
                            "compressed" if name.endswith(".gz") else "metadata")
                result.file = _Stream(result.file, self, category)
                return result
            return opened

        def receiving(output):
            """Count manifest/blob file writes at their shared exclusive receive boundary."""
            result = download_enter(output)
            output.file = _Stream(output.file, self, "receive")
            return result

        def hashing(name, data=b"", **kwargs):
            """Count initial hashlib input as well as subsequent updates, without rehashing."""
            start = time.perf_counter_ns()
            result = new_hash(name, data, **kwargs)
            self.add("hash_wall_ns", time.perf_counter_ns() - start)
            self.add("hash_bytes", len(data))
            return _Hash(result, self)

        def network(response, *args, **kwargs):
            """Count bytes actually returned by urllib3's raw entity reader, not server sends."""
            start = time.perf_counter_ns()
            data = raw_read(response, *args, **kwargs)
            self.add("network_read_wall_ns", time.perf_counter_ns() - start)
            self.add("network_receive_bytes", len(data) if data is not None else 0)
            return data

        def emitting(row, phase):
            """Count existing internal dispatch attempts separately from validation callbacks."""
            self.add("existing_progress_dispatches", 1)
            return emit(row, phase)

        with ExitStack() as stack:
            for name, replacement in (("read_file", safe_file(read_file)),
                                      ("create_file", safe_file(create_file))):
                stack.enter_context(patch.object(SafeDirectory, name, replacement))
            stack.enter_context(patch.object(_DownloadFile, "__enter__", receiving))
            stack.enter_context(patch.object(hashlib, "new", hashing))
            stack.enter_context(patch.object(HTTPResponse, "read", network))
            stack.enter_context(patch.object(operations._Observation, "emit", emitting))
            for module, name, phase in (
                (operations, "download_manifest", "acquisition"),
                (operations, "_get_blob_with_context", "acquisition"),
                (operations, "plan_graph", "graph-discovery"),
                (download, "receive_graph_blobs", "blob-acquisition"),
                (operations, "verify_graph", "graph-verification"),
                (operations, "_publish", "directory-publication"),
                (operations, "write_archive", "archive-packing"),
                (archive, "verify_graph", "graph-verification"),
                (archive, "_inflate", "archive-inflate"),
                (archive, "_preflight", "archive-preflight"),
                (archive, "_copy_members", "archive-copy"),
                (ContentStore, "copy_from", "snapshot-copy"),
                (SafeDirectory, "publish_file", "archive-publication"),
            ):
                stack.enter_context(patch.object(module, name, self.timed(getattr(module, name), phase)))
            yield


@contextmanager
def loopback(fixture: dict):
    """Serve only fixed synthetic bytes on loopback; join/close the owned server on every exit.

    No registry authentication, host credential store, environment proxy or
    netrc lookup is involved. Every Requests session created during the fixture,
    including pooled worker sessions, disables trust_env. The real client still
    exercises production pooled/legacy transport and receive hashing.
    """
    initialize_session = Session.__init__

    def isolated_session(session, *args, **kwargs):
        """Retain normal session setup but forbid environment proxy/netrc inheritance."""
        initialize_session(session, *args, **kwargs)
        session.trust_env = False

    class Handler(BaseHTTPRequestHandler):
        """Serve the deterministic pinned documents/blobs with explicit identity framing."""

        def log_message(self, *args):
            """Suppress synthetic access logs; raw reports contain counters, not URLs."""

        def do_GET(self):
            """Return the fixture root/tag or exact address, and fail unknown requests."""
            reference = self.path.rsplit("/", 1)[-1]
            body = fixture["root"] if reference == "moving" else fixture["objects"].get(reference)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Type", OCI_INDEX if body == fixture["root"] else (
                OCI_MANIFEST if b'"schemaVersion"' in body[:80] else "application/octet-stream"
            ))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
    thread.start()
    try:
        with (
            patch("regshape.libs.transport.client.resolve_auth_credentials",
                  return_value=RegistryCredentials(None, None)),
            patch.object(Session, "__init__", isolated_session),
        ):
            yield RegistryClient(TransportConfig(
                f"127.0.0.1:{server.server_port}", insecure=True, timeout=5,
            ))
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        if thread.is_alive():
            raise RuntimeError("Profiling loopback server did not stop")


def filesystem(path: Path) -> str:
    """Identify only the filesystem type, never persist a mount path or device identity."""
    if sys.platform == "darwin":
        device = subprocess.check_output(["df", str(path)], text=True).splitlines()[-1].split()[0]
        info = subprocess.check_output(["diskutil", "info", device], text=True)
        for line in info.splitlines():
            if "File System Personality:" in line:
                return line.split(":", 1)[1].strip()
        raise RuntimeError("Filesystem type was not reported")
    return subprocess.check_output(["stat", "-f", "-c", "%T", str(path)], text=True).strip()


def peak_rss_bytes() -> int:
    """Return post-exec process high-water resident bytes, including imports and fixture setup."""
    if sys.platform == "linux":
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
        raise RuntimeError("Post-exec VmHWM unavailable")
    import resource
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def sample(case: str, shape: str, *, observer: str = "none", probes: bool = True) -> dict:
    """Measure one bounded path; all setup is outside probes and all owned storage is cleaned.

    Observer construction is outside the measurement; teardown/final draws
    finish inside the timing, tracing and I/O boundary on success or failure.

    :param observer: Disabled, true no-op, or separately measured production rendering.
    :param probes: Enable stream/hash/tracing probes; false isolates wall/CPU timing.
    :raises ValueError: For an unknown path/mode or unsupported platform, before fixture effects.
    :raises AssertionError: If the real operation violates graph or cleanup expectations.
    """
    if (
        case not in PAIRED_CASES or shape not in SHAPES or observer not in OBSERVERS
        or sys.platform not in ("darwin", "linux")
    ):
        raise ValueError("A fixed profiling path/shape and native Linux/macOS are required")
    with tempfile.TemporaryDirectory(prefix="regshape-w1-") as temporary:
        root = Path(temporary).resolve()
        fixture = build_fixture(root, shape)
        meter = Meter(fixture["objects"])
        fs = filesystem(root)
        with ExitStack() as resources:
            resources.enter_context(patch.object(tempfile, "tempdir", str(root)))
            client = resources.enter_context(loopback(fixture)) if case.endswith("-pull") else None
            snapshot = None
            if case == "archive-packing":
                snapshot = resources.enter_context(operations.DirectorySnapshot(root / "layout"))
            parent = staging = None
            if case in ("archive-packing", "directory-publication"):
                parent = resources.enter_context(SafeDirectory.open(root))
            if case == "directory-publication":
                assert parent is not None
                namespace = resources.enter_context(SafeDirectory.private_namespace(parent))
                staging = namespace.temporary()
                store = ContentStore(staging, writable=True)
                for digest, raw in fixture["objects"].items():
                    store.put(digest, raw)
            wrapper = (root / "layout" / "index.json").read_bytes()
            with ExitStack() as observing:
                callback, receipt, counts, sink = observing.enter_context(
                    observer_scope(observer, counted=probes),
                )
                io_before = physical_io()
                if probes:
                    tracemalloc.start()
                wall, cpu = time.perf_counter(), time.process_time()
                peak_python = None
                try:
                    with ExitStack() as measurement:
                        if probes:
                            measurement.enter_context(meter.observe())
                            measurement.enter_context(meter.phase(case))
                        measurement.enter_context(observing.pop_all())
                        if client is not None:
                            result = operations.pull_artifact(
                                client, "repo", "moving", root / "out",
                                download_options=DownloadOptions(
                                    transport="legacy" if case == "legacy-pull" else "pooled",
                                    concurrency=1 if case != "parallel-pull" else 3,
                                    ranges_per_blob=1,
                                ),
                                validation_callback=callback, progress_callback=receipt,
                            )
                            assert result.bytes_stored == fixture["source_expectations"]["unique_content_bytes"]
                        elif case == "directory-publication":
                            assert parent is not None and staging is not None
                            operations._publish(parent, staging, "out", wrapper)
                        elif case == "archive-packing":
                            assert snapshot is not None and parent is not None
                            archive.write_archive(
                                snapshot.store, snapshot.graph, wrapper,
                                parent, "out", ArtifactLimits(), validation_callback=callback,
                            )
                        else:
                            with operations.snapshot_layout(
                                root / ("layout" if case == "directory-snapshot" else "fixture.tar.gz"),
                                validation_callback=callback,
                            ) as verified:
                                graph = verified.graph
                            assert len(graph.objects) == fixture["source_expectations"]["unique_objects"]
                            assert graph.reused_references == fixture["source_expectations"]["reused_references"]
                    wall_seconds, cpu_seconds = time.perf_counter() - wall, time.process_time() - cpu
                    if probes:
                        _, peak_python = tracemalloc.get_traced_memory()
                finally:
                    if probes:
                        tracemalloc.stop()
                io_after = physical_io()
        assert {entry.name for entry in root.iterdir()} == (
            {"layout", "fixture.tar.gz", "out"} if case.endswith("-pull") or
            case in ("directory-publication", "archive-packing") else {"layout", "fixture.tar.gz"}
        ), "Owned snapshot/spool namespace leaked"
        report = {
            "case": case, "shape": shape, "filesystem": fs,
            "source_expectations": fixture["source_expectations"],
            "observed": dict(sorted((name, dict(counts)) for name, counts in meter.counts.items())),
            "spans": meter.spans, "peak_python_traced_bytes": peak_python,
            "peak_process_rss_bytes": peak_rss_bytes(),
            "observer": observer, "probes": probes,
            "wall_seconds": wall_seconds, "process_cpu_seconds": cpu_seconds,
            "validation_callback_count": counts["validation"] if probes else None,
            "validation_callback_status": "counted" if probes else "not-counted-timing",
            "validation_observer_applicable": case != "directory-publication",
            "external_progress_callbacks": counts["receipt"], "rendered_frames": sink.frames,
            "rendered_characters": sink.characters,
            "kernel_storage_io_bytes": {
                name: io_after[name] - io_before[name] for name in io_before
            },
            "kernel_storage_io_scope": "process-wide operation delta; cache/writeback apply",
        }
    assert not root.exists(), "Fixture cleanup failed"
    return {**report, "cleanup_verified": True}


def source_identity() -> dict:
    """Bind the driver, fixture helpers and actual artifact/receive implementation source."""
    source = Path(__file__).resolve().parents[1]
    paths = [Path(__file__), Path(__file__).with_name("artifact_fixtures.py")]
    for package in ("artifacts", "blobs", "manifests", "transport"):
        paths.extend(sorted((source / "libs" / package).glob("*.py")))
    paths.extend([source / "libs" / "validation.py", source / "cli" / "progress.py"])
    return {str(path.relative_to(source)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}


def candidate_identity() -> dict:
    """Snapshot revision, tracked dirtiness and source hashes from this installed checkout.

    Git discovery is relative to the driver, never the caller's working
    directory. Capture before launching workers so unavailable provenance
    fails before sampling, then compare again before returning the report.
    """
    directory = Path(__file__).resolve().parent
    return {
        "candidate_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=directory, text=True,
        ).strip(),
        "tracked_worktree_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=directory, text=True,
        )),
        "source_sha256": source_identity(),
    }


def _run_sample(command: list[str], *, timeout: float = 120) -> str:
    """Reap a worker and remove parent-owned fixture storage even after timeout or interruption.

    Called on the driver thread. TMPDIR contains every child-created fixture,
    snapshot and spool. SIGTERM unwinds ownership before restoring the original
    handler. The timeout is in seconds; errors propagate after cleanup.
    """
    def terminate(signum, frame):
        """Convert termination into normal unwinding with the conventional signal exit status."""
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, terminate)
    try:
        with tempfile.TemporaryDirectory(prefix="regshape-w1-driver-") as temporary:
            return subprocess.check_output(
                command, timeout=timeout, text=True,
                env={**os.environ, "TMPDIR": temporary},
            )
    finally:
        signal.signal(signal.SIGTERM, previous)


def work_signature(sample_result: dict) -> dict:
    """Extract actual byte/call/pass counts, excluding observer cost and clock noise."""
    return {
        phase: {key: value for key, value in counters.items()
                if key.endswith("_bytes") or key in (
                    "read_calls", "write_calls", "seek_calls", "unique_objects",
                    "descriptor_occurrences", "reused_references",
                )}
        for phase, counters in sample_result["observed"].items()
    }


def paired_gate(pairs: list[dict]) -> dict:
    """Apply the fixed median gate and a paired-bootstrap uncertainty guard.

    All seven pairs contribute. A point estimate over 5% fails; otherwise a
    95% bootstrap upper bound above 5% is inconclusive, never a success.
    Repetitions are averaged within a sample, not misrepresented as new pairs.
    """
    if len(pairs) < 7:
        raise ValueError("At least seven complete pairs are required")
    none = [pair["none"] for pair in pairs]
    noop = [pair["no-op"] for pair in pairs]
    if any(not math.isfinite(value) or value <= 0 for value in (*none, *noop)):
        raise ValueError("Paired wall times must be finite and positive")
    overhead = 100 * (statistics.median(noop) / statistics.median(none) - 1)
    randomizer = random.Random(313)
    estimates = []
    for _ in range(2000):
        indexes = randomizer.choices(range(len(pairs)), k=len(pairs))
        estimates.append(100 * (
            statistics.median(noop[index] for index in indexes)
            / statistics.median(none[index] for index in indexes) - 1
        ))
    estimates.sort()
    lower, upper = estimates[49], estimates[1949]
    over_budget = overhead > 5 and not math.isclose(overhead, 5, rel_tol=0, abs_tol=1e-12)
    conclusive = upper <= 5 or math.isclose(upper, 5, rel_tol=0, abs_tol=1e-12)
    return {
        "status": "over-budget" if over_budget else ("passed" if conclusive else "inconclusive"),
        "pairs": len(pairs), "median_no_callback_seconds": statistics.median(none),
        "median_no_op_seconds": statistics.median(noop),
        "no_op_overhead_percent": overhead,
        "bootstrap_95_percent_interval": [lower, upper],
        "limit_percent": 5,
    }


def paired_report(repetitions: int) -> dict:
    """Run fixed fixtures sequentially; retain every pair and separate rendered/I/O probes.

    Each timing worker executes at most twenty bounded operations, with setup
    excluded from every timed interval. Resource probes are separate fresh
    processes. Capture provenance before sampling and retain the final identity
    separately; a changed checkout invalidates every gate without discarding data.
    Timing groups retain the integer repetition count and separate raw samples.
    A failed operation aborts explicitly rather than becoming data.
    """
    if not 1 <= repetitions <= 20:
        raise ValueError("Repetitions must be between 1 and 20")
    candidate = candidate_identity()
    timing, resources, gates = [], [], []
    for shape in SHAPES:
        for case in PAIRED_CASES:
            pairs = []
            for number in range(7):
                order = ("none", "no-op") if number % 2 == 0 else ("no-op", "none")
                pair = {}
                for mode in order:
                    command = [
                        sys.executable, "-m", "regshape.tests.benchmark_validation_progress",
                        "--worker", case, "--shape", shape, "--observer", mode,
                        "--timing", "--repetitions", str(repetitions),
                    ]
                    raw = json.loads(_run_sample(command))
                    pair[mode] = statistics.mean(value["wall_seconds"] for value in raw)
                    timing.append({
                        "case": case, "shape": shape, "pair": number + 1,
                        "order": list(order), "observer": mode,
                        "command": ["python", *command[1:]], "repetitions": repetitions,
                        "repetition_samples": raw,
                    })
                pairs.append(pair)
            probes = []
            for number in range(3):
                for mode in OBSERVERS:
                    command = [
                        sys.executable, "-m", "regshape.tests.benchmark_validation_progress",
                        "--worker", case, "--shape", shape, "--observer", mode,
                    ]
                    value = json.loads(_run_sample(command))
                    probes.append(value)
                    resources.append({
                        **value, "sample": number + 1, "command": ["python", *command[1:]],
                    })
            identical_work = all(work_signature(value) == work_signature(probes[0]) for value in probes)
            gate = paired_gate(pairs)
            if not identical_work:
                gate["status"] = "extra-work"
            gates.append({
                "case": case, "shape": shape, **gate,
                "identical_observed_work": identical_work,
                "observer_applicable": case != "directory-publication",
            })
    final_candidate = candidate_identity()
    consistent = candidate == final_candidate
    if not consistent:
        for gate in gates:
            gate["status"] = "source-changed"
    return {
        "schema_version": 2, "purpose": "W7 paired overhead and separate rendered resource evidence",
        **candidate,
        "final_candidate": final_candidate, "source_consistent": consistent,
        "protocol": PROTOCOL,
        "environment": {
            "platform": sys.platform, "os_release": platform.release(),
            "machine": platform.machine(), "python": platform.python_version(),
            "dependencies": {name: version(name) for name in ("requests", "urllib3", "click")},
            "perf_counter_resolution_seconds": time.get_clock_info("perf_counter").resolution,
            "cache": "freshly written fixtures; warm OS cache; no eviction or cold-cache claim",
            "contention": "shared host; no exclusive CPU or storage reservation",
            "timing": "whole operation wall/CPU, no Meter patches/tracemalloc; setup excluded",
            "resources": "separate instrumented samples; RSS includes setup/imports",
            "scope": "unchanged fixed <=~1.01 MiB unique fixtures; sequential bounded workers",
            "uncertainty": "2000 paired-bootstrap resamples; 95% upper bound must also meet 5%",
        },
        "gates": gates, "timing_samples": timing, "resource_samples": resources,
        "owner_exercise": {"status": "pending", "reason": "requires uncoached owner participation"},
        "platform_limits": "local native platform only; no hosted or Windows success inferred",
    }


def main() -> None:
    """Collect baseline or seven alternating pairs with separate resource/rendered samples.

    --worker is an internal fixed-case invocation. Reports are exclusively
    created; setup/errors abort rather than manufacture a successful result.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 8))
    parser.add_argument("--paired", action="store_true", help="Run W7 paired timing and separate resource probes")
    parser.add_argument("--repetitions", type=int, default=5, choices=range(1, 21))
    parser.add_argument("--observer", choices=OBSERVERS, default="none")
    parser.add_argument("--timing", action="store_true")
    parser.add_argument("--worker", choices=PAIRED_CASES)
    parser.add_argument("--shape", choices=SHAPES)
    args = parser.parse_args()
    if sys.platform not in ("darwin", "linux"):
        parser.error("Native Linux/macOS required; no unsupported-platform profiling")
    if args.worker:
        if args.shape is None:
            parser.error("--worker requires --shape")
        values = [sample(args.worker, args.shape, observer=args.observer, probes=not args.timing)
                  for _ in range(args.repetitions if args.timing else 1)]
        print(json.dumps(values if args.timing else values[0]))
        return
    if args.output is None or args.shape is not None:
        parser.error("--output required; --shape is internal to --worker")
    if args.observer != "none" or args.timing:
        parser.error("--observer/--timing are internal to --worker")
    if args.output.exists() or args.output.is_symlink():
        parser.error("--output must be a new file")
    if args.paired and args.samples != 7:
        parser.error("--paired requires --samples 7")
    if args.paired:
        report = paired_report(args.repetitions)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
        if any(result["status"] != "passed" for result in report["gates"]):
            raise SystemExit(1)
        return
    candidate = candidate_identity()
    samples = []
    for shape in SHAPES:
        for case in CASES:
            for number in range(args.samples):
                command = [sys.executable, "-m", "regshape.tests.benchmark_validation_progress",
                           "--worker", case, "--shape", shape]
                value = json.loads(_run_sample(command))
                samples.append({**value, "sample": number + 1,
                                "command": ["python", *command[1:]]})
    final_candidate = candidate_identity()
    report = {
        "schema_version": 1, "purpose": "W1 baseline, not a performance acceptance result",
        **candidate,
        "final_candidate": final_candidate, "source_consistent": candidate == final_candidate,
        "environment": {
            "platform": sys.platform, "os_release": platform.release(),
            "machine": platform.machine(), "python": platform.python_version(),
            "dependencies": {name: version(name) for name in ("requests", "urllib3")},
            "perf_counter_resolution_seconds": time.get_clock_info("perf_counter").resolution,
            "cache": "freshly written fixtures; warm OS cache; no eviction or cold-cache claim",
            "io": "successful binary stream bytes, not OS syscalls or physical device traffic",
            "kernel_io": ("proc_pid_rusage RUSAGE_INFO_V2 diskio bytes" if sys.platform == "darwin"
                          else "/proc/self/io read_bytes/write_bytes"),
            "timings": "instrumented inclusive spans; process CPU overlaps; do not sum nested spans",
            "memory": "RSS includes imports/setup; Python traced peak covers measured operation/probes",
            "scope": "loopback only, no ranges/retries/live registries; fixed <=~1.01 MiB unique fixtures",
        },
        "future_callback_protocol": PROTOCOL,
        "samples": samples,
    }
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(report, output, indent=2)
        output.write("\n")
    if not report["source_consistent"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
