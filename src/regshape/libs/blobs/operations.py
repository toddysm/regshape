#!/usr/bin/env python3

"""
:mod:`regshape.libs.blobs.operations` - OCI blob operations
============================================================

.. module:: regshape.libs.blobs.operations
   :platform: Unix, Windows
   :synopsis: Library-level functions for HEAD, GET, DELETE, upload (monolithic
              and chunked), and cross-repo mount of OCI blobs against
              OCI Distribution-compliant registries.

.. moduleauthor:: ToddySM <toddysm@gmail.com>

Each function accepts a :class:`~regshape.libs.transport.RegistryClient`
instance that is already initialised with the target registry, credentials,
and transport settings.  The functions are intentionally free of Click/CLI
concerns — error reporting is the caller's responsibility.
"""

import errno
import hashlib
import io
import logging
import os
import re
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Optional
from urllib.parse import parse_qsl

import requests

from regshape.libs._http import ClosingResponse, registry_error_detail, safe_error_chunks
from regshape.libs._http import download_total as _download_total
from regshape.libs._pull_report import PullReport, verified_download
from regshape.libs._push_report import PushReport
from regshape.libs.blobs.download import (
    BlobDownload,
    DownloadOptions,
    DownloadStatus,
    resolve_download_options,
)
from regshape.libs.decorators.scenario import track_scenario
from regshape.libs.decorators.timing import track_time
from regshape.libs.errors import AuthError, BlobError
from regshape.libs.manifests._stream import entity_chunks
from regshape.libs.manifests.download import _DownloadFile
from regshape.libs.manifests.operations import _BufferedManifestText
from regshape.libs.models.blob import (
    BlobInfo,
    BlobMountResult,
    BlobUploadResult,
    BlobUploadSession,
)
from regshape.libs.progress import (
    ProgressCallback,
    TransferDirection,
    TransferPhase,
    _TransferProgress,
)
from regshape.libs.transport import RegistryClient
from regshape.libs.transport.body import _UploadBody
from regshape.libs.transport.download import DownloadTransport
from regshape.libs.transport.observation import AssetBinding, registry_request

_DEFAULT_CHUNK_SIZE = 65_536
_DEFAULT_CONTENT_TYPE = "application/octet-stream"
_SUPPORTED_ALGORITHMS = {"sha256", "sha512"}
# Largest registry OCI-Chunk-Min-Length honored; bounds the pending chunk buffer.
_MAX_CHUNK_MIN_LENGTH = 256 * 1024 * 1024
_CHUNK_MIN_LENGTH_HEADER = "OCI-Chunk-Min-Length"
# An upload Range is "0-<inclusive end>". Leading zeros are allowed; the parser
# caps significant digits before int() and then enforces the int64 maximum.
_UPLOAD_RANGE_RE = re.compile(r"0-([0-9]+)")
_MAX_UPLOAD_RANGE_END = 2**63 - 1
# Offset reconciliations (status queries) allowed per chunked upload session.
_DEFAULT_MAX_OFFSET_RECOVERIES = 3
_MAX_OFFSET_RECOVERIES = 100
logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from regshape.libs.artifacts.storage import SafeDirectory


# ===========================================================================
# Public domain operations
# ===========================================================================


@track_time
def head_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
) -> BlobInfo:
    """Check existence and retrieve metadata for a blob without downloading
    its content.

    Issues a ``HEAD /v2/{repo}/blobs/{digest}`` request.  The 401→auth→retry
    cycle is handled transparently by *client*.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name (e.g. ``"myrepo/myimage"``).
    :param digest: Blob digest (e.g. ``"sha256:abc..."``).
    :returns: :class:`~regshape.libs.models.blob.BlobInfo` constructed from
        the response headers.
    :raises AuthError: On authentication failure.
    :raises BlobError: On a non-2xx registry response.
    :raises requests.exceptions.RequestException: On transport errors.

    The response is owned and closed on success/failure; cleanup preserves an
    active primary error. Only HTTP 200 confirms presence; status_code 404
    identifies a missing blob, and other statuses remain explicit failures.
    """
    path = f"/v2/{repo}/blobs/{digest}"
    with ClosingResponse(registry_request(
        client, "head", path, repository=repo, digest=digest,
    )) as response:
        _raise_for_blob_error(response, client.config.registry, repo, digest)
        if response.status_code != 200:
            raise BlobError("Blob existence requires HTTP 200 OK", status_code=response.status_code)
        return _blob_info_from_response(response, digest)


@track_time
def get_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
    output_path: Optional[str] = None,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
    max_bytes: int | None = None,
    output_dir_fd: int | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
) -> BlobInfo:
    """Download a blob and verify its digest.

    Issues a ``GET /v2/{repo}/blobs/{digest}`` request with streaming enabled.
    When *output_path* is supplied the response body is streamed to that file
    in *chunk_size*-byte increments.  When *output_path* is ``None`` the body
    is still consumed incrementally in chunks but only to compute the digest;
    the content itself is not retained after verification.  In both cases the
    digest of the received bytes is verified against *digest* before returning.

    The hash algorithm is derived from the *digest* prefix (e.g. ``sha256``
    or ``sha512``).  Unsupported algorithms cause an immediate
    :class:`~regshape.libs.errors.BlobError` before any network I/O.  The
    set of supported algorithms is ``sha256`` and ``sha512``.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param digest: Expected blob digest (e.g. ``"sha256:..."`` or
        ``"sha512:..."``).
    :param output_path: File path to write the blob to. When ``None`` the
        content is streamed only for digest verification and then discarded.
        Unbounded output follows trusted caller-owned symlinks; bounded output
        requires an absent filename and never overwrites a symlink.
        On digest mismatch, cleanup removes the output filename; for unbounded
        symlinks this removes only the link, leaving unverified bytes in its target.
    :param chunk_size: Streaming chunk size in bytes (default ``65536``).
        Must be a positive integer.
    :param progress_callback: Optional synchronous observer of immutable transfer
        events. Callback errors propagate unchanged, without recursive notification.
    :param total_size: Optional trusted size of the consumed payload. With progress
        enabled, a valid Content-Length is used when encoding permits; otherwise
        the total is unknown. A size mismatch raises :class:`BlobError`.
    :param max_bytes: Optional positive hard entity-byte cap. Enables bounded
        decoding/error bodies and exclusive output, checking counts before writes.
    :param output_dir_fd: Borrowed safe parent handle for a single output filename.
        Requires max_bytes; the caller checks platform support and parent identity.
    :param download_options: Immutable pooled policy, or explicit legacy rollback.
        Omitted options select the pool for supported clients and retain original
        serial behavior with a logged notice for unsupported custom clients.
        With ranges_per_blob above one, eligible blobs use bounded ordered
        ranges; smaller/unsupported blobs use an explicit full-stream strategy.
    :param download_status_callback: Optional caller-thread status/metrics observer;
        requires pooled support, even when options are omitted. Observer errors
        retain their exact identity after cancellation and cleanup.
    :returns: :class:`~regshape.libs.models.blob.BlobInfo` after verification.
        Pooled receipt reports the requested digest and consumed entity size;
        legacy receipt retains its response-header metadata.
    :raises AuthError: On authentication failure.
    :raises BlobError: On a non-2xx response, an unsupported digest
        algorithm, a digest mismatch, or an I/O error when *output_path*
        is supplied.
    :raises requests.exceptions.RequestException: On transport errors.
    :raises ValueError: For invalid policy or unsupported explicit pooled clients,
        before acquisition effects.
    """
    return _get_blob_with_context(
        client, repo, digest, output_path, chunk_size,
        progress_callback=progress_callback, total_size=total_size,
        max_bytes=max_bytes, output_dir_fd=output_dir_fd,
        download_options=download_options,
        download_status_callback=download_status_callback,
    )


