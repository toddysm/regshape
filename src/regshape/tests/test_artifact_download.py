"""Verify planned artifact acquisition, physical scheduling and publication boundaries.

Loopback HTTP proves shared object/range caps. Synthetic registries inject graph,
observer and stored-content faults without external credentials or services.
"""

import base64
import json
import os
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from regshape.cli.main import regshape
from regshape.libs.artifacts import (
    ArtifactError,
    ArtifactLimits,
    ArtifactProgress,
    pull_artifact,
    snapshot_layout,
)
from regshape.libs.artifacts.graph import OCI_INDEX, OCI_MANIFEST
from regshape.libs.artifacts.storage import ContentStore, SafeDirectory
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions
from regshape.libs.transport import RegistryClient
from regshape.libs.validation import ValidationPhase, ValidationProgress, ValidationScope, ValidationState
from regshape.tests.artifact_fixtures import (
    Registry,
    StreamResponse,
    address,
    document,
    edge,
    nested_registry,
)
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414 - minimum Click
from regshape.tests.test_blob_batch import _client
from regshape.tests.test_blob_ranges import _registry as range_registry
from regshape.tests.test_manifest_cli_progress import (
    reset_telemetry as reset_telemetry,  # noqa: PLC0414 - isolate command telemetry
)

pytestmark = pytest.mark.skipif(
    os.name == "nt",
    reason="Artifact native publication requires POSIX",
)
R = 65_536


@pytest.mark.parametrize("observer", [False, True])
@pytest.mark.parametrize("fault", [None, "mutate", "replace", "cancel", "observer"])
def test_incremental_acceptance_precedes_slow_receive_and_rechecks_storage(
    tmp_path, observer, fault,
):
    """Ready blobs are accepted before an earlier read ends; later mutation still blocks publication."""
    config = b"slow config"
    layers = [f"layer-{index}".encode() for index in range(7)]
    root = document(config=edge(config), layers=[edge(raw) for raw in layers])
    objects = {address(raw): raw for raw in (root, config, *layers)}
    registry = Registry(root, objects)
    slow_started, release = threading.Event(), threading.Event()
    checked: set[str] = set()
    events: list[ValidationProgress] = []
    receipts: list[ArtifactProgress] = []
    threads: set[int] = set()
    original_get, verify = registry.get, ContentStore.verify
    primary = KeyboardInterrupt("cancel incremental hash") if fault == "cancel" else OSError("observer")
    target: list[tuple[ContentStore, str]] = []

    def get(path, **kwargs):
        """Hold the config body while later source jobs and caller-thread validation run."""
        response = original_get(path, **kwargs)
        if "/blobs/" in path and path.endswith(address(config)):
            read = response.raw.read

            def read_chunk(*args, **options):
                """The first receive cannot complete until later validation is observed."""
                slow_started.set()
                assert release.wait(5), "Validation waited for all downloads"
                return read(*args, **options)

            response.raw.read = read_chunk
        elif "/blobs/" in path:
            assert slow_started.wait(5), "Slow source never started"
        return response

    def local_verify(store, digest, size, **kwargs):
        """Record actual stored-file verification independent of optional progress callbacks."""
        result = verify(store, digest, size, **kwargs)
        if digest in {address(raw) for raw in layers} and digest not in checked:
            threads.add(threading.get_ident())
            checked.add(digest)
            target.append((store, digest))
            if fault == "cancel":
                release.set()
                raise primary
            if not observer and len(checked) >= 2:
                release.set()
        return result

    def observe(event):
        """Require two accepted blobs before permitting the earlier download to finish."""
        threads.add(threading.get_ident())
        events.append(event)
        if (
            event.scope is ValidationScope.OBJECT and event.is_acceptance_pass
            and event.state is ValidationState.PASSED
            and event.digest in checked
        ):
            if fault == "observer":
                release.set()
                raise primary
            if len(checked) >= 2 and not release.is_set():
                assert slow_started.is_set()
                release.set()

    def receipt(event: ArtifactProgress):
        """Record public states and optionally alter accepted bytes before final graph checks."""
        receipts.append(event)
        if event.digest == address(config) and event.phase == "received" and fault in ("mutate", "replace"):
            store, digest = target[0]
            algorithm, encoded = digest.split(":")
            directory = store.algorithms[algorithm]
            if fault == "replace":
                directory.unlink(encoded)
                directory.write_bytes(encoded, objects[digest])
            else:
                with os.fdopen(os.open(encoded, os.O_WRONLY, dir_fd=directory.fd), "wb") as output:
                    output.write(b"!" * len(objects[digest]))

    with patch.object(RegistryClient, "get", side_effect=get), patch.object(ContentStore, "verify", local_verify):
        try:
            if fault in ("mutate", "replace"):
                with pytest.raises(ArtifactError, match="changed after validation"):
                    pull_artifact(
                        _client(), "repo", "moving", tmp_path / "out",
                        download_options=DownloadOptions(concurrency=3),
                        progress_callback=receipt, validation_callback=observe if observer else None,
                    )
            elif fault == "cancel" or (fault == "observer" and observer):
                with pytest.raises(type(primary)) as caught:
                    pull_artifact(
                        _client(), "repo", "moving", tmp_path / "out",
                        download_options=DownloadOptions(concurrency=3),
                        progress_callback=receipt,
                        validation_callback=observe if observer else None,
                    )
                assert caught.value is primary
            else:
                pull_artifact(
                    _client(), "repo", "moving", tmp_path / "out",
                    download_options=DownloadOptions(concurrency=3),
                    progress_callback=receipt,
                    validation_callback=observe if observer else None,
                )
                assert (tmp_path / "out").is_dir()
        finally:
            release.set()
    assert threads == {threading.get_ident()}
    assert checked
    if fault in ("mutate", "replace", "cancel") or (fault == "observer" and observer):
        assert not list(tmp_path.iterdir())
        assert not any(event.kind == "blob" and event.phase == "stored" for event in receipts)
    elif observer:
        accepted = [event.digest for event in events if event.scope is ValidationScope.OBJECT
                    and event.is_acceptance_pass and event.state is ValidationState.PASSED]
        assert len(accepted) == len(objects) and set(accepted) == objects.keys()
    if (tmp_path / "out").exists():
        for digest in (address(raw) for raw in (config, *layers)):
            phases = [event.phase for event in receipts if event.digest == digest]
            assert phases.count("stored") == 1 and phases[-1] == "stored"
    assert all(response.close_calls == 1 for response in registry.responses)


