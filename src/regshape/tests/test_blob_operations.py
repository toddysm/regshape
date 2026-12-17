#!/usr/bin/env python3

"""
Tests for :mod:`regshape.libs.blobs.operations`.

Exercises the domain functions directly (without the CLI layer).  The
:class:`~regshape.libs.transport.RegistryClient` and HTTP responses are
replaced with lightweight mocks so no network I/O is performed.
"""

import hashlib
import io
from pathlib import Path
from typing import BinaryIO
from unittest.mock import MagicMock, patch

import pytest

from regshape.libs.blobs import (
    BlobMountResult,
    BlobUploadResult,
    mount_blob,
    mount_blob_result,
    upload_blob_chunked_result,
    upload_blob_stream,
    upload_blob_stream_result,
)
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import operations
from regshape.libs.blobs.operations import (
    _trusted_file_size,
    get_blob,
    upload_blob,
    upload_blob_chunked,
)
from regshape.libs.decorators import (
    TelemetryConfig,
    configure_telemetry,
    get_telemetry_config,
)
from regshape.libs.errors import BlobError
from regshape.libs.models.blob import BlobInfo
from regshape.tests.upload_fixture import StrictUploadRegistry

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

REGISTRY = "acr.example.io"
REPO = "myrepo/myimage"
CONTENT = b"hello blob"


def _sha256_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _sha512_of(data: bytes) -> str:
    return "sha512:" + hashlib.sha512(data).hexdigest()


def _make_client(registry: str = REGISTRY) -> MagicMock:
    """Return a minimal mock RegistryClient."""
    client = MagicMock()
    client.config.registry = registry
    return client


def _make_response(
    content: bytes,
    status_code: int = 200,
    digest: str | None = None,
    content_type: str = "application/octet-stream",
) -> MagicMock:
    """Return a mock streaming response whose iter_content yields *content*."""
    response = MagicMock()
    response.status_code = status_code
    response.headers = {
        "Content-Type": content_type,
        "Content-Length": str(len(content)),
    }
    if digest:
        response.headers["Docker-Content-Digest"] = digest
    # iter_content yields the whole payload in one chunk
    response.iter_content.return_value = iter([content])
    return response


# ===========================================================================
# get_blob — algorithm detection
# ===========================================================================


class TestGetBlobAlgorithmDetection:

    def test_sha256_accepted(self):
        digest = _sha256_of(CONTENT)
        client = _make_client()
        client.get.return_value = _make_response(CONTENT, digest=digest)

        info = get_blob(client=client, repo=REPO, digest=digest)

        assert info.digest == digest

    def test_sha512_accepted(self):
        digest = _sha512_of(CONTENT)
        client = _make_client()
        client.get.return_value = _make_response(CONTENT, digest=digest)

        info = get_blob(client=client, repo=REPO, digest=digest)

        assert info.digest == digest

    def test_unsupported_algorithm_raises_before_http(self):
        """MD5 is not supported; BlobError must be raised before any HTTP call."""
        client = _make_client()
        bad_digest = "md5:" + "a" * 32

        with pytest.raises(BlobError, match="Unsupported digest algorithm"):
            get_blob(client=client, repo=REPO, digest=bad_digest)

        client.get.assert_not_called()

    def test_missing_separator_raises_before_http(self):
        """A digest with no ':' has no parseable algorithm prefix."""
        client = _make_client()

        with pytest.raises(BlobError, match="Unsupported digest algorithm"):
            get_blob(client=client, repo=REPO, digest="sha256abc" + "a" * 64)

        client.get.assert_not_called()

    def test_empty_digest_raises_before_http(self):
        client = _make_client()

        with pytest.raises(BlobError, match="Unsupported digest algorithm"):
            get_blob(client=client, repo=REPO, digest="")

        client.get.assert_not_called()

    def test_unsupported_algorithm_error_lists_supported(self):
        """Error detail should name the supported algorithms."""
        client = _make_client()

        with pytest.raises(BlobError) as exc_info:
            get_blob(client=client, repo=REPO, digest="md5:" + "a" * 32)

        assert "sha256" in str(exc_info.value)
        assert "sha512" in str(exc_info.value)


# ===========================================================================
# get_blob — digest verification
# ===========================================================================