def _get_blob_with_context(
    client: RegistryClient, repo: str, digest: str,
    output_path: str | None = None, chunk_size: int = _DEFAULT_CHUNK_SIZE, *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None, max_bytes: int | None = None,
    output_dir_fd: int | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
    staging: tuple["SafeDirectory", Path] | None = None,
    transfer_id: str | None = None,
) -> BlobInfo:
    """Dispatch verified receipt with optional private staging and logical identity.

    Public defaults, legacy/custom clients and enclosing coordinator selection
    match get_blob. Staging borrows its handle/path for default range scratch;
    explicit scratch overrides win. Serial success registers immediately after
    exclusive receiver close; pooled receipt hands off before terminal callbacks.
    The serial receiver verifies its retained identity inside the exclusive file
    context; its unchanged return type does not expose that identity to registration.
    A supplied transfer_id reaches the pooled receiver unchanged.
    Reporting keeps this scope alive through worker/transport cleanup and binds
    the requested address without fabricating a config/layer role.
    """
    if staging is not None and (
        output_path is None or str(Path(output_path)) != Path(output_path).name
        or output_dir_fd != staging[0].fd or max_bytes is None
    ):
        raise ValueError("Staged receipt requires bounded output under its staging handle")
    policy = resolve_download_options(
        client, download_options, requires_pooled=download_status_callback is not None,
    )
    with PullReport("blob get", client, repo, digest, output_path, blob=True):
        context = getattr(client, "_download_context", None)
        if policy.transport == "legacy" or (
            isinstance(context, DownloadTransport) and context.coordinator is None
            and download_status_callback is None
        ):
            info = _get_blob_serial(
                client, repo, digest, output_path, chunk_size,
                progress_callback=progress_callback, total_size=total_size,
                max_bytes=max_bytes, output_dir_fd=output_dir_fd,
            )
            if staging is not None and output_path is not None:
                staging[0].register(output_path)
            return info
        from regshape.libs.blobs.batch import _receive_blob

        return _receive_blob(client, policy, BlobDownload(
            digest, output_path, total_size, max_bytes, output_dir_fd, chunk_size,
        ), repo, progress_callback=progress_callback,
            download_status_callback=download_status_callback,
            staging=staging, transfer_id=transfer_id,
        )


def _get_blob_serial(
    client: RegistryClient, repo: str, digest: str, output_path: Optional[str],
    chunk_size: int, *, progress_callback: ProgressCallback | None,
    total_size: int | None, max_bytes: int | None, output_dir_fd: int | None,
) -> BlobInfo:
    """Retain the original verified full-stream receiver on a selected client.

    Caller owns transport lifetime. Existing progress, output cleanup and domain
    errors are unchanged; this receiver neither forks clients nor schedules jobs.
    Hash success contributes the actual entity size to opt-in reporting before
    later response/output cleanup or terminal observers can fail.
    """
    _validate_chunk_size(chunk_size)
    if max_bytes is not None:
        return _get_blob_bounded(
            client, repo, digest, output_path, chunk_size, progress_callback,
            total_size, max_bytes, output_dir_fd,
        )
    if output_dir_fd is not None:
        raise ValueError("output_dir_fd requires max_bytes")
    algorithm, sep, _ = digest.partition(":")
    if not sep or algorithm not in _SUPPORTED_ALGORITHMS:
        raise BlobError(
            f"Unsupported digest algorithm: {algorithm!r}",
            f"supported algorithms: {', '.join(sorted(_SUPPORTED_ALGORITHMS))}",
        )

    with _TransferProgress(
        digest, TransferDirection.DOWNLOAD, progress_callback, total_size,
    ) as progress:
        path = f"/v2/{repo}/blobs/{digest}"
        response = registry_request(
            client, "get", path, repository=repo, digest=digest, stream=True,
        )
        processed = False
        try:
            _raise_for_blob_error(response, client.config.registry, repo, digest)
            if total_size is None and progress_callback is not None:
                progress.set_total(_download_total(response.headers))
            progress.emit(TransferPhase.TRANSFERRING)
            hasher = hashlib.new(algorithm)
            if output_path is not None:
                try:
                    _stream_to_file(response, output_path, chunk_size, hasher.update, progress)
                except OSError as exc:
                    if progress.callback_failed or isinstance(exc, requests.exceptions.RequestException):
                        raise
                    raise BlobError(
                        f"Cannot write to output path: {output_path}", str(exc),
                    ) from exc
            else:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:
                        hasher.update(chunk)
                        progress.advance(len(chunk))

            progress.check_complete()
            progress.emit(TransferPhase.VERIFYING)
            computed = f"{algorithm}:{hasher.hexdigest()}"
            if computed != digest:
                if output_path is not None:
                    import os
                    try:
                        os.unlink(output_path)
                    except OSError as exc:
                        logger.error("Could not remove invalid blob output (%s)", type(exc).__name__)
                raise BlobError(
                    f"Digest mismatch: expected {digest}, got {computed}",
                    f"registry={client.config.registry} repo={repo}",
                )
            info = _blob_info_from_response(response, digest)
            verified_download(digest, progress.bytes_completed)
            processed = True
        finally:
            try:
                _close_download_resource(response, failing=not processed)
            except OSError as exc:
                raise requests.exceptions.RequestException(
                    "Could not close the blob download response",
                ) from exc
        progress.complete()
        return info


def _get_blob_bounded(
    client: RegistryClient,
    repo: str,
    digest: str,
    output_path: str | None,
    chunk_size: int,
    callback: ProgressCallback | None,
    total_size: int | None,
    max_bytes: int,
    dir_fd: int | None,
) -> BlobInfo:
    """Receive into an exclusive file under strict pre-write budgets.

    This opt-in path borrows a safe directory handle, never buffers an unbounded
    error body, and preserves immutable observer exceptions through close/cleanup.
    Blob redirects retain the transport's existing credential-stripping policy.
    Opt-in reporting counts exact verified entity bytes, not response lengths.
    Error-body transport failures keep their class/precedence without raw fields or chains.
    """
    from regshape.libs.manifests.download import _digest_algorithm

    algorithm = _digest_algorithm(digest)
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if output_path is None:
        raise ValueError("Bounded blob download requires output_path")
    progress = _TransferProgress(digest, TransferDirection.DOWNLOAD, callback, total_size)
    if total_size is not None and total_size > max_bytes:
        raise BlobError("Blob exceeds max_bytes")
    size = 0
    with progress, _DownloadFile(Path(output_path), dir_fd) as output:
        with ClosingResponse(registry_request(
            client, "get",
            f"/v2/{repo}/blobs/{digest}", stream=True,
            repository=repo, digest=digest,
            headers={"Accept-Encoding": "identity"},
            response_hook=_bounded_blob_redirect,
        )) as response:
            if response.status_code == 206 or "Content-Range" in response.headers:
                raise BlobError("Partial blob responses are not supported")
            if not 200 <= response.status_code < 300:
                payload = bytearray()
                for chunk in safe_error_chunks(entity_chunks(response, min(chunk_size, 65536))):
                    if len(payload) + len(chunk) > min(max_bytes, 65536):
                        raise BlobError("Registry error body exceeds max_bytes")
                    payload.extend(chunk)
                buffered = _BufferedManifestText(bytes(payload), response.encoding)
                buffered.status_code = response.status_code
                _raise_for_blob_error(buffered, client.config.registry, repo, digest)
            if total_size is None and callback is not None:
                progress.set_total(_download_total(response.headers))
            progress.emit(TransferPhase.TRANSFERRING)
            hasher = hashlib.new(algorithm)
            for chunk in entity_chunks(response, min(chunk_size, 65536, max_bytes + 1)):
                if size + len(chunk) > max_bytes:
                    raise BlobError("Blob exceeds max_bytes")
                progress.check_increment(len(chunk))
                output.write(chunk)
                hasher.update(chunk)
                size += len(chunk)
                progress.advance(len(chunk))
            progress.check_complete()
            progress.emit(TransferPhase.VERIFYING)
            if f"{algorithm}:{hasher.hexdigest()}" != digest:
                raise BlobError("Blob digest verification failed")
            content_type = response.headers.get("Content-Type", _DEFAULT_CONTENT_TYPE)
            info = BlobInfo(digest=digest, content_type=content_type, size=size)
            verified_download(digest, size)
        output.verify_identity()
        output.close()
        progress.complete()
        output.verify_identity()
    return info