@pytest.mark.parametrize("mode", ["parallel", "sequential", "legacy"])
def test_pull_validation_pass_purpose_and_exact_work(tmp_path, mode):
    """Incremental and serial acceptance count each object once, with observer-independent I/O."""
    from regshape.tests.benchmark_validation_progress import Meter

    content = b"x" * (3 * R + 7)
    inline = edge(b"", data="")
    root = document(config=edge(content), layers=[edge(content), inline, inline])
    objects = {address(raw): raw for raw in (root, content, b"")}
    options = {
        "parallel": DownloadOptions(concurrency=3),
        "sequential": DownloadOptions.sequential(),
        "legacy": DownloadOptions.legacy(),
    }[mode]
    events, threads, measurements, receipt_sequences = [], [], [], []

    def observe(event):
        """Record typed work on the invoking thread, without interpreting pass names."""
        threads.append(threading.get_ident())
        events.append(event)

    for enabled in (False, True):
        registry = Registry(root, objects)
        meter = Meter(objects)
        receipts = []
        with patch.object(RegistryClient, "get", side_effect=registry.get), meter.observe(), patch(
            "regshape.libs.validation.uuid4",
            side_effect=[SimpleNamespace(hex=name) for name in ("red", "blue", "green", "gold")],
        ):
            result = pull_artifact(
                _client(), "repo", "moving", tmp_path / str(enabled),
                download_options=options, validation_callback=observe if enabled else None,
                progress_callback=receipts.append,
            )
        receipt_sequences.append([
            (e.digest, e.kind, e.phase, e.role, e.bytes_completed, e.total_bytes, e.source)
            for e in receipts
        ])
        measurements.append({
            phase: {key: counts[key] for key in (
                "read_calls", "write_calls", "content_read_bytes", "hash_bytes",
            )}
            for phase, counts in meter.counts.items()
        })
        assert result.bytes_stored == sum(map(len, objects.values()))
    assert measurements[0] == measurements[1]
    assert receipt_sequences[0] == receipt_sequences[1]
    assert set(threads) == {threading.get_ident()}
    starts = [e for e in events if e.scope is ValidationScope.PASS and e.state is ValidationState.STARTED]
    assert [e.phase for e in starts] == [ValidationPhase.HASHING]
    assert [e.is_acceptance_pass for e in starts] == [True]
    assert starts[0].pass_id == "green"
    for start in starts:
        same_pass = [e for e in events if e.pass_id == start.pass_id]
        assert {e.is_acceptance_pass for e in same_pass} == {start.is_acceptance_pass}
    accepted = [e for e in events if e.scope is ValidationScope.OBJECT
                and e.is_acceptance_pass and e.state is ValidationState.PASSED]
    assert len(accepted) == len(objects)
    assert {e.digest for e in accepted} == objects.keys()
    assert accepted[-1].bytes_completed == result.bytes_stored
    assert accepted[-1].objects_verified == len(objects)
    if mode == "parallel":
        assert starts[0].total_bytes is None and starts[0].total_objects is None
        assert events[-1].total_bytes == result.bytes_stored
        assert events[-1].total_objects == len(objects)
    else:
        assert all(e.total_bytes is None and e.total_objects is None for e in events)
    content_events = [e for e in events if e.scope is ValidationScope.OBJECT
                      and e.is_acceptance_pass and e.digest == address(content)]
    assert any(0 < e.object_bytes_completed < len(content) for e in content_events)
    assert content_events[-1].object_bytes_completed == len(content)
    assert {e.role for e in content_events} == {"config"}
    assert events[-1].scope is ValidationScope.VALIDATION
    assert events[-1].state is ValidationState.PASSED
    assert {e.digest for e in receipts if e.phase == "stored"} == objects.keys()