class TestGetBlobDigestVerification:

    def test_sha256_mismatch_raises(self):
        wrong_digest = "sha256:" + "b" * 64
        client = _make_client()
        client.get.return_value = _make_response(CONTENT)

        with pytest.raises(BlobError, match="Digest mismatch"):
            get_blob(client=client, repo=REPO, digest=wrong_digest)

    def test_sha512_mismatch_raises(self):
        wrong_digest = "sha512:" + "b" * 128
        client = _make_client()
        client.get.return_value = _make_response(CONTENT)

        with pytest.raises(BlobError, match="Digest mismatch"):
            get_blob(client=client, repo=REPO, digest=wrong_digest)

    def test_sha256_mismatch_error_shows_expected_and_computed(self):
        expected = "sha256:" + "b" * 64
        client = _make_client()
        client.get.return_value = _make_response(CONTENT)

        with pytest.raises(BlobError) as exc_info:
            get_blob(client=client, repo=REPO, digest=expected)

        assert expected in str(exc_info.value)
        assert _sha256_of(CONTENT) in str(exc_info.value)

    def test_sha512_mismatch_computed_digest_has_sha512_prefix(self):
        """Computed digest in the error must use the sha512: prefix, not sha256:."""
        expected = "sha512:" + "b" * 128
        client = _make_client()
        client.get.return_value = _make_response(CONTENT)

        with pytest.raises(BlobError) as exc_info:
            get_blob(client=client, repo=REPO, digest=expected)

        # The error should mention the sha512: computed value, not a sha256: one
        error_text = str(exc_info.value)
        assert "sha512:" in error_text
        assert "sha256:" not in error_text

    def test_output_file_removed_on_mismatch(self, tmp_path):
        output = tmp_path / "blob.bin"
        wrong_digest = "sha256:" + "b" * 64
        client = _make_client()
        client.get.return_value = _make_response(CONTENT)

        with pytest.raises(BlobError, match="Digest mismatch"):
            get_blob(
                client=client,
                repo=REPO,
                digest=wrong_digest,
                output_path=str(output),
            )

        assert not output.exists(), "partial output file should be deleted on mismatch"

    def test_sha512_output_file_written_on_success(self, tmp_path):
        digest = _sha512_of(CONTENT)
        output = tmp_path / "blob.bin"
        client = _make_client()
        client.get.return_value = _make_response(CONTENT, digest=digest)

        get_blob(
            client=client,
            repo=REPO,
            digest=digest,
            output_path=str(output),
        )

        assert output.read_bytes() == CONTENT


# ===========================================================================
# get_blob — returned BlobInfo
# ===========================================================================


class TestGetBlobReturnValue:

    def test_returns_blob_info(self):
        digest = _sha256_of(CONTENT)
        client = _make_client()
        client.get.return_value = _make_response(
            CONTENT,
            digest=digest,
            content_type="application/vnd.oci.image.layer.v1.tar+gzip",
        )

        info = get_blob(client=client, repo=REPO, digest=digest)

        assert isinstance(info, BlobInfo)
        assert info.digest == digest
        assert info.size == len(CONTENT)
        assert info.content_type == "application/vnd.oci.image.layer.v1.tar+gzip"


# ===========================================================================
# upload_blob — completing PUT uses params= for digest
# ===========================================================================


DIGEST = _sha256_of(CONTENT)


def _make_post_response(location: str, status_code: int = 202) -> MagicMock:
    """Mock POST response that returns a Location header."""
    r = MagicMock()
    r.status_code = status_code
    r.headers = {"Location": location}
    r.text = ""
    return r


def _make_put_response(digest: str, status_code: int = 201) -> MagicMock:
    """Mock PUT response that confirms the digest."""
    r = MagicMock()
    r.status_code = status_code
    r.headers = {"Docker-Content-Digest": digest}
    r.request = None
    r.text = ""
    return r


def _make_patch_response(location: str = "", status_code: int = 202) -> MagicMock:
    """Mock PATCH response."""
    r = MagicMock()
    r.status_code = status_code
    r.headers = {"Location": location} if location else {}
    r.text = ""
    return r