def _bounded_blob_redirect(response: requests.Response, **kwargs: object) -> requests.Response:
    """Bound intermediate redirect bodies before Requests eagerly drains them.

    Signed download redirects still use Requests' authorization-stripping policy.
    A bounded discarded body is cached as empty solely to prevent an unbounded
    second read by redirect handling; final entity bytes are never changed.
    """
    if 300 <= response.status_code < 400:
        with ClosingResponse(response):
            count = 0
            for chunk in entity_chunks(response, 65536):
                count += len(chunk)
                if count > 65536:
                    raise BlobError("Blob redirect body exceeds metadata limit")
        response._content = b""
        response._content_consumed = True  # type: ignore[attr-defined]  # Requests' redirect cache flag
    return response


@track_time
def delete_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
) -> None:
    """Delete a blob from the registry.

    Issues a ``DELETE /v2/{repo}/blobs/{digest}`` request.  Expects
    ``202 Accepted``; all other responses are mapped to errors by
    :func:`_raise_for_blob_error`.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param digest: Blob digest to delete (``"sha256:..."``).
    :raises AuthError: On authentication failure.
    :raises BlobError: On a non-2xx registry response.
    :raises requests.exceptions.RequestException: On transport errors.
    """
    path = f"/v2/{repo}/blobs/{digest}"
    response = registry_request(client, "delete", path, repository=repo, digest=digest)
    _raise_for_blob_error(response, client.config.registry, repo, digest)


@track_scenario("blob upload")
def upload_blob(
    client: RegistryClient,
    repo: str,
    data: bytes,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
) -> str:
    """Upload a blob using the monolithic (POST + PUT) protocol.

    Two distinct HTTP calls are made:

    1. ``POST /v2/{repo}/blobs/uploads/`` — initiates the upload session.
    2. ``PUT <upload-url>?digest={digest}`` — commits the content in one shot.

    The digest returned by the registry in the ``Docker-Content-Digest``
    response header is verified against *digest* before returning.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param data: Raw blob bytes to upload.
    :param digest: Expected content digest (``"sha256:..."``). Sent as a
        query parameter on the completing PUT.
    :param content_type: MIME type for the ``Content-Type`` header on the PUT
        (default ``"application/octet-stream"``).
    :returns: The confirmed digest string from the ``Docker-Content-Digest``
        response header.
    :raises AuthError: On authentication failure at either step.
    :raises BlobError: On a non-2xx response at any step, or a confirmed
        digest mismatch.
    :raises requests.exceptions.RequestException: On transport errors.

    Opt-in reports bind both calls to one opaque upload ID. Only a 201 PUT
    retaining these bytes contributes acknowledged bytes; legacy return and
    acceptance behavior is unchanged.
    """
    registry = client.config.registry
    with PushReport("blob upload", destination=lambda: f"{registry}/{repo}") as report:
        init_path = f"/v2/{repo}/blobs/uploads/"
        init_response = report.blob(digest, upload=True).send(
            registry_request, client, "post", init_path, repository=repo, digest=digest,
        )
        _raise_for_upload_error(init_response, registry, session_id=None)
        location = init_response.headers.get("Location", "")
        session = _resolve_upload_session(client, init_response, location)

        _put_base, _put_params = _split_upload_path(session.upload_path)
        _put_params.append(("digest", digest))
        put_response = report.blob(digest, upload=True, publication=True).send(
            registry_request, client, "put", _put_base, repository=repo, digest=digest,
            data=data, params=_put_params,
            headers={"Content-Type": content_type, "Content-Length": str(len(data))},
            **_origin_kwargs(session),
        )
        _raise_for_upload_error(put_response, registry, session_id=session.session_id)
        confirmed = put_response.headers.get("Docker-Content-Digest", "")
        if confirmed and confirmed != digest:
            raise BlobError(
                f"Digest mismatch: expected {digest}, registry confirmed {confirmed}",
                f"registry={registry} repo={repo}",
            )
        if report.scope is not None and put_response.status_code == 201 and (
            put_response.request is not None and put_response.request.method == "PUT"
            and (put_response.request.body == data or (not data and put_response.request.body is None))
        ):
            report.acknowledge(digest, len(data))
        return confirmed or digest


def upload_blob_stream(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
) -> str:
    """Upload a borrowed binary source and return its confirmed digest.

    This backward-compatible facade delegates to :func:`upload_blob_stream_result`
    with the same arguments, replay/size checks, progress and exceptions. The
    caller owns *source*; it is never closed. Use the result API for actual sent
    payload size and the registry's final Location header.
    Opt-in request reporting is owned by the shared result implementation.
    """
    return upload_blob_stream_result(
        client, repo, source, digest, content_type,
        progress_callback=progress_callback, total_size=total_size,
    ).digest


@track_scenario("blob upload streamed")
def upload_blob_stream_result(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
) -> BlobUploadResult:
    """Upload a monolithic body without buffering a file solely to report progress.

    The source is borrowed and never closed. Seekable sources are replayed from
    their initial offset for authentication, redirects, and configured retries.
    Nonseekable sources require an explicit size and cannot be replayed after
    consumption. Bytes observed while the HTTP client reads are unconfirmed
    until the final response/digest check succeeds.

    :param client: Authenticated registry transport.
    :param repo: Destination repository.
    :param source: Binary payload positioned at its intended start.
    :param digest: Expected digest, passed to the completing PUT.
    :param content_type: Payload media type.
    :param progress_callback: Optional synchronous immutable-event observer.
    :param total_size: Trusted payload size, inferred by seeking when omitted.
        For a nonseekable source this frames the payload without waiting for EOF.
    :returns: Confirmed digest (requested if omitted), actual logical payload
        bytes in the successful attempt, and final Location header verbatim
        (canonical blob path if absent or empty). Replays are not double-counted.
    :raises BlobError: On size/replay/integrity or registry failures.
    :raises AuthError: On authentication failure.
    :raises requests.exceptions.RequestException: On transport failures.
    :raises OSError: On source I/O errors or failed source positioning.

    Owns each POST/PUT response, closing before success is reported and preserving
    primary transfer/observer failures if response cleanup also fails.
    Opt-in reporting retains valid commit/digest acknowledgements before
    verification/completion observers can fail; replays are physical requests,
    not duplicate logical asset bytes. Callback and digest-error precedence is
    unchanged.
    """
    with (
        PushReport("blob upload streamed", destination=lambda: f"{client.config.registry}/{repo}") as report,
        _TransferProgress(digest, TransferDirection.UPLOAD, progress_callback, total_size) as progress,
    ):
        with _UploadBody(source, progress) as body:
            with ClosingResponse(report.blob(digest, upload=True).send(
                registry_request, client, "post", f"/v2/{repo}/blobs/uploads/",
                repository=repo, digest=digest,
            )) as response:
                _raise_for_upload_error(response, client.config.registry, session_id=None)
                session = _resolve_upload_session(
                    client, response, response.headers.get("Location", ""),
                )
            path, params = _split_upload_path(session.upload_path)
            params.append(("digest", digest))
            with ClosingResponse(report.blob(digest, upload=True, publication=True).send(
                registry_request, client, "put", path, repository=repo, digest=digest,
                data=body, params=params,
                headers={"Content-Type": content_type, "Content-Length": str(len(body))},
                **_origin_kwargs(session),
            )) as response:
                body.raise_if_failed()
                _raise_for_upload_error(response, client.config.registry, session_id=session.session_id)
                _require_upload_commit(response, "Streamed")
                if response.request is not None and len(body) and response.request.body is not body:
                    raise BlobError("Streamed upload redirect removed the counted request body")
                progress.check_complete()
                confirmed = response.headers.get("Docker-Content-Digest", "")
                if (report.scope is not None and (not confirmed or confirmed == digest)
                        and response.request is not None and response.request.method == "PUT"):
                    report.acknowledge(digest, body.position)
                progress.emit(TransferPhase.VERIFYING)
                if confirmed and confirmed != digest:
                    raise BlobError("Registry confirmed a different digest for the streamed upload")
                confirmed = confirmed or digest
                result = BlobUploadResult(
                    confirmed, body.position, _blob_location(response, repo, confirmed),
                )
        progress.complete()
        return result


