#!/usr/bin/env python3

"""
:mod:`regshape.libs.manifests.operations` - OCI manifest operations
====================================================================

.. module:: regshape.libs.manifests.operations
   :platform: Unix, Windows
   :synopsis: Library-level functions for GET, HEAD, PUT, and DELETE
              manifest operations against OCI Distribution-compliant
              registries.

.. moduleauthor:: ToddySM <toddysm@gmail.com>

Each function accepts a :class:`~regshape.libs.transport.RegistryClient`
instance that is already initialised with the target registry, credentials,
and transport settings.  The functions are intentionally free of Click/CLI
concerns — error reporting (``sys.exit``, ``click.echo``) is the caller's
responsibility.
Report-only digest evidence is evaluated only in an active report scope;
disabled reporting does not add validation warnings to permissive calls.
"""

import hashlib
import json

import requests

from regshape.libs._http import ClosingResponse, download_total
from regshape.libs._pull_report import PullReport, known_digest
from regshape.libs._push_report import PushReport
from regshape.libs.decorators.request_report import current_report_scope
from regshape.libs.decorators.timing import track_time
from regshape.libs.errors import AuthError, ManifestError, ReferenceValidationError
from regshape.libs._http import registry_error_detail
from regshape.libs.models.mediatype import (
    ALL_MANIFEST_MEDIA_TYPES,
    INDEX_MEDIA_TYPES,
    MANIFEST_MEDIA_TYPES,
    OCI_IMAGE_MANIFEST,
)
from regshape.libs.progress import (
    ManifestKind,
    ManifestPhase,
    ManifestProgressCallback,
    _ManifestProgress,
)
from regshape.libs.refs import format_ref, is_digest, validate_digest
from regshape.libs.transport import RegistryClient
from regshape.libs.transport.observation import registry_request

_MANIFEST_CHUNK_SIZE = 64 * 1024
DEFAULT_MANIFEST_ACCEPT = ",".join(sorted(ALL_MANIFEST_MEDIA_TYPES))


class _BufferedManifestText(requests.Response):
    """Reuse Requests' text decoder over collected bytes without owning a network response."""

    def __init__(self, payload: bytes, encoding: str | None) -> None:
        """Borrow the payload and charset; inherited text handles detection and fallback."""
        super().__init__()
        self._payload = payload
        self.encoding = encoding

    @property
    def content(self) -> bytes:
        """Expose the collected payload to Requests' public text/apparent-encoding properties."""
        return self._payload