class TestUploadBlobPutParams:

    def test_digest_passed_as_param_not_in_path(self):
        """The digest must be a params entry, never embedded in the path string."""
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123"
        )
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob(client=client, repo=REPO, data=CONTENT, digest=DIGEST)

        _, put_kwargs = client.put.call_args
        assert "?" not in client.put.call_args.args[0], (
            "path passed to client.put must not contain a query string"
        )
        params = put_kwargs.get("params", [])
        assert any(k == "digest" and v == DIGEST for k, v in params), (
            "digest must appear in params"
        )

    def test_existing_session_params_preserved(self):
        """Query params from the upload Location (e.g. _state token) must survive."""
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123?_state=tok123"
        )
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob(client=client, repo=REPO, data=CONTENT, digest=DIGEST)

        _, put_kwargs = client.put.call_args
        params = put_kwargs.get("params", [])
        assert ("_state", "tok123") in params, "existing session token must be preserved"
        assert any(k == "digest" for k, v in params), "digest must be present"

    def test_session_param_ordering_token_before_digest(self):
        """Existing session params must appear before digest in the params list."""
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123?_state=tok123"
        )
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob(client=client, repo=REPO, data=CONTENT, digest=DIGEST)

        _, put_kwargs = client.put.call_args
        params = put_kwargs.get("params", [])
        keys = [k for k, v in params]
        assert keys.index("_state") < keys.index("digest")

    def test_no_session_params_only_digest(self):
        """When upload path has no query string, params must contain only digest."""
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123"
        )
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob(client=client, repo=REPO, data=CONTENT, digest=DIGEST)

        _, put_kwargs = client.put.call_args
        params = put_kwargs.get("params", [])
        assert params == [("digest", DIGEST)]


class TestUploadBlobChunkedPutParams:

    def test_digest_passed_as_param_not_in_path(self):
        """Completing PUT must use params= for the digest, not a bare string concat."""
        import io
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123"
        )
        client.patch.return_value = _make_patch_response()
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob_chunked(
            client=client, repo=REPO, source=io.BytesIO(CONTENT), digest=DIGEST
        )

        _, put_kwargs = client.put.call_args
        assert "?" not in client.put.call_args.args[0]
        params = put_kwargs.get("params", [])
        assert any(k == "digest" and v == DIGEST for k, v in params)

    def test_rotated_session_params_preserved_on_put(self):
        """If PATCH response rotates the Location with a new _state token,
        that token must survive to the completing PUT."""
        import io
        client = _make_client()
        client.post.return_value = _make_post_response(
            f"/v2/{REPO}/blobs/uploads/abc-123"
        )
        # PATCH returns a new Location with a rotated session token
        client.patch.return_value = _make_patch_response(
            location=f"/v2/{REPO}/blobs/uploads/abc-123?_state=rotated99"
        )
        client.put.return_value = _make_put_response(DIGEST)

        upload_blob_chunked(
            client=client, repo=REPO, source=io.BytesIO(CONTENT), digest=DIGEST
        )

        _, put_kwargs = client.put.call_args
        params = put_kwargs.get("params", [])
        assert ("_state", "rotated99") in params
        assert any(k == "digest" for k, v in params)


class _Nonseekable(io.BytesIO):
    """Provide payload bytes while rejecting size probes and rewinds."""

    def seekable(self) -> bool:
        """Advertise that only forward reads are supported."""
        return False

    def seek(self, offset: int, whence: int = 0) -> int:
        """Fail if a supposedly streaming upload tries to rewind."""
        raise io.UnsupportedOperation("not seekable")


def _result_client(location: str | None) -> MagicMock:
    """Consume streamed PUT bodies and accept chunked payloads without network I/O."""
    client = _make_client()
    client.post.return_value = _make_post_response(f"/v2/{REPO}/blobs/uploads/session")
    client.patch.return_value = _make_patch_response()

    def put(path: str, *, data: bytes | BinaryIO, **kwargs: object) -> MagicMock:
        """Read a monolithic payload before returning final registry metadata."""
        if not isinstance(data, bytes):
            while data.read(3):
                pass
        response = _make_put_response(DIGEST)
        if location is not None:
            response.headers["Location"] = location
        return response

    client.put.side_effect = put
    return client