@track_scenario("blob upload chunked")
def upload_blob_chunked(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
    max_offset_recoveries: int = _DEFAULT_MAX_OFFSET_RECOVERIES,
    final_chunk_in_put: bool = False,
) -> str:
    """Upload borrowed binary chunks and return the confirmed digest.

    Shares the protocol implementation with :func:`upload_blob_chunked_result`
    but preserves the legacy no-probe contract: no seeking or pre-reading is
    performed, and omitted *total_size* remains unknown. Explicit trusted totals
    are still enforced. The source remains caller-owned and is never closed.
    Opt-in reporting uses the shared implementation's opaque upload identity.
    *max_offset_recoveries* and *final_chunk_in_put* have the same meaning and
    validation as on :func:`upload_blob_chunked_result`.
    """
    return _upload_blob_chunked_result(
        client, repo, source, digest, content_type, chunk_size,
        progress_callback=progress_callback, total_size=total_size, infer_size=False,
        max_offset_recoveries=max_offset_recoveries,
        final_chunk_in_put=final_chunk_in_put,
    ).digest


@track_scenario("blob upload chunked")
def upload_blob_chunked_result(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str = _DEFAULT_CONTENT_TYPE,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    *,
    progress_callback: ProgressCallback | None = None,
    total_size: int | None = None,
    max_offset_recoveries: int = _DEFAULT_MAX_OFFSET_RECOVERIES,
    final_chunk_in_put: bool = False,
) -> BlobUploadResult:
    """Upload a blob using the chunked (POST + N×PATCH + PUT) protocol.

    Three or more HTTP calls are made:

    1. ``POST /v2/{repo}/blobs/uploads/`` with ``Content-Length: 0`` —
       initiates the upload session; ``202`` with a ``Location`` is required.
       A registry ``OCI-Chunk-Min-Length`` raises the effective chunk size.
    2. N × ``PATCH <upload-url>`` — streams content in effective-size chunks
       (only the last may be shorter); each PATCH carries an inclusive
       ``Content-Range: <start>-<end>``. Each response must be ``202``; a
       present ``Range`` must acknowledge exactly the bytes sent, and a
       present ``Location`` is used for the next request. A ``416`` or a
       mismatched ``Range`` triggers offset reconciliation: a streamed status
       ``GET <upload-url>`` (``204`` with ``Range``) decides whether the chunk
       was accepted (advance), partly accepted (resend the buffered
       remainder, never seeking *source*) or is unrecoverable (fail), within
       *max_offset_recoveries* status queries per session.
    3. ``PUT <upload-url>?digest={digest}`` — commits the upload with an
       empty body. Completion requires a final PUT with ``201 Created``.
       With *final_chunk_in_put*, the last chunk travels on this ``PUT``
       (``Content-Range``, ``Content-Type: application/octet-stream``) instead
       of a PATCH; a ``416`` on it is reconciled the same way, closing an
       already accepted chunk with an empty ``PUT``.

    If *source* is exhausted immediately (zero-byte blob), the PATCH loop
    is skipped and only the completing PUT is issued.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param source: Open binary file-like object to read chunks from.
    :param digest: Expected content digest. Sent as a query parameter on the
        completing PUT and verified against the registry's confirmed digest.
    :param content_type: MIME type sent on the completing PUT.
    :param chunk_size: Chunk size in bytes (default ``65536``).
        Must be a positive integer.
    :param progress_callback: Optional observer of accepted-byte/lifecycle events.
        Buffered-chunk transport retries are counted only once after success.
        Callback errors propagate unchanged; the caller retains ownership of source.
    :param total_size: Trusted count of bytes remaining in source. When omitted,
        regular-file bounds are probed without changing the source position;
        unsupported/unverified bounds remain unknown. Keep source content stable.
    :param max_offset_recoveries: Offset reconciliations allowed per upload
        session, an ``int`` from ``0`` to ``100`` (default ``3``). ``0`` fails
        fast with the ``416`` error exactly as before reconciliation existed.
    :param final_chunk_in_put: Carry the final chunk on the closing ``PUT``
        (default ``False``, an empty closing ``PUT``). Needs a one-byte
        read-ahead; with a known total the size is checked before the ``PUT``.
        The bodied ``PUT`` sends ``application/octet-stream``, not
        *content_type*; empty closing ``PUT`` requests keep *content_type*.
    :returns: Confirmed digest (requested if omitted), accepted payload bytes
        counted once, and final Location header verbatim (canonical blob path
        if absent or empty). Empty payloads have size zero.
    :raises AuthError: On authentication failure at any step.
    :raises BlobError: On a non-2xx response, an offset mismatch (416), a
        confirmed digest mismatch, an initiation that is not HTTP 202 with a
        ``Location``, a 2xx PATCH other than 202, a malformed upload ``Range``,
        an ``OCI-Chunk-Min-Length`` above 256 MiB, an invalid
        *max_offset_recoveries* or *final_chunk_in_put* (before network
        access), or a failed offset
        reconciliation (budget exhausted, failed status query, regressed or
        overreaching offset, or an ambiguous offset).
    :raises requests.exceptions.RequestException: On transport errors,
        including from a reconciliation status query; never reconciled.
    :raises OSError: On source/probe I/O errors or inability to restore position.

    Opt-in reporting retains a local upload ID across Location rotation,
    zero-based PATCH chunk indices and inclusive accepted payload ranges. A
    reconciliation status query is its own call without a chunk index, and
    each resend is a new ``range_restart`` call with the same chunk index,
    related to the rejected call. A bodied closing ``PUT`` is a publication
    call with the final chunk's index and range.
    """
    return _upload_blob_chunked_result(
        client, repo, source, digest, content_type, chunk_size,
        progress_callback=progress_callback, total_size=total_size, infer_size=True,
        max_offset_recoveries=max_offset_recoveries,
        final_chunk_in_put=final_chunk_in_put,
    )


def _upload_blob_chunked_result(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str,
    chunk_size: int,
    *,
    progress_callback: ProgressCallback | None,
    total_size: int | None,
    infer_size: bool,
    max_offset_recoveries: int,
    final_chunk_in_put: bool,
) -> BlobUploadResult:
    """Own chunked progress/commit checks while preserving each facade's sizing policy.

    Only the additive result facade opts into probing an omitted total. The
    legacy facade never probes; both enforce supplied totals and borrow source.
    Chunk-size, probe, transfer and observer failures propagate to the caller.
    """
    with PushReport("blob upload chunked", destination=lambda: f"{client.config.registry}/{repo}") as report:
        _validate_chunk_size(chunk_size)
        _validate_max_offset_recoveries(max_offset_recoveries)
        _validate_final_chunk_in_put(final_chunk_in_put)
        if infer_size and total_size is None:
            total_size = _trusted_file_size(source)
        with _TransferProgress(
            digest, TransferDirection.UPLOAD, progress_callback, total_size,
        ) as progress:
            result = _upload_blob_chunks(
                client, repo, source, digest, content_type, chunk_size, progress, report,
                max_offset_recoveries, final_chunk_in_put,
            )
            progress.complete()
            return result


