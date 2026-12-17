#!/usr/bin/env python3

"""Verify the opt-in final chunk on the closing ``PUT`` (design D4) against the strict fixture.

Covers the read-ahead that finds the last chunk, the pre-dispatch size check,
progress ordering, ``201`` and digest confirmation, ``416`` reconciliation on a
bodied ``PUT`` and reporting.
"""

from dataclasses import asdict

import pytest
import requests

from regshape.libs.blobs import operations
from regshape.libs.decorators import (
    RequestReportCollector,
    TelemetryConfig,
    telemetry_session,
)
from regshape.libs.errors import BlobError
from regshape.libs.progress import TransferPhase
from regshape.tests.test_upload_offset_recovery import _digest, _ForwardOnly
from regshape.tests.test_upload_offset_recovery import _once as _patch_once
from regshape.tests.upload_fixture import StrictUploadRegistry


@pytest.fixture(autouse=True)
def anonymous(monkeypatch):
    """Keep the loopback fixture anonymous regardless of the developer's credential store."""
    monkeypatch.setattr(
        "regshape.libs.transport.client.resolve_credentials", lambda *_args, **_kwargs: (None, None),
    )


def _push(registry: StrictUploadRegistry, payload: bytes, **kwargs: object) -> operations.BlobUploadResult:
    """Upload *payload* from a forward-only source with ``final_chunk_in_put=True``."""
    kwargs.setdefault("final_chunk_in_put", True)
    return operations.upload_blob_chunked_result(
        registry.client(), "repo", _ForwardOnly(payload), _digest(payload), **kwargs,
    )


def _put_headers(registry: StrictUploadRegistry) -> list[tuple[str | None, str, str]]:
    """Return each upload PUT's (Content-Range, Content-Length, Content-Type)."""
    return [
        (put.headers.get("Content-Range"), put.headers["Content-Length"], put.headers["Content-Type"])
        for put in registry.puts()
    ]


def _once(response: tuple) -> object:
    """Return a PUT hook answering only the first bodied PUT with *response*."""
    calls = []

    def hook(_session, _start, _end):
        """Answer the first bodied PUT with the scripted response."""
        calls.append(None)
        return response if len(calls) == 1 else None

    return hook


@pytest.mark.parametrize("size,patches,put_range", [
    (10, ["0-3", "4-7"], "8-9"),
    (8, ["0-3"], "4-7"),
    (4, [], "0-3"),
    (3, [], "0-2"),
])
def test_final_chunk_travels_on_closing_put(size, patches, put_range):
    """The last chunk is sent on the PUT; one-chunk blobs send no PATCH."""
    payload = bytes(range(size))
    with StrictUploadRegistry() as registry:
        result = _push(registry, payload, chunk_size=4, content_type="application/x-custom")
    assert registry.violations == []
    assert registry.blobs[result.digest] == payload and result.size == size
    assert [patch.headers["Content-Range"] for patch in registry.patches()] == patches
    length = int(put_range.split("-")[1]) - int(put_range.split("-")[0]) + 1
    assert _put_headers(registry) == [(put_range, str(length), "application/octet-stream")]


@pytest.mark.parametrize("final", [False, True])
def test_zero_byte_blob_sends_unchanged_empty_put(final):
    """A zero-byte blob sends the same empty PUT with the caller's content type either way."""
    with StrictUploadRegistry() as registry:
        result = _push(registry, b"", content_type="application/x-custom", final_chunk_in_put=final)
    assert result.size == 0 and registry.patches() == []
    assert _put_headers(registry) == [(None, "0", "application/x-custom")]


def test_default_keeps_empty_closing_put():
    """Without the option every chunk is a PATCH and the PUT stays empty."""
    payload = b"0123456789"
    with StrictUploadRegistry() as registry:
        operations.upload_blob_chunked_result(
            registry.client(), "repo", _ForwardOnly(payload), _digest(payload), chunk_size=4,
        )
    assert [patch.headers["Content-Range"] for patch in registry.patches()] == ["0-3", "4-7", "8-9"]
    assert _put_headers(registry) == [(None, "0", "application/octet-stream")]


