"""Exercise push attribution through actual prepared adapter dispatches and deterministic clocks.

Only network I/O is replaced. Existing graph verification, upload replay,
publication checks, response ownership and immutable callbacks remain active.
"""

from asyncio import CancelledError as AsyncCancelledError
from concurrent.futures import CancelledError
from contextlib import nullcontext
from dataclasses import asdict
import hashlib
import io
import json
import sys
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from regshape.libs.blobs import (
    mount_blob, mount_blob_result, upload_blob, upload_blob_chunked,
    upload_blob_chunked_result, upload_blob_stream, upload_blob_stream_result,
)
from regshape.libs.decorators import RequestReportCollector, TelemetryConfig, telemetry_session
from regshape.libs.docker.operations import push_image
from regshape.libs.errors import BlobError, ManifestError, RequestReportError
from regshape.libs.layout.operations import LayoutPushPlan, execute_layout_push, push_layout
from regshape.libs.manifests import push_manifest
from regshape.libs.models.mediatype import OCI_IMAGE_CONFIG
from regshape.libs.progress import TransferPhase
from regshape.libs.transport import RetryConfig
from regshape.tests.artifact_fixtures import address, document, edge, nested_registry, write_layout
from regshape.tests.test_request_observation import (
    _ImmutableError, _client, _result, network as network, reports as reports,
)

pytestmark = pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                                reason="Request report spooling requires native private namespaces")


class _Registry:
    """Route real prepared uploads, retaining accepted bytes independently of report assertions."""

    def __init__(self, monkeypatch, network):
        """Install an empty registry with secret-bearing, rotating session Locations."""
        self.network, self.send = network, network.send
        self.objects, self.sessions, self.publications = {}, {}, []
        self.serial = 0
        self.mount_status = 201
        self.lose_reference = None
        self.publication_error = requests.ConnectionError("private-response-loss")
        self.head_status = None
        monkeypatch.setattr(network, "send", self.dispatch)

    def dispatch(self, request, **kwargs):
        """Consume exactly one actual dispatch; no diagnostic probes or hidden request rows."""
        path = urlsplit(request.url).path
        reference = path.rsplit("/", 1)[-1]
        query = parse_qs(urlsplit(request.url).query)
        method = request.method
        headers = {"Content-Length": "0"}
        session = None
        if method == "HEAD":
            status = self.head_status or (200 if reference in self.objects else 404)
        elif method == "POST":
            if "mount" in query:
                status = self.mount_status
            else:
                status = 202
                session = f"private-session-{self.serial}"
                self.serial += 1
                self.sessions[session] = bytearray()
                headers["Location"] = f"/v2/repo/blobs/uploads/{session}?state=private-query"
        elif method == "PATCH":
            status = 202
            session = f"private-session-{self.serial}"
            self.serial += 1
            self.sessions[session] = self.sessions[reference]
            headers["Location"] = f"/v2/repo/blobs/uploads/{session}?state=rotated-private-query"
        else:
            assert method == "PUT"
            status = 201
            if "/manifests/" in path:
                digest = address(request.body)
                self.objects[digest] = request.body
                self.publications.append((reference, digest))
                if reference == self.lose_reference:
                    self.network.routes.append(self.publication_error)
                    return self.send(request, **kwargs)
            else:
                digest = query["digest"][0]
            headers["Docker-Content-Digest"] = digest
        self.network.routes.append((status, headers, b""))
        response = self.send(request, **kwargs)
        if method == "PATCH":
            self.sessions[session].extend(response.uploaded)
        if method == "PUT" and "/manifests/" not in path:
            raw = response.uploaded or bytes(self.sessions[reference])
            assert address(raw) == digest
            self.objects[digest] = raw
        return response


def _assets(report):
    """Index the bounded fixture's asset groups and reject duplicate content identities."""
    groups = [group for group in report.iter_groups() if group.category == "asset"]
    assert len({group.digest for group in groups}) == len(groups)
    return {group.digest: group for group in groups}