@pytest.mark.parametrize("mode", ["parallel", "sequential", "legacy"])
@pytest.mark.parametrize("surface", ["receipt", "validation"])
@pytest.mark.parametrize("shared", [False, True])
@pytest.mark.parametrize("error_type", [OSError, KeyboardInterrupt])
def test_validation_callback_failure_is_primary_and_stops_publication(
    tmp_path, mode, surface, shared, error_type,
):
    """Disable only the failing sink; healthy sibling sinks still receive failure/cancellation."""
    registry, _, _ = nested_registry()
    primary = error_type("validation observer")
    failed = False
    reentered = False
    receipts, validation_events = [], []

    def observe(event):
        """Fail on receipt or real local bytes, detecting even secondary recursive notifications."""
        nonlocal failed, reentered
        if failed:
            reentered = True
            raise AssertionError("Failed observer reentered")
        if (
            surface == "validation"
            and getattr(event, "scope", None) is ValidationScope.OBJECT
            and event.state is ValidationState.ADVANCED
        ) or (
            surface == "receipt" and getattr(event, "phase", None) == "received"
        ):
            failed = True
            raise primary

    options = {
        "parallel": DownloadOptions(concurrency=3),
        "sequential": DownloadOptions.sequential(),
        "legacy": DownloadOptions.legacy(),
    }[mode]
    with patch.object(RegistryClient, "get", side_effect=registry.get), pytest.raises(error_type) as caught:
        pull_artifact(
            _client(), "repo", "moving", tmp_path / "out", download_options=options,
            progress_callback=observe if shared or surface == "receipt" else receipts.append,
            validation_callback=observe if shared or surface == "validation" else validation_events.append,
        )
    assert failed and caught.value is primary
    assert not reentered
    if not shared:
        if surface == "validation":
            assert receipts[-1].phase == ("cancelled" if error_type is KeyboardInterrupt else "failed")
            assert receipts[-2].phase == "verifying"
            assert receipts[-1].transfer_id == receipts[-2].transfer_id
        else:
            assert validation_events[-1].scope is ValidationScope.VALIDATION
            assert validation_events[-1].state is (
                ValidationState.CANCELLED if error_type is KeyboardInterrupt else ValidationState.FAILED
            )
    assert not list(tmp_path.iterdir())
    assert all(response.close_calls == 1 for response in registry.responses)