@pytest.mark.parametrize("payload,total,message", [
    (b"abcdef", 7, "^Transfer byte count does not match the trusted total_size$"),
    (b"abcdefgh", 7, "^Transfer byte count exceeds the trusted total_size$"),
    (b"abc", 7, "^Transfer byte count does not match the trusted total_size$"),
])
def test_size_mismatch_fails_before_put(payload, total, message):
    """A short or long source against a trusted total never reaches the closing PUT."""
    with StrictUploadRegistry() as registry, pytest.raises(BlobError, match=message):
        _push(registry, payload, chunk_size=4, total_size=total)
    assert registry.puts() == [] and registry.blobs == {}


def test_progress_counts_final_bytes_once_after_commit():
    """COMMITTING precedes the PUT; the final bytes advance once, before VERIFYING and COMPLETED."""
    payload = b"0123456789"
    events = []
    with StrictUploadRegistry() as registry:
        _push(registry, payload, chunk_size=4, total_size=len(payload), progress_callback=events.append)
    trail = [(event.phase, event.bytes_completed) for event in events]
    committing = trail.index((TransferPhase.COMMITTING, 8))
    assert trail[committing + 1:] == [
        (TransferPhase.TRANSFERRING, 10), (TransferPhase.VERIFYING, 10), (TransferPhase.COMPLETED, 10),
    ]


@pytest.mark.parametrize("response,message,counted", [
    ((202, {}, True), "^Chunked upload completion requires HTTP 201 Created$", 8),
    (
        (201, {"Docker-Content-Digest": "sha256:" + "0" * 64}, True),
        r"^Digest mismatch: expected sha256:[0-9a-f]{64}, registry confirmed sha256:0{64} : registry=127\.0\.0\.1:[0-9]+ repo=repo$",
        10,
    ),
])
def test_bodied_put_requires_201_and_digest_confirmation(response, message, counted):
    """A bodied closing PUT is held to the same 201 and digest checks.

    A non-201 never counts the final bytes; a 201 with a mismatched digest
    counts them (D4) before verification fails.
    """
    payload = b"0123456789"
    events = []
    with (
        StrictUploadRegistry(on_put=_once(response)) as registry,
        pytest.raises(BlobError, match=message),
    ):
        _push(registry, payload, chunk_size=4, progress_callback=events.append)
    assert [header[0] for header in _put_headers(registry)] == ["8-9"]
    completed = [event.bytes_completed for event in events if event.phase is TransferPhase.TRANSFERRING]
    assert completed[-1] == counted


@pytest.mark.parametrize("accept,patches,put_range", [
    (False, ["0-3", "0-3", "4-7"], "8-9"),
    (2, ["0-3", "2-5"], "6-9"),
])
def test_patch_rejection_keeps_read_ahead_byte(accept, patches, put_range):
    """A rejected PATCH resends at full size and keeps the read-ahead byte for the next chunk."""
    payload = bytes(range(10))
    with StrictUploadRegistry(on_patch=_patch_once(0, (416, {}, accept))) as registry:
        result = _push(registry, payload, chunk_size=4, total_size=len(payload))
    assert registry.violations == []
    assert registry.blobs[result.digest] == payload and result.size == len(payload)
    assert [patch.headers["Content-Range"] for patch in registry.patches()] == patches
    assert [header[0] for header in _put_headers(registry)] == [put_range]


def test_put_416_with_accepted_chunk_closes_with_empty_put():
    """R1 on a bodied PUT: the chunk was stored, so an empty digest PUT closes the session."""
    payload = b"0123456789"
    events = []
    with StrictUploadRegistry(on_put=_once((416, {}, True))) as registry:
        result = _push(registry, payload, chunk_size=4, progress_callback=events.append)
    assert registry.blobs[result.digest] == payload
    assert _put_headers(registry) == [
        ("8-9", "2", "application/octet-stream"), (None, "0", "application/octet-stream"),
    ]
    assert len(registry.status_queries()) == 1
    completed = [event.bytes_completed for event in events if event.phase is TransferPhase.TRANSFERRING]
    assert completed[-2:] == [8, 10]


