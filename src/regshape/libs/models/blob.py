#!/usr/bin/env python3

"""
:mod:`regshape.libs.models.blob` - OCI blob metadata, results and upload sessions
==================================================================================

.. module:: regshape.libs.models.blob
   :platform: Unix, Windows
   :synopsis: Dataclasses for OCI blob metadata, completed upload/mount results
              and in-progress upload state.

.. moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

from regshape.libs.errors import BlobError

# Matches "sha256:<hex>" or "sha512:<hex>"
_DIGEST_RE = re.compile(r"^(sha256|sha512):[a-f0-9]+$")


@dataclass
class BlobInfo:
    """Metadata for an existing OCI blob.

    HEAD and legacy GET derive metadata from response headers. Verified pooled
    downloads instead report the requested verified digest and consumed entity
    size. There is no JSON body to parse.

    :param digest: SHA-256 (or SHA-512) content digest, taken from the
        ``Docker-Content-Digest`` response header or verified requested address.
        Must match
        ``(sha256|sha512):[a-f0-9]+``.
    :param content_type: MIME type of the blob, taken from ``Content-Type``.
        Must be a non-empty string.
    :param size: Consumed entity bytes for verified pooled downloads; otherwise
        ``Content-Length``, defaulting to ``0`` when absent, non-numeric or negative. Must
        be ``>= 0``.
    """

    digest: str
    content_type: str
    size: int

    def __post_init__(self) -> None:
        if not _DIGEST_RE.match(self.digest):
            raise ValueError(
                f"BlobInfo.digest must match '(sha256|sha512):[a-f0-9]+', "
                f"got {self.digest!r}"
            )
        if not self.content_type:
            raise ValueError("BlobInfo.content_type must not be empty")
        if self.size < 0:
            raise ValueError(
                f"BlobInfo.size must be >= 0, got {self.size}"
            )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def to_dict(self) -> dict:
        """Serialize to a plain dict.

        :returns: Dict with ``"digest"``, ``"content_type"``, and ``"size"``
            keys.
        """
        return {
            "digest": self.digest,
            "content_type": self.content_type,
            "size": self.size,
        }


@dataclass(frozen=True)
class BlobUploadResult:
    """Completed upload metadata, available only after successful commit.

    :param digest: Registry-confirmed digest, or requested digest if omitted.
    :param size: Logical payload bytes sent in the successful attempt, excluding
        replayed bytes, probes and upload-protocol overhead.
    :param location: Final registry Location header verbatim, or canonical blob
        path when that header is absent or empty.
    """

    digest: str
    size: int
    location: str

    def to_dict(self) -> dict[str, str | int]:
        """Return the existing upload JSON shape: digest, size and location."""
        return {"digest": self.digest, "size": self.size, "location": self.location}


@dataclass(frozen=True)
class BlobMountResult:
    """Successful cross-repository mount metadata; no payload size is inferred.

    :param digest: Registry-confirmed digest, or requested digest if omitted.
    :param location: Registry Location header verbatim, or canonical blob path
        when that header is absent or empty.

    ``status`` is always ``"mounted"``. A mount sends no payload and the registry
    response does not establish the blob's content size.
    """

    digest: str
    location: str
    status: str = field(default="mounted", init=False)

    def to_dict(self) -> dict[str, str]:
        """Return the existing mount JSON shape without adding a size field."""
        return {"digest": self.digest, "status": self.status, "location": self.location}


@dataclass
class BlobUploadSession:
    """State for an in-progress OCI blob upload.

    Derived from the ``Location`` header returned by the initiating
    ``POST /v2/<name>/blobs/uploads/`` call.  Used internally by
    :func:`~regshape.libs.blobs.operations.upload_blob` and
    :func:`~regshape.libs.blobs.operations.upload_blob_chunked`
    to track the upload path and byte offset across the multi-step
    POST → (PATCH*) → PUT call sequence.

    :param upload_path: Path (and optional preserved query string) derived
        from the ``Location`` header, e.g.
        ``"/v2/repo/blobs/uploads/abc-123"`` or
        ``"/v2/repo/blobs/uploads/abc-123?_state=tok"``.
        Many registries embed required state tokens in the query component;
        the full path+query is preserved so that subsequent PATCH and PUT
        calls carry those tokens unchanged.  The ``digest`` query parameter
        is *appended* rather than replacing the existing query.
    :param session_id: UUID at the end of the path component of
        *upload_path*; the final non-empty path segment before any ``?``.
    :param offset: Current byte offset into the upload. Starts at ``0`` and
        is advanced by the domain layer after each successful PATCH.
    :param origin: ``None`` (the default) when requests go to the registry
        origin; otherwise the normalized ``scheme://host[:port]`` origin of a
        delegated upload host, with no path, query or userinfo. Requests are
        then sent to ``origin + upload_path``. Set only by :meth:`resolve`, for
        this session only.
    """

    upload_path: str
    session_id: str
    offset: int = field(default=0)
    origin: str | None = field(default=None)

    def __post_init__(self) -> None:
        if not self.upload_path or not self.upload_path.startswith("/"):
            raise ValueError(
                "BlobUploadSession.upload_path must be a non-empty string "
                f"starting with '/', got {self.upload_path!r}"
            )
        if not self.session_id:
            raise ValueError(
                "BlobUploadSession.session_id must not be empty"
            )
        if self.offset < 0:
            raise ValueError(
                f"BlobUploadSession.offset must be >= 0, got {self.offset}"
            )
        if self.origin is not None:
            from regshape.libs.transport.urls import normalized_origin

            try:
                valid = normalized_origin(self.origin) == self.origin
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(
                    "BlobUploadSession.origin must be a normalized scheme://host[:port] origin"
                )

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    @classmethod
    def from_location(cls, location: str) -> "BlobUploadSession":
        """Parse a ``Location`` header value into an upload session.

        Accepts both absolute URLs and relative paths::

            https://registry.example.com/v2/repo/blobs/uploads/abc-123?_state=tok
            /v2/repo/blobs/uploads/abc-123?_state=tok

        ``urllib.parse.urlparse`` is used to separate the scheme/host from
        the path and query so that the stored :attr:`upload_path` is always
        a scheme-less ``/v2/...`` path (with any query string preserved).
        Registries commonly embed required state tokens in the query
        component; stripping them would break subsequent PATCH/PUT calls.

        :param location: Raw ``Location`` header value from a POST response.
        :returns: A :class:`BlobUploadSession` with ``offset=0``.
        :raises BlobError: If *location* is empty, the parsed path does not
            start with ``/v2/``, or the path is too shallow to contain a
            session ID segment.
        """
        if not location:
            raise BlobError(
                "Failed to parse upload session from Location header",
                "Location header is empty",
            )
        parsed = urlparse(location)
        path = parsed.path
        if not path.startswith("/v2/"):
            raise BlobError(
                "Failed to parse upload session from Location header",
                f"expected path starting with '/v2/', got {path!r}",
            )
        # The session ID is the last non-empty path segment (before any query).
        # Require at least three non-empty segments (e.g. 'v2', 'repo', 'uuid')
        # so that bare '/v2/' or '/v2/x' are rejected.
        parts = [p for p in path.split("/") if p]
        if len(parts) < 3:
            raise BlobError(
                "Failed to parse upload session from Location header",
                f"upload path is too short to contain a session ID: {path!r}",
            )
        segment = parts[-1]
        clean_path = parsed.path.rstrip("/")
        upload_url = clean_path + ("?" + parsed.query if parsed.query else "")
        return cls(upload_path=upload_url, session_id=segment)

    @classmethod
    def resolve(
        cls,
        location: str,
        *,
        response_url: str,
        registry_base_url: str,
        insecure: bool,
        current_origin: str | None = None,
        status_code: int | None = None,
    ) -> "BlobUploadSession":
        """Resolve an upload ``Location`` into a session, recording any delegated origin.

        Only a trusted response can establish where the upload continues:

        * **Trust check:** the origin of *response_url* (the final URL after
          redirects) must be the registry origin or *current_origin*.
        * **Resolution:** *location* is resolved against *response_url*
          (RFC 3986 section 5).
        * **Registry hostname:** a result on the registry's hostname
          (case-insensitive) keeps ``origin=None`` and accepts any non-empty
          path, even when scheme or port differ.
        * **Other hostname:** ``origin`` is recorded. It must use ``https``
          unless *insecure*, and may not differ from an already delegated
          *current_origin*.

        The session-ID segment must be non-empty in every case. Origin errors
        name only the screened ``scheme://host[:port]`` of the rejected URL.

        :param location: Raw ``Location`` header value.
        :param response_url: Final URL of the response carrying *location*.
        :param registry_base_url: Configured registry base URL.
        :param insecure: Whether plain-HTTP cross-origin locations are allowed.
        :param current_origin: The session's current delegated origin, if any.
        :param status_code: Response status recorded on raised errors.
        :returns: A :class:`BlobUploadSession` with ``offset=0``.
        :raises BlobError: For an empty or unparsable location, an untrusted
            response or location origin, or an insecure cross-origin location.
        """
        from urllib.parse import urlsplit

        from regshape.libs.transport.urls import (
            _resolve_reference,
            _screened,
            _url_origin,
            normalized_origin,
            origin_suffix,
        )

        def untrusted(url: object, message: str = "Upload Location changed to an untrusted origin") -> BlobError:
            """Build an origin error naming only the screened origin of *url*."""
            return BlobError(message + origin_suffix(url), status_code=status_code)

        try:
            response_origin = normalized_origin(response_url)
            registry_origin = normalized_origin(registry_base_url)
        except ValueError:
            raise untrusted(response_url) from None
        if response_origin not in (registry_origin, current_origin):
            raise untrusted(response_url)
        if not location:
            raise BlobError(
                "Failed to parse upload session from Location header",
                "Location header is empty", status_code=status_code,
            )
        if not _screened(location):
            raise BlobError(
                "Failed to parse upload session from Location header",
                "Location header contains invalid characters", status_code=status_code,
            )
        try:
            resolved = _resolve_reference(response_url, location)
        except ValueError:
            # Parser errors can echo the authority (including userinfo); never surface them.
            raise untrusted(location) from None
        try:
            _url_origin(resolved)
        except ValueError:
            raise untrusted(resolved) from None
        parts = urlsplit(resolved)
        origin = None
        if parts.hostname.lower() != urlsplit(registry_base_url).hostname.lower():
            if parts.scheme != "https" and not insecure:
                raise untrusted(resolved, "Insecure cross-origin upload Location")
            origin = normalized_origin(resolved)
            if current_origin is not None and origin != current_origin:
                raise untrusted(resolved)
        path = parts.path.rstrip("/")
        segments = [segment for segment in path.split("/") if segment]
        if not segments:
            raise BlobError(
                "Failed to parse upload session from Location header",
                "upload path has no session ID", status_code=status_code,
            )
        upload_path = path + ("?" + parts.query if parts.query else "")
        return cls(upload_path=upload_path, session_id=segments[-1], origin=origin)
