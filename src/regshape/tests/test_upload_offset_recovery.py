#!/usr/bin/env python3

"""Verify chunked-upload offset reconciliation (design D3) against the strict fixture.

A PATCH ``416`` or mismatched ``Range`` triggers a streamed status ``GET`` and
rules R5 then R1–R4 within the per-session ``max_offset_recoveries`` budget.
Sources here are forward-only, so any seek would fail the test.
"""

import hashlib
import io
import logging
import sys
from dataclasses import asdict

import pytest
import requests

from regshape.libs.blobs import operations
from regshape.libs.decorators import RequestReportCollector, TelemetryConfig, telemetry_session
from regshape.libs.errors import BlobError
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.tests.upload_fixture import StrictUploadRegistry


@pytest.fixture(autouse=True)
def anonymous(monkeypatch):
    """Keep the loopback fixture anonymous regardless of the developer's credential store."""
    monkeypatch.setattr(
        "regshape.libs.transport.client.resolve_credentials", lambda *_args, **_kwargs: (None, None),
    )


class _ForwardOnly(io.RawIOBase):
    """Serve bytes forward-only; any seek or tell fails the test."""

    def __init__(self, payload: bytes) -> None:
        """Serve *payload* from the start."""
        self._source = io.BytesIO(payload)

    def readable(self) -> bool:
        """Report readability for buffered consumers."""
        return True

    def read(self, size: int = -1) -> bytes:
        """Read forward from the payload."""
        return self._source.read(size)

    def seekable(self) -> bool:
        """Declare the stream non-seekable."""
        return False

    def seek(self, *_args: object) -> int:
        """Fail: reconciliation must never seek the source."""
        raise AssertionError("source must not be seeked")

    def tell(self) -> int:
        """Fail: reconciliation must never query the source position."""
        raise AssertionError("source must not be queried")


def _digest(raw: bytes) -> str:
    """Return the OCI sha256 digest of *raw*."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _push(registry: StrictUploadRegistry, payload: bytes, *, client: RegistryClient | None = None,
          **kwargs: object) -> operations.BlobUploadResult:
    """Upload *payload* from a forward-only source to the fixture's ``repo``."""
    return operations.upload_blob_chunked_result(
        client or registry.client(), "repo", _ForwardOnly(payload), _digest(payload), **kwargs,
    )


def _once(index: int, response: tuple) -> object:
    """Return a PATCH hook that answers PATCH number *index* with *response* and defaults otherwise."""
    return lambda _session, patch_index, _start, _end: response if patch_index == index else None


def _ranges(registry: StrictUploadRegistry) -> list[str]:
    """Return every PATCH's Content-Range in order."""
    return [patch.headers["Content-Range"] for patch in registry.patches()]


# --- R5: ambiguous "0-0" ------------------------------------------------------


def test_r5_empty_session_resends_whole_chunk():
    """A rejected first PATCH on an empty session is resent in full after one status query."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=_once(0, (416, {}, False))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert _ranges(registry) == ["0-3", "0-3", "4-7", "8-9"]
    assert len(registry.status_queries()) == 1


def test_r5_first_byte_accepted_resolves_on_second_guess():
    """One accepted byte of a longer chunk: guess 0 is rejected, guess 1 resends the rest."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=_once(0, (416, {}, 1))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert _ranges(registry) == ["0-3", "0-3", "1-4", "5-8", "9-9"]
    assert len(registry.status_queries()) == 2