@pytest.mark.parametrize("operation", [upload_blob_stream_result, upload_blob_chunked_result])
@pytest.mark.parametrize("location", [
    None, "", "/registry/content/blob?download=1",
    "https://storage.example.invalid/content/blob?download=1",
])
def test_upload_result_reports_sent_bytes_and_final_location(operation, location):
    """Use final metadata verbatim, falling back only when Location is absent/empty."""
    client = _result_client(location)
    source = io.BytesIO(b"prefix" + CONTENT)
    source.seek(6)

    result = operation(client, REPO, source, DIGEST)

    assert isinstance(result, BlobUploadResult)
    assert result.to_dict() == {
        "digest": DIGEST, "size": len(CONTENT),
        "location": location or f"/v2/{REPO}/blobs/{DIGEST}",
    }
    assert source.tell() == 6 + len(CONTENT) and not source.closed


@pytest.mark.parametrize("operation", [upload_blob_stream_result, upload_blob_chunked_result])
def test_empty_upload_result_uses_zero_actual_bytes(operation):
    """An empty upload commits successfully without inventing size or PATCH data."""
    client = _result_client(None)
    result = operation(client, REPO, io.BytesIO(), DIGEST)
    assert result.size == 0
    client.patch.assert_not_called()


@pytest.mark.parametrize("operation", [upload_blob_stream, upload_blob_chunked])
def test_legacy_upload_api_still_returns_digest_string(operation):
    """Additive result APIs do not change the existing string-returning contract."""
    assert operation(_result_client(None), REPO, io.BytesIO(CONTENT), DIGEST) == DIGEST


@pytest.mark.parametrize("payload,offset", [(b"", 0), (CONTENT, 0), (CONTENT, 3)])
def test_trusted_file_size_preserves_position(tmp_path: Path, payload: bytes, offset: int):
    """Probe real remaining file bytes, retaining known zero and the original offset."""
    path = tmp_path / "source"
    path.write_bytes(payload)
    with path.open("rb") as source:
        source.seek(offset)
        assert _trusted_file_size(source) == len(payload) - offset
        assert source.tell() == offset
        assert source.read() == payload[offset:]


@pytest.mark.parametrize("source_type", [io.BytesIO, _Nonseekable])
def test_unsupported_size_probe_does_not_consume_payload(source_type):
    """Missing descriptors and nonseekable sources stay unknown without reading."""
    source = source_type(CONTENT)
    assert _trusted_file_size(source) is None
    assert source.tell() == 0 and source.read() == CONTENT


@pytest.mark.parametrize("payload", [b"", CONTENT])
def test_chunked_upload_infers_regular_file_total(tmp_path: Path, payload: bytes):
    """The library, not the CLI, supplies trusted file totals to progress."""
    path = tmp_path / "source"
    path.write_bytes(b"prefix" + payload)
    events = []
    with path.open("rb") as source:
        source.seek(6)
        result = upload_blob_chunked_result(
            _result_client(None), REPO, source, DIGEST, progress_callback=events.append,
        )
        assert not source.closed
    assert result.size == len(payload)
    assert all(event.total_bytes == len(payload) for event in events)


@pytest.mark.parametrize("total_size", [None, len(CONTENT)])
def test_legacy_chunked_upload_does_not_probe_regular_files(tmp_path: Path, total_size):
    """Legacy callers retain forward-only reads and unknown totals unless supplied."""
    path = tmp_path / "source"
    path.write_bytes(CONTENT)
    events = []
    with path.open("rb") as source, (
        patch.object(source, "seek", side_effect=AssertionError("unexpected seek"))
    ), patch.object(source, "fileno", side_effect=AssertionError("unexpected size probe")):
        confirmed = upload_blob_chunked(
            _result_client(None), REPO, source, DIGEST,
            total_size=total_size, progress_callback=events.append,
        )
        assert not source.closed and source.tell() == len(CONTENT)
    assert confirmed == DIGEST
    assert events[-1].bytes_completed == len(CONTENT)
    assert all(event.total_bytes == total_size for event in events)


def test_chunked_nonseekable_result_counts_payload_without_total():
    """Unknown-length streams report accepted bytes without any seek or size guess."""
    source = _Nonseekable(CONTENT)
    client = _result_client(None)
    result = upload_blob_chunked_result(client, REPO, source, DIGEST, chunk_size=3)
    assert result.size == len(CONTENT)
    assert b"".join(call.kwargs["data"] for call in client.patch.call_args_list) == CONTENT
    assert not source.closed


