"""Verify pull attribution against actual adapter dispatches, not fabricated request rows.

Synthetic registry payloads exercise real receivers, graph traversal, workers and
native publication; a controlled clock makes sequential interval assertions exact.
"""

import base64
from contextlib import nullcontext
import io
import sys
import threading
from urllib.parse import urlsplit

import pytest
import requests

from regshape.libs.artifacts import ArtifactPhase, compile_filters, inspect_artifact, pull_artifact
from regshape.libs.artifacts.graph import OCI_INDEX, OCI_MANIFEST
from regshape.libs.blobs import BlobDownload, DownloadOptions, get_blob, get_blobs
from regshape.libs.blobs._download_worker import _BlobOutput
from regshape.libs.components import download_config, download_layer
from regshape.libs.decorators import RequestReportCollector, TelemetryConfig, telemetry_session
from regshape.libs.decorators.request_report import current_report_scope
from regshape.libs.errors import ArtifactError, RequestReportError
from regshape.libs.manifests import download_manifest, get_manifest
from regshape.libs.models.mediatype import OCI_IMAGE_CONFIG
from regshape.libs.progress import TransferPhase
from regshape.libs.transport import RetryConfig
from regshape.libs.transport.download import _DownloadSession
from regshape.tests.artifact_fixtures import address, document, edge, nested_registry
from regshape.tests.test_request_observation import (
    _ImmutableError, _client, _result,
    network as network, reports as reports,
)

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                                reason="Request report spooling requires native private namespaces")
R = 65_536


def _registry(monkeypatch, network, root, objects, *, modify=None, body_barrier=None):
    """Route real prepared requests by fixture identity, supporting bounded ranges and faults.

    The shared physical ledger/clock remains authoritative. Dispatch setup is
    serialized only to avoid interleaving fixture route queues across workers.
    """
    send = network.send
    lock = threading.Lock()

    def dispatch(request, **kwargs):
        """Return one exact fixture entity or inclusive range; never issue a discovery probe."""
        reference = urlsplit(request.url).path.rsplit("/", 1)[-1]
        payload = root if reference == "moving" else objects[reference]
        headers = {"Content-Length": str(len(payload))}
        status = 200
        interval = request.headers.get("Range")
        if interval:
            start, end = map(int, interval.removeprefix("bytes=").split("-"))
            end = min(end, len(payload) - 1)
            headers.update({
                "Content-Range": f"bytes {start}-{end}/{len(payload)}", "ETag": '"stable"',
                "Content-Length": str(end - start + 1),
            })
            payload, status = payload[start:end + 1], 206
        result = status, headers, payload
        if modify is not None:
            result = modify(request, result)
        with lock:
            network.routes.append(result)
            response = send(request, **kwargs)
        if body_barrier is not None:
            read = response.raw._fp.read
            first = True

            def read_body(size=-1):
                """Hold first body reads until every worker has dispatched and received headers."""
                nonlocal first
                if first:
                    first = False
                    body_barrier.wait(timeout=5)
                return read(size)

            response.raw._fp.read = read_body
        return response

    monkeypatch.setattr(network, "send", dispatch)


def _assets(report):
    """Index the bounded test report's content groups; production readers remain paged."""
    groups = [group for group in report.iter_groups() if group.category == "asset"]
    assert len({group.digest for group in groups}) == len(groups)
    return {group.digest: group for group in groups}


@pytest.mark.parametrize("legacy", [False, True])
def test_inspection_reports_only_actual_metadata_receipts(monkeypatch, reports, network, legacy):
    """Inspection borrows real authentication/transport attribution without requesting layers or subjects."""
    config = b'{"os":"linux","architecture":"arm64"}'
    leaf = document(
        config=edge(config, OCI_IMAGE_CONFIG), layers=[edge(b"unreceived layer")],
        subject=edge(b"unreceived subject", OCI_MANIFEST),
    )
    root = document(children=[
        edge(leaf, OCI_MANIFEST, platform={"os": "linux", "architecture": "arm64"}),
        edge(leaf, OCI_MANIFEST, platform={"os": "windows", "architecture": "arm64"}),
    ])
    _registry(monkeypatch, network, root, {address(leaf): leaf, address(config): config})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = inspect_artifact(
            _client(), "repo", "moving",
            query=compile_filters(['descriptor.platform.os == "linux"', 'config.os == "linux"']),
            download_options=DownloadOptions.legacy() if legacy else DownloadOptions(),
        )
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert result.complete and len(result.matching_references) == 1
    assert len(rows) == len(calls) == 3
    assert report.operation.name == "artifact inspect" and report.operation.outcome == "succeeded"
    assert {digest for digest, group in groups.items() if group.verified} == {
        address(root), address(leaf), address(config),
    }
    assert report.summary.verified_download_bytes == sum(map(len, (root, leaf, config)))
    assert groups[address(config)].kind == "config"
    assert len(list(report.iter_references(groups[address(leaf)].id))) == 2