def test_r5_lost_one_byte_response_advances_without_resend():
    """An accepted one-byte PATCH whose response was lost advances under R1 on the second guess."""
    payload = b"x"
    with StrictUploadRegistry(on_patch=_once(0, (416, {}, True))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload and result.size == 1
    assert _ranges(registry) == ["0-0", "0-0"]
    assert len(registry.status_queries()) == 2


def test_r5_second_ambiguous_rejection_fails():
    """A rejected second guess fails as ambiguous, keeping the rejection's status."""
    with StrictUploadRegistry(on_patch=lambda *_: (416, {}, False)) as registry:
        with pytest.raises(BlobError, match="^Registry upload offset is ambiguous$") as err:
            _push(registry, b"abcd", chunk_size=4, max_offset_recoveries=100)
    assert err.value.status_code == 416
    assert len(registry.status_queries()) == 2


def test_r5_budget_exhausted_on_first_guess_uses_exhaustion_error():
    """With budget 1, a rejected first guess reports exhaustion, not ambiguity."""
    with StrictUploadRegistry(on_patch=lambda *_: (416, {}, False)) as registry:
        with pytest.raises(BlobError, match="Offset mismatch during chunked upload after 1 offset recoveries") as err:
            _push(registry, b"abcd", chunk_size=4, max_offset_recoveries=1)
    assert err.value.status_code == 416


# --- R1/R2 on later chunks ----------------------------------------------------


def test_r2_mismatched_range_resends_topped_up_remainder():
    """A partly accepted chunk resends its remainder, topped up to the effective size."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=_once(1, (202, {"Range": "0-5"}, 2))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert _ranges(registry) == ["0-3", "4-7", "6-9"]
    assert len(registry.status_queries()) == 1


def test_r1_mismatched_range_with_accepted_chunk_advances():
    """A stale Range on an accepted chunk advances after the status query, with no resend."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=_once(1, (202, {"Range": "0-3"}, True))) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert _ranges(registry) == ["0-3", "4-7", "8-9"]


def test_progress_counts_each_byte_once():
    """Progress is monotonic and ends at the payload size despite a partial resend."""
    payload = b"0123456789"
    events = []
    with StrictUploadRegistry(on_patch=_once(1, (416, {}, 3))) as registry:
        _push(registry, payload, chunk_size=4, progress_callback=events.append, total_size=len(payload))
    completed = [event.bytes_completed for event in events]
    assert completed == sorted(completed) and completed[-1] == len(payload)


# --- Fatal outcomes -----------------------------------------------------------


@pytest.mark.parametrize("reported,message", [
    ("0-1", "^Registry regressed acknowledged upload offset$"),
    ("0-99", "^Registry reported an upload offset beyond sent data$"),
])
def test_r3_r4_are_fatal(reported, message):
    """A regressed or overreaching status offset fails with status 204."""
    with StrictUploadRegistry(
        on_patch=_once(1, (416, {}, False)), on_status=lambda _s: (204, {"Range": reported}),
    ) as registry:
        with pytest.raises(BlobError, match=message) as err:
            _push(registry, b"0123456789", chunk_size=4)
    assert err.value.status_code == 204


@pytest.mark.parametrize("response,status", [
    ((404, {}), 404), ((200, {"Range": "0-3"}), 200), ((204, {}), 204), ((204, {"Range": "bytes=0-3"}), 204),
])
def test_status_query_failure_preserves_original_cause(response, status):
    """A non-204 or Range-less status response is fatal and chains the original rejection."""
    with StrictUploadRegistry(on_patch=_once(1, (416, {}, False)), on_status=lambda _s: response) as registry:
        with pytest.raises(BlobError, match="^Upload status query failed during offset recovery$") as err:
            _push(registry, b"0123456789", chunk_size=4)
    assert err.value.status_code == status
    assert isinstance(err.value.__cause__, BlobError) and err.value.__cause__.status_code == 416


def test_status_query_transport_error_propagates_unchanged():
    """A transport failure on the status GET propagates with the rejection as context."""
    def hang_up(_session):
        """Abort the connection without a response."""
        raise ConnectionAbortedError("drop")

    with StrictUploadRegistry(on_patch=_once(0, (416, {}, False)), on_status=hang_up) as registry:
        with pytest.raises(requests.exceptions.RequestException) as err:
            _push(registry, b"abcd", chunk_size=4)
    assert isinstance(err.value.__context__, BlobError)


def test_patch_transport_error_is_not_reconciled():
    """A transport failure on a PATCH propagates without any status query."""
    def hang_up(*_args):
        """Abort the connection without a response."""
        raise ConnectionAbortedError("drop")

    with StrictUploadRegistry(on_patch=hang_up) as registry:
        with pytest.raises(requests.exceptions.RequestException):
            _push(registry, b"abcd", chunk_size=4)
    assert registry.status_queries() == []


# --- Budget -------------------------------------------------------------------


def test_budget_is_per_session():
    """Two recoveries in one upload exhaust a budget of one."""
    def reject_second_and_fourth(_session, index, _start, _end):
        """Reject the second chunk's first attempt and the third chunk's first attempt."""
        return (416, {}, False) if index in (1, 3) else None

    with StrictUploadRegistry(on_patch=reject_second_and_fourth) as registry:
        with pytest.raises(BlobError) as err:
            _push(registry, b"0123456789AB", chunk_size=4, max_offset_recoveries=1)
    assert str(err.value) == "Offset mismatch during chunked upload after 1 offset recoveries : HTTP 416"
    assert err.value.status_code == 416 and len(registry.status_queries()) == 1


def test_mismatched_range_exhaustion_message():
    """An exhausted budget on a mismatched Range extends that trigger's message."""
    with StrictUploadRegistry(on_patch=lambda *_: (202, {"Range": "0-0"}, True)) as registry:
        with pytest.raises(BlobError, match="^Registry reported an unexpected upload offset after 2 offset recoveries$") as err:
            _push(registry, b"0123456789", chunk_size=4, max_offset_recoveries=2)
    assert err.value.status_code == 202


def test_416_location_is_adopted_before_status_query():
    """A rotated Location on a recoverable 416 is used for the status GET and the resend."""
    def rotate_on_second(session, index, _start, _end):
        """Reject the second chunk once while rotating the session's live URL."""
        if index != 1:
            return None
        return 416, {"Location": f"/v2/repo/blobs/uploads/{session.session_id}?_state=rotated-416"}, False

    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=rotate_on_second) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.violations == [] and registry.blobs[result.digest] == payload
    assert registry.status_queries()[0].path.endswith("_state=rotated-416")