def test_put_416_with_partial_chunk_resends_remainder():
    """R2 on a bodied PUT: the unaccepted remainder goes on a new bodied PUT."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_put=_once((416, {}, 1))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert [header[0] for header in _put_headers(registry)] == ["8-9", "9-9"]


def test_put_416_on_one_chunk_blob_uses_r5_guess():
    """A rejected one-chunk PUT on an empty session is resent whole (R5 first guess)."""
    with StrictUploadRegistry(on_put=_once((416, {}, False))) as registry:
        result = _push(registry, b"abc", chunk_size=4)
    assert registry.blobs[result.digest] == b"abc"
    assert [header[0] for header in _put_headers(registry)] == ["0-2", "0-2"]


def test_put_416_at_budget_zero_fails_fast():
    """With no recovery budget a bodied-PUT 416 raises today's offset error."""
    with (
        StrictUploadRegistry(on_put=_once((416, {}, False))) as registry,
        pytest.raises(BlobError, match="^Offset mismatch during chunked upload") as err,
    ):
        _push(registry, b"abc", chunk_size=4, max_offset_recoveries=0)
    assert err.value.status_code == 416 and registry.status_queries() == []


def test_put_416_location_is_adopted_before_status_query():
    """A rotated Location on a recoverable bodied-PUT 416 is used for the status GET and close."""
    def rotate(session, _start, _end):
        """Reject the first bodied PUT while rotating the session's live URL."""
        return 416, {"Location": f"/v2/repo/blobs/uploads/{session.session_id}?_state=put-416"}, True

    payload = b"0123456789"
    calls = []

    def hook(session, start, end):
        """Answer only the first bodied PUT with the rotating 416."""
        calls.append(None)
        return rotate(session, start, end) if len(calls) == 1 else None

    with StrictUploadRegistry(on_put=hook) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.violations == [] and registry.blobs[result.digest] == payload
    assert registry.status_queries()[0].path.endswith("_state=put-416")


def test_put_416_stays_primary_when_response_cleanup_fails(monkeypatch):
    """A failing close of the rejected bodied PUT never replaces the 416 at budget 0."""
    original_close = requests.Response.close

    def failing_close(response):
        """Fail cleanup for the rejected PUT response only."""
        original_close(response)
        if response.request.method == "PUT" and response.status_code == 416:
            raise OSError("close failed")

    monkeypatch.setattr(requests.Response, "close", failing_close)
    with (
        StrictUploadRegistry(on_put=_once((416, {}, False))) as registry,
        pytest.raises(BlobError) as err,
    ):
        _push(registry, b"abc", chunk_size=4, max_offset_recoveries=0)
    assert str(err.value) == "Offset mismatch during chunked upload : HTTP 416"


@pytest.mark.parametrize("value", [1, 0, "yes", None])
def test_invalid_final_chunk_in_put_fails_before_network(value):
    """Only a real bool is accepted, before any request."""
    with (
        StrictUploadRegistry() as registry,
        pytest.raises(BlobError, match="^Blob final_chunk_in_put must be a boolean$"),
    ):
        _push(registry, b"abc", final_chunk_in_put=value)
    assert registry.requests == []


def test_report_records_bodied_put_as_final_chunk(tmp_path):
    """The bodied PUT is a publication call carrying the final chunk index and range."""
    payload = b"0123456789"
    with (
        StrictUploadRegistry() as registry,
        RequestReportCollector(spool_dir=tmp_path) as reports,
    ):
        with telemetry_session(TelemetryConfig(request_report_collector=reports)):
            _push(registry, payload, chunk_size=4)
        [report] = reports.iter_reports()
        calls = list(report.iter_calls())
        rows = [asdict(row) for row in report.iter_requests()]
        acknowledged = report.summary.acknowledged_upload_bytes
    assert [row["method"] for row in rows] == ["POST", "PATCH", "PATCH", "PUT"]
    put = calls[-1]
    assert put.chunk_index == 2 and (put.range.start, put.range.end) == (8, 9)
    assert acknowledged == len(payload)


def test_report_keeps_acknowledgement_when_final_observer_fails(tmp_path):
    """An observer failure on the final-byte event propagates without erasing the committed upload."""
    payload = b"0123456789"

    def observer(event):
        """Fail on the post-commit TRANSFERRING event."""
        if event.phase is TransferPhase.TRANSFERRING and event.bytes_completed == len(payload):
            raise RuntimeError("observer failed")

    with (
        StrictUploadRegistry() as registry,
        RequestReportCollector(spool_dir=tmp_path) as reports,
    ):
        with telemetry_session(TelemetryConfig(request_report_collector=reports)):
            with pytest.raises(RuntimeError, match="^observer failed$"):
                _push(registry, payload, chunk_size=4, progress_callback=observer)
        [report] = reports.iter_reports()
        acknowledged = report.summary.acknowledged_upload_bytes
    assert registry.blobs[_digest(payload)] == payload
    assert acknowledged == len(payload)