@pytest.mark.parametrize("location", [None, "", "/content/blob", "https://storage.example.invalid/blob"])
@pytest.mark.parametrize("confirmed_digest", [None, "", DIGEST])
def test_mount_result_preserves_shape_and_registry_location(location, confirmed_digest):
    """Absent/empty digests fall back consistently without changing keys or size I/O."""
    client = _make_client()
    response = _make_put_response(DIGEST)
    response.headers.pop("Docker-Content-Digest")
    if confirmed_digest is not None:
        response.headers["Docker-Content-Digest"] = confirmed_digest
    if location is not None:
        response.headers["Location"] = location
    client.post.return_value = response
    result = mount_blob_result(client, REPO, DIGEST, "source/repo")
    assert isinstance(result, BlobMountResult)
    assert result.to_dict() == {
        "digest": DIGEST, "status": "mounted",
        "location": location or f"/v2/{REPO}/blobs/{DIGEST}",
    }
    assert mount_blob(client, REPO, DIGEST, "source/repo") == DIGEST
    client.head.assert_not_called()
    response.close.assert_called()


@pytest.mark.parametrize("operation", [mount_blob, mount_blob_result])
@pytest.mark.parametrize("status", [201, 202])
def test_mount_timing_uses_selected_public_api_label(operation, status):
    """Legacy/result calls record their own timing exactly once on success or error."""
    client = _make_client()
    client.post.return_value = _make_put_response(DIGEST, status_code=status)
    previous = get_telemetry_config()
    config = TelemetryConfig(time_methods_enabled=True)
    configure_telemetry(config)
    try:
        if status == 202:
            with pytest.raises(BlobError, match="Blob mount not accepted"):
                operation(client, REPO, DIGEST, "source/repo")
        else:
            operation(client, REPO, DIGEST, "source/repo")
        assert [name for name, elapsed in config.method_timings] == [operation.__name__]
    finally:
        configure_telemetry(previous)


def test_mount_result_rejects_fallback_and_closes_response():
    """A 202 mount response remains an error rather than a successful result."""
    client = _make_client()
    response = _make_post_response("/uploads/session")
    client.post.return_value = response
    with pytest.raises(BlobError, match="Blob mount not accepted"):
        mount_blob_result(client, REPO, DIGEST, "source/repo")
    response.close.assert_called_once()


# ===========================================================================
# Chunked upload conformance against a strict registry (#361)
# ===========================================================================


@pytest.fixture
def anonymous():
    """Keep stored credentials out of loopback strict-registry clients."""
    with patch(
        "regshape.libs.transport.client.resolve_auth_credentials",
        return_value=RegistryCredentials(None, None),
    ):
        yield


def _push(registry: StrictUploadRegistry, payload: bytes, source: BinaryIO | None = None,
          **kwargs: object) -> BlobUploadResult:
    """Upload *payload* in chunks to the strict registry's ``repo`` repository."""
    return upload_blob_chunked_result(
        registry.client(), "repo", source or io.BytesIO(payload), _sha256_of(payload), **kwargs,
    )


class _TrickleSource(io.RawIOBase):
    """Return at most one byte per read to exercise pending-buffer top-up."""

    def __init__(self, payload: bytes) -> None:
        """Serve *payload* one byte at a time."""
        self._payload = payload
        self._offset = 0

    def readable(self) -> bool:
        """Advertise forward reads."""
        return True

    def read(self, size: int = -1) -> bytes:
        """Return the next single byte, or ``b""`` at end of input."""
        data = self._payload[self._offset:self._offset + 1]
        self._offset += len(data)
        return data


def test_strict_fixture_rejects_nonconformant_chunks(anonymous):
    """The fixture itself fails open-ended, out-of-order and mistyped chunks."""
    import requests

    with StrictUploadRegistry() as registry:
        base = f"http://{registry.registry}"
        location = requests.post(
            f"{base}/v2/repo/blobs/uploads/", headers={"Content-Length": "0"}, timeout=5,
        ).headers["Location"]
        cases = [
            ({"Content-Range": "0-3/*", "Content-Type": "application/octet-stream"}, 400),
            ({"Content-Range": "1-4", "Content-Type": "application/octet-stream"}, 416),
            ({"Content-Range": "0-3", "Content-Type": "text/plain"}, 400),
        ]
        for headers, status in cases:
            assert requests.patch(f"{base}{location}", data=b"abcd", headers=headers,
                                  timeout=5).status_code == status
        assert len(registry.violations) == 3