def test_416_location_is_ignored_when_failing_fast():
    """At budget 0 a 416 is raised unchanged, even with an untrusted Location."""
    hook = _once(0, (416, {"Location": "https://user:pw@elsewhere.example/v2/repo/blobs/uploads/x"}, False))
    with StrictUploadRegistry(on_patch=hook) as registry, pytest.raises(BlobError) as err:
        _push(registry, b"abc", chunk_size=4, max_offset_recoveries=0)
    assert str(err.value) == "Offset mismatch during chunked upload : HTTP 416"


def test_rejection_stays_primary_when_response_cleanup_fails(monkeypatch):
    """A failing close of the rejected PATCH response never replaces the rejection."""
    original_close = requests.Response.close

    def failing_close(response):
        """Fail cleanup for the rejected PATCH response only."""
        original_close(response)
        if response.request.method == "PATCH" and response.status_code == 416:
            raise OSError("close failed")

    monkeypatch.setattr(requests.Response, "close", failing_close)
    with StrictUploadRegistry(on_patch=_once(0, (416, {}, False))) as registry, pytest.raises(BlobError) as err:
        _push(registry, b"abc", chunk_size=4, max_offset_recoveries=0)
    assert str(err.value) == "Offset mismatch during chunked upload : HTTP 416"


@pytest.mark.parametrize("value", [-1, 101, True, 1.0, "3", None])
def test_invalid_budget_fails_before_network(value):
    """Invalid budgets fail with the fixed message before any request."""
    with StrictUploadRegistry() as registry:
        with pytest.raises(BlobError, match="^Blob max_offset_recoveries must be an integer from 0 to 100$"):
            _push(registry, b"abc", max_offset_recoveries=value)
    assert registry.requests == []


def test_caching_client_reads_fresh_status_each_time():
    """With caching enabled, two recoveries on one URL each reach the registry."""
    def reject_first_attempts(_session, index, _start, _end):
        """Reject the first attempt of the second and third chunks."""
        return (416, {}, False) if index in (1, 3) else None

    payload = b"0123456789AB"
    with StrictUploadRegistry(on_patch=reject_first_attempts, rotate_location=False) as registry:
        client = RegistryClient(TransportConfig(registry=registry.registry, insecure=True, enable_caching=True))
        result = _push(registry, payload, client=client, chunk_size=4)
    assert registry.blobs[result.digest] == payload
    assert len(registry.status_queries()) == 2