@pytest.mark.parametrize("case", [
    "parallel-pull", "legacy-pull", "directory-publication", "archive-packing",
    "directory-snapshot", "archive-snapshot",
])
@pytest.mark.parametrize("shape", ["chunk-boundary", "shared"])
def test_validation_profiling_exact_stream_passes(case, shape):
    """The disabled profiler measures real passes and never counts seeks as reads."""
    from regshape.tests.benchmark_validation_progress import sample

    measured = sample(case, shape)
    expected, observed = measured["source_expectations"], measured["observed"]
    unique = expected["unique_content_bytes"]
    documents, inline = expected["document_bytes"], expected["inline_bytes"]
    if case in ("parallel-pull", "legacy-pull"):
        assert observed["acquisition"]["network_receive_bytes"] == unique - inline
        assert observed["acquisition"]["receive_write_bytes"] == unique - inline
        assert observed["acquisition"]["hash_bytes"] == unique - inline
    if case == "parallel-pull":
        assert observed["graph-discovery"]["content_read_bytes"] == documents + inline
        assert observed["graph-discovery"]["hash_bytes"] == documents + 2 * inline
    if case in ("parallel-pull", "legacy-pull", "directory-snapshot", "archive-snapshot"):
        verification = observed["graph-verification"]
        assert verification["content_read_bytes"] == (documents if case == "parallel-pull" else unique)
        assert verification["hash_bytes"] == (documents if case == "parallel-pull" else unique) + inline
        assert verification["unique_objects"] == 5
        assert verification["descriptor_occurrences"] == 7
        assert verification["reused_references"] == 2
        if case == "parallel-pull":
            # Incremental acceptance moves blob hashes, not adds another U-byte pass.
            ready = observed["blob-acquisition"]
            assert ready["content_read_bytes"] == unique - documents - inline
            assert ready["hash_bytes"] == unique - documents - inline
            assert sum(phase.get("content_read_bytes", 0) for phase in observed.values()) == unique + documents
    if case in ("directory-publication", "parallel-pull", "legacy-pull"):
        publication = observed["directory-publication"]
        assert publication.get("content_read_bytes", 0) == 0
        assert publication.get("hash_bytes", 0) == 0
    if case == "archive-packing":
        assert observed[case]["content_read_bytes"] == unique
        assert observed[case]["hash_bytes"] == unique
        assert sum(counts.get("compressed_write_bytes", 0) for counts in observed.values()) > 0
    if case == "directory-snapshot":
        assert observed["snapshot-copy"]["content_read_bytes"] == unique
        assert observed["snapshot-copy"]["content_write_bytes"] == unique
    if case == "archive-snapshot":
        assert observed["archive-inflate"]["compressed_read_bytes"] == expected["compressed_input_bytes"]
        assert observed["archive-inflate"]["spool_write_bytes"] == expected["expanded_tar_bytes"]
        assert observed["archive-copy"]["spool_read_bytes"] == unique + expected["wrapper_bytes"]
        preflight = observed["archive-preflight"]
        assert preflight["spool_read_bytes"] == expected["expanded_tar_bytes"] - (
            unique + expected["wrapper_bytes"]
        )
        assert preflight["seek_forward_bytes"] == unique + expected["wrapper_bytes"]
        assert preflight.get("hash_bytes", 0) == 0
    assert measured["cleanup_verified"]
    assert all(value >= 0 for value in measured["kernel_storage_io_bytes"].values())
    assert measured["validation_callback_count"] == 0
    assert measured["external_progress_callbacks"] == measured["rendered_frames"] == 0


def test_validation_profiling_fixture_determinism(tmp_path):
    """Byte-identical fixture/archive generation is independent of path and clock."""
    from regshape.tests.benchmark_validation_progress import build_fixture

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    left, right = build_fixture(first, "shared"), build_fixture(second, "shared")
    assert left == right
    assert (first / "fixture.tar.gz").read_bytes() == (second / "fixture.tar.gz").read_bytes()
    assert len(left["objects"][address(b"")]) == 0
    assert left["source_expectations"]["unique_content_bytes"] < 1_060_000


def test_validation_profiling_restores_probes_after_failure(monkeypatch, tmp_path):
    """A primary storage failure escapes; probes, fixture directories and spools are removed."""
    import hashlib
    import tempfile
    from regshape.libs.artifacts import archive
    from regshape.tests.benchmark_validation_progress import sample

    original_hash, original_read = hashlib.new, SafeDirectory.read_file
    original_inflate = archive._inflate

    def failed_inflate(*args, **kwargs):
        """Accept instrumented decoder arguments and fail after snapshot ownership is established."""
        raise OSError("profiling test failure")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(archive, "_inflate", failed_inflate)
    with pytest.raises(OSError, match="profiling test failure"):
        sample("archive-snapshot", "chunk-boundary")
    assert hashlib.new is original_hash
    assert SafeDirectory.read_file is original_read
    assert archive._inflate is failed_inflate
    monkeypatch.setattr(archive, "_inflate", original_inflate)
    assert list(tmp_path.iterdir()) == []