def _manifest_kind(content_type: str) -> ManifestKind:
    """Classify advertised media types without parsing or validating the response body."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type in INDEX_MEDIA_TYPES:
        return ManifestKind.INDEX
    if media_type in MANIFEST_MEDIA_TYPES:
        return ManifestKind.MANIFEST
    return ManifestKind.UNKNOWN


def _pinned_digest(reference: str, strict: bool) -> str | None:
    """Return the digest a strict read must honor, or ``None`` when nothing is pinned.

    :raises ReferenceValidationError: If a strict digest reference is malformed
        or uses an unsupported algorithm, and so could not be verified.
    """
    return validate_digest(reference) if strict and is_digest(reference) else None


# ===========================================================================
# Public domain operations
# ===========================================================================


@track_time
def get_manifest(
    client: RegistryClient,
    repo: str,
    reference: str,
    accept: str | None = None,
    *,
    progress_callback: ManifestProgressCallback | None = None,
    strict: bool = True,
) -> tuple[str, str, str]:
    """Fetch the manifest for *repo*/*reference*.

    Issues a GET request to ``/v2/{repo}/manifests/{reference}``.  The
    401→auth→retry cycle is handled transparently by *client*. When *reference*
    is a digest, the received bytes must match it.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name (e.g. ``myrepo/myimage``).
    :param reference: Tag or digest (e.g. ``latest`` or
                      ``sha256:abc...``).
    :param accept: ``Accept`` header override, sent verbatim (including empty
        strings). Omitted/``None`` uses :data:`DEFAULT_MANIFEST_ACCEPT`.
    :param progress_callback: Optional synchronous byte observer. Enables streaming
        in 64 KiB reads; RECEIVED follows strict digest verification, decoding and
        response cleanup, but not model validation or caller output. Omission
        retains buffered decoding.
    :param strict: Validate a digest reference before HTTP and verify the received
        content against it. ``False`` returns the response unverified, for
        deliberate conformance testing. Tag references are unaffected.
    :returns: ``(body_str, content_type, digest)`` with unchanged Requests text
        decoding and empty strings for absent headers. The complete result is
        buffered in memory even when byte observations are enabled.
    :raises AuthError: On authentication failure.
    :raises ManifestError: On a non-2xx registry response, or when content does
        not match a digest reference.
    :raises ReferenceValidationError: If a strict digest reference is malformed.
    :raises requests.exceptions.RequestException: On transport errors.
    :raises TypeError: If the supplied observer is not callable.

    Observer and cleanup exceptions propagate unchanged. The owned response is
    closed on every path; secondary cleanup/notification failures never replace
    an active error. Length metadata and the returned digest header are advisory,
    not an integrity guarantee.
    Opt-in request reporting resolves advertised kind/digest without claiming
    verification or making an additional registry request.
    """
    if accept is None:
        accept = DEFAULT_MANIFEST_ACCEPT
    pinned = _pinned_digest(reference, strict)
    path = f"/v2/{repo}/manifests/{reference}"
    with PullReport("manifest get", client, repo, reference) as report, _ManifestProgress(progress_callback) as progress:
        stream_options = {"stream": True} if progress_callback is not None else {}
        with ClosingResponse(registry_request(
            client, "get", path, repository=repo, reference=reference,
            digest=known_digest(reference) if current_report_scope() is not None else None,
            headers={"Accept": accept}, **stream_options,
        )) as response:
            _raise_for_manifest_error(response, client.config.registry, repo, reference)
            content_type = response.headers.get("Content-Type", "")
            digest = response.headers.get("Docker-Content-Digest", "")
            report.manifest(content_type, digest)
            if progress_callback is None:
                _verify_content(pinned, response)
                body = response.text
            else:
                progress.kind = _manifest_kind(content_type)
                progress.total_bytes = download_total(response.headers)
                progress.emit(ManifestPhase.TRANSFERRING)
                chunks: list[bytes] = []
                for chunk in response.iter_content(chunk_size=_MANIFEST_CHUNK_SIZE):
                    if chunk:
                        chunks.append(chunk)
                        progress.advance(len(chunk))
                progress.finish_body()
                payload = b"".join(chunks)
                chunks.clear()
                buffered = _BufferedManifestText(payload, response.encoding)
                _verify_content(pinned, buffered)
                body = buffered.text
        progress.emit(ManifestPhase.RECEIVED)
        return body, content_type, digest


@track_time
def head_manifest(
    client: RegistryClient,
    repo: str,
    reference: str,
    accept: str | None = None,
    *,
    strict: bool = True,
) -> tuple[str, str, int]:
    """Return metadata for *repo*/*reference* without downloading the body.

    Issues a HEAD request to ``/v2/{repo}/manifests/{reference}``. There is no
    content to verify, so a digest reference is only compared with the digest the
    registry reports.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param reference: Tag or digest.
    :param accept: ``Accept`` header override, sent verbatim (including empty
        strings). Omitted/``None`` uses :data:`DEFAULT_MANIFEST_ACCEPT`.
    :param strict: Validate a digest reference before HTTP and reject a different
        reported digest, including one with another algorithm. ``False`` returns
        the reported value unchecked, for deliberate conformance testing.
    :returns: ``(digest, media_type, size)``. For a strict digest reference the
        digest is the requested one, including when the registry reports none.
    :raises AuthError: On authentication failure.
    :raises ManifestError: On a non-2xx registry response, or when the registry
        reports a digest other than the requested one.
    :raises ReferenceValidationError: If a strict digest reference is malformed.
    :raises requests.exceptions.RequestException: On transport errors.
    """
    if accept is None:
        accept = DEFAULT_MANIFEST_ACCEPT
    pinned = _pinned_digest(reference, strict)
    path = f"/v2/{repo}/manifests/{reference}"
    response = registry_request(
        client, "head", path, repository=repo, reference=reference,
        digest=known_digest(reference) if current_report_scope() is not None else None,
        headers={"Accept": accept},
    )
    _raise_for_manifest_error(response, client.config.registry, repo, reference)
    digest = response.headers.get("Docker-Content-Digest", "")
    if pinned is not None:
        if digest.strip() and digest.strip() != pinned:
            raise ManifestError(
                "Registry reported a different manifest digest",
                "use 'manifest get' to verify the content",
            )
        digest = pinned
    media_type = response.headers.get("Content-Type", "")
    try:
        size = int(response.headers.get("Content-Length", "0"))
    except ValueError:
        size = 0
    return digest, media_type, size


@track_time
def resolve_digest(
    client: RegistryClient,
    repo: str,
    reference: str,
    *,
    accept: str | None = None,
) -> str:
    """Resolve a parsed final reference token to a manifest digest.

    Digest-shaped tokens pass through unchanged without HTTP or validation;
    callers wanting strict supported-digest validation can use
    :func:`~regshape.libs.refs.validate_digest`. Tags require one manifest HEAD.
    A nonblank response digest is returned verbatim, not normalized/verified.

    :param client: Caller-owned transport client for the target registry.
    :param repo: Repository name, separate from the registry and reference.
    :param reference: Parsed tag or digest token, not a complete artifact reference.
    :param accept: Verbatim HEAD negotiation override. Omitted/``None`` uses
        :data:`DEFAULT_MANIFEST_ACCEPT` through :func:`head_manifest`.
    :returns: The original digest-shaped token or nonblank registry digest header.
    :raises ManifestError: On registry errors or a missing/blank digest header.
    :raises AuthError: On authentication failure.
    :raises requests.exceptions.RequestException: On transport errors.
    """
    if is_digest(reference):
        return reference
    digest, _, _ = head_manifest(
        client=client, repo=repo, reference=reference, accept=accept,
    )
    if not digest.strip():
        raise ManifestError(
            f"Cannot resolve tag {reference!r}",
            "HEAD response is missing Docker-Content-Digest",
        )
    return digest


@track_time
def push_manifest(
    client: RegistryClient,
    repo: str,
    reference: str,
    body: bytes,
    content_type: str | None = None,
    *,
    expected_digest: str | None = None,
) -> str:
    """Push a manifest to *repo* as *reference*.

    Issues a PUT request to ``/v2/{repo}/manifests/{reference}``.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param reference: Tag or digest to create/overwrite.
    :param body: Raw manifest JSON bytes.
    :param content_type: Header override, sent verbatim (including empty
        strings). Omitted/``None`` uses the JSON object's ``mediaType`` field,
        falling back to ``OCI_IMAGE_MANIFEST`` for a missing field, non-object
        JSON or undecodable/invalid JSON. The body bytes are never rewritten.
    :param expected_digest: Optional strict SHA-256/SHA-512 payload identity.
        When supplied, verify bytes before sending, require 201 Created, and
        verify any reported digest (including a different supported algorithm).
        A digest reference is independently verified against the same bytes.
        The final response must identify a prepared PUT carrying those exact
        bytes; method/body-changing redirects or missing request evidence fail.
    :returns: The reported header for legacy callers; with expected_digest,
        the locally verified expected identity, including when no header exists.
    :raises AuthError: On authentication failure.
    :raises ManifestError: On registry errors or strict acknowledgement mismatch.
    :raises ValueError: On malformed strict-mode inputs, before network effects.
    :raises requests.exceptions.RequestException: On transport errors.

    Owns/closes every acquired response. A secondary close failure never replaces
    an active error. Omitting expected_digest retains legacy 2xx/header behavior.
    Opt-in reporting identifies submitted bytes, preserves separate alias PUTs,
    and counts only a 201 PUT carrying that payload with consistent digest
    evidence as acknowledged. Report-only header verification never tightens
    legacy returns/errors. Its precomputed payload identity also supplies URL
    evidence for storage redirects without requiring strict mode. It never
    probes or rolls back a lost publication.
    """
    from regshape.libs.manifests.download import _digest_algorithm, _validate_inputs

    with PushReport(
        "manifest put", destination=lambda: format_ref(client.config.registry, repo, reference),
    ) as report:
        if content_type is None:
            try:
                obj = json.loads(body)
            except (json.JSONDecodeError, UnicodeDecodeError):
                content_type = OCI_IMAGE_MANIFEST
            else:
                content_type = (
                    obj.get("mediaType", OCI_IMAGE_MANIFEST)
                    if isinstance(obj, dict) else OCI_IMAGE_MANIFEST
                )

        if expected_digest is not None:
            requested = _validate_inputs(repo, reference, content_type, expected_digest, None, max(1, len(body)))
            for digest in (expected_digest, requested):
                if digest is not None:
                    algorithm = _digest_algorithm(digest)
                    if f"{algorithm}:{hashlib.new(algorithm, body).hexdigest()}" != digest:
                        raise ManifestError("Submitted manifest does not match expected/requested digest")
        path = f"/v2/{repo}/manifests/{reference}"
        identity, binding = report.manifest(
            body, reference, content_type, registry=client.config.registry,
            repo=repo, expected_digest=expected_digest,
        )
        with ClosingResponse(binding.send(
            registry_request, client, "put", path, repository=repo, reference=reference,
            digest=(
                expected_digest or known_digest(reference) or identity
                if current_report_scope() is not None else None
            ),
            headers={"Content-Type": content_type}, data=body,
        )) as response:
            _raise_for_manifest_error(response, client.config.registry, repo, reference)
            reported = response.headers.get("Docker-Content-Digest", "")
            prepared = response.request if expected_digest is not None or report.scope is not None else None
            exact = prepared is not None and prepared.method == "PUT" and prepared.body == body
            if expected_digest is not None:
                if response.status_code != 201:
                    raise ManifestError("Manifest publication requires HTTP 201 Created")
                if not exact:
                    raise ManifestError(
                        "Manifest acknowledgement does not identify a PUT with the verified payload",
                        "a redirect may have changed the method or removed the body",
                    )
                if "Docker-Content-Digest" in response.headers:
                    try:
                        algorithm = _digest_algorithm(reported)
                    except ValueError as error:
                        raise ManifestError("Registry reported an invalid manifest digest") from error
                    if f"{algorithm}:{hashlib.new(algorithm, body).hexdigest()}" != reported:
                        raise ManifestError("Registry reported a digest different from the submitted manifest")
            if response.status_code == 201 and exact and identity is not None:
                acknowledged = (
                    expected_digest is not None or reported == identity
                    or "Docker-Content-Digest" not in response.headers
                )
                if not acknowledged and known_digest(reported) is not None:
                    algorithm = _digest_algorithm(reported)
                    acknowledged = f"{algorithm}:{hashlib.new(algorithm, body).hexdigest()}" == reported
                if acknowledged:
                    report.acknowledge(identity, len(body))
            return reported if expected_digest is None else expected_digest


@track_time
def delete_manifest(
    client: RegistryClient,
    repo: str,
    digest: str,
    *,
    strict: bool = True,
) -> None:
    """Delete the manifest identified by *digest* from *repo*.

    Issues a DELETE request to ``/v2/{repo}/manifests/{digest}``. Per the OCI
    Distribution Spec, every tag pointing to the manifest stops resolving. Use
    :func:`~regshape.libs.tags.delete_tag` to delete by tag.

    :param client: Authenticated transport client for the target registry.
    :param repo: Repository name.
    :param digest: Complete lowercase SHA-256 or SHA-512 manifest digest.
    :param strict: Validate the digest before HTTP by default. ``False`` sends
        the supplied value verbatim for deliberate registry-conformance tests.
    :raises ReferenceValidationError: On an invalid digest when strict is enabled.
    :raises AuthError: On authentication failure.
    :raises ManifestError: On a non-2xx registry response.
    :raises requests.exceptions.RequestException: On transport errors.
    """
    if strict:
        validate_manifest_digest(digest)
    path = f"/v2/{repo}/manifests/{digest}"
    response = registry_request(
        client, "delete", path, repository=repo, reference=digest,
        digest=known_digest(digest) if current_report_scope() is not None else None,
    )
    _raise_for_manifest_error(response, client.config.registry, repo, digest)


def validate_manifest_digest(digest: str) -> str:
    """Validate a manifest-delete target without transport or credential access.

    :param digest: Parsed manifest digest; tags and invalid digests are rejected.
    :returns: The complete, supported digest unchanged.
    :raises ReferenceValidationError: If shared digest validation fails, with
        the manifest-delete usage message retained for CLI compatibility.
    """
    try:
        return validate_digest(digest)
    except ReferenceValidationError as exc:
        raise ReferenceValidationError(
            "manifest delete requires a digest reference (@sha256:...); "
            "use 'tag delete' to delete a tag"
        ) from exc


def _verify_content(pinned: str | None, response: requests.Response) -> None:
    """Require received entity bytes to match a pinned digest; do nothing without one.

    :raises ManifestError: On a mismatch, without echoing content or digests.
    """
    if pinned is None:
        return
    algorithm = pinned.partition(":")[0]
    if f"{algorithm}:{hashlib.new(algorithm, response.content).hexdigest()}" != pinned:
        raise ManifestError(
            "Manifest digest verification failed", "the registry returned other content; do not use it",
        )


# ===========================================================================
# Private error helper
# ===========================================================================


def _raise_for_manifest_error(
    response: requests.Response,
    registry: str,
    repo: str,
    reference: str,
) -> None:
    """Raise on non-2xx responses.

    Maps HTTP status codes to :class:`~regshape.libs.errors.ManifestError`
    or :class:`~regshape.libs.errors.AuthError` with fixed classification,
    HTTP status and a recognized OCI code. Remote messages/details are omitted.

    Read error payloads before tolerant parsing so framing/read failures retain
    their exception class/precedence instead of becoming malformed error JSON.
    Raw Requests detail and chains are not retained.

    :raises AuthError: For 401.
    :raises ManifestError: For all other non-2xx status codes.
    :raises requests.exceptions.RequestException: If the error body cannot be read.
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
        raise ManifestError(
            "Manifest not found",
            detail,
        )
    raise ManifestError(
        "Registry error during manifest request",
        detail,
    )