def test_chunked_upload_conforms_to_strict_registry(anonymous):
    """POST sends an empty body and PATCH ranges are inclusive without ``/*``."""
    payload = b"0123456789"
    with StrictUploadRegistry() as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.violations == []
    assert result.size == len(payload) and registry.blobs[result.digest] == payload
    post = next(request for request in registry.requests if request.method == "POST")
    assert post.headers["Content-Length"] == "0"
    assert [p.headers["Content-Range"] for p in registry.patches()] == ["0-3", "4-7", "8-9"]
    assert all(p.headers["Content-Type"] == "application/octet-stream" for p in registry.patches())


def test_minimum_chunk_length_raises_effective_size(anonymous, caplog):
    """Every chunk except the last is exactly the effective size, even from short reads."""
    payload = bytes(range(20))
    caplog.set_level("DEBUG", logger="regshape.libs.blobs.operations")
    with StrictUploadRegistry(min_chunk_length="6") as registry:
        _push(registry, payload, source=_TrickleSource(payload), chunk_size=4)
    assert registry.violations == []
    assert [p.body_length for p in registry.patches()] == [6, 6, 6, 2]
    assert "effective chunk size: 6 bytes" in caplog.text


@pytest.mark.parametrize("value", ["", "abc", "0", "000", "-5", "7x", "\u00b2"])
def test_invalid_minimum_chunk_length_is_ignored(anonymous, caplog, value):
    """Advisory minimums that are not positive decimal integers leave the size unchanged."""
    payload = b"0123456789"
    caplog.set_level("DEBUG", logger="regshape.libs.blobs.operations")
    with patch("regshape.libs.blobs.operations._chunk_min_length",
               wraps=operations._chunk_min_length) as parse:
        with StrictUploadRegistry(min_chunk_length=value) as registry:
            _push(registry, payload, chunk_size=4)
    parse.assert_called_once()
    assert [p.body_length for p in registry.patches()] == [4, 4, 2]
    assert "Ignoring invalid or absent OCI-Chunk-Min-Length" in caplog.text


def test_zero_padded_minimum_chunk_length_is_honored(anonymous):
    """Leading zeros do not count toward the digit bound or reach int() unbounded."""
    payload = b"0123456789"
    with StrictUploadRegistry(min_chunk_length="0" * 5000 + "6") as registry:
        _push(registry, payload, chunk_size=4)
    assert [p.body_length for p in registry.patches()] == [6, 4]


@pytest.mark.parametrize("value", [
    str(256 * 1024 * 1024 + 1), "9" * 5000, "0" * 5000 + "9" * 20,
    "0" * 5000 + str(256 * 1024 * 1024 + 1),
])
def test_minimum_chunk_length_above_ceiling_fails_before_patch(anonymous, value):
    """An unsupported minimum fails with status 202 before buffering any chunk."""
    with StrictUploadRegistry(min_chunk_length=value) as registry:
        with pytest.raises(BlobError, match="minimum chunk length exceeds supported maximum") as err:
            _push(registry, b"abc")
    assert err.value.status_code == 202 and registry.patches() == []


@pytest.mark.parametrize("response", [
    (201, {"Location": "/v2/repo/blobs/uploads/x"}),
    (202, {}),
])
def test_initiation_requires_202_with_location(anonymous, response):
    """A non-202 2xx or a missing Location fails with the response status."""
    with StrictUploadRegistry(on_post=lambda: response) as registry:
        with pytest.raises(BlobError, match="Upload initiation requires HTTP 202 with a Location") as err:
            _push(registry, b"abc")
    assert err.value.status_code == response[0]


@pytest.mark.parametrize("status", [200, 201, 204])
def test_patch_requires_202(anonymous, status):
    """A successful but non-202 PATCH status is not an accepted chunk."""
    with StrictUploadRegistry(on_patch=lambda *_: (status, {}, True)) as registry:
        with pytest.raises(BlobError, match="Chunk upload requires HTTP 202") as err:
            _push(registry, b"abc")
    assert err.value.status_code == status


@pytest.mark.parametrize("status,message", [
    (400, "Invalid upload"), (404, "Upload session not found"),
    (416, "Offset mismatch during chunked upload"),
])
def test_patch_error_mappings_unchanged(anonymous, status, message):
    """Existing PATCH error mappings keep their messages and status codes (416 at budget 0)."""
    with StrictUploadRegistry(on_patch=lambda *_: (status, {}, False)) as registry:
        with pytest.raises(BlobError, match=message) as err:
            _push(registry, b"abc", max_offset_recoveries=0)
    assert err.value.status_code == status and registry.status_queries() == []