# --- Cancellation, observers and sources --------------------------------------


@pytest.mark.parametrize("error", [KeyboardInterrupt, RuntimeError])
def test_observer_errors_are_not_reconciled(error):
    """Observer exceptions propagate unchanged without a status query."""
    def observe(_event):
        """Fail on the first event."""
        raise error("stop")

    with StrictUploadRegistry() as registry:
        with pytest.raises(error):
            _push(registry, b"abcd", chunk_size=4, progress_callback=observe)
    assert registry.status_queries() == []


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_source_errors_after_a_rejection_are_not_reconciled(error):
    """A source failure while topping up a resend propagates without another status query."""
    class _Failing(_ForwardOnly):
        """Fail the second read."""

        reads = 0

        def read(self, size: int = -1) -> bytes:
            """Serve the first read, then fail."""
            self.reads += 1
            if self.reads > 1:
                raise error("source")
            return super().read(size)

    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=_once(0, (202, {"Range": "0-1"}, 2))) as registry:
        with pytest.raises(error):
            operations.upload_blob_chunked_result(
                registry.client(), "repo", _Failing(payload), _digest(payload), chunk_size=4,
            )
    assert len(registry.status_queries()) == 1


# --- Observability ------------------------------------------------------------


def test_reconciliation_outcomes_logged_without_session_urls(caplog):
    """Each outcome is logged at DEBUG without upload URLs or session IDs."""
    caplog.set_level(logging.DEBUG, logger="regshape.libs.blobs.operations")
    with StrictUploadRegistry(on_patch=_once(1, (202, {"Range": "0-5"}, 2))) as registry:
        _push(registry, b"0123456789", chunk_size=4)
    with StrictUploadRegistry(on_patch=_once(1, (202, {"Range": "0-3"}, True))) as registry:
        _push(registry, b"0123456789", chunk_size=4)
    with StrictUploadRegistry(
        on_patch=_once(1, (416, {}, False)), on_status=lambda _s: (204, {"Range": "0-1"}),
    ) as registry, pytest.raises(BlobError):
        _push(registry, b"0123456789", chunk_size=4)
    messages = [record.getMessage() for record in caplog.records if "reconciliation" in record.getMessage()]
    assert messages == [f"Chunked upload offset reconciliation: {outcome}"
                        for outcome in ("resent", "advanced", "fatal")]
    assert not any("uploads/" in record.getMessage() for record in caplog.records)


@pytest.mark.skipif(sys.platform not in {"darwin", "linux"},
                    reason="Request report spooling requires native private namespaces")
def test_report_records_status_query_and_range_restart(tmp_path):
    """The status GET is its own call; the resend is a related range_restart with the same chunk index."""
    payload = b"0123456789"
    with (
        StrictUploadRegistry(on_patch=_once(1, (202, {"Range": "0-5"}, 2))) as registry,
        RequestReportCollector(spool_dir=tmp_path) as reports,
    ):
        with telemetry_session(TelemetryConfig(request_report_collector=reports)):
            _push(registry, payload, chunk_size=4)
        [report] = reports.iter_reports()
        calls = list(report.iter_calls())
        rows = [asdict(row) for row in report.iter_requests()]
        acknowledged = report.summary.acknowledged_upload_bytes
    assert [row["method"] for row in rows] == ["POST", "PATCH", "PATCH", "GET", "PATCH", "PUT"]
    rejected, status, resend = calls[2], calls[3], calls[4]
    assert (status.reason, status.chunk_index, status.range) == ("initial", None, None)
    assert status.upload_id == rejected.upload_id == resend.upload_id is not None
    assert resend.reason == "range_restart" and resend.chunk_index == rejected.chunk_index == 1
    assert (resend.related_call_id, resend.related_call_attempt) == (rejected.id, rejected.attempt)
    assert (resend.range.start, resend.range.end) == (6, 9)
    assert acknowledged == len(payload)