def test_validation_profiling_unavailable_kernel_counters_fail(monkeypatch, tmp_path):
    """Missing kernel access fails explicitly and cleans prepared storage, never inventing zero I/O."""
    import tempfile
    from regshape.tests import benchmark_validation_progress as profiling

    def denied():
        """Represent a kernel resource-counter permission failure."""
        raise PermissionError("kernel counters unavailable")

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(profiling, "physical_io", denied)
    with pytest.raises(PermissionError, match="kernel counters unavailable"):
        profiling.sample("directory-publication", "chunk-boundary")
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("case", ["parallel-pull", "legacy-pull"])
def test_validation_profiling_never_inherits_proxy_or_netrc(monkeypatch, case):
    """Both real transport paths ignore hostile host proxy/netrc settings and restore session setup."""
    from requests.sessions import Session
    from regshape.tests.benchmark_validation_progress import sample

    original_init = Session.__init__

    def forbidden(*args, **kwargs):
        """Fail if Requests tries to consult the host proxy or netrc environment."""
        raise AssertionError("Offline profiling consulted host request settings")

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr("requests.sessions.get_netrc_auth", forbidden)
    monkeypatch.setattr("requests.sessions.get_environ_proxies", forbidden)
    result = sample(case, "chunk-boundary")
    expected = result["source_expectations"]
    assert result["observed"]["acquisition"]["network_receive_bytes"] == (
        expected["unique_content_bytes"] - expected["inline_bytes"]
    )
    assert Session.__init__ is original_init


def test_validation_profiling_parent_cleans_timed_out_worker(monkeypatch, tmp_path):
    """A killed worker's nested fixtures/spools are removed by its parent after reaping."""
    import signal
    import subprocess
    import sys
    import tempfile
    from regshape.tests.benchmark_validation_progress import _run_sample

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    previous = signal.getsignal(signal.SIGTERM)
    command = [
        sys.executable, "-c",
        "import pathlib,tempfile,time; "
        "root=pathlib.Path(tempfile.mkdtemp()); "
        "(root/'snapshot').mkdir(); "
        "(root/'snapshot'/'archive.tar').write_bytes(b'spool'); "
        "print('fixture-created',flush=True); time.sleep(60)",
    ]
    with pytest.raises(subprocess.TimeoutExpired) as failure:
        _run_sample(command, timeout=1)
    assert b"fixture-created" in failure.value.output
    assert list(tmp_path.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) is previous