@pytest.mark.parametrize("value", ["bytes=0-2", "1-2", "0-", "0--1", "0-1-2", "0-" + "9" * 20])
def test_malformed_upload_range_fails(anonymous, value):
    """Only ``0-<end>`` is a valid upload Range."""
    hook = lambda *_: (202, {"Range": value}, True)  # noqa: E731 - concise per-case hook.
    with StrictUploadRegistry(on_patch=hook) as registry:
        with pytest.raises(BlobError, match="Registry returned an invalid upload Range") as err:
            _push(registry, b"abc")
    assert err.value.status_code == 202


def test_zero_padded_upload_range_is_accepted(anonymous):
    """A matching Range whose end has leading zeros is valid ``0-<end>`` syntax."""
    payload = b"0123456789"
    hook = lambda _session, _index, _start, end: (202, {"Range": f"0-{end:025d}"}, True)  # noqa: E731
    with StrictUploadRegistry(on_patch=hook) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.blobs[result.digest] == payload


def test_read_chunk_passes_full_reads_through_and_assembles_short_reads():
    """A full read is returned without a copy; short reads are joined to the full size."""
    block = b"x" * 8
    full = MagicMock()
    full.read.return_value = block
    assert operations._read_chunk(full, 8) is block
    payload = b"abcdefghij"
    trickle = _TrickleSource(payload)
    assert operations._read_chunk(trickle, 4) == b"abcd"
    assert operations._read_chunk(io.BytesIO(b""), 4) == b""


def test_strict_fixture_reports_empty_and_sized_blobs_on_head(anonymous):
    """HEAD finds a committed empty blob and reports each blob's stored size."""
    for payload in (b"", b"0123456789"):
        with StrictUploadRegistry() as registry:
            result = _push(registry, payload, chunk_size=4)
            info = operations.head_blob(registry.client(), "repo", result.digest)
        assert info.size == len(payload)


def test_strict_fixture_rejects_stale_upload_urls_and_reused_session_ids(anonymous):
    """Requests to a superseded Location fail, and closed sessions never free their ID."""
    import requests

    with StrictUploadRegistry() as registry:
        base = f"http://{registry.registry}"
        first = requests.post(base + "/v2/repo/blobs/uploads/", headers={"Content-Length": "0"}, timeout=5)
        second = requests.post(base + "/v2/repo/blobs/uploads/", headers={"Content-Length": "0"}, timeout=5)
        headers = {"Content-Range": "0-0", "Content-Type": "application/octet-stream"}
        assert requests.patch(base + first.headers["Location"], data=b"a", headers=headers, timeout=5).status_code == 202
        stale = requests.patch(base + first.headers["Location"], data=b"b",
                               headers={**headers, "Content-Range": "1-1"}, timeout=5)
        assert stale.status_code == 404 and "request to a stale upload URL" in registry.violations
        empty = _sha256_of(b"")
        assert requests.put(base + second.headers["Location"] + "&digest=" + empty, timeout=5).status_code == 201
        third = requests.post(base + "/v2/repo/blobs/uploads/", headers={"Content-Length": "0"}, timeout=5)
    ids = [response.headers["Location"].split("?")[0].rsplit("/", 1)[-1] for response in (first, second, third)]
    assert len(set(ids)) == 3


def test_mismatched_upload_range_fails(anonymous):
    """At budget 0, a well-formed Range that disagrees with the sent bytes fails with status 202."""
    with StrictUploadRegistry(on_patch=lambda *_: (202, {"Range": "0-1"}, True)) as registry:
        with pytest.raises(BlobError, match="^Registry reported an unexpected upload offset$") as err:
            _push(registry, b"abc", max_offset_recoveries=0)
    assert err.value.status_code == 202 and registry.status_queries() == []


def test_absent_range_and_location_are_tolerated(anonymous):
    """Without Range or Location the chunk is accepted and the current URL is reused."""
    payload = b"0123456789"
    with StrictUploadRegistry(on_patch=lambda *_: (202, {}, True)) as registry:
        result = _push(registry, payload, chunk_size=4)
    assert registry.violations == [] and registry.blobs[result.digest] == payload
    assert len({p.path for p in registry.patches()}) == 1