@pytest.mark.parametrize("api", [
    upload_blob, upload_blob_stream, upload_blob_stream_result,
    upload_blob_chunked, upload_blob_chunked_result,
])
@pytest.mark.parametrize("empty", [False, True])
def test_upload_facades_keep_opaque_session_chunks_and_exact_acknowledgements(
    tmp_path, monkeypatch, reports, network, api, empty,
):
    """Every facade reports actual protocol calls and accepted bytes without changing its result."""
    registry = _Registry(monkeypatch, network)
    raw = b"" if empty else b"abcdefg"
    digest = address(raw)
    chunked = api in {upload_blob_chunked, upload_blob_chunked_result}
    source = raw if api is upload_blob else io.BytesIO(raw)
    kwargs = {"chunk_size": 3} if chunked else {}
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = api(_client(), "repo", source, digest, **kwargs)
    report, rows, calls = _result(reports, network)
    chunks = (len(raw) + 2) // 3 if chunked else 0
    assert [row.method for row in rows] == ["POST", *(["PATCH"] * chunks), "PUT"]
    assert len(calls) == chunks + 2
    assert report.summary.unique_endpoint_count == chunks + 2
    assert report.summary.assets_uploaded == 1 and report.summary.assets_already_present == 0
    assert report.summary.acknowledged_upload_bytes == report.summary.sent_body_bytes == len(raw)
    assert report.summary.operation_elapsed_s == 5 * len(rows)
    assert report.summary.remote_elapsed_s == 5 * len(rows) - 3
    assert registry.objects[digest] == raw
    assert result == digest if isinstance(result, str) else result.digest == digest and result.size == len(raw)
    [group] = _assets(report).values()
    assert group.kind == "blob" and group.digest_source == "requested"
    assert {call.group_id for call in calls} == {group.id}
    assert len({call.upload_id for call in calls}) == 1 and calls[0].upload_id is not None
    base = "https://registry.example/v2/repo/blobs/uploads/"
    expected_endpoints = [
        base,
        *([base + "<redacted:upload-session>?state=<redacted:session>"] * chunks),
        base + "<redacted:upload-session>?state=<redacted:session>&digest=" + digest.replace(":", "%3A"),
    ]
    assert [row.endpoint for row in rows] == expected_endpoints
    assert [call.original_endpoint for call in calls] == expected_endpoints
    assert [call.final_endpoint for call in calls] == expected_endpoints
    assert [call.chunk_index for call in calls[1:-1]] == list(range(chunks))
    expected_ranges = [
        (start, min(len(raw), start + 3) - 1) for start in range(0, len(raw), 3)
    ] if chunked else []
    assert [(call.range.start, call.range.end) for call in calls[1:-1]] == expected_ranges
    output = io.StringIO()
    report.write_json(output)
    assert "private-session" not in output.getvalue() and "private-query" not in output.getvalue()
    for path in tmp_path.rglob("*"):
        if path.is_file():
            retained = path.read_bytes()
            assert b"private-session" not in retained and b"private-query" not in retained
    if source is not raw:
        assert not source.closed


@pytest.mark.parametrize("force,present", [(False, False), (False, True), (True, True)])
@pytest.mark.parametrize("direct", [False, True])
def test_nested_shared_layout_has_unique_assets_and_all_publications(
    tmp_path, monkeypatch, reports, network, force, present, direct,
):
    """Shared/subject/index content retains every edge while HEAD skips and force stay truthful."""
    registry = _Registry(monkeypatch, network)
    _, root, objects = nested_registry()
    source = tmp_path / "layout"
    write_layout(source, root, objects)
    blobs = {digest: raw for digest, raw in objects.items() if not raw.startswith(b"{\n")}
    if present:
        registry.objects.update(blobs)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        if direct:
            with LayoutPushPlan(source, "release") as plan:
                result = execute_layout_push(plan, _client(), "repo", force=force)
        else:
            result = push_layout(source, _client(), "repo", tag_override="release", force=force)
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    uploaded = force or not present
    assert set(groups) == objects.keys() and all(group.verified for group in groups.values())
    assert len(registry.publications) == 5
    assert len(rows) == len(calls) == 5 + (4 if uploaded else 0) + (0 if force else 2)
    assert report.summary.unique_endpoint_count == 5 + (3 if uploaded else 0) + (0 if force else 2)
    assert report.summary.assets_uploaded == 5 + (2 if uploaded else 0)
    assert report.summary.assets_already_present == (0 if uploaded else 2)
    assert report.summary.acknowledged_upload_bytes == sum(
        len(raw) for digest, raw in objects.items() if uploaded or digest not in blobs
    )
    assert result.blobs_uploaded == (2 if uploaded else 0)
    assert result.manifests_pushed == 5 and registry.publications[-1][0] == "release"
    assert set(asdict(result)) == {
        "layout_path", "destination", "manifests", "manifests_pushed",
        "blobs_uploaded", "blobs_skipped", "bytes_uploaded",
    }
    refs = {digest: list(report.iter_references(group.id)) for digest, group in groups.items()}
    assert sum(map(len, refs.values())) == 12
    assert sum(ref.role == "subject" for references in refs.values() for ref in references) == 2
    assert {(ref.ordinal, ref.platform) for references in refs.values() for ref in references
            if ref.parent_group_id == groups[address(root)].id and ref.role == "manifest"} == {
        (0, "linux/amd64"), (1, "windows/arm64"),
    }
    assert all(call.annotation == ("already_present" if present else "missing_blob")
               for call, row in zip(calls, rows) if row.method == "HEAD")
    assert report.operation.outcome == "succeeded"