def _upload_blob_chunks(
    client: RegistryClient,
    repo: str,
    source: BinaryIO,
    digest: str,
    content_type: str,
    chunk_size: int,
    progress: _TransferProgress,
    report: PushReport,
    max_offset_recoveries: int,
    final_chunk_in_put: bool,
) -> BlobUploadResult:
    """Upload buffered chunks, advancing progress only after accepted responses.

    Applies the chunked conformance rules: an empty ``POST`` that must return
    ``202`` with a ``Location``, an effective chunk size raised by a valid
    ``OCI-Chunk-Min-Length``, inclusive ``Content-Range`` PATCHes that must
    return ``202``, and verification of any acknowledged ``Range``. A ``416``
    or mismatched ``Range`` is reconciled through :func:`_query_upload_offset` and
    :func:`_apply_reconciled_offset` within *max_offset_recoveries* per session; a partly accepted chunk is
    resent from the pending buffer (topped up to the effective size), never by
    seeking the source. With *final_chunk_in_put*, a one-byte read-ahead finds
    the last chunk, which is size-checked and sent on the closing ``PUT``;
    its bytes are counted once, after the ``201``. The caller owns source and the observer lifecycle. This helper preserves
    upload-session query values and returns final digest, location and accepted
    payload size after confirmation. Each response is closed before advancing
    success, without masking primary errors.
    The borrowed report binds only actual client calls; progress and source
    callbacks remain outside request attribution. A valid final acknowledgement
    is retained before verification callbacks without changing error precedence.
    """
    registry = client.config.registry

    # --- Step 1: initiate upload session ---
    init_path = f"/v2/{repo}/blobs/uploads/"
    with ClosingResponse(report.blob(digest, upload=True).send(
        registry_request, client, "post", init_path, repository=repo, digest=digest,
        headers={"Content-Length": "0"},
    )) as init_response:
        _raise_for_upload_error(init_response, registry, session_id=None)
        location = init_response.headers.get("Location", "")
        if init_response.status_code != 202 or not location:
            raise BlobError(
                "Upload initiation requires HTTP 202 with a Location",
                status_code=init_response.status_code,
            )
        session = _resolve_upload_session(client, init_response, location)
        effective_size = max(chunk_size, _chunk_min_length(init_response.headers))
    logger.debug("Chunked upload effective chunk size: %d bytes", effective_size)
    progress.emit(TransferPhase.TRANSFERRING)

    # --- Step 2: PATCH loop ---
    # Every chunk except the final one is exactly effective_size bytes. Pending
    # holds the unacknowledged bytes; a partly accepted chunk keeps its
    # remainder and is topped up from source, so at most one chunk plus one
    # assembly buffer is alive at a time (2 x effective_size).
    # With final_chunk_in_put, a one-byte read-ahead after each full chunk
    # tells whether it is the last one; the read-ahead byte is carried forward,
    # and kept apart while a fully rejected chunk is resent at full size.
    reconciler = _OffsetReconciler(client, repo, digest, report, session, max_offset_recoveries)
    chunk_index = 0
    pending = b""
    lookahead = b""
    restart_of: tuple[str, int] | None = None
    final = False
    while True:
        if lookahead and len(pending) < effective_size:
            pending, lookahead = pending + lookahead, b""
        pending = _top_up(pending, source, effective_size)
        if not pending:
            break
        if final_chunk_in_put:
            if len(pending) == effective_size and not lookahead:
                lookahead = _read_chunk(source, 1)
            final = not lookahead
            if final:
                break
        progress.check_increment(len(pending))
        start = session.offset
        end = start + len(pending) - 1
        binding = report.blob(
            digest, upload=True, chunk_index=chunk_index, start=start, end=end,
            restart_of=restart_of,
        )
        rejection = None
        accepted = len(pending)
        try:
            # Raising inside the block keeps the rejection primary if closing fails.
            with ClosingResponse(binding.send(
                registry_request, client, "patch", session.upload_path, repository=repo,
                digest=digest, data=pending,
                headers={
                    "Content-Range": f"{start}-{end}",
                    "Content-Length": str(len(pending)),
                    "Content-Type": "application/octet-stream",
                },
                **_origin_kwargs(session),
            )) as patch_response:
                rejection = _chunk_rejection(
                    client, patch_response, session, end, adopt_location=reconciler.recoverable,
                )
                if rejection is not None:
                    raise rejection
        except BlobError as raised:
            if raised is not rejection:
                raise
            accepted = reconciler.accepted(rejection, start, len(pending))
        patch_response = None
        session.offset += accepted
        if accepted:
            progress.advance(accepted)
        if accepted == len(pending):
            pending = b""
            chunk_index += 1
            restart_of = None
            reconciler.settled()
        else:
            pending = pending[accepted:]
            restart_of = binding.call
        binding = None

    # --- Step 3: completing PUT ---
    final_bytes = len(pending) if final else 0
    if final_bytes:
        # Size checks run before dispatch so a short or long source is never committed.
        progress.check_increment(final_bytes)
        progress.check_complete(pending=final_bytes)
    else:
        progress.check_complete()
    progress.emit(TransferPhase.COMMITTING)
    put_response = None
    while pending and final:
        start = session.offset
        end = start + len(pending) - 1
        binding = report.blob(
            digest, upload=True, publication=True, chunk_index=chunk_index,
            start=start, end=end, restart_of=restart_of,
        )
        response = _send_closing_put(
            client, repo, digest, binding, session, pending, "application/octet-stream",
            content_range=f"{start}-{end}",
        )
        if response.status_code != 416:
            put_response = response
            break
        rejection = None
        try:
            with ClosingResponse(response):
                rejection = _chunk_rejection(
                    client, response, session, end, adopt_location=reconciler.recoverable,
                )
                raise rejection
        except BlobError as raised:
            if raised is not rejection:
                raise
            accepted = reconciler.accepted(rejection, start, len(pending))
        response = None
        session.offset += accepted
        pending = pending[accepted:]
        if pending:
            restart_of = binding.call
        # Otherwise (R1) every byte was accepted; the empty PUT below closes the session.
        binding = None
    if put_response is None:
        put_response = _send_closing_put(
            client, repo, digest, report.blob(digest, upload=True, publication=True),
            session, b"", content_type,
        )
    with ClosingResponse(put_response):
        _raise_for_upload_error(put_response, registry, session_id=session.session_id)
        _require_upload_commit(put_response, "Chunked")
        session.offset += len(pending)
        confirmed = put_response.headers.get("Docker-Content-Digest", "")
        if (report.scope is not None and (not confirmed or confirmed == digest)
                and put_response.request is not None and put_response.request.method == "PUT"):
            report.acknowledge(digest, session.offset)
        if final_bytes:
            # Final-chunk bytes are counted once, only after the closing 201 is
            # acknowledged, so an observer failure cannot erase the record.
            progress.advance(final_bytes)
            progress.check_complete()
        progress.emit(TransferPhase.VERIFYING)
        if confirmed and confirmed != digest:
            raise BlobError(
                f"Digest mismatch: expected {digest}, registry confirmed {confirmed}",
                f"registry={registry} repo={repo}",
            )
        confirmed = confirmed or digest
        result = BlobUploadResult(
            confirmed, session.offset, _blob_location(put_response, repo, confirmed),
        )
    return result


@track_time
def mount_blob(
    client: RegistryClient,
    repo: str,
    digest: str,
    from_repo: str,
) -> str:
    """Mount a blob and return its confirmed digest, preserving the legacy API.

    Shares the protocol implementation with :func:`mount_blob_result` and keeps
    the ``mount_blob`` method-timing label, without double-counting an inner
    result API call. No upload fallback or size query is performed. Registry,
    authentication and transport errors propagate unchanged.
    Opt-in reporting records the actual mount outcome without inventing a fallback.
    """
    return _mount_blob_result(client, repo, digest, from_repo).digest


@track_time
def mount_blob_result(
    client: RegistryClient,
    repo: str,
    digest: str,
    from_repo: str,
) -> BlobMountResult:
    """Attempt to cross-repository mount a blob without a data transfer.

    Issues ``POST /v2/{repo}/blobs/uploads/?from={from_repo}&mount={digest}``.

    * ``201 Created`` — mount succeeded; returns confirmed digest and location.
    * ``202 Accepted`` — the registry cannot perform the mount (unsupported
      feature or the source blob is inaccessible); raises :class:`BlobError`
      directing the caller to fall back to :func:`upload_blob` or
      :func:`upload_blob_chunked`.

    :param client: Authenticated transport client for the target registry.
    :param repo: Destination repository name.
    :param digest: Blob digest to mount (``"sha256:..."``).
    :param from_repo: Source repository name (without registry prefix).
    :returns: Confirmed digest (requested if absent/empty), mounted status and the
        registry Location header verbatim (canonical blob path if absent/empty).
        Does not issue a HEAD request or invent a content size.
    :raises AuthError: On authentication failure.
    :raises BlobError: If the registry returns ``202`` (mount not accepted)
        or any other non-2xx status.
    :raises requests.exceptions.RequestException: On transport errors.

    Method timings use ``mount_blob_result``, including CLI callers. The legacy
    :func:`mount_blob` facade retains its original ``mount_blob`` timing label.
    Opt-in reports annotate 201/202 outcomes; successful mounts count as
    already-present content only with a matching digest confirmation, with no
    invented payload size or upload bytes. Legacy header returns are unchanged.
    """
    return _mount_blob_result(client, repo, digest, from_repo)