@pytest.mark.parametrize("ranges", [False, True])
@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_physical_objects_and_ranges_share_one_cap(tmp_path, ranges, output_format):
    """Three blocked bodies overlap, while ranges and full objects share C and per-blob W."""
    payloads = [b"config", b"large" * R, b"other layer"]
    root = document(
        config=edge(payloads[0]), layers=[edge(raw) for raw in payloads[1:]]
    )
    objects = {address(raw): raw for raw in [root, *payloads]}
    lock, barrier = threading.Lock(), threading.Barrier(3)
    active, peaks = Counter(), Counter()
    calls, errors = [], []
    peak = started = 0

    class Handler(BaseHTTPRequestHandler):
        """Serve the pinned manifest and exact single ranges over real local sockets."""

        def log_message(self, *args):
            """Keep loopback access logs out of test evidence."""

        def do_GET(self):
            """Frame headers before coordinating the first three independent body lifetimes."""
            nonlocal peak, started
            reference = self.path.rsplit("/", 1)[-1]
            body = root if reference == "moving" else objects[reference]
            interval = self.headers.get("Range")
            headers = {}
            if interval:
                start, end = map(int, interval.removeprefix("bytes=").split("-"))
                end = min(end, len(body) - 1)
                headers = {
                    "Content-Range": f"bytes {start}-{end}/{len(body)}",
                    "ETag": '"stable"',
                }
                body = body[start : end + 1]
            blob = "/blobs/" in self.path
            with lock:
                calls.append((reference, interval))
                if blob:
                    started += 1
                    number = started
                    active[reference] += 1
                    peak = max(peak, sum(active.values()))
                    peaks[reference] = max(peaks[reference], active[reference])
            self.send_response(206 if interval else 200)
            self.send_header("Content-Length", str(len(body)))
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            try:
                if blob and number <= 3:
                    barrier.wait(timeout=10)
                self.wfile.write(body)
                self.wfile.flush()
            except (OSError, threading.BrokenBarrierError) as error:
                errors.append(error)
            finally:
                if blob:
                    with lock:
                        active[reference] -= 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    caller, callback_threads = threading.get_ident(), []
    statuses, events, bookkeeping = [], [], []
    register, promote = SafeDirectory.register, ContentStore.promote

    def observe(event):
        """Record all public progress on the invoking thread, including interleaved blobs."""
        callback_threads.append(threading.get_ident())
        events.append(event)

    def status(event):
        """Record immutable aggregate metrics and prove summary follows publication."""
        callback_threads.append(threading.get_ident())
        statuses.append(event)
        if event.event == "summary":
            assert (tmp_path / "out").exists()

    def registered(directory, filename):
        """Track caller-only shared directory mutation without changing its safety checks."""
        bookkeeping.append(threading.get_ident())
        return register(directory, filename)

    def promoted(store, filename, digest):
        """Track caller-only store promotion while preserving native no-replace operations."""
        bookkeeping.append(threading.get_ident())
        return promote(store, filename, digest)

    try:
        with (
            patch.object(SafeDirectory, "register", registered),
            patch.object(ContentStore, "promote", promoted),
        ):
            result = pull_artifact(
                _client(f"127.0.0.1:{server.server_port}"),
                "repo",
                "moving",
                tmp_path / "out",
                output_format=output_format,
                download_options=DownloadOptions(
                    concurrency=3,
                    ranges_per_blob=2 if ranges else 1,
                    range_size=R,
                ),
                progress_callback=observe,
                download_status_callback=status,
            )
    finally:
        barrier.abort()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert not errors and not thread.is_alive()
    assert peak == statuses[-1].stats.active_requests_peak == 3
    assert max(peaks.values()) <= (2 if ranges else 1)
    assert statuses[-1].stats.scratch_bytes_peak <= (3 * R if ranges else 0)
    assert statuses[-1].stats.request_count == len(calls)
    assert (
        statuses[-1].stats.bytes_received
        == statuses[-1].stats.bytes_accepted
        == sum(map(len, payloads))
    )
    assert set(callback_threads + bookkeeping) == {caller}
    assert bool(any(interval for _, interval in calls)) is ranges
    assert calls.count(("moving", None)) == 1
    assert result.bytes_stored == sum(map(len, objects.values()))
    with snapshot_layout(tmp_path / "out") as snapshot:
        assert {obj.digest for obj in snapshot.graph.objects} == objects.keys()
        for obj in snapshot.graph.objects:
            assert (
                snapshot.store.verify(
                    obj.digest,
                    obj.size,
                    cap=max(map(len, objects.values())),
                )
                == objects[obj.digest]
            )
    assert set(tmp_path.iterdir()) == {tmp_path / "out"}
    for digest in map(address, payloads):
        rows = [event for event in events if event.digest == digest]
        assert rows[-1].phase == "stored"
        assert len({event.transfer_id for event in rows}) == 1
        assert {event.transfer_id for event in statuses if event.digest == digest} == {
            rows[0].transfer_id
        }


@pytest.mark.parametrize(
    "field,boundary",
    [
        ("max_objects", 4),
        ("max_edges", 5),
        ("max_depth", 2),
        ("max_total_bytes", None),
        ("max_manifest_bytes", None),
    ],
)
def test_complete_plan_limits_are_reserved_before_any_blob(tmp_path, field, boundary):
    """Exact graph budgets pass; one less fails before any blob, even one visited earlier."""
    payloads = [b"config", b"layer"]
    child = document(
        config=edge(payloads[0]), layers=[edge(payloads[1]), edge(payloads[0])]
    )
    root = document(children=[edge(child, OCI_MANIFEST)])
    objects = {address(raw): raw for raw in [root, child, *payloads]}
    if boundary is None:
        boundary = (
            sum(map(len, objects.values()))
            if field == "max_total_bytes"
            else max(map(len, objects.values()))
        )
    registry = Registry(root, objects)
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "exact",
            limits=ArtifactLimits(**{field: boundary}),
        )
    registry.calls.clear()
    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(ArtifactError),
    ):
        pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "bad",
            limits=ArtifactLimits(**{field: boundary - 1}),
        )
    assert not any("/blobs/" in path for path in registry.calls)
    assert set(tmp_path.iterdir()) == {tmp_path / "exact"}


