"""Controlled HTTP gates for metadata scale, exact ceilings and selected payload savings.

All content is immutable synthetic data. Reported HTTP bytes include actual
response headers/bodies, not TCP overhead; payload counters distinguish config
and layer bodies from structural metadata. No public registry or approved layout
benchmark input is used. Native receipt/publication requires Linux/macOS.
"""

import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import threading
import time
from collections import Counter
from contextlib import contextmanager
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from regshape.cli.main import regshape
from regshape.libs.artifacts import (
    ArtifactFormat,
    FilterMatch,
    InspectionLimits,
    MetadataOccurrence,
    PlatformSelector,
    compile_filters,
    inspect_artifact,
    pull_artifact,
    snapshot_layout,
)
from regshape.libs.artifacts.graph import (
    DOCKER_INDEX,
    DOCKER_MANIFEST,
    OCI_INDEX,
    OCI_MANIFEST,
    Edge,
    parse_document,
)
from regshape.libs.artifacts.inspection import _Content, _Scanner
from regshape.libs.artifacts.selection import _prepare_selection
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions
from regshape.libs.errors import ArtifactError, FilterValidationError
from regshape.libs.layout import push_layout
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.tests.artifact_fixtures import address, edge
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414
from regshape.tests.test_manifest_cli_progress import reset_telemetry as reset_telemetry  # noqa: PLC0414

pytestmark = pytest.mark.skipif(os.name == "nt", reason="Existing native receipt requires POSIX")
CONFIG = "application/vnd.oci.image.config.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar"


def _record(observation):
    """Emit measured scalars and optionally retain JSON Lines in the CI-owned artifact path."""
    encoded = json.dumps(observation, sort_keys=True)
    print(encoded)
    destination = os.environ.get("REGSHAPE_METADATA_OBSERVATIONS")
    if destination:
        with open(destination, "a", encoding="utf-8") as output:
            output.write(encoded + "\n")


def _json(value, size=None):
    """Encode deterministic JSON, optionally padding one unknown extension to an exact byte size."""
    value = dict(value)
    if size is not None:
        value["padding"] = ""
        length = len(json.dumps(value, separators=(",", ":")).encode())
        assert length <= size
        value["padding"] = "x" * (size - length)
    raw = json.dumps(value, separators=(",", ":")).encode()
    assert size is None or len(raw) == size
    return raw


def _tar(index):
    """Produce equal-sized valid uncompressed layers with distinct immutable payload bytes."""
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as archive:
        info = tarfile.TarInfo("payload")
        payload = bytes([index % 256]) * 32768
        info.size = len(payload)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(payload))
    return output.getvalue()