def _mount_blob_result(
    client: RegistryClient,
    repo: str,
    digest: str,
    from_repo: str,
) -> BlobMountResult:
    """Perform one mount request, leaving timing to the selected public facade.

    Return registry metadata after response cleanup, or propagate registry/auth/
    transport/cleanup errors. Missing or empty digest/Location headers use the
    requested digest/canonical blob path. No payload or size request is sent.
    Report attribution ends before response cleanup and preserves the 202 error.
    A contradictory digest return does not prove the requested asset present.
    """
    registry = client.config.registry
    path = f"/v2/{repo}/blobs/uploads/"
    with PushReport("blob mount", destination=lambda: f"{registry}/{repo}") as report:
        with ClosingResponse(report.blob(digest, purpose="mount").send(
            registry_request, client, "post", path,
            repository=repo, digest=digest, mount_from=from_repo,
            params={"from": from_repo, "mount": digest},
        )) as response:
            if response.status_code == 202:
                raise BlobError(
                    f"Blob mount not accepted for {registry}/{repo}@{digest}"
                    f": registry returned 202 — retry with upload_blob or upload_blob_chunked",
                    f"from_repo={from_repo}",
                )

            _raise_for_blob_error(response, registry, repo, digest)
            confirmed = response.headers.get("Docker-Content-Digest") or digest
            if (report.scope is not None and response.status_code == 201 and confirmed == digest
                    and response.request is not None and response.request.method == "POST"):
                report.acknowledge(digest, present=True)
            return BlobMountResult(confirmed, _blob_location(response, repo, confirmed))


# ===========================================================================
# Private helpers
# ===========================================================================


def _blob_location(response: requests.Response, repo: str, digest: str) -> str:
    """Prefer the final response Location verbatim, falling back only when empty."""
    return response.headers.get("Location") or f"/v2/{repo}/blobs/{digest}"


def _trusted_file_size(source: BinaryIO) -> int | None:
    """Verify remaining regular-file bytes without changing the source position.

    Unsupported descriptors/seeking and virtual-file size hints remain unknown;
    genuine empty files return zero. The caller must keep content stable.

    :raises OSError: On I/O errors or inability to restore the original position.
    """
    if not source.seekable():
        return None
    try:
        descriptor = source.fileno()
    except (AttributeError, io.UnsupportedOperation):
        logger.debug("Upload source has no file descriptor; using an unknown total")
        return None
    info = os.fstat(descriptor)
    if not stat.S_ISREG(info.st_mode):
        return None
    position = source.tell()
    if position > info.st_size:
        return None
    try:
        source.seek(info.st_size)
        if source.read(1):
            return None
        if info.st_size:
            source.seek(info.st_size - 1)
            if not source.read(1):
                return None
        return info.st_size - position
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.ESPIPE, errno.ENOTSUP):
            raise
        logger.debug("File size probe unsupported (%s); using an unknown total", type(exc).__name__)
        return None
    finally:
        if source.tell() != position:
            source.seek(position)


def _require_upload_commit(response: requests.Response, protocol: str) -> None:
    """Raise :class:`BlobError` unless the response confirms a final PUT with 201 Created."""
    if response.request is not None and response.request.method != "PUT":
        raise BlobError(f"{protocol} upload redirect changed the completing PUT method")
    if response.status_code != 201:
        raise BlobError(f"{protocol} upload completion requires HTTP 201 Created")


def _split_upload_path(upload_path: str) -> tuple[str, list[tuple[str, str]]]:
    """Split *upload_path* into a bare path and a list of (key, value) query params.

    Registries may embed required session tokens in the query string of the
    upload URL (e.g. ``?_state=...``).  Callers append ``digest`` to the
    returned list and pass both the bare path and params list to
    ``client.put(..., params=params)``, letting ``requests`` handle
    percent-encoding rather than building the URL manually.

    :param upload_path: Upload path from :attr:`BlobUploadSession.upload_path`,
        optionally containing a query string.
    :returns: ``(bare_path, [(key, value), ...])`` pair; *params* preserves
        the original ordering and allows duplicate keys.

    The path is split at the first ``?`` without URL parsing, so a delegated
    path with leading empty segments (``//bucket/session``) is preserved
    rather than read as an authority. Any ``#fragment`` is dropped.
    """
    path, _, query = upload_path.partition("#")[0].partition("?")
    return path, parse_qsl(query, keep_blank_values=True)


def _blob_info_from_response(
    response: requests.Response,
    fallback_digest: str,
) -> BlobInfo:
    """Construct a :class:`BlobInfo`, normalizing unusable length metadata to zero.

    :param response: A successful HEAD or GET response.
    :param fallback_digest: Digest to use when ``Docker-Content-Digest`` is
        absent from the response headers (should be the requested digest).
    :returns: A :class:`BlobInfo` instance.
    """
    digest = response.headers.get("Docker-Content-Digest", fallback_digest)
    content_type = response.headers.get("Content-Type", "application/octet-stream")
    try:
        size = max(0, int(response.headers.get("Content-Length", "0")))
    except ValueError:
        size = 0
    return BlobInfo(digest=digest, content_type=content_type, size=size)


def _stream_to_file(
    response: requests.Response,
    output_path: str,
    chunk_size: int,
    update_hash: Callable[[bytes], None],
    progress: _TransferProgress,
) -> None:
    """Stream a response body to a file, updating *hasher* as bytes arrive.

    :param response: A streaming GET response.
    :param output_path: Destination file path.
    :param chunk_size: Read/write chunk size in bytes.
    :param update_hash: Hash update function called for each nonempty chunk.
    :param progress: Invocation-local observer, advanced after writing each chunk.
    """
    fh = open(output_path, "wb")  # noqa: SIM115 - close must preserve the primary failure
    consumed = False
    try:
        for chunk in response.iter_content(chunk_size=chunk_size):
            if chunk:
                update_hash(chunk)
                fh.write(chunk)
                progress.advance(len(chunk))
        consumed = True
    finally:
        _close_download_resource(fh, failing=not consumed)


def _resolve_upload_session(
    client: RegistryClient,
    response: requests.Response,
    location: str,
    *,
    current_origin: str | None = None,
) -> BlobUploadSession:
    """Resolve an upload ``Location`` with the origin trust rules of design D2.

    Uses the response's final URL and the client's registry base URL. Falls
    back to the configured registry authority (without any userinfo) when the
    client has no ``base_url``, and to the registry base URL when the response
    has no ``url`` (for example on test doubles). A delegated origin is only
    accepted on a middleware-pipeline :class:`RegistryClient`, which can
    dispatch to it.

    :param client: Client that issued the request carrying *location*.
    :param response: Response whose ``Location`` header is being resolved.
    :param location: Raw ``Location`` header value.
    :param current_origin: The session's current delegated origin, if any.
    :returns: The resolved :class:`BlobUploadSession`.
    :raises BlobError: For an unparsable or untrusted location, or a delegated
        origin on a transport that cannot dispatch to it.
    """
    from regshape.libs.transport.urls import origin_suffix

    insecure = getattr(client.config, "insecure", False) is True
    base_url = getattr(client, "base_url", None)
    if not isinstance(base_url, str) or not base_url:
        authority = str(client.config.registry).rpartition("@")[2]
        base_url = f"{'http' if insecure else 'https'}://{authority}"
    response_url = getattr(response, "url", None)
    if not isinstance(response_url, str) or not response_url:
        response_url = base_url
    status = getattr(response, "status_code", None)
    status = status if isinstance(status, int) else None
    session = BlobUploadSession.resolve(
        location, response_url=response_url, registry_base_url=base_url,
        insecure=insecure, current_origin=current_origin, status_code=status,
    )
    if session.origin is not None and not (
        isinstance(client, RegistryClient) and client._pipeline is not None
    ):
        raise BlobError(
            "Cross-origin upload Location requires the middleware transport"
            + origin_suffix(session.origin),
            status_code=status,
        )
    return session