@pytest.mark.parametrize("problem", ["size", "type", "inline", "role", "depth"])
def test_late_graph_contradictions_precede_blob_scheduling(tmp_path, problem):
    """Repeated/inline/document-role conflicts and reused subtree heights share verifier rules."""
    config = b"shared"
    first = document(config=edge(config))
    repeated = edge(config)
    if problem == "size":
        repeated["size"] += 1
    elif problem == "type":
        repeated["mediaType"] = "other/type"
    elif problem == "inline":
        repeated["data"] = "%%%%"
    if problem == "role":
        second = document(children=[edge(first, OCI_MANIFEST)])
        first = document(config=edge(second, OCI_INDEX))
        root = document(children=[edge(first, OCI_MANIFEST), edge(second, OCI_INDEX)])
    elif problem == "depth":
        first = document(children=[edge(document(children=[]), OCI_INDEX)])
        second = document(children=[edge(first, OCI_INDEX)])
        root = document(children=[edge(first, OCI_INDEX), edge(second, OCI_INDEX)])
    else:
        second = document(config=repeated)
        root = document(
            children=[edge(first, OCI_MANIFEST), edge(second, OCI_MANIFEST)]
        )
    registry = Registry(
        root,
        {address(raw): raw for raw in (config, first, second, document(children=[]))},
    )
    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(ArtifactError),
    ):
        pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "out",
            limits=ArtifactLimits(max_depth=2) if problem == "depth" else None,
        )
    assert not any("/blobs/" in path for path in registry.calls)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("output_format", ["oci", "oci-tar-gzip"])
def test_plan_retains_provenance_roles_reuse_and_pinned_bytes(tmp_path, output_format):
    """Final local validation cannot replace network/embedded provenance or first-role identity."""
    embedded, shared = b"embedded", b"shared"
    first = document(
        config=edge(embedded, data=base64.b64encode(embedded).decode()),
        layers=[edge(shared)],
    )
    second = document(config=edge(shared), layers=[edge(embedded), edge(shared)])
    root = document(
        children=[
            edge(first, OCI_MANIFEST),
            edge(second, OCI_MANIFEST),
            edge(first, OCI_MANIFEST),
        ]
    )
    objects = {address(raw): raw for raw in (root, first, second, embedded, shared)}
    registry = Registry(root, objects)
    registry.after_get = lambda path: setattr(registry, "root", document(children=[]))
    events = []
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        result = pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "out",
            output_format=output_format,
            progress_callback=events.append,
        )
    assert result.root.digest == address(root) and result.reused_references == 4
    assert result.embedded_objects == 1 and result.downloaded_objects == 4
    assert result.bytes_downloaded == sum(map(len, (root, first, second, shared)))
    assert result.bytes_stored == sum(map(len, objects.values()))
    assert {event.role for event in events if event.digest == address(shared)} == {
        "layer"
    }
    assert {event.source for event in events if event.digest == address(embedded)} == {
        "embedded"
    }
    assert len(registry.calls) == len(set(registry.calls)) == 4
    assert all("/manifests/" in path for path in registry.calls[:3])
    with snapshot_layout(tmp_path / "out") as snapshot:
        assert {obj.digest for obj in snapshot.graph.objects} == objects.keys()
        for obj in snapshot.graph.objects:
            assert (
                snapshot.store.verify(obj.digest, obj.size, cap=4096)
                == objects[obj.digest]
            )


@pytest.mark.parametrize(
    "surface,phase",
    [
        ("progress", "transferring"),
        ("progress", "stored"),
        ("status", "strategy"),
        ("status", "completed"),
    ],
)
def test_observer_failure_drains_without_partial_publication(tmp_path, surface, phase):
    """Exact callback exceptions survive cleanup; failed observers are never reentered."""
    registry, _, _ = nested_registry()
    primary = OSError("synthetic observer fault")
    failed = False

    def observe(event):
        """Fail once at the requested blob lifecycle boundary, detecting recursive callbacks."""
        nonlocal failed
        assert not failed
        if getattr(event, "phase" if surface == "progress" else "event") == phase and (
            getattr(event, "kind", "blob") == "blob"
        ):
            failed = True
            raise primary

    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(OSError) as caught,
    ):
        pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "out",
            **{
                f"{surface}_callback"
                if surface == "progress"
                else "download_status_callback": observe
            },
        )
    assert failed and caught.value is primary
    assert all(response.close_calls == 1 for response in registry.responses)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("concurrency", [1, 4])
