"""Serve a strict loopback OCI registry for chunked-upload conformance tests.

The registry validates every upload request the way a conformant server may:
``Content-Range`` must be ``<start>-<end>`` with inclusive bounds that continue
the session's offset, chunk bodies must be ``application/octet-stream`` and the
closing ``PUT`` digest must match the received bytes. Violations are recorded
and answered with an error status so the client under test fails loudly.
Only an ephemeral ``127.0.0.1`` listener is used; no credentials are involved.
"""

import hashlib
import itertools
import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import TracebackType
from urllib.parse import parse_qs, urlsplit

from regshape.libs.transport import RegistryClient, TransportConfig

_CONTENT_RANGE = re.compile(r"[0-9]{1,19}-[0-9]{1,19}")

# A hook returns None to keep the strict default, or (status, headers, accept).
# ``accept`` is True/False to append the whole chunk or nothing, or an int
# (not bool) to append only that many leading bytes.
PatchHook = Callable[["UploadSession", int, int, int], "tuple[int, dict[str, str], bool | int] | None"]
PostHook = Callable[[], "tuple[int, dict[str, str]] | None"]
# A bodied-PUT hook receives the session and inclusive bounds and returns None
# to commit normally, or (status, headers, accept) to answer without closing.
PutHook = Callable[["UploadSession", int, int], "tuple[int, dict[str, str], bool | int] | None"]
# A status hook returns None for the default 204 + Range, or (status, headers).
StatusHook = Callable[["UploadSession"], "tuple[int, dict[str, str]] | None"]