@pytest.mark.parametrize("concurrency", [0, 1, 3])
def test_nested_shared_subject_platforms_keep_every_reference(
    tmp_path, monkeypatch, reports, network, concurrency,
):
    """One graph address owns all requests and incoming roles across serial/parallel paths."""
    _, root, objects = nested_registry()
    _registry(monkeypatch, network, root, objects)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "layout",
            download_options=(
                DownloadOptions(concurrency=concurrency) if concurrency else DownloadOptions.legacy()
            ),
        )
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert set(groups) == objects.keys()
    assert len(rows) == len(calls) == 7
    assert all(group.verified and group.digest_source == "verified" for group in groups.values())
    assert report.summary.verified_download_bytes == result.bytes_stored == sum(map(len, objects.values()))
    assert report.operation.name == "artifact pull" and report.operation.outcome == "succeeded"
    assert groups[address(root)].kind == "index"
    assert groups[address(root)].name == "Root index (moving)"
    references = {
        digest: list(report.iter_references(group.id)) for digest, group in groups.items()
    }
    assert sum(map(len, references.values())) == 12
    assert sum(ref.role == "subject" for refs in references.values() for ref in refs) == 2
    assert {
        (ref.ordinal, ref.platform)
        for refs in references.values() for ref in refs
        if ref.parent_group_id == groups[address(root)].id and ref.role == "manifest"
    } == {(0, "linux/amd64"), (1, "windows/arm64")}
    shared = next(group for digest, group in groups.items()
                  if {ref.role for ref in references[digest]} == {"config", "content"})
    assert len(references[shared.digest]) == 3
    assert {ref.ordinal for ref in references[shared.digest] if ref.role == "content"} == {1}
    assert {call.group_id for call in calls} == {group.id for group in groups.values()}
    endpoints = [row.endpoint for row in sorted(rows, key=lambda row: row.sequence)]
    dispatched_endpoints = [url for _, url in network.ledger]
    assert sorted(endpoints) == sorted(dispatched_endpoints)
    assert all(call.original_endpoint == call.final_endpoint == call.last_endpoint for call in calls)
    if concurrency < 2:
        assert endpoints == dispatched_endpoints
        assert network.reads == 14
        assert report.summary.remote_elapsed_s == 56
        assert report.summary.operation_elapsed_s == 56


