"""Profile six real artifact paths using bounded, deterministic offline fixtures.

Run as a module with --output for fresh-process raw samples. Test-only wrappers
count successful binary stream reads/writes and hashlib input, NOT physical
device traffic. Timings include instrumentation; nested process-CPU spans overlap.
No validation callback exists yet, so this driver cannot certify callback overhead.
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
import os
import platform
import random
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tracemalloc
from importlib.metadata import version
from collections import Counter, defaultdict
from contextlib import ExitStack, contextmanager
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import BinaryIO
from unittest.mock import patch

from requests.sessions import Session
from urllib3.response import HTTPResponse

from regshape.libs.artifacts import archive, download, operations
from regshape.libs.artifacts.graph import GraphPlan, OCI_INDEX, OCI_MANIFEST, VerifiedGraph
from regshape.libs.artifacts.models import ArtifactLimits
from regshape.libs.artifacts.storage import ContentStore, SafeDirectory
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions
from regshape.libs.manifests.download import _DownloadFile
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.tests.artifact_fixtures import address, document, edge, write_layout

CASES = (
    "parallel-pull", "legacy-pull", "directory-publication", "archive-packing",
    "directory-snapshot", "archive-snapshot",
)
SHAPES = {"chunk-boundary": 65_537, "shared": 1_048_593}
PROTOCOL = {
    "status": "not-measured-instrumentation-not-implemented",
    "minimum_pairs_per_fixture_path": 7,
    "pair_order": ["no-callback,no-op", "no-op,no-callback"],
    "median_no_op_overhead_limit_percent": 5,
    "formula": "100 * (median(no_op_seconds) / median(no_callback_seconds) - 1)",
    "progress_only_content_reads_scans": 0,
    "rendering": "measure separately; no rendered 5% guarantee",
    "noise_policy": "inconclusive blocks W7; increase bounded repetitions only within approval",
}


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
        self.counts = defaultdict(Counter)
        self.spans = []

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


def sample(case: str, shape: str) -> dict:
    """Measure one bounded path; all setup is outside probes and all owned storage is cleaned.

    :raises ValueError: For an unknown path or unsupported platform, before fixture effects.
    :raises AssertionError: If the real operation violates graph or cleanup expectations.
    """
    if case not in CASES or shape not in SHAPES or sys.platform not in ("darwin", "linux"):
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
                namespace = resources.enter_context(SafeDirectory.private_namespace(parent))
                staging = namespace.temporary()
                store = ContentStore(staging, writable=True)
                for digest, raw in fixture["objects"].items():
                    store.put(digest, raw)
            wrapper = (root / "layout" / "index.json").read_bytes()
            io_before = physical_io()
            tracemalloc.start()
            try:
                with meter.observe(), meter.phase(case):
                    if client is not None:
                        result = operations.pull_artifact(
                            client, "repo", "moving", root / "out",
                            download_options=DownloadOptions(
                                transport="legacy" if case == "legacy-pull" else "pooled",
                                concurrency=1 if case == "legacy-pull" else 3,
                                ranges_per_blob=1,
                            ),
                        )
                        assert result.bytes_stored == fixture["source_expectations"]["unique_content_bytes"]
                    elif case == "directory-publication":
                        operations._publish(parent, staging, "out", wrapper)
                    elif case == "archive-packing":
                        archive.write_archive(snapshot.store, snapshot.graph, wrapper,
                                              parent, "out", ArtifactLimits())
                    else:
                        with operations.snapshot_layout(
                            root / ("layout" if case == "directory-snapshot" else "fixture.tar.gz")
                        ) as verified:
                            graph = verified.graph
                        assert len(graph.objects) == fixture["source_expectations"]["unique_objects"]
                        assert graph.reused_references == fixture["source_expectations"]["reused_references"]
                _, peak_python = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            io_after = physical_io()
        assert {entry.name for entry in root.iterdir()} == (
            {"layout", "fixture.tar.gz", "out"} if case.endswith("-pull") or
            case in ("directory-publication", "archive-packing") else {"layout", "fixture.tar.gz"}
        ), "Owned snapshot/spool namespace leaked"
        result = {
            "case": case, "shape": shape, "filesystem": fs,
            "source_expectations": fixture["source_expectations"],
            "observed": dict(sorted((name, dict(counts)) for name, counts in meter.counts.items())),
            "spans": meter.spans, "peak_python_traced_bytes": peak_python,
            "peak_process_rss_bytes": peak_rss_bytes(),
            "validation_callback_count": None, "validation_callback_status": "not-implemented",
            "external_progress_callbacks": 0, "rendered_frames": 0,
            "kernel_storage_io_bytes": {
                name: io_after[name] - io_before[name] for name in io_before
            },
            "kernel_storage_io_scope": "process-wide operation delta; cache/writeback apply",
        }
    assert not root.exists(), "Fixture cleanup failed"
    return {**result, "cleanup_verified": True}


def source_identity() -> dict:
    """Bind the driver, fixture helpers and actual artifact/receive implementation source."""
    source = Path(__file__).resolve().parents[1]
    paths = [Path(__file__), Path(__file__).with_name("artifact_fixtures.py")]
    for package in ("artifacts", "blobs", "manifests", "transport"):
        paths.extend(sorted((source / "libs" / package).glob("*.py")))
    return {str(path.relative_to(source)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in paths}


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


def main() -> None:
    """Collect at most seven samples per fixed path/shape in fresh, timeout-bounded processes.

    --worker is an internal fixed-case invocation. Reports are exclusively
    created; setup/errors abort rather than manufacture a successful result.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--samples", type=int, default=3, choices=range(1, 8))
    parser.add_argument("--worker", choices=CASES)
    parser.add_argument("--shape", choices=SHAPES)
    args = parser.parse_args()
    if sys.platform not in ("darwin", "linux"):
        parser.error("Native Linux/macOS required; no unsupported-platform profiling")
    if args.worker:
        if args.shape is None:
            parser.error("--worker requires --shape")
        print(json.dumps(sample(args.worker, args.shape)))
        return
    if args.output is None or args.shape is not None:
        parser.error("--output required; --shape is internal to --worker")
    if args.output.exists() or args.output.is_symlink():
        parser.error("--output must be a new file")
    samples = []
    for shape in SHAPES:
        for case in CASES:
            for number in range(args.samples):
                command = [sys.executable, "-m", "regshape.tests.benchmark_validation_progress",
                           "--worker", case, "--shape", shape]
                value = json.loads(_run_sample(command))
                samples.append({**value, "sample": number + 1,
                                "command": ["python", *command[1:]]})
    report = {
        "schema_version": 1, "purpose": "W1 baseline, not a performance acceptance result",
        "candidate_revision": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], text=True).strip(),
        "tracked_worktree_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--untracked-files=no"], text=True)),
        "source_sha256": source_identity(),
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


if __name__ == "__main__":
    main()