def _sha256(raw: bytes) -> str:
    """Return the OCI ``sha256:`` digest of *raw*."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


@dataclass
class UploadSession:
    """Track one upload session's received bytes, rotation counter and live URL state.

    ``state`` is the ``_state`` query value of the most recently issued
    ``Location``; when set, requests carrying any other value are rejected as
    stale. ``None`` (the default) accepts any query.
    """

    session_id: str
    data: bytearray = field(default_factory=bytearray)
    rotation: int = 0
    state: str | None = None


@dataclass
class ObservedRequest:
    """Record one parsed request without credentials or bodies."""

    method: str
    path: str
    headers: dict[str, str]
    body_length: int


class StrictUploadRegistry:
    """Own a strict loopback registry whose upload handling can be scripted per test.

    :param min_chunk_length: Raw ``OCI-Chunk-Min-Length`` value returned on
        ``POST``; ``None`` omits the header.
    :param report_range: Return ``Range: 0-<offset-1>`` on accepted chunks.
    :param rotate_location: Return a rotated ``Location`` on each accepted chunk.
    :param on_post: Optional override for the initiation response.
    :param on_patch: Optional override receiving the session, chunk index and
        inclusive bounds, evaluated after strict validation passes.
    :param on_status: Optional override for the upload status ``GET``, which
        otherwise answers ``204`` with ``Range: 0-<offset-1>`` (``0-0`` for an
        empty session, as ``distribution`` does) and the current ``Location``.
    :param on_put: Optional override for a closing ``PUT`` carrying a chunk, evaluated
        after strict validation; ``accept`` works as for *on_patch* and the
        session stays open.

    ``violations`` lists every strictness failure; conformant clients leave it
    empty. Instances are single-use context managers.
    """

    def __init__(
        self,
        *,
        min_chunk_length: str | None = None,
        report_range: bool = True,
        rotate_location: bool = True,
        on_post: PostHook | None = None,
        on_patch: PatchHook | None = None,
        on_status: StatusHook | None = None,
        on_put: PutHook | None = None,
    ) -> None:
        """Retain the scripted behavior without binding a socket."""
        self.min_chunk_length = min_chunk_length
        self.report_range = report_range
        self.rotate_location = rotate_location
        self.on_post = on_post
        self.on_patch = on_patch
        self.on_status = on_status
        self.on_put = on_put
        self.lock = threading.Lock()
        self.sessions: dict[str, UploadSession] = {}
        self.blobs: dict[str, bytes] = {}
        self.manifests: dict[str, bytes] = {}
        self.requests: list[ObservedRequest] = []
        self.violations: list[str] = []
        self.chunks: list[tuple[int, int]] = []
        self.patch_count = 0
        self._session_ids = itertools.count(1)

    def __enter__(self) -> "StrictUploadRegistry":  # noqa: PYI034 - Python 3.10 has no typing.Self.
        """Start the listener thread and expose ``registry`` as ``127.0.0.1:<port>``."""
        owner = self

        class Handler(BaseHTTPRequestHandler):
            """Dispatch strict upload, blob and manifest requests to the owner."""

            protocol_version = "HTTP/1.1"

            def log_message(self, _format: str, *_args: object) -> None:
                """Suppress access logs; observations are asserted explicitly."""

            def _body(self) -> bytes:
                """Read exactly the declared request body."""
                raw = self.rfile.read(int(self.headers.get("Content-Length", "0") or 0))
                with owner.lock:
                    owner.requests.append(ObservedRequest(
                        self.command, self.path,
                        {name: value for name, value in self.headers.items()
                         if name.lower() != "authorization"},
                        len(raw),
                    ))
                return raw

            def _respond(self, status: int, headers: dict[str, str] | None = None,
                         raw: bytes = b"") -> None:
                """Write a framed response; HEAD responses omit the body."""
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                for name, value in (headers or {}).items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)

            def _reject(self, status: int, reason: str) -> None:
                """Record a strictness violation and answer with an OCI error body."""
                with owner.lock:
                    owner.violations.append(reason)
                self._respond(status, {"Content-Type": "application/json"},
                              json.dumps({"errors": [{"code": "BLOB_UPLOAD_INVALID"}]}).encode())

            def _session(self, target: str) -> UploadSession | None:
                """Return the session addressed by an upload URL, or ``None`` if unknown or stale.

                A request whose ``_state`` differs from the last issued
                ``Location`` is recorded as a violation and treated as unknown.
                """
                parsed = urlsplit(target)
                session = owner.sessions.get(parsed.path.rsplit("/", 1)[-1])
                if session is not None and session.state is not None:
                    if parse_qs(parsed.query).get("_state", [None])[0] != session.state:
                        with owner.lock:
                            owner.violations.append("request to a stale upload URL")
                        return None
                return session

            def _location(self, session: UploadSession) -> str:
                """Build and record the session's current (optionally rotated) relative Location."""
                session.state = str(session.rotation) if owner.rotate_location else None
                suffix = f"?_state={session.state}" if session.state is not None else ""
                return f"/v2/repo/blobs/uploads/{session.session_id}{suffix}"

            def do_GET(self) -> None:
                """Answer the API base probe, upload status queries and stored blob reads."""
                self._body()
                path = urlsplit(self.path).path
                if path == "/v2/":
                    return self._respond(200)
                if "/blobs/uploads/" in path:
                    session = self._session(self.path)
                    if session is None:
                        return self._reject(404, "status query to unknown session")
                    override = owner.on_status(session) if owner.on_status else None
                    if override is not None:
                        return self._respond(*override)
                    return self._respond(204, {
                        "Range": f"0-{max(len(session.data) - 1, 0)}",
                        "Location": self._location(session),
                    })
                raw = owner.blobs.get(path.rsplit("/", 1)[-1])
                return self._respond(200 if raw is not None else 404, raw=raw or b"")

            def do_HEAD(self) -> None:
                """Report whether a blob or manifest already exists."""
                self._body()
                reference = urlsplit(self.path).path.rsplit("/", 1)[-1]
                raw = owner.blobs.get(reference)
                if raw is None:
                    raw = owner.manifests.get(reference)
                headers = {"Docker-Content-Digest": _sha256(raw)} if raw is not None else None
                # _respond derives Content-Length from raw and omits the body for HEAD.
                self._respond(200 if raw is not None else 404, headers, raw=raw or b"")

            def do_POST(self) -> None:
                """Create an upload session, validating the empty initiation body."""
                raw = self._body()
                if raw or self.headers.get("Content-Length") != "0":
                    return self._reject(400, "POST without Content-Length: 0")
                override = owner.on_post() if owner.on_post else None
                if override is not None:
                    return self._respond(*override)
                with owner.lock:
                    session = UploadSession(str(next(owner._session_ids)))
                    owner.sessions[session.session_id] = session
                headers = {"Location": self._location(session)}
                if owner.min_chunk_length is not None:
                    headers["OCI-Chunk-Min-Length"] = owner.min_chunk_length
                self._respond(202, headers)

            def do_PATCH(self) -> None:
                """Append one strictly validated, in-order octet-stream chunk."""
                raw = self._body()
                session = self._session(self.path)
                if session is None:
                    return self._reject(404, "PATCH to unknown session")
                content_range = self.headers.get("Content-Range", "")
                if not _CONTENT_RANGE.fullmatch(content_range):
                    return self._reject(400, f"malformed Content-Range {content_range!r}")
                if self.headers.get("Content-Type") != "application/octet-stream":
                    return self._reject(400, "chunk Content-Type is not application/octet-stream")
                start, end = (int(part) for part in content_range.split("-"))
                if start != len(session.data) or end - start + 1 != len(raw):
                    return self._reject(416, f"out-of-order Content-Range {content_range}")
                with owner.lock:
                    index = owner.patch_count
                    owner.patch_count += 1
                override = owner.on_patch(session, index, start, end) if owner.on_patch else None
                status, headers, accept = override if override is not None else (202, None, True)
                if accept is not False:
                    session.data += raw if accept is True else raw[:accept]
                    session.rotation += 1
                    with owner.lock:
                        owner.chunks.append((start, end))
                if headers is not None and headers.get("Location"):
                    # A scripted Location replaces the live URL state.
                    session.state = parse_qs(urlsplit(headers["Location"]).query).get("_state", [None])[0]
                if headers is None:
                    headers = {"Location": self._location(session)}
                    if owner.report_range:
                        headers["Range"] = f"0-{len(session.data) - 1}"
                self._respond(status, headers)

            def do_PUT(self) -> None:
                """Close an upload with a matching digest, or store a manifest.

                A closing ``PUT`` with ``Content-Range`` is validated like a
                PATCH chunk first; an empty one must not carry it.
                """
                raw = self._body()
                parsed = urlsplit(self.path)
                if "/manifests/" in parsed.path:
                    digest = _sha256(raw)
                    owner.manifests[digest] = raw
                    owner.manifests[parsed.path.rsplit("/", 1)[-1]] = raw
                    return self._respond(201, {"Docker-Content-Digest": digest})
                session = self._session(self.path)
                if session is None:
                    return self._reject(404, "PUT to unknown session")
                content_range = self.headers.get("Content-Range")
                if not raw and content_range is not None:
                    return self._reject(400, "empty closing PUT carries Content-Range")
                # A bodied PUT without Content-Range is a monolithic upload.
                if raw and content_range is not None:
                    if not _CONTENT_RANGE.fullmatch(content_range):
                        return self._reject(400, f"malformed PUT Content-Range {content_range!r}")
                    if self.headers.get("Content-Type") != "application/octet-stream":
                        return self._reject(400, "PUT chunk Content-Type is not application/octet-stream")
                    start, end = (int(part) for part in content_range.split("-"))
                    if start != len(session.data) or end - start + 1 != len(raw):
                        return self._reject(416, f"out-of-order PUT Content-Range {content_range}")
                    override = owner.on_put(session, start, end) if owner.on_put else None
                    if override is not None:
                        status, headers, accept = override
                        if accept is not False:
                            session.data += raw if accept is True else raw[:accept]
                        if headers.get("Location"):
                            # A scripted Location replaces the live URL state.
                            session.state = parse_qs(urlsplit(headers["Location"]).query).get("_state", [None])[0]
                        return self._respond(status, headers)
                session.data += raw
                # Echo only the server-computed digest, never the client's query value.
                digest = _sha256(bytes(session.data))
                if parse_qs(parsed.query).get("digest", [""])[0] != digest:
                    return self._reject(400, "closing PUT digest mismatch")
                owner.blobs[digest] = bytes(session.data)
                del owner.sessions[session.session_id]
                self._respond(201, {
                    "Docker-Content-Digest": digest,
                    "Location": f"/v2/repo/blobs/{digest}",
                })

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True,
        )
        self.thread.start()
        self.registry = f"127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Stop and join the owned listener."""
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def client(self) -> RegistryClient:
        """Return an anonymous insecure client bound to this registry."""
        return RegistryClient(TransportConfig(registry=self.registry, insecure=True))

    def patches(self) -> list[ObservedRequest]:
        """Return the observed PATCH requests in order."""
        return [request for request in self.requests if request.method == "PATCH"]

    def puts(self) -> list[ObservedRequest]:
        """Return the observed upload ``PUT`` requests in order."""
        return [request for request in self.requests
                if request.method == "PUT" and "/blobs/uploads/" in request.path]

    def status_queries(self) -> list[ObservedRequest]:
        """Return the observed upload status ``GET`` requests in order."""
        return [request for request in self.requests
                if request.method == "GET" and "/blobs/uploads/" in request.path]