def _graph(count, *, depth=1, padded=False, layers=1, unique_platform=False, config_sizes=None):
    """Build bounded metadata or a complete equal-payload multi-platform graph.

    Padded profiles intentionally omit layer bodies so any layer request fails.
    ``layers=0`` plus config_sizes builds layer-free exact-size metadata graphs.
    """
    layer_values = [_tar(i) for i in range(max(count if unique_platform else layers, 1))]
    objects = {}
    configs, manifests, payload_ids = [], [], set()
    entries = []
    for index in range(count):
        arch = "arm64" if not unique_platform or index == 0 else "amd64"
        selected_layers = [layer_values[index]] if unique_platform else layer_values[:layers]
        config = _json({
            "os": "linux", "architecture": arch, "author": f"candidate-{index:03d}",
            "rootfs": {"type": "layers", "diff_ids": [address(raw) for raw in selected_layers]},
        }, config_sizes[index] if config_sizes is not None else (16384 if padded else None))
        manifest = _json({
            "schemaVersion": 2, "mediaType": OCI_MANIFEST, "config": edge(config, CONFIG),
            "layers": [
                edge(raw, LAYER, annotations={"slot": str(slot)})
                for slot, raw in enumerate(selected_layers)
            ],
        }, 16384 if padded else None)
        configs.append(config)
        manifests.append(manifest)
        objects[address(config)] = config
        objects[address(manifest)] = manifest
        entries.append(edge(manifest, OCI_MANIFEST, platform={"os": "linux", "architecture": arch}))
        for raw in selected_layers:
            payload_ids.add(address(raw))
            if not padded:
                objects[address(raw)] = raw
    root = _json({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": entries})
    indexes = [root]
    for _ in range(depth - 1):
        root = _json({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": [edge(root, OCI_INDEX)]})
        indexes.append(root)
    objects.update({address(raw): raw for raw in indexes})
    return {
        "root": root, "objects": objects, "configs": configs, "manifests": manifests,
        "indexes": indexes, "layer_ids": payload_ids,
    }


class _WireRegistry:
    """Own a loopback HTTP server and record complete response bytes and physical request paths."""

    def __init__(self, graph):
        """Retain synthetic content; each operation starts with explicit counter reset."""
        self.graph = graph
        self.root = graph["root"]
        self.paths = []
        self.body_bytes = Counter()
        self.header_bytes = Counter()
        self.condition = threading.Condition()
        self.active = 0
        self.move_after_root = None
        self.completed_responses = 0
        self.stored = {}
        self.references = {}
        self.documents = []
        self.uploads = 0
        self.drop_paths = set()

    def reset(self):
        """Reset completed-operation counters, never a live request or invocation cache."""
        with self.condition:
            assert self.active == 0
            self.paths.clear()
            self.body_bytes.clear()
            self.header_bytes.clear()
            self.completed_responses = 0

    def snapshot(self):
        """Wait for response bookkeeping and return immutable aggregate copies."""
        with self.condition:
            assert self.condition.wait_for(lambda: self.active == 0, timeout=5)
            return list(self.paths), dict(self.body_bytes), dict(self.header_bytes)

    def __enter__(self):
        """Start only a private loopback endpoint, with no external network or credentials."""
        owner = self

        def tracked(method):
            """Record every parsed HTTP attempt before any body read or response write can fail."""
            @wraps(method)
            def invoke(handler):
                """Keep failed requests observable and always settle the bookkeeping condition."""
                with owner.condition:
                    owner.active += 1
                    owner.paths.append(handler.path)
                try:
                    return method(handler)
                finally:
                    with owner.condition:
                        owner.active -= 1
                        owner.condition.notify_all()
            return invoke

        class Handler(BaseHTTPRequestHandler):
            """Serve byte-exact manifests/blobs and retain actual successful response writes."""

            protocol_version = "HTTP/1.1"

            def setup(self):
                """Avoid delayed-ACK artifacts in small deterministic metadata responses."""
                super().setup()
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

            def log_message(self, _format, *_args):
                """Suppress access-log noise; HTTP status, paths and bytes remain explicit assertions."""

            @tracked
            def do_GET(self):
                """Serve the moving tag or one content address without discovery shortcuts."""
                if self.path in owner.drop_paths:
                    self.connection.shutdown(socket.SHUT_RDWR)
                    self.close_connection = True
                    return
                reference = self.path.rsplit("/", 1)[-1]
                raw = owner.root if reference == "moving" else owner.graph["objects"].get(reference)
                status = 200 if raw is not None else 404
                raw = raw if raw is not None else b'{"errors":[{"code":"BLOB_UNKNOWN"}]}'
                self._respond(status, raw, {
                    "Content-Type": "application/json" if "/manifests/" in self.path else "application/octet-stream",
                    "Docker-Content-Digest": address(raw),
                })
                with owner.condition:
                    if reference == "moving" and owner.move_after_root is not None:
                        owner.root = owner.move_after_root

            def _respond(self, status, raw=b"", headers=None, *, head=False):
                """Count completed response bytes separately from entry-time request attempts."""
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                header_size = sum(map(len, self._headers_buffer)) + 2
                self.end_headers()
                body = b"" if head else raw
                assert self.wfile.write(body) == len(body)
                with owner.condition:
                    owner.body_bytes[self.path] += len(body)
                    owner.header_bytes[self.path] += header_size
                    owner.completed_responses += 1

            @tracked
            def do_HEAD(self):
                """Answer actual destination existence checks without inventing uploaded data."""
                digest = urlsplit(self.path).path.rsplit("/", 1)[-1]
                raw = owner.stored.get(digest)
                self._respond(
                    200 if raw is not None else 404, raw or b"",
                    {"Docker-Content-Digest": digest} if raw is not None else None, head=True,
                )

            @tracked
            def do_POST(self):
                """Create a bounded monolithic-upload location for the actual push implementation."""
                assert int(self.headers.get("Content-Length", "0")) == 0
                owner.uploads += 1
                self._respond(202, headers={"Location": f"/v2/dest/blobs/uploads/{owner.uploads}"})

            @tracked
            def do_PUT(self):
                """Accept original blobs/manifests and reject missing document dependencies."""
                length = int(self.headers.get("Content-Length", "0"))
                assert 0 <= length <= 1024**2
                raw = self.rfile.read(length)
                assert len(raw) == length
                parsed = urlsplit(self.path)
                reference = parsed.path.rsplit("/", 1)[-1]
                if "/manifests/" in parsed.path:
                    body = json.loads(raw)
                    dependencies = body.get("layers", []) + body.get("manifests", [])
                    if "config" in body:
                        dependencies.append(body["config"])
                    if "subject" in body:
                        dependencies.append(body["subject"])
                    assert all(item["digest"] in owner.stored for item in dependencies)
                    digest = address(raw)
                    if ":" in reference:
                        assert digest == reference
                    owner.stored[digest] = raw
                    owner.references[reference] = digest
                    owner.documents.append((reference, raw))
                    self._respond(201, headers={"Docker-Content-Digest": digest})
                else:
                    digest = parse_qs(parsed.query)["digest"][0]
                    assert address(raw) == digest
                    owner.stored[digest] = raw
                    self._respond(201, headers={"Docker-Content-Digest": digest})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()
        self.registry = f"127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, exc_type, exc, traceback):
        """Close the owned server and join its accept loop without touching other processes."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        assert not self.thread.is_alive()

    def client(self):
        """Construct an anonymous HTTP client; stored credentials are replaced by the fixture."""
        return RegistryClient(TransportConfig(registry=self.registry, insecure=True))


@contextmanager
def _wire(graph):
    """Provide an explicitly anonymous controlled registry and guarantee server cleanup."""
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        _WireRegistry(graph) as server,
    ):
        yield server


@pytest.mark.parametrize("depth", [1, 8])
@pytest.mark.parametrize("level", ["descriptors", "manifests", "configs"])
def test_sized_metadata_profiles_bound_receipts_and_observed_bytes(depth, level):
    """Exercise 512 leaves, 64 conditions and 32 layers without receiving a layer payload."""
    graph = _graph(512, depth=depth, padded=True, layers=32)
    if level == "descriptors":
        conditions = ["descriptor.size > 0"] * 64
    else:
        source = 'manifest.mediaType == "' + OCI_MANIFEST + '"' if level == "manifests" else 'config.os == "linux"'
        conditions = [source] * 62 + [
            'manifest.layers[].annotations["slot"] == "1"',
            'manifest.layers[].annotations["slot"] == "31"',
        ]
    with _wire(graph) as server:
        started = time.perf_counter()
        result = inspect_artifact(server.client(), "repo", "moving", query=compile_filters(conditions))
        elapsed = time.perf_counter() - started
        paths, bodies, headers = server.snapshot()
    expected = depth + (512 if level != "descriptors" else 0) + (512 if level == "configs" else 0)
    assert result.complete and len(result.matching_references) == 512
    assert len(paths) == len(set(paths)) == expected
    assert paths.count("/v2/repo/manifests/moving") == 1
    assert max(len(item.path) for item in result.occurrences) == depth
    assert not any(path.rsplit("/", 1)[-1] in graph["layer_ids"] for path in paths)
    assert sum(map(len, graph["indexes"])) <= 1024**2
    assert max(map(len, (*graph["configs"], *graph["manifests"]))) <= 16384
    assert sum(bodies.values()) <= 17 * 1024**2
    assert len(paths) == server.completed_responses
    _record({
        "profile": f"{level}-depth-{depth}", "leaves": 512, "conditions": 64,
        "requests": len(paths), "metadata_bytes": sum(bodies.values()),
        "http_response_bytes": sum(bodies.values()) + sum(headers.values()),
        "elapsed_seconds": elapsed,
        "occurrence_count": len(result.occurrences), "issue_count": len(result.issues),
        "matching_reference_count": len(result.matching_references),
        "unique_request_count": len(set(paths)),
    })


@pytest.mark.parametrize("output_format", list(ArtifactFormat))
@pytest.mark.parametrize("legacy", [False, True])
def test_observed_selected_payload_savings_and_exact_closure(tmp_path, output_format, legacy):
    """Paired cold-cache 20:1 payloads prove 95% config/layer savings, not invented wire savings."""
    graph = _graph(20, unique_platform=True)
    options = DownloadOptions.legacy() if legacy else DownloadOptions(concurrency=3)
    with _wire(graph) as server:
        full = pull_artifact(
            server.client(), "repo", "moving", tmp_path / "full",
            output_format=output_format, download_options=options,
        )
        full_paths, full_bodies, full_headers = server.snapshot()
        server.reset()
        selected = pull_artifact(
            server.client(), "repo", "moving", tmp_path / "selected",
            output_format=output_format, download_options=options,
            platform=PlatformSelector.parse("linux/arm64"),
        )
        paths, bodies, headers = server.snapshot()
    full_payload = sum(size for path, size in full_bodies.items() if "/blobs/" in path)
    selected_payload = sum(size for path, size in bodies.items() if "/blobs/" in path)
    assert full_payload == selected_payload * 20
    assert (full_payload - selected_payload) * 100 >= full_payload * 95
    selected_config = address(graph["configs"][0])
    selected_manifest = address(graph["manifests"][0])
    selected_layer = json.loads(graph["manifests"][0])["layers"][0]["digest"]
    assert {path.rsplit("/", 1)[-1] for path in paths if "/blobs/" in path} == {selected_config, selected_layer}
    assert len(paths) == len(set(paths)) == 4
    assert len(full_paths) == len(set(full_paths)) == 61
    assert selected.root.digest == selected_manifest
    assert selected.resolved_reference.endswith(address(graph["root"]))
    assert selected.selection.metadata_bytes == len(graph["root"])
    with snapshot_layout(tmp_path / "selected") as snapshot:
        expected = {selected_manifest, selected_config, selected_layer}
        assert {item.digest for item in snapshot.graph.objects} == expected
        for digest in expected:
            raw = graph["objects"][digest]
            assert snapshot.store.verify(digest, len(raw), cap=1024**2) == raw
    expected_paths = {"oci-layout", "index.json"} | {"blobs/" + digest.replace(":", "/") for digest in expected}
    if output_format is ArtifactFormat.OCI:
        assert {
            path.relative_to(tmp_path / "selected").as_posix()
            for path in (tmp_path / "selected").rglob("*") if path.is_file()
        } == expected_paths
    else:
        with tarfile.open(tmp_path / "selected", "r:gz") as archive:
            assert set(archive.getnames()) == expected_paths
    assert full.bytes_stored > selected.bytes_stored
    _record({
        "selected_payload_bytes": selected_payload, "full_payload_bytes": full_payload,
        "payload_reduction_percent": 100 * (full_payload - selected_payload) / full_payload,
        "full_http_response_bytes": sum(full_bodies.values()) + sum(full_headers.values()),
        "selected_http_response_bytes": sum(bodies.values()) + sum(headers.values()),
        "source_only_metadata_bytes": selected.selection.metadata_bytes,
        "physical_retry_count": len(paths) - len(set(paths)),
    })


def test_exact_default_64mib_metadata_receipt_and_one_byte_failure(tmp_path):
    """Actually receive exactly 64 MiB once per address, then reject a one-byte-smaller override."""
    target = 64 * 1024**2
    sizes = [16 * 1024**2] * 4
    for _ in range(3):
        graph = _graph(4, layers=0, config_sizes=sizes)
        old_root = graph["root"]
        root_body = json.loads(old_root)
        root_body["manifests"].append({
            **root_body["manifests"][0], "annotations": {"alias": "same-address"},
        })
        graph["root"] = _json(root_body)
        del graph["objects"][address(old_root)]
        graph["objects"][address(graph["root"])] = graph["root"]
        graph["indexes"] = [graph["root"]]
        total = sum(map(len, graph["objects"].values()))
        if total == target:
            break
        sizes[-1] += target - total
    assert total == target
    with _wire(graph) as server:
        result = inspect_artifact(
            server.client(), "repo", "moving", query=compile_filters(['config.os == "linux"']),
        )
        paths, bodies, _ = server.snapshot()
        assert result.complete and len(result.matching_references) == 4
        assert len(result.occurrences) == 6
        assert len(paths) == 9 and sum(bodies.values()) == target
        del result
        server.reset()
        selected = pull_artifact(
            server.client(), "repo", "moving", tmp_path / "selected",
            filters=compile_filters(['config.author == "candidate-000"']),
        )
        selected_paths, selected_bodies, _ = server.snapshot()
        assert len(selected_paths) == 9 and sum(selected_bodies.values()) == target
        assert selected.bytes_stored + selected.selection.metadata_bytes == target
        server.reset()
        with pytest.raises(ArtifactError, match="max_total_bytes"):
            inspect_artifact(
                server.client(), "repo", "moving", query=compile_filters(['config.os == "linux"']),
                limits=InspectionLimits(max_total_bytes=target - 1),
            )
        failed_paths, failed_bodies, _ = server.snapshot()
        assert len(failed_paths) == 8
        assert sum(failed_bodies.values()) < target - 1


def test_live_utf8_and_condition_boundaries_fail_before_effects(runner):
    """Exact 64/65 and 65,536/65,537 UTF-8 boundaries retain safe CLI errors before clients/logs."""
    prefix = 'descriptor.annotations["private-\u00e9"] == "hidden"'
    exact = prefix + " " * (65536 - len(prefix.encode()))
    graph = _graph(1)
    with _wire(graph) as server:
        result = inspect_artifact(server.client(), "repo", "moving", query=compile_filters([exact]))
        assert result.complete and not result.matching_references
        assert len(server.snapshot()[0]) == 1
        server.reset()
        result = inspect_artifact(
            server.client(), "repo", "moving", query=compile_filters(["descriptor.size > 0"] * 64),
        )
        assert len(result.matching_references) == 1 and len(server.snapshot()[0]) == 1
        for conditions, reason, index, offset in (
            ([exact + " "], "byte-limit", 1, 65537),
            (["descriptor.size > 0"] * 65, "count-limit", 65, 1),
        ):
            with pytest.raises(FilterValidationError) as caught:
                compile_filters(conditions)
            assert (caught.value.reason, caught.value.condition_index, caught.value.byte_offset) == (reason, index, offset)
            with (
                patch("regshape.cli.inspection.RegistryClient") as client,
                patch("regshape.cli.telemetry.telemetry_session") as telemetry,
            ):
                args = ["artifact", "inspect", "-a", f"{server.registry}/repo:moving", "--json"]
                for condition in conditions:
                    args.extend(("--filter", condition))
                failed = runner.invoke(regshape, args)
            assert failed.exit_code == 2 and failed.stdout == ""
            assert "private-" not in failed.stderr and "hidden" not in failed.stderr
            assert f"condition {index} at byte {offset}" in failed.stderr
            client.assert_not_called()
            telemetry.assert_not_called()
            assert len(server.snapshot()[0]) == 1


def test_real_http_moving_tag_is_resolved_once():
    """Changing the server tag after its first response cannot change an invocation's pinned graph."""
    graph = _graph(2)
    with _wire(graph) as server:
        server.move_after_root = _graph(1, unique_platform=True)["root"]
        result = inspect_artifact(
            server.client(), "repo", "moving", query=compile_filters(['config.os == "linux"']),
        )
        paths, _, _ = server.snapshot()
    assert result.root.digest == address(graph["root"])
    assert len(result.matching_references) == 2
    assert paths.count("/v2/repo/manifests/moving") == 1


def test_fresh_sdk_query_has_no_click_or_cli_imports():
    """A fresh Python process can actually inspect metadata without importing the command framework."""
    source = (
        "import sys\n"
        "from regshape.libs.artifacts import compile_filters, inspect_artifact\n"
        "from regshape.tests.artifact_fixtures import Registry, document, edge\n"
        "leaf=document(config=edge(b'{}'),layers=[])\n"
        "root=document(children=[edge(leaf,'application/vnd.oci.image.manifest.v1+json')])\n"
        "result=inspect_artifact(Registry(root),'repo','moving',query=compile_filters(['descriptor.size > 0']))\n"
        "assert result.complete and len(result.matching_references)==1\n"
        "assert 'click' not in sys.modules and not any(k.startswith('regshape.cli') for k in sys.modules)\n"
        "print('library-only query passed')\n"
    )
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    result = subprocess.run([sys.executable, "-c", source], env=env, text=True, capture_output=True, check=True)
    assert result.stdout == "library-only query passed\n"


@pytest.mark.parametrize("docker", [False, True])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("digest_root", [False, True])
def test_wire_formats_roots_occurrences_and_opaque_entries(docker, direct, digest_root):
    """OCI/Docker tag/digest roots preserve per-occurrence AND and deduplicate actual receipts."""
    graph = _graph(1)
    manifest_type = DOCKER_MANIFEST if docker else OCI_MANIFEST
    index_type = DOCKER_INDEX if docker else OCI_INDEX
    body = json.loads(graph["manifests"][0])
    body["mediaType"] = manifest_type
    if docker:
        body["config"]["mediaType"] = "application/vnd.docker.container.image.v1+json"
    leaf = _json(body)
    graph["objects"][address(leaf)] = leaf
    if direct:
        root = leaf
        conditions = ['config.os == "linux"']
    else:
        nested = _json({
            "schemaVersion": 2, "mediaType": index_type,
            "manifests": [
                edge(leaf, manifest_type, annotations={"left": "yes"}),
                edge(leaf, manifest_type, annotations={"right": "yes"}),
                edge(leaf, manifest_type, annotations={"left": "yes", "right": "yes"}),
            ],
        })
        graph["objects"][address(nested)] = nested
        root = _json({
            "schemaVersion": 2, "mediaType": index_type,
            "annotations": {"left": "yes", "right": "yes"},
            "manifests": [
                edge(nested, index_type), edge(leaf, manifest_type, annotations={"left": "yes"}),
                edge(b"opaque", "application/example.unknown"),
            ],
        })
        conditions = [
            'descriptor.annotations["left"] == "yes"',
            'descriptor.annotations["right"] == "yes"', 'config.os == "linux"',
        ]
    graph["root"] = root
    graph["objects"][address(root)] = root
    with _wire(graph) as server:
        reference = address(root) if digest_root else "moving"
        result = inspect_artifact(server.client(), "repo", reference, query=compile_filters(conditions))
        paths, _, _ = server.snapshot()
    assert result.complete and result.matching_references == (f"{server.registry}/repo@{address(leaf)}",)
    assert result.root.digest == address(root)
    assert len(paths) == len(set(paths)) == (2 if direct else 4)
    assert paths.count(f"/v2/repo/manifests/{reference}") == 1
    if not direct:
        assert [item.path for item in result.occurrences if item.match is FilterMatch.MATCH] == [(0, 2)]
        assert result.issues[0].code == "unsupported-media-type"


def test_wire_request_report_tracks_metadata_without_contaminating_stdout(runner):
    """Actual HTTP attempts remain in the opt-in report while stdout stays a plain reference array."""
    graph = _graph(1)
    with _wire(graph) as server:
        result = runner.invoke(regshape, [
            "--insecure", "artifact", "inspect", "-a", f"{server.registry}/repo:moving",
            "--json", "--request-report", "--telemetry-format", "json",
        ])
        paths, _, _ = server.snapshot()
    assert result.exit_code == 0, (result.output, result.exception)
    assert json.loads(result.stdout) == [f"{server.registry}/repo@{address(graph['manifests'][0])}"]
    report = json.loads(result.stderr)
    assert report["summary"]["request_attempt_count"] == len(paths) == 1


def test_synthetic_cached_subject_cycle_is_bounded_before_publication():
    """Isolate cycle defense after trusted receipt; valid SHA cycles cannot be constructed as wire fixtures."""
    config = _json({"os": "linux", "architecture": "arm64"})
    config_edge = Edge(address(config), len(config), CONFIG, False, "config")
    digest = "sha256:" + "a" * 64
    body = {
        "schemaVersion": 2, "mediaType": OCI_MANIFEST,
        "config": edge(config, CONFIG), "layers": [],
        "subject": {"mediaType": OCI_MANIFEST, "digest": digest, "size": 0},
    }
    for _ in range(4):
        body["subject"]["size"] = len(_json(body))
    raw = _json(body)
    assert body["subject"]["size"] == len(raw)
    root = Edge(digest, len(raw), OCI_MANIFEST, True)
    budget = InspectionLimits()
    content = _Content(root, body, parse_document(raw, budget, media_type=OCI_MANIFEST))
    cache = {digest: content, config_edge.digest: _Content(config_edge, json.loads(config), None)}
    scanner = Mock(spec=_Scanner)
    scanner.client = SimpleNamespace(config=SimpleNamespace(registry="registry.example"))
    scanner.repo = "repo"
    scanner.query = compile_filters(())
    scanner.limits = budget
    scanner.cache = cache
    scanner.issues = []
    scanner.root.return_value = content
    scanner.receive.side_effect = lambda selected: cache[selected.digest]
    scanner.occurrences = [MetadataOccurrence(
        None, None, (), {"mediaType": OCI_MANIFEST, "digest": digest, "size": len(raw)},
        body, json.loads(config), {"descriptor": "available", "manifest": "available", "config": "available"},
        FilterMatch.MATCH,
    )]
    store = Mock()
    from regshape.libs.errors import ArtifactSelectionError

    with pytest.raises(ArtifactSelectionError) as caught:
        _prepare_selection(scanner, "moving", PlatformSelector.parse("linux/arm64"), store, budget)
    assert caught.value.reason == "subject-scope"
    assert scanner.receive.call_count <= 4
    store.put.assert_not_called()


@pytest.mark.parametrize("subject_escape", [False, True])
def test_wire_config_and_subject_mismatch_reject_before_payload(subject_escape, tmp_path):
    """Verified remote contradictions fail before any selected or subject layer response."""
    graph = _graph(1)
    original = json.loads(graph["manifests"][0])
    bad_config = _json({**json.loads(graph["configs"][0]), "os": "windows"})
    bad_leaf = _json({**original, "config": edge(bad_config, CONFIG)})
    leaf = _json({**original, "subject": edge(bad_leaf, OCI_MANIFEST)}) if subject_escape else bad_leaf
    root = _json({
        "schemaVersion": 2, "mediaType": OCI_INDEX,
        "manifests": [edge(leaf, OCI_MANIFEST, platform={"os": "linux", "architecture": "arm64"})],
    })
    graph["root"] = root
    graph["objects"].update({address(raw): raw for raw in (bad_config, bad_leaf, leaf, root)})
    from regshape.libs.errors import ArtifactSelectionError

    with _wire(graph) as server:
        with pytest.raises(ArtifactSelectionError) as caught:
            pull_artifact(
                server.client(), "repo", "moving", tmp_path / "out",
                platform=PlatformSelector.parse("linux/arm64"), download_options=DownloadOptions.legacy(),
            )
        paths, _, _ = server.snapshot()
    assert caught.value.reason == ("subject-scope" if subject_escape else "config-mismatch")
    assert not any(path.rsplit("/", 1)[-1] in graph["layer_ids"] for path in paths)
    assert not (tmp_path / "out").exists()


def test_wire_unknown_required_config_never_becomes_empty_cli_success(runner):
    """An opaque required namespace produces explicit incompleteness, not an empty success document."""
    graph = _graph(1)
    body = json.loads(graph["manifests"][0])
    body["config"]["mediaType"] = "application/example.opaque"
    leaf = _json(body)
    root = _json({"schemaVersion": 2, "mediaType": OCI_INDEX, "manifests": [edge(leaf, OCI_MANIFEST)]})
    graph["root"] = root
    graph["objects"].update({address(root): root, address(leaf): leaf})
    with _wire(graph) as server:
        result = inspect_artifact(
            server.client(), "repo", "moving", query=compile_filters(['config.os == "linux"']),
        )
        assert not result.complete and result.issues[0].code == "metadata-unresolved"
        assert len(server.snapshot()[0]) == 2
        server.reset()
        command = runner.invoke(regshape, [
            "--insecure", "artifact", "inspect", "-a", f"{server.registry}/repo:moving",
            "--filter", 'config.os == "linux"', "--json",
        ])
        assert command.exit_code == 1 and command.stdout == ""
        assert "incomplete" in command.stderr
        assert len(server.snapshot()[0]) == 2


@pytest.mark.parametrize("output_format", list(ArtifactFormat))
def test_wire_allowed_subject_pushes_original_selected_digest(tmp_path, output_format):
    """Accept a complete same-platform subject and push original selected bytes over real HTTP."""
    graph = _graph(2)
    subject = graph["manifests"][1]
    original = json.loads(graph["manifests"][0])
    leaf = _json({**original, "subject": edge(subject, OCI_MANIFEST)})
    root = _json({
        "schemaVersion": 2, "mediaType": OCI_INDEX,
        "manifests": [edge(leaf, OCI_MANIFEST, platform={"os": "linux", "architecture": "arm64"})],
    })
    graph["root"] = root
    graph["objects"].update({address(root): root, address(leaf): leaf})
    with _wire(graph) as server:
        selected = pull_artifact(
            server.client(), "repo", "moving", tmp_path / "selected",
            platform=PlatformSelector.parse("linux/arm64"), output_format=output_format,
        )
        assert selected.manifests == 2
        push_layout(tmp_path / "selected", server.client(), "dest", tag_override="selected")
        assert server.references["selected"] == selected.root.digest == address(leaf)
        assert server.documents[-1] == ("selected", leaf)
        assert server.stored[address(subject)] == subject
        assert address(root) not in server.stored


@pytest.mark.parametrize("selector,reason", [("linux/arm64", "ambiguous"), ("windows/amd64", "no-match")])
def test_wire_selection_outcomes_never_schedule_payload(tmp_path, selector, reason):
    """Ambiguity and no-match are explicit failures before any manifest/config/layer acquisition."""
    graph = _graph(2)
    from regshape.libs.errors import ArtifactSelectionError

    with _wire(graph) as server:
        with pytest.raises(ArtifactSelectionError) as caught:
            pull_artifact(
                server.client(), "repo", "moving", tmp_path / "out",
                platform=PlatformSelector.parse(selector),
            )
        paths, _, _ = server.snapshot()
    assert caught.value.reason == reason
    assert paths == ["/v2/repo/manifests/moving"]
    assert not (tmp_path / "out").exists()


def test_wire_fixture_records_aborted_attempt_before_response():
    """A deliberately dropped response cannot hide a layer request from zero-payload assertions."""
    graph = _graph(1)
    path = "/v2/repo/blobs/" + next(iter(graph["layer_ids"]))
    with _wire(graph) as server:
        server.drop_paths.add(path)
        with socket.create_connection(server.server.server_address, timeout=5) as connection:
            connection.sendall(
                f"GET {path} HTTP/1.1\r\nHost: {server.registry}\r\nConnection: close\r\n\r\n".encode(),
            )
            assert connection.recv(1) == b""
        paths, bodies, headers = server.snapshot()
        assert paths == [path]
        assert server.completed_responses == 0
        assert not bodies and not headers