def test_root_aliases_are_separate_puts_not_duplicate_assets(tmp_path, monkeypatch, reports, network):
    """Two root tags for identical bytes publish twice but share a content group and byte count."""
    _Registry(monkeypatch, network)
    root = document(children=[])
    source = tmp_path / "layout"
    write_layout(source, root, {})
    wrapper = json.loads((source / "index.json").read_bytes())
    descriptor = wrapper["manifests"][0]
    wrapper["manifests"] = [
        {**descriptor, "annotations": {"org.opencontainers.image.ref.name": name}}
        for name in ("first", "second")
    ]
    (source / "index.json").write_text(json.dumps(wrapper))
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = push_layout(source, _client(), "repo")
    report, rows, calls = _result(reports, network)
    [group] = _assets(report).values()
    assert len(rows) == len(calls) == result.manifests_pushed == 2
    assert len(list(report.iter_references(group.id))) == 2
    assert report.summary.unique_endpoint_count == 2 and report.summary.assets_uploaded == 1
    assert report.summary.acknowledged_upload_bytes == len(root)


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("redirect", [None, 307, 303])
def test_standalone_manifest_keeps_alias_request_methods_and_acknowledgement(
    reports, network, strict, redirect,
):
    """Only an acknowledged exact PUT counts bytes; legacy method-changing success stays compatible."""
    raw = document(children=[])
    digest = address(raw)
    network.routes = [
        *([(redirect, {"Content-Length": "0", "Location": "/v2/repo/manifests/target"}, b"")]
          if redirect else []),
        (201, {"Content-Length": "0", "Docker-Content-Digest": digest}, b""),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(ManifestError) if strict and redirect == 303 else nullcontext():
            assert push_manifest(
                _client(), "repo", "release", raw,
                expected_digest=digest if strict else None,
            ) == digest
    report, rows, calls = _result(reports, network)
    assert [row.method for row in rows] == ["PUT", *(["GET" if redirect == 303 else "PUT"] if redirect else [])]
    assert report.summary.unique_endpoint_count == (2 if redirect else 1)
    assert report.summary.assets_uploaded == int(redirect != 303)
    assert report.summary.acknowledged_upload_bytes == (0 if redirect == 303 else len(raw))
    [group] = _assets(report).values()
    assert group.kind == "index" and group.digest == digest and group.verified
    assert len(calls) == 1


@pytest.mark.parametrize("strict", [False, True])
def test_tag_manifest_push_redirect_uses_already_verified_payload_digest(reports, network, strict):
    """Legacy and strict tag PUTs recognize only the already-computed submitted object."""
    raw = document(children=[])
    digest = address(raw)
    target = "https://storage.example/download/private-capability/" + digest.split(":")[1]
    network.routes = [
        (307, {"Content-Length": "0", "Location": target}, b""),
        (201, {"Content-Length": "0", "Docker-Content-Digest": digest}, b""),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        assert push_manifest(
            _client(), "repo", "release", raw, expected_digest=digest if strict else None,
        ) == digest
    _, [first, final], [call] = _result(reports, network)
    expected = target.replace("private-capability", "<redacted:path-credential>")
    assert first.redirect_target == final.endpoint == call.final_endpoint == expected
    assert [method for method, _ in network.ledger] == ["PUT", "PUT"]


@pytest.mark.parametrize("confirmation", ["different", "invalid", "empty", "sha512", "missing"])
def test_legacy_manifest_acknowledgement_requires_consistent_digest_evidence(reports, network, confirmation):
    """Keep legacy header returns but count only absent or payload-verified confirmation digests."""
    raw = document(children=[])
    reported = {
        "different": address(b"other"),
        "invalid": "sha256:invalid",
        "empty": "",
        "sha512": "sha512:" + hashlib.sha512(raw).hexdigest(),
        "missing": None,
    }[confirmation]
    headers = {"Content-Length": "0"}
    if reported is not None:
        headers["Docker-Content-Digest"] = reported
    network.routes = [(201, headers, b"")]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        assert push_manifest(_client(), "repo", "release", raw) == (reported or "")
    report, [row], _ = _result(reports, network)
    acknowledged = int(confirmation in {"sha512", "missing"})
    assert row.method == "PUT" and row.status == 201 and report.operation.outcome == "succeeded"
    assert report.summary.assets_uploaded == acknowledged
    assert report.summary.acknowledged_upload_bytes == acknowledged * len(raw)


@pytest.mark.parametrize("image", [False, True])
def test_image_layers_and_non_image_content_keep_source_ordinals(
    tmp_path, monkeypatch, reports, network, image,
):
    """A blob reused as config/content is one asset with every truthful incoming role."""
    _Registry(monkeypatch, network)
    config, layer = b"config", b"layer"
    config_type = OCI_IMAGE_CONFIG if image else "application/example.config"
    root = document(
        config=edge(config, config_type),
        layers=[edge(layer), edge(config, config_type)],
    )
    source = tmp_path / "layout"
    write_layout(source, root, {address(raw): raw for raw in (config, layer)}, root_type=json.loads(root)["mediaType"])
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        push_layout(source, _client(), "repo")
    report, _, _ = _result(reports, network)
    groups = _assets(report)
    role = "layer" if image else "content"
    assert groups[address(layer)].kind == role and groups[address(config)].kind == "config"
    assert {(ref.role, ref.ordinal) for ref in report.iter_references(groups[address(config)].id)} == {
        ("config", None), (role, 1),
    }


@pytest.mark.parametrize("facade", [mount_blob, mount_blob_result])
@pytest.mark.parametrize("accepted", [False, True])
def test_mount_outcome_never_invents_fallback(monkeypatch, reports, network, facade, accepted):
    """Mount success counts presence; rejection preserves BlobError and sends no extra requests."""
    registry = _Registry(monkeypatch, network)
    registry.mount_status = 201 if accepted else 202
    digest = address(b"blob")
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with nullcontext() if accepted else pytest.raises(BlobError):
            facade(_client(), "repo", digest, "source")
    report, [row], [call] = _result(reports, network)
    assert row.method == "POST" and row.status == registry.mount_status
    assert call.annotation == ("mounted" if accepted else "mount_not_accepted")
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0
    assert report.summary.assets_already_present == int(accepted)
    assert report.operation.outcome == ("succeeded" if accepted else "failed")
    expected = "https://registry.example/v2/repo/blobs/uploads/?from=source&mount=" + digest.replace(":", "%3A")
    assert row.endpoint == call.original_endpoint == call.final_endpoint == expected


@pytest.mark.parametrize("facade", [mount_blob, mount_blob_result])
def test_mount_disagreement_preserves_result_without_false_presence(reports, network, facade):
    """A contradictory 201 digest keeps the legacy result without proving the requested asset present."""
    confirmed = address(b"other")
    network.routes = [(201, {"Content-Length": "0", "Docker-Content-Digest": confirmed}, b"")]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = facade(_client(), "repo", address(b"blob"), "source")
    assert (result if isinstance(result, str) else result.digest) == confirmed
    report, [row], _ = _result(reports, network)
    assert row.method == "POST" and row.status == 201 and report.operation.outcome == "succeeded"
    assert report.summary.assets_already_present == 0
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0


def test_caller_executed_mount_fallback_aggregates_only_actual_calls(monkeypatch, reports, network):
    """An explicit outer push aggregates a rejected mount and actual fallback, without phantom probes."""
    registry = _Registry(monkeypatch, network)
    registry.mount_status = 202
    raw = b"blob"
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with reports.operation("caller push", "push") as scope:
            scope.record_asset_totals(assets_uploaded=0, assets_already_present=0, acknowledged_upload_bytes=0)
            with pytest.raises(BlobError):
                mount_blob(_client(), "repo", address(raw), "source")
            upload_blob(_client(), "repo", raw, address(raw))
    report, rows, _ = _result(reports, network)
    assert [row.method for row in rows] == ["POST", "POST", "PUT"]
    assert report.operation.outcome == "succeeded" and report.summary.assets_uploaded == 1
    assert report.summary.unique_endpoint_count == 2 and report.summary.acknowledged_upload_bytes == len(raw)


@pytest.mark.parametrize("api", [upload_blob_stream_result, upload_blob_chunked_result])
@pytest.mark.parametrize("phase", [TransferPhase.VERIFYING, TransferPhase.COMPLETED])
def test_acknowledgement_survives_immutable_callback_error(monkeypatch, reports, network, api, phase):
    """Acknowledged bytes remain factual even if a later callback fails; the exception stays identical."""
    _Registry(monkeypatch, network)
    primary = _ImmutableError("private-callback-error")
    raw = b"payload"

    def callback(event):
        """Fail after acknowledgement, not during the HTTP client's body consumption."""
        if event.phase == phase:
            raise primary

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(_ImmutableError) as caught:
            api(_client(), "repo", io.BytesIO(raw), address(raw), progress_callback=callback)
    report, _, _ = _result(reports, network)
    assert caught.value is primary and report.operation.outcome == "failed"
    assert report.summary.assets_uploaded == 1 and report.summary.acknowledged_upload_bytes == len(raw)


@pytest.mark.parametrize("api", [upload_blob_stream_result, upload_blob_chunked_result])
def test_invalid_acknowledgement_keeps_verification_callback_failure(reports, network, api):
    """A mismatched digest is not acknowledged, and verification callbacks retain failure precedence."""
    raw = b"payload"
    network.routes = [
        (202, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/private"}, b""),
        *([(202, {"Content-Length": "0"}, b"")] if api is upload_blob_chunked_result else []),
        (201, {"Content-Length": "0", "Docker-Content-Digest": address(b"other")}, b""),
    ]
    primary = _ImmutableError("private-verification-callback")

    def callback(event):
        """Preserve the existing observer failure before the digest mismatch is raised."""
        if event.phase == TransferPhase.VERIFYING:
            raise primary

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(_ImmutableError) as caught:
            api(_client(), "repo", io.BytesIO(raw), address(raw), progress_callback=callback)
    report, _, _ = _result(reports, network)
    assert caught.value is primary and report.operation.outcome == "failed"
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0


def test_chunk_retry_retains_chunk_identity_without_duplicate_acknowledged_bytes(reports, network):
    """A replayed PATCH is a second physical attempt of the same zero-based chunk."""
    raw, digest = b"abc", address(b"abc")
    network.routes = [
        (202, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/private"}, b""),
        (503, {"Content-Length": "0"}, b""),
        (202, {"Content-Length": "0"}, b""),
        (201, {"Content-Length": "0", "Docker-Content-Digest": digest}, b""),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = upload_blob_chunked_result(
            _client(enable_retries=True, retry_config=RetryConfig(max_retries=1, backoff_factor=0)),
            "repo", io.BytesIO(raw), digest, chunk_size=3,
        )
    report, rows, calls = _result(reports, network)
    assert [row.method for row in rows] == ["POST", "PATCH", "PATCH", "PUT"]
    chunks = [call for call in calls if call.chunk_index is not None]
    assert [(call.chunk_index, call.range.start, call.range.end) for call in chunks] == [(0, 0, 2)] * 2
    assert chunks[0].id == chunks[1].id and [call.attempt for call in chunks] == [1, 2]
    assert report.summary.sent_body_bytes == 6 and report.summary.acknowledged_upload_bytes == result.size == 3
    assert report.summary.unique_endpoint_count == 2 and report.summary.assets_uploaded == 1


@pytest.mark.parametrize("error", [KeyboardInterrupt(), _ImmutableError("private-transfer-callback")])
def test_upload_cancellation_and_callback_keep_original_exception(monkeypatch, reports, network, error):
    """Interrupting body consumption sends no rollback/retry and never closes the borrowed source."""
    _Registry(monkeypatch, network)
    source = io.BytesIO(b"payload")

    def callback(event):
        """Stop during body consumption, before a publication acknowledgement."""
        if event.phase == TransferPhase.TRANSFERRING and event.bytes_completed:
            raise error

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(type(error)) as caught:
            upload_blob_stream_result(
                _client(), "repo", source, address(b"payload"), progress_callback=callback,
            )
    report, rows, _ = _result(reports, network)
    assert caught.value is error and not source.closed
    assert [row.method for row in rows] == ["POST", "PUT"]
    assert report.operation.outcome == ("cancelled" if isinstance(error, KeyboardInterrupt) else "failed")
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0


def test_reentrant_completion_callback_does_not_inherit_upload_attribution(monkeypatch, reports, network):
    """A callback publication gets its own manifest identity, not the completed blob's upload ID."""
    _Registry(monkeypatch, network)
    raw, manifest = b"payload", document(children=[])
    client = _client()

    def callback(event):
        """Publish unrelated content after the outer upload has been acknowledged."""
        if event.phase == TransferPhase.COMPLETED:
            push_manifest(client, "repo", "callback", manifest, expected_digest=address(manifest))

    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        upload_blob_stream_result(
            client, "repo", io.BytesIO(raw), address(raw), progress_callback=callback,
        )
    report, rows, calls = _result(reports, network)
    groups = _assets(report)
    [publication] = [call for call in calls if call.group_id == groups[address(manifest)].id]
    assert publication.upload_id is publication.chunk_index is None
    assert len(rows) == 3 and report.summary.assets_uploaded == 2
    assert report.summary.acknowledged_upload_bytes == len(raw) + len(manifest)


def test_unexpected_existence_failure_does_not_start_upload(tmp_path, monkeypatch, reports, network):
    """Only HEAD 404 is expected missing content; other errors preserve failure and zero writes."""
    registry = _Registry(monkeypatch, network)
    registry.head_status = 500
    config = b"config"
    root = document(config=edge(config))
    source = tmp_path / "layout"
    write_layout(source, root, {address(config): config}, root_type=json.loads(root)["mediaType"])
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(BlobError):
            push_layout(source, _client(), "repo")
    report, [row], [call] = _result(reports, network)
    assert row.method == "HEAD" and row.status == 500 and call.annotation is None
    assert report.operation.outcome == "failed" and report.summary.assets_uploaded == 0


def test_uncertain_final_root_put_keeps_partial_facts_without_probes(
    tmp_path, monkeypatch, reports, network,
):
    """A committed root with lost response is not counted or retried by reporting."""
    registry = _Registry(monkeypatch, network)
    registry.lose_reference = "release"
    root = document(children=[])
    source = tmp_path / "layout"
    write_layout(source, root, {})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(ManifestError, match="outcome uncertain") as caught:
            push_layout(source, _client(), "repo", tag_override="release")
    report, [row], [call] = _result(reports, network)
    assert isinstance(caught.value.__cause__, requests.ConnectionError)
    assert report.operation.failure.publication_uncertain and row.failure.publication_uncertain
    assert row.method == "PUT" and row.status is None and call.chain_state == "failed"
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0
    assert registry.objects[address(root)] == root


@pytest.mark.parametrize("publication", ["blob", "manifest"])
@pytest.mark.parametrize("lost_count,final_status", [(0, 404), (1, 404), (2, 404), (1, 201)])
def test_publication_retry_retains_each_lost_dispatch(reports, network, publication, lost_count, final_status):
    """A later HTTP result cannot erase lost PUTs or turn an acknowledged retry into failure."""
    raw = b"payload" if publication == "blob" else document(children=[])
    digest = address(raw)
    network.routes = [
        *([(202, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/private"}, b"")]
          if publication == "blob" else []),
        *(requests.ConnectionError("private-lost-publication") for _ in range(lost_count)),
        (final_status, {"Content-Length": "0", "Docker-Content-Digest": digest}, b""),
    ]
    client = _client(
        enable_retries=True,
        retry_config=RetryConfig(max_retries=max(1, lost_count), backoff_factor=0),
    )
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        error = BlobError if publication == "blob" else ManifestError
        with pytest.raises(error) if final_status == 404 else nullcontext():
            if publication == "blob":
                assert upload_blob(client, "repo", raw, digest) == digest
            else:
                assert push_manifest(client, "repo", "release", raw, expected_digest=digest) == digest
    report, rows, _ = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    assert [row.method for row in rows] == [
        *(["POST"] if publication == "blob" else []), *(["PUT"] * (lost_count + 1)),
    ]
    lost = [row for row in rows if row.status is None]
    assert len(lost) == lost_count and all(row.failure.publication_uncertain for row in lost)
    assert rows[-1].status == final_status
    acknowledged = int(final_status == 201)
    assert report.summary.assets_uploaded == acknowledged
    assert report.summary.acknowledged_upload_bytes == acknowledged * len(raw)
    if acknowledged:
        assert report.operation.outcome == "succeeded" and report.operation.failure is None
    else:
        assert report.operation.outcome == "failed"
        assert report.operation.failure.publication_uncertain == bool(lost_count)


def test_publication_body_failure_retains_status_and_uncertainty(reports, network):
    """A final response whose body fails is not a completed acknowledgement, even after 201 headers."""
    raw = document(children=[])
    network.routes = [(201, {}, b"{}")]
    primary = requests.ConnectionError("private-response-body")
    network.read_error = primary
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(requests.exceptions.ChunkedEncodingError) as caught:
            push_manifest(_client(), "repo", "release", raw, expected_digest=address(raw))
    report, [row], _ = _result(reports, network)
    assert caught.value.args == ("Registry request failed: request error.",)
    assert caught.value.__cause__ is caught.value.__context__ is None
    assert row.status == 201 and row.full_response_s is None
    assert row.failure.publication_uncertain and report.operation.failure.publication_uncertain
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0


@pytest.mark.parametrize("error", [KeyboardInterrupt(), CancelledError(), AsyncCancelledError()])
def test_cancelled_publication_retains_uncertain_commit(tmp_path, monkeypatch, reports, network, error):
    """Cancellation after a committed root keeps uncertainty and the identical primary exception."""
    registry = _Registry(monkeypatch, network)
    registry.lose_reference, registry.publication_error = "release", error
    root = document(children=[])
    source = tmp_path / "layout"
    write_layout(source, root, {})
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(type(error)) as caught:
            push_layout(source, _client(), "repo", tag_override="release")
    report, [row], [call] = _result(reports, network)
    assert caught.value is error and report.operation.outcome == "cancelled"
    assert report.operation.failure.publication_uncertain and row.failure.publication_uncertain
    assert row.method == "PUT" and row.status is None and call.chain_state == "cancelled"
    assert report.summary.assets_uploaded == report.summary.acknowledged_upload_bytes == 0
    assert registry.objects[address(root)] == root


@pytest.mark.parametrize("middleware", [False, True])
def test_nonseekable_upload_auth_replay_stays_forbidden(reports, network, middleware):
    """Reporting never rewinds a one-pass source or invents a second PUT after auth consumes it."""
    class OnePass(io.BytesIO):
        """Expose a borrowed payload whose consumed bytes cannot be replayed."""

        def seekable(self):
            """Declare the source's native one-pass ownership contract."""
            return False

        def seek(self, *args):
            """Reject all diagnostic or replay attempts to reposition the source."""
            raise AssertionError("A one-pass source must not be sought")

    raw, digest = b"abc", address(b"abc")
    source = OnePass(raw)
    network.routes = [
        (202, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/private"}, b""),
        (401, {"Content-Length": "0", "WWW-Authenticate":
               'Bearer realm="https://registry.example/token",service="registry.example",scope="repository:repo:push"'}, b""),
        (200, {"Content-Length": "21"}, b'{"token":"synthetic"}'),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        with pytest.raises(BlobError, match="replay"):
            upload_blob_stream_result(
                _client(enable_middleware=middleware), "repo", source, digest, total_size=len(raw),
            )
    report, rows, _ = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    assert [row.method for row in rows] == ["POST", "PUT", "GET"] and not source.closed
    assert report.operation.outcome == "failed" and report.summary.acknowledged_upload_bytes == 0


@pytest.mark.parametrize("middleware", [False, True])
def test_upload_auth_retry_and_commit_redirect_preserve_every_request(
    reports, network, middleware,
):
    """Auth challenges, a configured retry and a 307 preserve the same upload/asset identities."""
    raw, digest = b"abc", address(b"abc")
    network.routes = [
        (202, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/private"}, b""),
        (401, {"Content-Length": "0", "WWW-Authenticate":
               'Bearer realm="https://registry.example/token",service="registry.example",scope="repository:repo:push"'}, b""),
        (200, {"Content-Length": "21"}, b'{"token":"synthetic"}'),
        *([(503, {"Content-Length": "0"}, b"")] if middleware else []),
        (307, {"Content-Length": "0", "Location": "/v2/repo/blobs/uploads/rotated"}, b""),
        (201, {"Content-Length": "0", "Docker-Content-Digest": digest}, b""),
    ]
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        result = upload_blob_stream_result(_client(
            enable_middleware=middleware,
            enable_retries=middleware,
            retry_config=RetryConfig(max_retries=1, backoff_factor=0),
        ), "repo", io.BytesIO(raw), digest)
    report, rows, calls = _result(reports, network)
    rows.sort(key=lambda row: row.sequence)
    assert result.size == len(raw)
    assert [row.method for row in rows] == ["POST", "PUT", "GET", *(["PUT"] if middleware else []), "PUT", "PUT"]
    assert [row.status for row in rows] == [202, 401, 200, *([503] if middleware else []), 307, 201]
    assert report.summary.authentication_request_count == 1 and report.summary.redirect_hop_count == 1
    assert report.summary.assets_uploaded == 1 and report.summary.acknowledged_upload_bytes == len(raw)
    asset_calls = [call for call in calls if call.group_id != "authentication"]
    assert len({call.upload_id for call in asset_calls}) == 1
    assert {call.reason for call in asset_calls} == (
        {"initial", "authentication", "retry"} if middleware else {"initial", "authentication"}
    )
    assert report.summary.unique_endpoint_count == 4


def test_docker_local_dispatch_and_export_time_are_not_remote_counts(
    tmp_path, monkeypatch, reports, network,
):
    """Uninstrumented daemon Sessions remain local; export/verification/cleanup extend only operation time."""
    registry = _Registry(monkeypatch, network)
    root = document(children=[])

    def export(image_ref, output, **kwargs):
        """Simulate actual local daemon adapter traffic followed by a valid converted layout."""
        session = requests.Session()
        network.routes.append((200, {"Content-Length": "0"}, b""))
        # Docker owns its Sessions; registry instrumentation never patches them.
        monkeypatch.setattr(network, "send", registry.send)
        try:
            with session.get("http://localhost/images/export"):
                pass
        finally:
            monkeypatch.setattr(network, "send", registry.dispatch)
        network.now += 11
        write_layout(output, root, {})

    monkeypatch.setattr("regshape.libs.docker.operations.export_image", export)
    with telemetry_session(TelemetryConfig(request_report_collector=reports)):
        push_image("local:latest", "registry.example/repo", client=_client())
    [report] = reports.iter_reports()
    [row] = report.iter_requests()
    assert len(network.ledger) == 2 and report.summary.request_attempt_count == 1
    assert row.method == "PUT" and report.summary.unique_endpoint_count == 1
    assert report.summary.remote_elapsed_s == 2 and report.summary.operation_elapsed_s == 21
    assert report.operation.name == "docker push"


def test_collection_limit_does_not_change_successful_upload(tmp_path, monkeypatch, network):
    """A frozen detail spool makes asset totals unknown, not a transfer failure or partial success."""
    _Registry(monkeypatch, network)
    raw = b"payload"
    with pytest.raises(RequestReportError):
        with RequestReportCollector(spool_dir=tmp_path, max_spool_bytes=1) as reports:
            with telemetry_session(TelemetryConfig(request_report_collector=reports)):
                assert upload_blob(_client(), "repo", raw, address(raw)) == address(raw)
            [report] = reports.iter_reports()
            assert not report.collection.complete
            assert report.operation.outcome == "succeeded" and len(network.ledger) == 2
            assert report.summary.assets_uploaded is report.summary.acknowledged_upload_bytes is None