def _origin_kwargs(session: BlobUploadSession) -> dict[str, str]:
    """Return the private request keyword routing to a delegated origin, if any."""
    return {"_upload_origin": session.origin} if session.origin is not None else {}


def _chunk_min_length(headers: Mapping[str, str]) -> int:
    """Return the registry's honored ``OCI-Chunk-Min-Length``, or ``0`` when ignored.

    A positive decimal integer up to ``_MAX_CHUNK_MIN_LENGTH`` is honored. An
    absent, empty or otherwise invalid value is advisory, so it is ignored and
    logged at DEBUG without its raw text.

    :raises BlobError: When the minimum exceeds the supported maximum (status 202).
    """
    raw = headers.get(_CHUNK_MIN_LENGTH_HEADER)
    value = raw.strip() if isinstance(raw, str) else ""
    significant = value.lstrip("0")
    if not (value.isascii() and value.isdigit()) or not significant:
        logger.debug("Ignoring invalid or absent %s header", _CHUNK_MIN_LENGTH_HEADER)
        return 0
    # Convert only significant digits, bounded first, so padding cannot exhaust int().
    if len(significant) > 19 or int(significant) > _MAX_CHUNK_MIN_LENGTH:
        raise BlobError(
            "Registry minimum chunk length exceeds supported maximum", status_code=202,
        )
    return int(significant)


def _parse_upload_range(value: str) -> int:
    """Return the inclusive end of an upload ``Range`` of the form ``0-<end>``.

    Only ``^0-[0-9]+$`` is accepted, including leading zeros in the end;
    surrounding whitespace, a ``bytes=`` prefix, other starts and values beyond
    a signed 64-bit offset are rejected.

    :raises BlobError: When the value is malformed (status 202).
    """
    match = _UPLOAD_RANGE_RE.fullmatch(value) if isinstance(value, str) else None
    significant = match.group(1).lstrip("0") or "0" if match is not None else ""
    if match is None or len(significant) > 19 or int(significant) > _MAX_UPLOAD_RANGE_END:
        raise BlobError("Registry returned an invalid upload Range", status_code=202)
    return int(significant)


def _read_chunk(source: BinaryIO, size: int) -> bytes:
    """Read the next chunk of up to *size* bytes with forward-only ``source.read(n)`` calls.

    A full first read is returned as-is without copying. Short reads are
    assembled in one buffer, so at most the buffer and its final copy are
    alive (2 x *size*). Returns fewer than *size* bytes only at end of input
    and ``b""`` when the source is exhausted; the source is never seeked or closed.
    """
    data = source.read(size)
    if not data or len(data) >= size:
        return data if isinstance(data, bytes) else bytes(data or b"")
    buffer = bytearray(data)
    del data
    while len(buffer) < size:
        more = source.read(size - len(buffer))
        if not more:
            break
        buffer += more
    return bytes(buffer)


class _OffsetReconciler:
    """Per-session offset reconciliation state: the recovery budget and R5 guesses (design D3).

    One instance serves every PATCH and bodied closing ``PUT`` of an upload
    session, so *budget* counts status queries across the whole session.
    """

    def __init__(
        self, client: RegistryClient, repo: str, digest: str, report: PushReport,
        session: BlobUploadSession, budget: int,
    ) -> None:
        """Bind the session's request context and its validated *budget*."""
        self._client = client
        self._repo = repo
        self._digest = digest
        self._report = report
        self._session = session
        self._budget = budget
        self._recoveries = 0
        self._ambiguous_guesses = 0

    @property
    def recoverable(self) -> bool:
        """Whether the next rejection will be reconciled rather than raised.

        Callers adopt a rejection's ``Location`` only when this is true, so a
        fail-fast rejection is raised unchanged.
        """
        return self._ambiguous_guesses < 2 and self._recoveries < self._budget

    def accepted(self, rejection: BlobError, start: int, length: int) -> int:
        """Reconcile *rejection* of *length* bytes sent at *start*; return how many were accepted.

        Applies R5 (``0-0`` with *start* ``0``: guess ``0``, then ``1``) and
        R1–R4 via :func:`_apply_reconciled_offset` after a status query.
        Call it from inside the handler for *rejection*, so a transport error
        from the status ``GET`` carries the rejection as ``__context__`` (D3).

        :raises BlobError: *rejection* unchanged at budget ``0``; the
            exhaustion error; "Registry upload offset is ambiguous" when a
            second R5 guess was rejected; or a status-query/R3/R4 failure.
        """
        if self._ambiguous_guesses == 2:
            logger.debug("Chunked upload offset reconciliation: fatal")
            raise BlobError(
                "Registry upload offset is ambiguous", status_code=rejection.status_code,
            ) from rejection
        if self._recoveries >= self._budget:
            if self._recoveries == 0:
                raise rejection
            raise _exhausted(rejection, self._recoveries) from rejection
        self._recoveries += 1
        reported_end = _query_upload_offset(
            self._client, self._repo, self._digest, self._report, self._session, rejection,
        )
        if reported_end == 0 and start == 0:
            # R5: "0-0" is either an empty session or one accepted byte.
            self._ambiguous_guesses += 1
            acknowledged = 0 if self._ambiguous_guesses == 1 else 1
        else:
            acknowledged = reported_end + 1
        return _apply_reconciled_offset(acknowledged, start, length)

    def settled(self) -> None:
        """Forget R5 guesses once the in-flight bytes are fully accepted."""
        self._ambiguous_guesses = 0


def _send_closing_put(
    client: RegistryClient,
    repo: str,
    digest: str,
    binding: AssetBinding,
    session: BlobUploadSession,
    body: bytes,
    content_type: str,
    *,
    content_range: str | None = None,
) -> requests.Response:
    """Send the closing ``PUT <upload-url>?digest=`` with *body*; the caller owns the response.

    An empty *body* reproduces the default request exactly (caller's
    *content_type*, ``Content-Length: 0``). A bodied final chunk also carries
    *content_range*. Session query values are preserved.
    """
    put_base, put_params = _split_upload_path(session.upload_path)
    put_params.append(("digest", digest))
    headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
    if content_range is not None:
        headers["Content-Range"] = content_range
    return binding.send(
        registry_request, client, "put", put_base, repository=repo, digest=digest,
        data=body, params=put_params, headers=headers, **_origin_kwargs(session),
    )


def _validate_final_chunk_in_put(value: object) -> None:
    """Require a real ``bool`` for *final_chunk_in_put* before any request.

    :raises BlobError: "Blob final_chunk_in_put must be a boolean".
    """
    if not isinstance(value, bool):
        raise BlobError("Blob final_chunk_in_put must be a boolean")


def _top_up(pending: bytes, source: BinaryIO, size: int) -> bytes:
    """Fill *pending* up to *size* bytes from *source*, returning it unchanged when full.

    An empty *pending* reads a fresh chunk via :func:`_read_chunk` (no copy for
    a full read); a partial remainder from reconciliation is extended with
    forward-only reads. Returns fewer than *size* bytes only at end of input.
    """
    if not pending:
        return _read_chunk(source, size)
    if len(pending) >= size:
        return pending
    return pending + _read_chunk(source, size - len(pending))


def _chunk_rejection(
    client: RegistryClient,
    response: requests.Response,
    session: BlobUploadSession,
    end: int,
    *,
    adopt_location: bool,
) -> BlobError | None:
    """Classify a PATCH (or bodied closing PUT 416) response, returning a reconcilable rejection or ``None``.

    A ``416`` yields today's "Offset mismatch" error and a ``202`` whose valid
    ``Range`` does not end at *end* yields "Registry reported an unexpected
    upload offset"; both are returned unraised so the caller can reconcile.
    A present ``Location`` on a ``202`` rotates *session* first; on a ``416``
    it does so only when *adopt_location* is true (recovery will follow), so
    a fail-fast ``416`` is raised unchanged. Every other failure raises
    immediately and is never reconciled.

    :raises AuthError: On 401.
    :raises BlobError: On other non-2xx statuses, a 2xx other than 202, a
        malformed ``Range`` or an unusable rotated ``Location``.
    """
    registry = client.config.registry
    if response.status_code == 416:
        if adopt_location:
            _rotate_upload_session(client, response, session)
        return BlobError(
            "Offset mismatch during chunked upload",
            registry_error_detail(response), status_code=416,
        )
    _raise_for_upload_error(response, registry, session_id=session.session_id)
    if response.status_code != 202:
        raise BlobError("Chunk upload requires HTTP 202", status_code=response.status_code)
    upload_range = response.headers.get("Range")
    reported_end = None if upload_range is None else _parse_upload_range(upload_range)
    # A present rotated URL must be usable; an absent one keeps the current URL.
    _rotate_upload_session(client, response, session)
    if reported_end is not None and reported_end != end:
        return BlobError("Registry reported an unexpected upload offset", status_code=202)
    return None