@pytest.mark.parametrize("extra_blob", [False, True])
def test_final_verifier_rejects_post_receive_corruption(
    tmp_path, concurrency, extra_blob
):
    """Corruption fails the blob row without stored success or publication in either mode."""
    payloads = [b"original", b"other"] if extra_blob else [b"original"]
    root = document(
        config=edge(payloads[0]), layers=[edge(raw) for raw in payloads[1:]]
    )
    objects = {address(raw): raw for raw in payloads}
    registry = Registry(root, objects)
    original = ContentStore.promote
    events, promoted, validation_events = [], [], []

    def promote(store, filename, digest):
        """Corrupt only a promoted blob in this controlled fault-injection namespace."""
        original(store, filename, digest)
        if digest not in objects:
            return
        promoted.append(digest)
        if len(promoted) == 1:
            algorithm, encoded = digest.split(":")
            fd = os.open(encoded, os.O_WRONLY, dir_fd=store.algorithms[algorithm].fd)
            with os.fdopen(fd, "wb") as stream:
                stream.write(b"x" * len(objects[digest]))

    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        patch.object(ContentStore, "promote", promote),
        pytest.raises(ArtifactError, match="digest or size mismatch"),
    ):
        pull_artifact(
            _client(),
            "repo",
            "moving",
            tmp_path / "out",
            download_options=DownloadOptions(concurrency=concurrency),
            progress_callback=events.append,
            validation_callback=validation_events.append,
        )
    assert len(promoted) == 1
    phases = [event.phase for event in events if event.digest == promoted[0]]
    assert phases[-1] == "failed"
    assert "verifying" in phases and "stored" not in phases
    assert not any(
        event.phase in ("stored", "failed") and event.digest in promoted[1:]
        for event in events
    )
    assert not list(tmp_path.iterdir())
    assert validation_events[-1].state is ValidationState.FAILED
    assert any(e.digest == promoted[0] and e.scope is ValidationScope.OBJECT
               and e.object_bytes_completed == len(objects[promoted[0]])
               for e in validation_events)
    assert not any(e.digest == promoted[0] and e.scope is ValidationScope.OBJECT
                   and e.state is ValidationState.PASSED for e in validation_events)


@pytest.mark.parametrize("affected,fail", [(2, False), (1, True)])
@pytest.mark.parametrize("suppressed", ["--json", "--no-progress"])
def test_actual_etag_fallback_warns_once_after_artifact_result_or_error(
    tmp_path,
    runner,
    affected,
    fail,
    suppressed,
):
    """Actual multi-blob range resets survive dedup and warn after stdout/error and cleanup."""
    payloads = [bytes([index]) * (5 * R) for index in range(affected)]
    root = document(
        config=edge(payloads[0]),
        layers=[
            *(edge(raw) for raw in payloads[1:]),
            edge(payloads[0]),
        ],
    )
    registry = Registry(root)

    def modify(start, end, headers, response):
        """Rotate one later validator and optionally fail its full-stream fallback."""
        if headers.get("Range") and start == R:
            response.headers["ETag"] = '"rotated"'
        if fail and "Range" not in headers:
            return StreamResponse(b"", status=404)
        return response

    receivers = {address(raw): range_registry(raw, modify=modify) for raw in payloads}

    def get(client, path, **kwargs):
        """Use real manifest receipt and the real ranged engine, substituting only HTTP."""
        if "/manifests/" in path:
            return registry.get(path, **kwargs)
        receiver, _, _ = receivers[path.rsplit("/", 1)[-1]]
        return receiver(client, path, **kwargs)

    with (
        patch.object(RegistryClient, "get", autospec=True, side_effect=get),
        patch(
            "regshape.libs.transport.client.resolve_auth_credentials",
            return_value=RegistryCredentials(None, None),
        ),
    ):
        result = runner.invoke(
            regshape,
            [
                "artifact",
                "pull",
                "-a",
                "registry.example/repo:moving",
                "-o",
                str(tmp_path / "out"),
                "--concurrency",
                "3",
                "--ranges-per-blob",
                "2",
                "--range-size",
                str(R),
                suppressed,
            ],
        )
    assert result.exit_code == int(fail), result.exception
    warning = f"Warning: ETag changed for {affected} blobs;"
    before_report = result.stderr.split("Pull request report", 1)[0]
    assert (
        result.stderr.count("Warning:") == 1
        and warning in before_report.splitlines()[-1]
    )
    if fail:
        assert not result.stdout
        assert "did not complete" in before_report.splitlines()[-1]
        assert not list(tmp_path.iterdir())
    else:
        if suppressed == "--json":
            assert json.loads(result.stdout)["blobs"] == affected
        else:
            assert result.stdout.startswith("Downloaded complete artifact.")
        assert "verified their digests" in before_report.splitlines()[-1]
        assert set(tmp_path.iterdir()) == {tmp_path / "out"}
    for _, _, responses in receivers.values():
        assert all(response.close_calls == 1 for response in responses)