@pytest.mark.parametrize("component", ["config", "layer"])
@pytest.mark.parametrize("image", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_component_uses_selected_ordinal_and_truthful_content_labels(
    tmp_path, monkeypatch, reports, network, component, image, legacy,
):
    """Only the chosen descriptor is attributed, with zero-based content/image-layer selection."""
    config, first, selected = b"config", b"first", b"selected"
    root = document(
        config=edge(config, OCI_IMAGE_CONFIG if image else "application/example.config"),
        layers=[edge(first), edge(selected)],
    )
    objects = {address(raw): raw for raw in (config, first, selected)}
    _registry(monkeypatch, network, root, objects)
    output = tmp_path / "component"
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        kwargs = {"layer_index": 1} if component == "layer" else {}
        result = (download_layer if component == "layer" else download_config)(
            _client(), "repo", "moving", output, **kwargs,
            download_options=DownloadOptions.legacy() if legacy else DownloadOptions(concurrency=1),
        )
    report, rows, calls = _result(reports, network)
    payload = selected if component == "layer" else config
    groups = _assets(report)
    assert len(rows) == len(calls) == len(groups) == 2
    assert output.read_bytes() == payload and result.digest == address(payload)
    group = groups[address(payload)]
    kind = "config" if component == "config" else "layer" if image else "content"
    assert group.kind == kind
    [ref] = report.iter_references(group.id)
    assert (ref.role, ref.ordinal, ref.parent_group_id) == (
        kind, 1 if component == "layer" else None, groups[address(root)].id,
    )
    assert report.summary.verified_download_bytes == len(root) + len(payload)
    assert network.reads == 4
    assert report.summary.operation_elapsed_s == report.summary.remote_elapsed_s == 16


def test_unknown_buffered_root_does_not_invent_kind_digest_or_verification(reports, network):
    """A missing header is unknown, not a computed digest or an extra report-only HEAD."""
    network.routes = [(200, {"Content-Length": "2"}, b"{}")]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        assert get_manifest(_client(), "repo", "moving") == ("{}", "", "")
    report, [row], [call] = _result(reports, network)
    [group] = _assets(report).values()
    assert group.kind == "unknown" and group.digest is group.digest_source is None
    assert not group.verified and call.group_id == group.id
    assert report.summary.verified_download_bytes == 0
    assert network.reads == 2
    assert row.headers_s == 2 and row.full_response_s == 8
    assert row.endpoint == call.original_endpoint == call.final_endpoint == call.last_endpoint == (
        "https://registry.example/v2/repo/manifests/moving"
    )
    assert report.summary.operation_elapsed_s == report.summary.remote_elapsed_s == 8


@pytest.mark.parametrize("pooled", [False, True])
def test_blob_storage_redirect_retains_digest_after_worker_scope_restores(reports, network, pooled):
    """Both receivers preserve object routes at streamed completion without extra requests or reads."""
    payload = b"verified blob"
    digest = address(payload)
    hexadecimal = digest.split(":")[1]
    target = f"https://storage.example/download/private-capability/{hexadecimal}?sig=private-signature"
    network.routes = [
        (307, {"Content-Length": "0", "Location": target}, b""),
        (200, {"Content-Length": str(len(payload))}, payload),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(
            _client(), "repo", digest,
            download_options=DownloadOptions(concurrency=1) if pooled else DownloadOptions.legacy(),
        )
    report, [first, final], [call] = _result(reports, network)
    expected = f"https://storage.example/download/<redacted:path-credential>/{hexadecimal}?sig=<redacted:signature>"
    assert first.endpoint == call.original_endpoint == f"https://registry.example/v2/repo/blobs/{digest}"
    assert first.redirect_target == final.endpoint == call.final_endpoint == call.last_endpoint == expected
    assert report.summary.verified_download_bytes == len(payload)
    assert len(network.ledger) == 2 and network.reads == 3


@pytest.mark.parametrize("streaming", [False, True])
def test_advertised_manifest_identity_is_not_verification(reports, network, streaming):
    """Both buffered and progress-enabled receive use actual header provenance without hashing claims."""
    payload = b"{}"
    digest = address(payload)
    network.routes = [(200, {
        "Content-Length": "2", "Content-Type": OCI_INDEX, "Docker-Content-Digest": digest,
    }, payload)]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_manifest(_client(), "repo", "moving",
                     progress_callback=(lambda event: None) if streaming else None)
    report, _, [call] = _result(reports, network)
    group = _assets(report)[digest]
    assert group.kind == "index" and group.digest_source == "response_header" and not group.verified
    assert call.group_id == group.id and report.summary.verified_download_bytes == 0


def test_verified_raw_manifest_keeps_computed_identity_without_a_header(tmp_path, reports, network):
    """Raw receipt knows a verified address even when buffered manifest get would leave it unknown."""
    payload = b"{}"
    network.routes = [(200, {"Content-Length": "2"}, payload)]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = download_manifest(_client(), "repo", "moving", OCI_MANIFEST, tmp_path / "raw")
    report, _, [call] = _result(reports, network)
    group = _assets(report)[address(payload)]
    assert group.kind == "unknown" and group.verified and group.digest_source == "verified"
    assert result.reported_digest == "" and result.digest == group.digest
    assert report.summary.verified_download_bytes == 2 and call.group_id == group.id


def test_embedded_objects_have_verified_groups_but_no_fabricated_requests(
    tmp_path, monkeypatch, reports, network,
):
    """Inline content contributes unique verification bytes without creating a call or endpoint."""
    payload = b"embedded"
    root = document(config=edge(payload, data=base64.b64encode(payload).decode()))
    _registry(monkeypatch, network, root, {})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = pull_artifact(_client(), "repo", "moving", tmp_path / "out",
                               download_options=DownloadOptions(concurrency=3))
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert len(rows) == len(calls) == 1 and len(groups) == 2
    assert groups[address(payload)].verified
    assert groups[address(payload)].id not in {call.group_id for call in calls}
    assert result.embedded_objects == 1
    assert report.summary.verified_download_bytes == len(root) + len(payload)


@pytest.mark.parametrize("concurrency", [0, 3])
@pytest.mark.parametrize("failure", ["parse", "observer"])
def test_embedded_hash_success_survives_later_graph_failure(
    tmp_path, monkeypatch, reports, network, concurrency, failure,
):
    """Verified inline bytes survive later parsing/observer failure without fabricated requests."""
    payload = b"{" if failure == "parse" else document(children=[])
    root = document(children=[
        edge(payload, OCI_INDEX, data=base64.b64encode(payload).decode()),
    ])
    _registry(monkeypatch, network, root, {})
    interruption = RuntimeError("after inline verification")

    def progress(event):
        """Interrupt inline verification progress after the descriptor data has been hashed."""
        if failure == "observer" and event.digest == address(payload) and event.phase == "verifying":
            raise interruption

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(ArtifactError if failure == "parse" else RuntimeError) as caught:
            pull_artifact(
                _client(), "repo", "moving", tmp_path / "out",
                progress_callback=progress,
                download_options=(
                    DownloadOptions(concurrency=concurrency) if concurrency else DownloadOptions.legacy()
                ),
            )
    if failure == "observer":
        assert caught.value is interruption
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert report.operation.outcome == "failed" and not (tmp_path / "out").exists()
    assert len(rows) == len(calls) == 1 and len(groups) == 2
    assert groups[address(payload)].verified and groups[address(payload)].digest_source == "verified"
    assert groups[address(payload)].id not in {call.group_id for call in calls}
    assert report.summary.verified_download_bytes == len(root) + len(payload)
    assert report.summary.received_body_bytes == len(root)


def test_reused_embedded_hash_survives_later_descriptor_metadata_failure(
    tmp_path, monkeypatch, reports, network,
):
    """A repeated inline occurrence proves deferred blob bytes before incompatible metadata fails."""
    payload = b"deferred embedded content"
    first = document(config=edge(payload))
    second = document(config=edge(
        payload, "application/example.config", data=base64.b64encode(payload).decode(),
    ))
    root = document(children=[edge(first, OCI_MANIFEST), edge(second, OCI_MANIFEST)])
    _registry(monkeypatch, network, root, {address(first): first, address(second): second})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(ArtifactError, match="Repeated descriptor has incompatible size/type"):
            pull_artifact(
                _client(), "repo", "moving", tmp_path / "out",
                download_options=DownloadOptions(concurrency=3),
            )
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert report.operation.outcome == "failed" and not (tmp_path / "out").exists()
    assert len(rows) == len(calls) == 3 and len(groups) == 4
    assert groups[address(payload)].verified
    assert groups[address(payload)].id not in {call.group_id for call in calls}
    assert report.summary.verified_download_bytes == sum(map(len, (root, first, second, payload)))
    assert report.summary.received_body_bytes == sum(map(len, (root, first, second)))


def test_retry_retains_attempts_but_counts_verified_entity_once(
    tmp_path, monkeypatch, reports, network,
):
    """A discarded HTTP retry remains visible and does not inflate verified entity accounting."""
    payload = b"verified blob"
    failed = False

    def modify(request, result):
        """Fail exactly the first physical dispatch before any entity bytes are accepted."""
        nonlocal failed
        if not failed:
            failed = True
            return 503, {"Content-Length": "0"}, b""
        return result

    _registry(monkeypatch, network, b"", {address(payload): payload}, modify=modify)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(
            _client(enable_retries=True, retry_config=RetryConfig(max_retries=1, backoff_factor=0)),
            "repo", address(payload),
            download_options=DownloadOptions(concurrency=1),
        )
    report, rows, calls = _result(reports, network)
    assert len(rows) == 2 and [row.status for row in rows] == [503, 200]
    assert len({call.id for call in calls}) == 1
    assert [call.attempt for call in calls] == [1, 2]
    assert [call.reason for call in calls] == ["initial", "retry"]
    assert len(_assets(report)) == 1
    assert report.summary.verified_download_bytes == len(payload)
    assert report.summary.received_body_bytes == len(payload)
    assert report.summary.operation_elapsed_s == report.summary.remote_elapsed_s == 10
    assert [row.endpoint for row in rows] == [url for _, url in network.ledger]


def test_etag_restart_keeps_discarded_range_and_all_network_bytes(
    tmp_path, monkeypatch, reports, network,
):
    """Entity reset keeps its original group while accepted verification excludes replayed range bytes."""
    payload = b"x" * (4 * R)
    peer_dispatched = threading.Event()

    def modify(request, result):
        """Dispatch both next-window parts, then reject both validators without consuming either body."""
        status, headers, body = result
        interval = request.headers.get("Range", "")
        if interval.startswith(f"bytes={R}-"):
            assert peer_dispatched.wait(timeout=5)
            headers["ETag"] = '"changed"'
        elif interval.startswith(f"bytes={2 * R}-"):
            peer_dispatched.set()
            headers["ETag"] = '"changed"'
        return status, headers, body

    _registry(monkeypatch, network, b"", {address(payload): payload}, modify=modify)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(_client(), "repo", address(payload), str(tmp_path / "out"),
                 total_size=len(payload),
                 download_options=DownloadOptions(concurrency=2, ranges_per_blob=2, range_size=R))
    report, rows, calls = _result(reports, network)
    assert len(rows) == len(calls) == 4
    assert {(call.range.start, call.range.end) if call.range else None for call in calls} == {
        (0, R - 1), (R, 2 * R - 1), (2 * R, 3 * R - 1), None,
    }
    assert [call.reason for call in calls] == ["initial", "initial", "initial", "range_restart"]
    assert len({call.group_id for call in calls}) == len(_assets(report)) == 1
    assert report.summary.verified_download_bytes == len(payload)
    assert report.summary.received_body_bytes == len(payload) + R
    assert (tmp_path / "out").read_bytes() == payload


def test_successful_range_windows_retain_blob_scope(tmp_path, monkeypatch, reports, network):
    """All four range calls bind the declaring blob scope, including lazily generated later windows."""
    payload = b"x" * (4 * R)
    _registry(monkeypatch, network, b"", {address(payload): payload})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(
            _client(), "repo", address(payload), total_size=len(payload),
            download_options=DownloadOptions(concurrency=2, ranges_per_blob=2, range_size=R),
        )
    report, rows, calls = _result(reports, network)
    assert len(rows) == len(calls) == 4 and len(_assets(report)) == 1
    assert sorted((call.range.start, call.range.end) for call in calls) == [
        (i * R, (i + 1) * R - 1) for i in range(4)
    ]
    assert len({call.scope_id for call in calls}) == 1
    [group] = _assets(report).values()
    assert group.kind == "blob" and group.verified
    assert report.summary.verified_download_bytes == report.summary.received_body_bytes == len(payload)


@pytest.mark.parametrize("legacy", [False, True])
def test_authentication_cause_stays_separate_from_named_blob(reports, network, legacy):
    """Token exchange and challenged blob retain their distinct groups and exact causal attempt."""
    network.routes = [
        (401, {
            "WWW-Authenticate": 'Bearer realm="https://registry.example/token",service="registry",scope="repository:repo:pull"',
            "Content-Length": "0",
        }, b""),
        (200, {"Content-Length": "15"}, b'{"token":"new"}'),
        (200, {"Content-Length": "4"}, b"blob"),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(
            _client(), "repo", address(b"blob"),
            download_options=DownloadOptions.legacy() if legacy else DownloadOptions(concurrency=1),
        )
    report, rows, calls = _result(reports, network)
    group = _assets(report)[address(b"blob")]
    asset_calls = [call for call in calls if call.group_id == group.id]
    [auth] = [call for call in calls if call.group_id == "authentication"]
    assert len(rows) == 3 and len(asset_calls) == 2 and len(_assets(report)) == 1
    assert [call.reason for call in asset_calls] == ["initial", "authentication"]
    assert (auth.related_call_id, auth.related_call_attempt) == (asset_calls[0].id, 1)
    assert report.summary.authentication_request_count == 1
    assert report.summary.verified_download_bytes == 4


def test_batch_workers_keep_per_asset_scope_without_changing_results(
    tmp_path, monkeypatch, reports, network,
):
    """Parallel batch bodies group by requested digest rather than worker or completion order."""
    payloads = [b"a", b"bb", b"ccc"]
    _registry(monkeypatch, network, b"", {address(raw): raw for raw in payloads})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = get_blobs(
            _client(), "repo", [BlobDownload(address(raw)) for raw in payloads],
            download_options=DownloadOptions(concurrency=3),
        )
    report, rows, calls = _result(reports, network)
    assert [info.digest for info in result.blobs] == [address(raw) for raw in payloads]
    assert len(rows) == len(calls) == len(_assets(report)) == 3
    assert all(group.kind == "blob" and group.verified for group in _assets(report).values())
    assert report.summary.verified_download_bytes == 6
    assert len({call.scope_id for call in calls}) == 1
    assert all(call.group_id in {group.id for group in _assets(report).values()} for call in calls)


@pytest.mark.parametrize("legacy", [False, True])
def test_pathlike_blob_output_remains_usable_with_reporting(tmp_path, reports, network, legacy):
    """Reporting accepts an existing receiver's PathLike output without changing its saved bytes."""
    network.routes = [(200, {"Content-Length": "4"}, b"blob")]
    output = tmp_path / "out"
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(
            _client(), "repo", address(b"blob"), output,
            download_options=DownloadOptions.legacy() if legacy else DownloadOptions(concurrency=1),
        )
    report, _, _ = _result(reports, network)
    assert output.read_bytes() == b"blob"
    assert report.operation.destination is not None
    assert report.summary.verified_download_bytes == 4


def test_overlapping_bodies_use_remote_interval_not_sum(tmp_path, monkeypatch, reports, network):
    """Three simultaneously open responses occupy 24 clock seconds, not their summed durations."""
    payloads = [b"a", b"bb", b"ccc"]
    _registry(monkeypatch, network, b"", {address(raw): raw for raw in payloads},
              body_barrier=threading.Barrier(3))
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blobs(_client(), "repo", [BlobDownload(address(raw)) for raw in payloads],
                  download_options=DownloadOptions(concurrency=3))
    report, rows, calls = _result(reports, network)
    assert len(rows) == len(calls) == 3 and network.reads == 6
    assert report.summary.operation_elapsed_s == report.summary.remote_elapsed_s == 24
    assert sum(row.elapsed_s for row in rows) > report.summary.remote_elapsed_s
    assert max(row.started_offset_s + row.elapsed_s for row in rows) == 24
    assert report.summary.verified_download_bytes == report.summary.received_body_bytes == 6


@pytest.mark.parametrize("collision", ["digest", "sink"])
def test_rejected_batch_does_not_declare_assets_in_outer_report(
    tmp_path, reports, network, collision,
):
    """Batch preflight failures leave the caller's report and existing output untouched."""
    path = tmp_path / "blob"
    path.write_bytes(b"caller output")
    first = BlobDownload(address(b"first"), output_path=path)
    second = BlobDownload(
        first.digest if collision == "digest" else address(b"second"),
        output_path=tmp_path / "other" if collision == "digest" else path,
    )
    with reports.operation("outer", "pull"):
        with pytest.raises(ValueError, match="distinct digests|distinct output paths"):
            get_blobs(_client(), "repo", [first, second])
    report, rows, calls = _result(reports, network)
    assert not _assets(report) and not rows and not calls
    assert path.read_bytes() == b"caller output" and not (tmp_path / "other").exists()


def test_repeated_blob_access_with_redirects_shares_one_verified_identity(reports, network):
    """An explicit outer scope keeps both real accesses/hops without counting verified bytes twice."""
    payload = b"blob"
    network.routes = [
        (302, {"Content-Length": "0", "Location": "https://storage.example/first"}, b""),
        (200, {"Content-Length": "4"}, payload),
        (302, {"Content-Length": "0", "Location": "https://storage.example/second"}, b""),
        (200, {"Content-Length": "4"}, payload),
    ]
    with reports.operation("repeated pull", "pull"):
        for _ in range(2):
            get_blob(_client(), "repo", address(payload), download_options=DownloadOptions.legacy())
    report, rows, calls = _result(reports, network)
    assert len(rows) == 4 and len(calls) == 2 and len(_assets(report)) == 1
    [group] = _assets(report).values()
    assert group.verified and {call.group_id for call in calls} == {group.id}
    assert report.summary.verified_download_bytes == 4
    assert report.summary.received_body_bytes == 8 and report.summary.redirect_hop_count == 2
    assert {row.hop for row in rows} == {0, 1}


@pytest.mark.parametrize("requested", [False, True])
def test_pinned_digest_provenance_survives_absent_headers(tmp_path, reports, network, requested):
    """Failed receipt retains actual requested/descriptor identity, never invented header provenance."""
    digest = address(b"expected")
    network.routes = [OSError("synthetic transport failure")]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(OSError):
            download_manifest(
                _client(), "repo", digest if requested else "moving", OCI_MANIFEST, tmp_path / "out",
                expected_digest=None if requested else digest,
            )
    report, [row], [call] = _result(reports, network)
    group = _assets(report)[digest]
    assert group.digest_source == ("requested" if requested else "descriptor")
    assert not group.verified and row.status is None and call.group_id == group.id
    assert report.summary.verified_download_bytes == 0


def test_collection_failure_during_verification_does_not_change_download(tmp_path, network, monkeypatch):
    """Lost uniqueness bookkeeping makes bytes unknown but preserves a successful verified operation."""
    network.routes = [(200, {"Content-Length": "4"}, b"blob")]
    with pytest.raises(RequestReportError, match="spool_read"):
        with RequestReportCollector(spool_dir=tmp_path) as reports:
            lookup = reports._store.get
            failed = False

            def get(operation, kind, key):
                """Inject one safe read failure precisely at download-verification lookup."""
                nonlocal failed
                if kind == "verified_download" and not failed:
                    failed = True
                    raise RequestReportError("spool_read")
                return lookup(operation, kind, key)

            monkeypatch.setattr(reports._store, "get", get)
            with telemetry_session(TelemetryConfig(request_report_collector=reports)):
                info = get_blob(_client(), "repo", address(b"blob"), download_options=DownloadOptions.legacy())
            [report] = reports.iter_reports()
            assert info.digest == address(b"blob") and report.operation.outcome == "succeeded"
            assert not report.collection.complete and report.collection.failure.code == "spool_read"
            assert report.summary.request_attempt_count == 1
            assert report.summary.verified_download_bytes is None


@pytest.mark.parametrize("error", [_ImmutableError("private-error"), KeyboardInterrupt()])
def test_interruption_restores_context_and_keeps_primary(reports, network, error):
    """Cancellation before body consumption records headers, restores identity and never claims verification."""
    payload = b"not received"
    network.routes = [(200, {"Content-Length": str(len(payload))}, payload)]

    def progress(event):
        """Interrupt after headers but before the serial receiver consumes any entity bytes."""
        if event.phase == TransferPhase.TRANSFERRING:
            raise error

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(type(error)) as caught:
            get_blob(_client(), "repo", address(payload), progress_callback=progress,
                     download_options=DownloadOptions.legacy())
        assert caught.value is error and current_report_scope() is None
    report, [row], [call] = _result(reports, network)
    assert report.operation.outcome == ("cancelled" if isinstance(error, KeyboardInterrupt) else "failed")
    assert row.body_state == "incomplete" and row.received_body_bytes == 0
    assert not _assets(report)[address(payload)].verified
    assert report.summary.verified_download_bytes == 0
    assert report.summary.remote_elapsed_s == 2 and call.group_id == _assets(report)[address(payload)].id


def test_publication_interruption_does_not_mislabel_verified_bytes_as_published(
    tmp_path, monkeypatch, reports, network,
):
    """Verified selected bytes survive in metadata even when publication is cancelled and output is absent."""
    payload = b"opaque"
    root = document(config=edge(payload))
    _registry(monkeypatch, network, root, {address(payload): payload})

    def phase(event):
        """Cancel at the existing pre-publication boundary without adding any network request."""
        network.now += 11
        raise KeyboardInterrupt

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(KeyboardInterrupt):
            download_config(
                _client(), "repo", "moving", tmp_path / "out", phase_callback=phase,
                download_options=DownloadOptions(concurrency=1),
            )
    report, rows, _ = _result(reports, network)
    assert not (tmp_path / "out").exists() and len(rows) == 2
    assert report.operation.outcome == "cancelled"
    assert report.summary.verified_download_bytes == len(root) + len(payload)
    assert report.summary.remote_elapsed_s == 16 and report.summary.operation_elapsed_s == 27


@pytest.mark.parametrize("stage", ["response", "output", "session", "range-output"])
def test_pooled_hash_success_survives_later_cleanup_failure(
    tmp_path, monkeypatch, reports, network, stage,
):
    """Hash proof precedes cleanup: a failed result still retains exact verified bytes and safe output removal."""
    ranged = stage == "range-output"
    payload = b"x" * (4 * R) if ranged else b"verified blob"
    _registry(monkeypatch, network, b"", {address(payload): payload})
    primary = RuntimeError("synthetic cleanup failure")
    failed = False
    caller = threading.get_ident()
    if stage == "response":
        close = requests.Response.close

        def close_response(response):
            """Release the actual response first, then fail its one cleanup attempt."""
            close(response)
            raise primary

        monkeypatch.setattr(requests.Response, "close", close_response)
    elif stage == "session":
        close = _DownloadSession.close

        def close_session(session):
            """Fail only the worker's close, not the outer borrowed transport cleanup."""
            nonlocal failed
            close(session)
            if threading.get_ident() != caller and not failed:
                failed = True
                raise primary

        monkeypatch.setattr(_DownloadSession, "close", close_session)
    else:
        close = _BlobOutput.close

        def close_output(output):
            """Finalize the verified output once, retaining its original primary failure."""
            was_open = output.file is not None and not output.closed
            close(output)
            if was_open:
                raise primary

        monkeypatch.setattr(_BlobOutput, "close", close_output)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(RuntimeError) as caught:
            get_blob(
                _client(), "repo", address(payload), str(tmp_path / "out"), max_bytes=len(payload),
                total_size=len(payload),
                download_options=DownloadOptions(
                    concurrency=2, ranges_per_blob=2 if ranged else 1, range_size=R,
                ),
            )
        assert caught.value is primary
    report, rows, _ = _result(reports, network)
    [group] = _assets(report).values()
    assert group.verified and group.digest_source == "verified"
    assert report.summary.verified_download_bytes == len(payload)
    assert report.operation.outcome == "failed" and len(rows) == (4 if ranged else 1)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("raw", [False, True])
def test_unrelated_manifest_from_blob_observer_keeps_its_own_identity(
    tmp_path, monkeypatch, reports, network, raw,
):
    """A reentrant manifest receive must not resolve or overwrite its enclosing blob's identity."""
    blob, manifest = b"blob", b"{}"
    _registry(monkeypatch, network, b"", {address(blob): blob, address(manifest): manifest})
    nested = False

    def progress(event):
        """Perform one unrelated public receive while the blob asset is bound."""
        nonlocal nested
        if nested:
            return
        nested = True
        if raw:
            download_manifest(_client(), "repo", address(manifest), OCI_INDEX, tmp_path / "manifest")
        else:
            get_manifest(_client(), "repo", address(manifest))

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_blob(_client(), "repo", address(blob), progress_callback=progress,
                 download_options=DownloadOptions.legacy())
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert nested and report.operation.outcome == "succeeded"
    assert len(rows) == len(calls) == len(groups) == 2
    assert groups[address(blob)].kind == "blob" and groups[address(blob)].verified
    assert groups[address(manifest)].kind == "unknown" and groups[address(manifest)].verified is raw
    assert {call.group_id for call in calls} == {group.id for group in groups.values()}
    assert report.summary.verified_download_bytes == len(blob) + (len(manifest) if raw else 0)


def test_repeated_manifest_without_media_type_preserves_resolved_kind(reports, network):
    """A later header-unknown read of the same address cannot erase its earlier index classification."""
    payload = b"{}"
    network.routes = [
        (200, {"Content-Length": "2", "Content-Type": OCI_INDEX}, payload),
        (200, {"Content-Length": "2"}, payload),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with reports.operation("repeated manifest pull", "pull"):
            get_manifest(_client(), "repo", address(payload))
            get_manifest(_client(), "repo", address(payload))
    report, rows, calls = _result(reports, network)
    [group] = _assets(report).values()
    assert group.kind == "index" and group.name == f"Root index ({address(payload)})"
    assert not group.verified and group.digest_source == "requested"
    assert len(rows) == len(calls) == len(list(report.iter_references(group.id))) == 2
    assert {call.group_id for call in calls} == {group.id}


def test_reentrant_same_tag_manifest_does_not_inherit_public_receiver(tmp_path, reports, network):
    """Public manifest callbacks cannot share provisional identities even when a mutable selector matches."""
    inner, outer = b"inner", b"outer"
    network.routes = [
        (200, {"Content-Length": str(len(raw)), "Docker-Content-Digest": address(raw)}, raw)
        for raw in (inner, outer)
    ]
    nested = False

    def progress(event):
        """Resolve the same tag to a different address before the outer dispatch."""
        nonlocal nested
        if not nested:
            nested = True
            get_manifest(_client(), "repo", "moving")

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        download_manifest(_client(), "repo", "moving", OCI_INDEX, tmp_path / "outer",
                          progress_callback=progress)
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert len(rows) == len(calls) == len(groups) == 2
    assert groups[address(outer)].verified and not groups[address(inner)].verified
    assert report.summary.verified_download_bytes == len(outer)
    assert (tmp_path / "outer").read_bytes() == outer


@pytest.mark.parametrize("platform_size", [4096, 4097])
def test_platform_report_limit_does_not_change_successful_graph_publication(
    tmp_path, monkeypatch, network, platform_size,
):
    """The exact label limit is accepted; larger display metadata yields explicit incomplete collection."""
    child = document(children=[])
    root = document(children=[edge(child, OCI_INDEX, platform={
        "os": "x" * (platform_size - 6), "architecture": "amd64",
    })])
    _registry(monkeypatch, network, root, {address(child): child})
    oversized = platform_size > 4096
    with (
        pytest.raises(RequestReportError, match="report_coverage") if oversized else nullcontext(),
        RequestReportCollector(spool_dir=tmp_path) as collector,
    ):
        with telemetry_session(TelemetryConfig(request_report_collector=collector)):
            result = pull_artifact(
                _client(), "repo", "moving", tmp_path / "layout",
                download_options=DownloadOptions(concurrency=2),
            )
        [report] = collector.iter_reports()
        assert result.bytes_stored == len(root) + len(child)
        assert (tmp_path / "layout" / "blobs" / "sha256" / address(child).split(":")[1]).read_bytes() == child
        assert report.operation.outcome == "succeeded" and report.summary.request_attempt_count == 2
        assert report.collection.complete is not oversized
        if oversized:
            assert report.collection.failure.code == "report_coverage"
            assert report.collection.missing_request_count == 1
            assert report.summary.verified_download_bytes is None
        else:
            [reference] = report.iter_references(_assets(report)[address(child)].id)
            assert len(reference.platform) == platform_size
            assert report.summary.verified_download_bytes == result.bytes_stored


@pytest.mark.parametrize("known_media_type", [False, True])
@pytest.mark.parametrize("secret_size", [0, 5000])
def test_legacy_manifest_query_selector_is_redacted_in_initial_and_resolved_names(
    reports, network, known_media_type, secret_size,
):
    """Redacted query/fragment lengths do not reject permissive selectors or leak into persisted labels."""
    query_secret = "synthetic-query-canary" + "x" * secret_size
    fragment_secret = "synthetic-fragment-canary" + "y" * secret_size
    selector = f"moving?access_token={query_secret}#{fragment_secret}"
    headers = {"Content-Length": "2"}
    if known_media_type:
        headers["Content-Type"] = OCI_INDEX
    network.routes = [(200, headers, b"{}")]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        get_manifest(_client(), "repo", selector)
    report, _, _ = _result(reports, network)
    assert f"access_token={query_secret}" in network.ledger[0][1]
    [group] = _assets(report).values()
    assert "moving?<redacted>" in group.name
    exported = io.StringIO()
    report.write_json(exported)
    stored = reports._store.path.read_bytes()
    for secret in (query_secret, fragment_secret):
        assert secret not in exported.getvalue()
        assert secret.encode() not in stored


@pytest.mark.parametrize("concurrency", [0, 2])
def test_publication_callback_same_tag_fetch_is_not_an_internal_manifest_receive(
    tmp_path, monkeypatch, reports, network, concurrency,
):
    """A tag moving during publication cannot replace the verified graph's root identity or abort its publish."""
    root, moved = document(children=[]), b"{}"
    nested = False

    def modify(request, result):
        """Return the new tag target only for the callback's later request."""
        if nested:
            return 200, {
                "Content-Length": str(len(moved)), "Content-Type": OCI_INDEX,
                "Docker-Content-Digest": address(moved),
            }, moved
        return result

    def phase(phase):
        """Resolve the same selector again after root receipt and before publication."""
        nonlocal nested
        if phase is ArtifactPhase.PUBLISHING:
            nested = True
            get_manifest(_client(), "repo", "moving")

    _registry(monkeypatch, network, root, {}, modify=modify)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "layout", phase_callback=phase,
            download_options=(
                DownloadOptions(concurrency=concurrency) if concurrency else DownloadOptions.legacy()
            ),
        )
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    assert nested and report.operation.outcome == "succeeded"
    assert len(rows) == len(calls) == len(groups) == 2
    assert groups[address(root)].verified and not groups[address(moved)].verified
    assert report.summary.verified_download_bytes == result.bytes_stored == len(root)
    assert (tmp_path / "layout" / "blobs" / "sha256" / address(root).split(":")[1]).read_bytes() == root


@pytest.mark.parametrize("first_blob", [False, True])
def test_classification_survives_new_selector_reconciliation(reports, network, first_blob):
    """Refine the canonical shared address, not a provisional group whose kind can be lost when merged."""
    payload = b"{}"
    network.routes = [
        (200, {"Content-Length": "2", "Docker-Content-Digest": address(payload)}, payload),
        (200, {
            "Content-Length": "2", "Content-Type": OCI_INDEX,
            "Docker-Content-Digest": address(payload),
        }, payload),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with reports.operation("reconciled manifest pull", "pull"):
            if first_blob:
                get_blob(_client(), "repo", address(payload), download_options=DownloadOptions.legacy())
            else:
                get_manifest(_client(), "repo", "one")
            get_manifest(_client(), "repo", "two")
    report, rows, calls = _result(reports, network)
    [group] = _assets(report).values()
    assert group.kind == "index" and group.digest == address(payload)
    assert group.verified is first_blob
    assert group.digest_source == ("verified" if first_blob else "response_header")
    assert len(rows) == len(calls) == 2 and {call.group_id for call in calls} == {group.id}


@pytest.mark.parametrize("raw", [False, True])
def test_older_unknown_outer_group_cannot_erase_reentrant_known_classification(
    tmp_path, reports, network, raw,
):
    """Alias merging preserves a nested receive's known kind when an older outer placeholder resolves later."""
    payload = document(children=[])
    network.routes = [
        (200, {"Content-Length": str(len(payload)), "Content-Type": OCI_INDEX}, payload),
        (200, {
            "Content-Length": str(len(payload)), "Docker-Content-Digest": address(payload),
        }, payload),
    ]
    nested = False

    def progress(event):
        """Resolve the eventual outer address with a known kind before the outer unknown header arrives."""
        nonlocal nested
        if not nested:
            nested = True
            get_manifest(_client(), "repo", address(payload))

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        if raw:
            download_manifest(_client(), "repo", "moving", OCI_INDEX, tmp_path / "outer",
                              progress_callback=progress)
        else:
            get_manifest(_client(), "repo", "moving", progress_callback=progress)
    report, rows, calls = _result(reports, network)
    [group] = _assets(report).values()
    assert group.kind == "index" and group.name.startswith("Root index")
    assert group.verified is raw
    assert report.summary.verified_download_bytes == (len(payload) if raw else 0)
    assert len(rows) == len(calls) == 2 and {call.group_id for call in calls} == {group.id}