def _rotate_upload_session(
    client: RegistryClient, response: requests.Response, session: BlobUploadSession,
) -> None:
    """Adopt a present ``Location`` from *response* for *session*, keeping its origin trust.

    :raises BlobError: When the ``Location`` is unusable or names an untrusted origin.
    """
    new_location = response.headers.get("Location", "")
    if new_location:
        updated = _resolve_upload_session(
            client, response, new_location, current_origin=session.origin,
        )
        session.upload_path = updated.upload_path
        session.session_id = updated.session_id
        session.origin = updated.origin


def _exhausted(rejection: BlobError, recoveries: int) -> BlobError:
    """Return the budget-exhaustion error for *rejection* after *recoveries* reconciliations.

    Extends the rejection's own message (the ``416`` or mismatched-``Range``
    error) and keeps its status code and registry detail.
    """
    message = (
        "Offset mismatch during chunked upload" if rejection.status_code == 416
        else "Registry reported an unexpected upload offset"
    )
    detail = rejection.message.partition(" : ")[2] or None
    error = BlobError(
        f"{message} after {recoveries} offset recoveries", detail,
        status_code=rejection.status_code,
    )
    error.__cause__ = rejection
    return error


def _query_upload_offset(
    client: RegistryClient,
    repo: str,
    digest: str,
    report: PushReport,
    session: BlobUploadSession,
    cause: BlobError,
) -> int:
    """Ask the registry for the session's acknowledged offset; return the reported ``Range`` end.

    Sends a streamed ``GET <upload-url>`` (bypassing cached responses) to the
    session's origin and closes it after the headers. A present ``Location``
    rotates *session*. Transport exceptions propagate unchanged.

    :raises BlobError: "Upload status query failed during offset recovery"
        (with *cause* chained) unless the response is ``204`` with a valid
        ``Range``; or, from :func:`_rotate_upload_session`, when a present
        ``Location`` is unusable or names an untrusted origin.
    """
    with ClosingResponse(report.blob(digest, upload=True).send(
        registry_request, client, "get", session.upload_path, repository=repo, digest=digest,
        stream=True, **_origin_kwargs(session),
    )) as response:
        reported = response.headers.get("Range")
        reported_end = None
        if response.status_code == 204 and isinstance(reported, str):
            try:
                reported_end = _parse_upload_range(reported)
            except BlobError:
                reported_end = None
        if reported_end is None:
            logger.debug("Chunked upload offset reconciliation: fatal")
            raise BlobError(
                "Upload status query failed during offset recovery",
                status_code=response.status_code,
            ) from cause
        _rotate_upload_session(client, response, session)
    return reported_end


def _apply_reconciled_offset(acknowledged: int, confirmed: int, length: int) -> int:
    """Apply reconciliation rules R1–R4; return how many in-flight bytes were accepted.

    *acknowledged* is the registry's accepted byte count, *confirmed* the
    offset before the in-flight chunk and *length* its size. Returns *length*
    when the chunk was fully accepted (R1) or the accepted prefix to resend
    from (R2). Outcomes are logged at ``DEBUG`` without URLs or session IDs.

    :raises BlobError: When the offset regressed (R3) or exceeds the sent data (R4), status 204.
    """
    if acknowledged == confirmed + length:
        logger.debug("Chunked upload offset reconciliation: advanced")
        return length
    if confirmed <= acknowledged < confirmed + length:
        logger.debug("Chunked upload offset reconciliation: resent")
        return acknowledged - confirmed
    logger.debug("Chunked upload offset reconciliation: fatal")
    if acknowledged < confirmed:
        raise BlobError("Registry regressed acknowledged upload offset", status_code=204)
    raise BlobError("Registry reported an upload offset beyond sent data", status_code=204)


def _validate_max_offset_recoveries(value: int) -> None:
    """Reject a non-integer or out-of-range reconciliation budget before network access."""
    if (isinstance(value, bool) or not isinstance(value, int)
            or not 0 <= value <= _MAX_OFFSET_RECOVERIES):
        raise BlobError("Blob max_offset_recoveries must be an integer from 0 to 100")


def _validate_chunk_size(chunk_size: int) -> None:
    """Reject zero/negative/noninteger reads before network access or file creation."""
    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size <= 0:
        raise BlobError("Blob chunk_size must be a positive integer")


def _close_download_resource(
    resource: BinaryIO | requests.Response, *, failing: bool,
) -> None:
    """Preserve this transfer's failure, not an unrelated caller exception context."""
    try:
        resource.close()
    except (OSError, requests.exceptions.RequestException) as exc:
        if not failing:
            raise
        logger.error(
            "Download resource cleanup failed (%s); preserving the original error",
            type(exc).__name__,
        )


def _raise_for_blob_error(
    response: requests.Response,
    registry: str,
    repo: str,
    digest: str,
) -> None:
    """Raise on non-2xx responses for blob content-read and delete operations.

    Retain HTTP status/recognized OCI codes, not remote prose or resource selectors.
    Requests body-read failures retain their class with safe detail and no raw chain.

    * 401 → :class:`~regshape.libs.errors.AuthError`
    * 404 → :class:`~regshape.libs.errors.BlobError` "Blob not found"
    * 405 → :class:`~regshape.libs.errors.BlobError` "not supported"
    * other → :class:`~regshape.libs.errors.BlobError` generic

    :raises AuthError: On 401.
    :raises BlobError: On all other non-2xx status codes.
    """
    if 200 <= response.status_code < 300:
        return

    detail = registry_error_detail(response)

    if response.status_code == 401:
        raise AuthError(
            "Authentication failed",
            detail,
        )
    if response.status_code == 404:
        raise BlobError(
            "Blob not found",
            detail,
            status_code=404,
        )
    if response.status_code == 405:
        raise BlobError(
            "Operation not supported by this registry",
            detail,
            status_code=405,
        )
    raise BlobError(
        "Registry error during blob request",
        detail,
        status_code=response.status_code,
    )


def _raise_for_upload_error(
    response: requests.Response,
    registry: str,
    session_id: Optional[str],
) -> None:
    """Raise on non-2xx responses during a blob upload workflow.

    Used for POST (initiate), PATCH (chunks), and PUT (completing) stages.
    Retain status/recognized OCI codes, never remote prose or upload session IDs.

    * 401 → :class:`~regshape.libs.errors.AuthError`
    * 400 → :class:`~regshape.libs.errors.BlobError` "Invalid upload"
    * 404 → :class:`~regshape.libs.errors.BlobError` "Upload session not found"
    * 416 → :class:`~regshape.libs.errors.BlobError` "Offset mismatch"
    * other → :class:`~regshape.libs.errors.BlobError` generic

    :raises AuthError: On 401.
    :raises BlobError: On all other non-2xx status codes.
    """
    if 200 <= response.status_code < 300:
        return

    detail = registry_error_detail(response)

    if response.status_code == 401:
        raise AuthError(
            "Authentication failed",
            detail,
        )
    if response.status_code == 400:
        raise BlobError(
            "Invalid upload",
            detail,
            status_code=400,
        )
    if response.status_code == 404:
        raise BlobError(
            "Upload session not found",
            detail,
            status_code=404,
        )
    if response.status_code == 416:
        raise BlobError(
            "Offset mismatch during chunked upload",
            detail,
            status_code=416,
        )
    raise BlobError(
        "Registry error during blob upload",
        detail,
        status_code=response.status_code,
    )
