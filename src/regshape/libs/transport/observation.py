"""Invocation-local physical HTTP observation without probes or payload buffering.

Only operation-owned adapters are instrumented. Logical calls retain retry/auth
causes; each adapter send owns a separately numbered hop. Readers borrow payloads
and preserve raw framing, decoding, replay and response-close ownership.
Completed metadata lives in the report store, not an in-memory dispatch list.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from contextvars import ContextVar
from functools import wraps
import io
import logging
import re
import sys
import time
from types import TracebackType
from typing import TYPE_CHECKING, Any, Concatenate, Literal, ParamSpec, TypeVar
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from regshape.libs._http import close_response, report_secondary_failure
from regshape.libs.decorators.request_report import (
    CallAnnotation, ChainState, Failure, Range, Reason, ReportScope, Stage, current_report_scope,
)
from regshape.libs.decorators.sanitization import ReportURLContext, sanitize_report_url
from regshape.libs.errors import RequestReportError
from regshape.libs.transport.urls import _url_origin

if TYPE_CHECKING:
    from regshape.libs.transport.client import RegistryClient

P = ParamSpec("P")
T = TypeVar("T")
_logical: ContextVar[_LogicalCall | None] = ContextVar("report_logical_call", default=None)
_attempt: ContextVar[_Attempt | None] = ContextVar("report_http_attempt", default=None)
_redirect_chain: ContextVar[ObservedRedirectChain | None] = ContextVar("report_redirect_chain", default=None)
_authentication: ContextVar[bool] = ContextVar("authentication_http_traffic", default=False)
_asset: ContextVar[tuple[ReportScope, str, tuple[str, str, str] | None] | None] = ContextVar(
    "report_asset", default=None,
)
_attribution: ContextVar[AssetBinding | None] = ContextVar("report_call_attribution", default=None)
_operation_url: ContextVar[tuple[object, ReportURLContext | None] | None] = ContextVar(
    "report_operation_url", default=None,
)
_registry_dispatch: ContextVar[_LogicalCall | None] = ContextVar(
    "report_registry_dispatch", default=None,
)


def registry_request(
    client: RegistryClient, method: str, path: str, *,
    repository: str | None = None, reference: str | None = None,
    digest: str | None = None, mount_from: str | None = None,
    artifact_type: str | None = None, public_last: str | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Send an existing semantic operation with request-local public URL evidence.

    Delegate unchanged arguments to the client's method, including custom clients.
    No asset binding is required. Invalid conformance-test selectors only omit
    disclosure evidence, with a fixed warning; they do not prevent dispatch.
    Cursor evidence must be caller-selected or a returned current-page item.
    The receiving client consumes the binding before middleware or hooks run.
    """
    context = None
    if current_report_scope() is not None:
        try:
            context = ReportURLContext(
                "registry", client.base_url, repository=repository, reference=reference,
                digest=digest, mount_from=mount_from, artifact_type=artifact_type,
                public_last=public_last,
            )
        except ValueError:
            logging.getLogger(__name__).warning(
                "Invalid operation metadata omitted from request-report URL context"
            )
    token = _operation_url.set((client, context))
    try:
        return getattr(client, method)(path, **kwargs)
    finally:
        _operation_url.reset(token)


def authentication_url_context(realm: str, service: str, scope: str) -> None:
    """Bind parsed token-service metadata only to the active authentication call.

    Retain no realm path/query or token. Malformed metadata omits disclosure
    evidence with a fixed warning, without tightening authentication policy.
    """
    logical = _logical.get()
    if logical is None or not logical.authentication:
        return
    try:
        parsed = urlsplit(realm)
        origin = urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], "", "", ""))
        parts = scope.split(":")
        repository = (
            parts[1] if len(parts) == 3 and parts[0] == "repository"
            and set(parts[2].split(",")) <= {"pull", "push", "delete", "*"} else None
        )
        logical.url_context = ReportURLContext(
            "authentication", origin, service=service or None, repository=repository,
        )
    except ValueError:
        logical.url_context = None
        logging.getLogger(__name__).warning(
            "Invalid authentication metadata omitted from request-report URL context"
        )


def _context_for_url(context: ReportURLContext | None, url: str) -> ReportURLContext | None:
    """Reclassify one actual/proposed endpoint without granting foreign registry trust.

    Only the operation's known digest can authorize a storage template, even
    on the registry host. The original origin remains authoritative when a
    redirect chain later returns to its registry.
    """
    if context is None:
        return None
    parsed = urlsplit(url)
    origin = urlunsplit((parsed.scheme, parsed.netloc.rsplit("@", 1)[-1], "", "", ""))
    if _url_origin(origin) == _url_origin(context.origin) and (
        context.kind != "registry" or parsed.path.startswith("/v2/")
    ):
        return context
    if context.digest is not None:
        return ReportURLContext("storage", origin, digest=context.digest)
    return None


class AssetBinding(AbstractContextManager[None]):
    """Borrow one operation-declared asset identity; never classify requests from their URLs."""

    def __init__(
        self, scope: ReportScope | None, group_id: str | None, *,
        reference: tuple[str, str, str] | None = None,
        upload_id: str | None = None, chunk_index: int | None = None,
        byte_range: Range | None = None,
        purpose: Literal["check", "mount"] | None = None,
        publication: bool = False,
        restart_of: tuple[str, int] | None = None,
    ) -> None:
        """Retain an identity and optional explicit registry/repository/manifest selector.

        A selector permits same-asset inheritance by an internal manifest
        receiver, not by an unrelated reentrant call. Disabled reports acquire
        no metadata; ordinary transport bindings need no selector. Upload IDs
        come from an operation scope, never a secret-bearing Location. Optional
        chunk ranges are caller-known inclusive payload offsets.

        *restart_of* marks the bound call as an explicit ``range_restart`` of
        the given ``(call_id, attempt)``. After dispatch, ``call`` holds the
        bound call's latest ``(call_id, attempt)`` (``None`` when unreported).
        """
        self.value = None if scope is None or group_id is None else (scope, group_id, reference)
        self.upload_id, self.chunk_index = upload_id, chunk_index
        self.byte_range, self.purpose = byte_range, purpose
        self.publication = publication
        self.restart_of = restart_of
        self.call: tuple[str, int] | None = None

    def __enter__(self) -> None:
        """Bind this asset for logical calls in the current thread only."""
        self.token = _asset.set(self.value)
        self.attribution_token = _attribution.set(self if self.value is not None else None)

    def __exit__(self, exc_type, exc, traceback) -> Literal[False]:
        """Restore the prior identity without changing an active primary exception."""
        _asset.reset(self.token)
        _attribution.reset(self.attribution_token)
        return False

    def send(self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Bind only the actual call, leaving later progress/verification/cleanup unbound."""
        with self:
            return function(*args, **kwargs)


def current_report_asset(
    scope: ReportScope, *, reference: tuple[str, str, str] | None = None,
) -> str | None:
    """Return a same-invocation identity, requiring a matching selector when supplied."""
    bound = _asset.get()
    return bound[1] if (
        bound is not None and bound[0]._inv is scope._inv
        and (reference is None or bound[2] == reference)
    ) else None


def is_authentication_request() -> bool:
    """Identify explicitly marked auth traffic for credential-safe existing debug diagnostics."""
    return _authentication.get()


def diagnostic_url_context() -> ReportURLContext | None:
    """Snapshot public evidence only for the next authorized terminal dispatch.

    The debug wrapper calls this before the HTTP observer consumes the
    capability. Hooks and output callbacks cannot borrow a caller's context.
    Absent report provenance, formatters remain conservative.
    """
    logical = _registry_dispatch.get()
    return logical.url_context if logical is not None and logical is _logical.get() else None


class _LogicalCall:
    """Bounded identity shared by actual retry/auth resends of one logical call."""

    def __init__(
        self, scope: ReportScope, *, authentication: bool = False,
        url_context: ReportURLContext | None = None,
    ) -> None:
        """Capture causal/asset/upload context without retaining credentials or session URLs."""
        self.scope = scope
        self.authentication = authentication
        self.url_context = url_context
        self.group: str | None = None if authentication else current_report_asset(scope)
        self.attribution = _attribution.get() if self.group is not None else None
        self.identity: str | None = None
        self.attempt = 0
        self.reason: Reason = "initial"
        self.worker = False
        parent = _logical.get()
        self.related = (
            (parent.identity, parent.attempt)
            if authentication and parent is not None and parent.scope is scope
            and parent.identity is not None else (None, None)
        )
        if self.attribution is not None and self.attribution.restart_of is not None:
            self.reason = "range_restart"
            self.related = self.attribution.restart_of

    def begin(self, request: requests.PreparedRequest) -> _Attempt:
        """Allocate at dispatch; parse str/byte Range metadata without changing the original header."""
        url = request.url
        if url is None:
            raise ValueError("Prepared request has no URL")
        if self.group is None:
            self.group = self.scope.add_group(
                "Authentication" if self.authentication else "Unknown asset",
                category="authentication" if self.authentication else "asset",
                kind=None if self.authentication else "unknown",
            )
        self.attempt += 1
        raw_range = request.headers.get("Range", "")
        range_text = raw_range.decode("latin-1") if isinstance(raw_range, bytes) else raw_range
        match = re.fullmatch(r"bytes=([0-9]+)-([0-9]*)", range_text)
        byte_range = None
        if match is not None:
            try:
                byte_range = Range(int(match[1]), int(match[2]) if match[2] else None)
            except ValueError:
                logging.getLogger(__name__).warning(
                    "Unrepresentable byte range omitted from HTTP report"
                )
        self.identity = self.scope.start_call(
            self.group, url, call_id=self.identity, attempt=self.attempt,
            reason=self.reason, related_call_id=self.related[0],
            related_call_attempt=self.related[1],
            byte_range=(
                self.attribution.byte_range
                if self.attribution is not None and self.attribution.byte_range is not None else byte_range
            ),
            upload_id=None if self.attribution is None else self.attribution.upload_id,
            chunk_index=None if self.attribution is None else self.attribution.chunk_index,
            url_context=_context_for_url(self.url_context, url),
        )
        self.reason = "retry"
        if self.attribution is not None:
            self.attribution.call = (self.identity, self.attempt)
        return _Attempt(self, self.identity, self.attempt)


def authentication_retry() -> None:
    """Mark the next actual resend as authentication, without inventing a dispatch."""
    logical = _logical.get()
    if logical is not None:
        logical.reason = "authentication"


def observe_registry_call(
    function: Callable[Concatenate[RegistryClient, P], requests.Response],
) -> Callable[Concatenate[RegistryClient, P], requests.Response]:
    """Give one registry call a retry identity and consume its request-local URL evidence."""
    @wraps(function)
    def wrapped(client: RegistryClient, *args: P.args, **kwargs: P.kwargs) -> requests.Response:
        """Consume this client's provenance before callbacks; restore worker/reentrant state."""
        context = kwargs.pop("url_context", None)
        bound = _operation_url.get()
        if context is None and bound is not None and bound[0] is client:
            context = bound[1]
        if context is not None and not isinstance(context, ReportURLContext):
            raise ValueError("Invalid request-report URL context")
        scope = current_report_scope()
        if scope is None:
            return function(client, *args, **kwargs)
        parent = _logical.get()
        logical = (
            parent if parent is not None and parent.scope is scope and parent.worker
            and _attempt.get() is None
            else _LogicalCall(scope)
        )
        previous, worker = logical.url_context, logical.worker
        logical.url_context = context
        logical.worker = False
        token = _logical.set(logical)
        context_token = _operation_url.set(None)
        try:
            return function(client, *args, **kwargs)
        finally:
            logical.url_context = previous
            logical.worker = worker
            _operation_url.reset(context_token)
            _logical.reset(token)
    return wrapped


def observe_registry_dispatch(function: Callable[P, T]) -> Callable[P, T]:
    """Lend a registry/authentication identity only to its next terminal HTTP invocation.

    Middleware retains retry/authentication state but unrelated raw calls cannot
    use it. The HTTP observer consumes this capability before Requests callbacks.
    """
    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        """Restore the dispatch capability on success or an unchanged primary failure."""
        token = _registry_dispatch.set(_logical.get())
        try:
            return function(*args, **kwargs)
        finally:
            _registry_dispatch.reset(token)
    return wrapped


def observe_transfer(function: Callable[P, T], *, restart: bool = False) -> Callable[P, T]:
    """Keep worker transport retries in one call; distinguish explicit entity/range restarts."""
    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        """Bind only this job's call identity, restoring any enclosing auth/operation context."""
        scope = current_report_scope()
        if scope is None:
            return function(*args, **kwargs)
        logical = _LogicalCall(scope)
        logical.worker = True
        if restart:
            logical.reason = "range_restart"
        token = _logical.set(logical)
        try:
            return function(*args, **kwargs)
        finally:
            _logical.reset(token)
    return wrapped


def observe_authentication(function: Callable[P, T]) -> Callable[P, T]:
    """Explicitly group negotiation/probe traffic and relate it to its triggering asset call."""
    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        """Keep asset 401s outside Authentication and restore their context after negotiation."""
        scope = current_report_scope()
        token = None if scope is None else _logical.set(_LogicalCall(
            scope, authentication=True,
        ))
        auth_token = _authentication.set(True)
        try:
            return function(*args, **kwargs)
        finally:
            _authentication.reset(auth_token)
            if token is not None:
                _logical.reset(token)
    return wrapped


class ObservedRedirectChain:
    """Explicit continuation capability for a caller-owned, validated manual redirect loop.

    The caller validates each target before invoking ``send`` again. Hooks and
    unrelated HTTP calls cannot borrow this chain. No response payload is retained.
    """

    def __init__(self) -> None:
        """Capture the active scope; allocate no logical call until a real adapter dispatch."""
        self.scope = current_report_scope()
        self.attempt: _Attempt | None = None

    def send(self, function: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        """Run a validated next hop; downstream transport retries allocate separate attempts.

        Restore the capability even when an immutable primary error propagates.
        """
        token = _redirect_chain.set(self)
        try:
            return function(*args, **kwargs)
        finally:
            _redirect_chain.reset(token)


class _Attempt:
    """One HTTP request chain; retain only the current hop and constant-size chain totals."""

    def __init__(self, logical: _LogicalCall, identity: str, number: int) -> None:
        """Bind immutable attempt identity so later resends cannot alter a live stream."""
        self.logical, self.scope = logical, logical.scope
        self.url_context = logical.url_context
        self.identity, self.number = identity, number
        self.current: _Hop | None = None
        self.response: requests.Response | None = None
        self.started: float | None = None
        self.hop = 0
        self.redirect_seconds: float | None = 0.0
        self.settled = False
        self.failure: Failure | None = None

    def dispatch(self, request: requests.PreparedRequest, send: Callable[[], requests.Response]) -> requests.Response:
        """Observe one adapter call, recording headers before Requests hooks.

        Text streams retain the transport's native encoding interface and an
        unknown byte count rather than changing legacy http.client behavior.
        """
        url, method = request.url, request.method
        if url is None or method is None:
            raise ValueError("Incomplete prepared request")
        previous = self.current
        context = _context_for_url(self.url_context, url)
        started = time.perf_counter()
        sequence = self.scope.start_request(
            self.identity, url, method, attempt=self.number, hop=self.hop,
            observed_at=started,
            url_context=context,
        )
        if self.started is None:
            self.started = started
        if previous is not None:
            self.scope.record_redirect(
                previous.sequence, url, next_sequence=sequence,
                url_context=context,
            )
            if previous.complete and self.redirect_seconds is not None:
                self.redirect_seconds += previous.elapsed
            else:
                self.redirect_seconds = None
        hop = _Hop(self, sequence, url, started, method, context)
        self.current = hop
        self.hop += 1
        original_body = request.body
        buffer_size: int | None = None
        upload: _UploadReader | _UploadIterator | None = (
            _UploadReader(original_body)
            if hasattr(original_body, "read") and not isinstance(original_body, io.TextIOBase) else None
        )
        if upload is not None:
            request.body = upload
        elif original_body is not None and not isinstance(original_body, (str, io.TextIOBase)):
            try:
                with memoryview(original_body) as buffer:
                    buffer_size = buffer.nbytes
            except TypeError:
                upload = _UploadIterator(original_body)
                request.body = upload
        try:
            response = send()
        except BaseException as error:
            hop.sent = upload.count if upload is not None else 0 if original_body is None else None
            hop.finish(error=error, stage="dispatch")
            raise
        finally:
            request.body = original_body
        hop.sent = (
            upload.count if upload is not None else
            0 if original_body is None else buffer_size
        )
        hop.status = response.status_code
        hop.headers_at = time.perf_counter()
        self.response = response
        status: int | None = response.status_code
        if type(status) is not int or not 100 <= status <= 599:
            logging.getLogger(__name__).warning(
                "Unrepresentable response status omitted from HTTP report"
            )
            status = None
        self.scope.record_headers(sequence, status, observed_at=hop.headers_at)
        attribution = self.logical.attribution
        if attribution is not None:
            annotation: CallAnnotation | None = (
                "missing_blob" if attribution.purpose == "check" and status == 404 else
                "already_present" if attribution.purpose == "check" and status == 200 else
                "mounted" if attribution.purpose == "mount" and method == "POST" and status == 201 else
                "mount_not_accepted" if attribution.purpose == "mount" and method == "POST" and status == 202 else None
            )
            if annotation is not None:
                self.scope.annotate_call(self.identity, self.number, annotation)
        hop.redirect = response.is_redirect
        if hop.redirect:
            try:
                target = urljoin(url, response.headers["Location"])
                target_context = _context_for_url(self.url_context, target)
                self.scope.record_redirect(sequence, target, url_context=target_context)
            except ValueError:
                logging.getLogger(__name__).warning(
                    "Unrepresentable redirect target omitted from HTTP report"
                )
        response.raw = _ResponseReader(response.raw, hop)
        original_close = response.close

        def close() -> None:
            """Compose with Requests/raw close and later response leases; never consume payloads."""
            primary = sys.exc_info()[1] if not hop.complete else None
            try:
                original_close()
            except BaseException as error:
                hop.finish(
                    error=primary if primary is not None else error,
                    stage="body" if primary is not None else "cleanup",
                )
                raise
            finally:
                hop.finish(error=primary)

        response.close = close
        if method.upper() == "HEAD" or response.status_code in (204, 304) or (
            (
                getattr(response.raw, "length_remaining", None) == 0
                or response.headers.get("Content-Length") == "0"
            )
            and not response.headers.get("Transfer-Encoding")
        ):
            hop.received = 0
            hop.finish(complete=True, observed_at=hop.headers_at)
        return response

    def finish(self) -> None:
        """Retain a settled chain only at its last hop's actual EOF, failure or explicit close."""
        hop = self.current
        if not self.settled or hop is None or not hop.finished:
            return
        failure = hop.failure or self.failure
        cancelled = failure is not None and failure.code in {
            "KeyboardInterrupt", "CancelledError",
        }
        state: ChainState = (
            "cancelled" if cancelled else
            "failed" if failure is not None and failure.stage in {"dispatch", "body", "cleanup"} else
            "blocked" if hop.redirect else
            "failed" if failure is not None else
            "complete" if hop.complete else "incomplete"
        )
        self.scope.finish_call(
            self.identity, self.number, state=state,
            final_url=hop.endpoint if hop.status is not None and not hop.redirect else None,
            last_url=hop.endpoint, redirect_response_s=self.redirect_seconds,
            chain_headers_s=(
                None if hop.redirect or hop.headers_at is None or self.started is None
                else max(0.0, hop.headers_at - self.started)
            ),
            chain_elapsed_s=(
                None if self.started is None else max(0.0, hop.ended - self.started)
            ),
            url_context=hop.url_context,
        )


class _Hop:
    """A physical dispatch whose finish method is idempotent across EOF, close and failures."""

    def __init__(
        self, chain: _Attempt, sequence: int, url: str, started: float, method: str,
        url_context: ReportURLContext | None,
    ) -> None:
        """Retain selected-mode endpoint/counters, never payloads; safe mode discards credentials."""
        self.chain, self.sequence, self.started = chain, sequence, started
        self.url_context = url_context
        self.endpoint = sanitize_report_url(
            url, url_context=url_context,
            url_redaction=chain.logical.scope._inv.collector._url_redaction,
        )
        self.status: int | None = None
        self.headers_at: float | None = None
        self.sent: int | None = None
        self.received: int | None = 0
        self.redirect = False
        self.finished = self.complete = False
        self.elapsed = 0.0
        self.ended = started
        self.failure: Failure | None = None
        self.method = method

    def finish(
        self, *, complete: bool = False, error: BaseException | None = None,
        stage: Stage = "body", observed_at: float | None = None,
    ) -> None:
        """Record one terminal instant; later hook/cleanup errors may annotate but never retime it.

        Persist lost publication PUTs immediately, before a retry can return a
        normal HTTP result and hide the earlier unacknowledged dispatch.
        """
        attribution = self.chain.logical.attribution
        uncertain = (
            error is not None and attribution is not None
            and attribution.publication and self.method == "PUT"
        )
        if self.finished:
            if error is not None and self.failure is None:
                self.failure = Failure.from_exception(error, stage)
                try:
                    self.chain.scope.record_request_failure(self.sequence, error, stage=stage)
                    if uncertain:
                        self.chain.scope.mark_publication_uncertain(sequence=self.sequence)
                    self.chain.finish()
                except BaseException as secondary:
                    report_secondary_failure(error, secondary, "HTTP lifecycle observation")
            return
        self.finished, self.complete = True, complete
        self.failure = None if error is None else Failure.from_exception(error, stage)
        self.ended = time.perf_counter() if observed_at is None else observed_at
        self.elapsed = max(0.0, self.ended - self.started)
        try:
            self.chain.scope.finish_request(
                self.sequence, body_state=(
                    "complete" if complete else "not_received" if self.status is None else "incomplete"
                ),
                sent_body_bytes=self.sent, received_body_bytes=self.received,
                error=error, stage=stage, observed_at=self.ended,
            )
            if uncertain:
                self.chain.scope.mark_publication_uncertain(sequence=self.sequence)
            self.chain.finish()
        except BaseException as secondary:
            if error is None:
                raise
            report_secondary_failure(error, secondary, "HTTP lifecycle observation")


class _ResponseReader:
    """Borrow a urllib3 reader, counting encoded bytes via tell without decoding or buffering.

    Stream exhaustion, not a short read or Content-Length guess, proves EOF.
    Raw properties (notably legacy framing enforcement) are forwarded unchanged.
    """

    def __init__(self, raw: Any, hop: _Hop) -> None:
        """Wrap without reading, taking ownership, or changing the underlying decoder."""
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_hop", hop)

    def __getattr__(self, name: str) -> Any:
        """Preserve urllib3's remaining connection, framing and decoder interface."""
        if name == "read1":
            getattr(self._raw, name)
            return self._read1
        if name == "json":
            getattr(self._raw, name)
            return self._json
        return getattr(self._raw, name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Forward consumer changes such as enforce_content_length to the real reader."""
        setattr(self._raw, name, value)

    def __enter__(self) -> _ResponseReader:
        """Retain the underlying context's entry checks while keeping reads observed."""
        self._raw.__enter__()
        return self

    def __exit__(
        self, kind: type[BaseException] | None, error: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        """Delegate raw-context disposal/suppression without transferring response-lease ownership."""
        return self._dispose(lambda: self._raw.__exit__(kind, error, traceback), error)

    def _count(self) -> int | None:
        """Return native progress independently of retained totals, which stay unknown for chunked bodies."""
        try:
            count = self._raw.tell()
        except (AttributeError, io.UnsupportedOperation):
            count = None
        count = count if type(count) is int and count >= 0 else None
        self._hop.received = None if getattr(self._raw, "chunked", False) else count
        return count

    def read(self, amt: int | None = None, *args: Any, **kwargs: Any) -> bytes:
        """Preserve raw read arguments/results/errors; zero-length reads do not prove EOF."""
        return self._read(self._raw.read, amt, args, kwargs)

    @property
    def data(self) -> bytes:
        """Retain native cached-data semantics without bypassing encoded-byte/EOF observation."""
        return self._read(lambda _: self._raw.data, None, (), {})

    def drain_conn(self) -> None:
        """Delegate native version-specific drain suppression while observing its reads."""
        self._consume(self._raw.drain_conn)

    def _json(self, *args: Any, **kwargs: Any) -> Any:
        """Preserve optional native JSON parsing; parsing errors do not fail a completed transfer."""
        return self._consume(self._raw.json, *args, **kwargs)

    def _consume(self, consume: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Observe native convenience consumers without changing their caching/error policies.

        Only this response's public/raw read entries are temporarily observed.
        Nested reads count once; restore exact instance/descriptor state on exit.
        """
        active = False
        bindings: list[tuple[str, Callable[..., bytes], bool]] = []

        def observe(read: Callable[..., bytes], read_all: bool) -> Callable[..., bytes]:
            """Keep native consumer policy and let the outermost reader own completion."""
            def observed_read(amt: int | None = None, *args: Any, **kwargs: Any) -> bytes:
                """Observe one native read without completing nested decoder/framing work early."""
                nonlocal active
                if active:
                    return read(amt, *args, **kwargs)
                active = True
                try:
                    return self._read(read, amt, args, kwargs, read_all=read_all)
                finally:
                    active = False
            return observed_read

        try:
            for name in ("read", "_raw_read"):
                read = getattr(self._raw, name, None)
                if read is not None:
                    local = name in vars(self._raw)
                    setattr(self._raw, name, observe(read, name == "read"))
                    bindings.append((name, read, local))
            return consume(*args, **kwargs)
        finally:
            for name, read, local in reversed(bindings):
                if local:
                    setattr(self._raw, name, read)
                else:
                    delattr(self._raw, name)

    def _read1(self, amt: int | None = None, *args: Any, **kwargs: Any) -> bytes:
        """Observe partial reads only where the underlying urllib3 version supports read1."""
        return self._read(self._raw.read1, amt, args, kwargs, read_all=False)

    def readline(self, size: int = -1) -> bytes:
        """Return the original line without treating an unbounded line read as whole-body EOF."""
        return self._read(self._raw.readline, size, (), {}, read_all=False)

    def readlines(self, hint: int = -1) -> list[bytes]:
        """Preserve caller-requested line buffering and optional size hints without a second copy."""
        return self._read(self._raw.readlines, hint or -1, (), {})

    def __iter__(self) -> Iterator[bytes]:
        """Preserve urllib3's own line splitting and decoding while observing iteration through EOF."""
        return self._iterate(iter(self._raw))

    def __next__(self) -> bytes:
        """Yield one original line, letting readline account for actual EOF or read failure."""
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def _drained(self) -> bool:
        """Check exhausted framing without mistaking urllib3's pending decoded output for EOF."""
        decoder = getattr(self._raw, "_decoder", None)
        return (
            getattr(self._raw, "length_remaining", None) == 0
            and not getattr(self._raw, "_decoded_buffer", b"")
            and not getattr(decoder, "has_unconsumed_tail", False)
        )

    def _read(
        self, read: Callable[..., T], amt: int | None, args: tuple[Any, ...], kwargs: dict[str, Any],
        *, read_all: bool = True,
    ) -> T:
        """Measure one read; empty decoded output with encoded progress does not prove EOF."""
        received = self._count()
        try:
            data = read(amt, *args, **kwargs)
            current = self._count()
        except BaseException as error:
            self._count()
            self._hop.finish(error=error)
            raise
        progressed = (
            received is not None and current is not None and current > received
        )
        if amt != 0 and (
            not data and not progressed
            or read_all and (amt is None or amt < 0)
            or self._drained()
        ):
            self._hop.finish(complete=True)
        return data

    def readinto(self, buffer: Any) -> int:
        """Observe zero-copy readinto, distinguishing decoder progress from an empty EOF."""
        received = self._count()
        try:
            count = self._raw.readinto(buffer)
            current = self._count()
        except BaseException as error:
            self._count()
            self._hop.finish(error=error)
            raise
        progressed = (
            received is not None and current is not None and current > received
        )
        if len(buffer) and (
            count == 0 and not progressed or self._drained()
        ):
            self._hop.finish(complete=True)
        return count

    def stream(self, *args: Any, **kwargs: Any) -> Iterator[bytes]:
        """Yield original chunks once and finish only when the caller resumes through EOF."""
        yield from self._iterate(self._raw.stream(*args, **kwargs))

    def read_chunked(self, *args: Any, **kwargs: Any) -> Iterator[bytes]:
        """Observe direct chunked consumers without bypassing urllib3 framing validation."""
        yield from self._iterate(self._raw.read_chunked(*args, **kwargs))

    def _iterate(self, chunks: Iterator[bytes]) -> Iterator[bytes]:
        """Preserve reader errors and caller backpressure without treating abandoned iteration as EOF."""
        try:
            for chunk in chunks:
                self._count()
                yield chunk
        except GeneratorExit:
            raise
        except BaseException as error:
            self._count()
            self._hop.finish(error=error)
            raise
        else:
            self._count()
            self._hop.finish(complete=True)

    def close(self) -> None:
        """Dispose without draining, retaining incomplete duration when EOF was not observed."""
        self._dispose(self._raw.close, sys.exc_info()[1])

    def _dispose(self, dispose: Callable[[], T], primary: BaseException | None) -> T:
        """Observe borrowed raw disposal once, retaining an unfinished consumer's primary failure."""
        primary = primary if not self._hop.complete else None
        try:
            return dispose()
        except BaseException as error:
            self._hop.finish(
                error=primary if primary is not None else error,
                stage="body" if primary is not None else "cleanup",
            )
            raise
        finally:
            self._hop.finish(error=primary)


class _UploadReader:
    """Count only source bytes consumed by urllib3, forwarding length/seek/replay behavior."""

    def __init__(self, source: Any) -> None:
        """Borrow a prepared body without probing or rewinding it."""
        self.source = source
        self.count: int | None = 0

    def __getattr__(self, name: str) -> Any:
        """Preserve source seek/tell and callback-error ownership."""
        return getattr(self.source, name)

    def read(self, *args: Any, **kwargs: Any) -> Any:
        """Return the original chunk without buffering or suppressing source/observer errors."""
        chunk = self.source.read(*args, **kwargs)
        if self.count is not None:
            self.count = self.count + len(chunk) if isinstance(chunk, bytes) else None
        return chunk


class _UploadIterator:
    """Count iterable upload chunks once without inventing length or replay support."""

    def __init__(self, source: Any) -> None:
        """Borrow the original iterator; the caller retains ownership."""
        self.source = source
        self.count: int | None = 0

    def __iter__(self) -> Iterator[bytes]:
        """Yield each original chunk exactly once, counting only when transport consumes it."""
        for chunk in self.source:
            if self.count is not None:
                self.count = self.count + len(chunk) if isinstance(chunk, bytes) else None
            yield chunk


class ObservedHTTPAdapter(requests.adapters.HTTPAdapter):
    """Observe owned adapter dispatches; never install on caller-owned sessions globally."""

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Isolate changed hook scopes before observing direct adapter auth/retry resends."""
        attempt = _attempt.get()
        scope = current_report_scope()
        if attempt is not None and attempt.logical.scope is not scope:
            with _ObservationSuspension():
                if scope is None:
                    return super().send(request, **kwargs)
                return _send_in_scope(scope, request, kwargs, self.send)
        if attempt is None:
            return super().send(request, **kwargs)
        if attempt.current is None and attempt.logical.identity is None:
            raise RuntimeError("Request-report attempt was not allocated")
        current = attempt.current
        if current is not None and not current.redirect:
            previous = attempt
            previous.settled, previous.response = True, None
            previous.finish()
            previous.logical.reason = (
                "authentication" if current.status in (401, 407) else "retry"
            )
            attempt = previous.logical.begin(request)
            continuation = _redirect_chain.get()
            if continuation is not None and continuation.attempt is previous:
                continuation.attempt = attempt
            # The surrounding send_observed owns reset; recursive redirects must see the successor.
            _attempt.set(attempt)
        return attempt.dispatch(request, lambda: super(ObservedHTTPAdapter, self).send(request, **kwargs))


class _ObservedSession(requests.Session):
    """Own fresh observed adapters while preserving Requests' proxy/TLS/redirect defaults."""

    def __init__(self) -> None:
        """Close unused default adapters before mounting private observation adapters."""
        super().__init__()
        for adapter in self.adapters.values():
            adapter.close()
        self.mount("http://", ObservedHTTPAdapter())
        self.mount("https://", ObservedHTTPAdapter())

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        """Allocate at the adapter boundary while retaining the chain across recursive redirects."""
        return send_observed(self, request, kwargs, super().send)


class _ObservationSuspension(AbstractContextManager[None]):
    """Suspend parent orchestration without assigning attributes to primary exceptions."""

    def __enter__(self) -> None:
        """Temporarily clear observation ownership for one disabled/reentrant send."""
        self.attempt = _attempt.set(None)
        self.redirect = _redirect_chain.set(None)
        self.logical = _logical.set(None)
        self.dispatch = _registry_dispatch.set(None)

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Restore all ownership tokens and propagate the original exception unchanged."""
        _registry_dispatch.reset(self.dispatch)
        _logical.reset(self.logical)
        _redirect_chain.reset(self.redirect)
        _attempt.reset(self.attempt)
        return False


def send_observed(
    session: requests.Session, request: requests.PreparedRequest, kwargs: dict[str, Any],
    send: Callable[..., requests.Response],
) -> requests.Response:
    """Bind one attempt around Requests orchestration, preserving exact hook/failure ownership.

    Pooled sessions call this only after acquiring their existing global slot.
    Recursive redirect sends reuse the current chain, never creating extra calls.
    Explicit manual continuations reuse only redirects, not downstream retry attempts.
    """
    scope = current_report_scope()
    if scope is None:
        with _ObservationSuspension():
            return send(request, **kwargs)
    enclosing = _attempt.get()
    if enclosing is not None and enclosing.logical.scope is not scope:
        with _ObservationSuspension():
            return send_observed(session, request, kwargs, send)
    if not isinstance(session.get_adapter(request.url), ObservedHTTPAdapter):
        raise RequestReportError("report_coverage")
    return _send_in_scope(scope, request, kwargs, send)


def _send_in_scope(
    scope: ReportScope, request: requests.PreparedRequest, kwargs: dict[str, Any],
    send: Callable[..., requests.Response],
) -> requests.Response:
    """Share attempt/failure orchestration between session sends and isolated direct adapter resends."""
    if _attempt.get() is not None:
        return send(request, **kwargs)
    logical = _logical.get()
    if logical is None or logical.scope is not scope:
        logical = _LogicalCall(scope)
    continuation = _redirect_chain.get()
    if continuation is not None and continuation.scope is scope:
        chain = continuation.attempt
        if chain is None or chain.current is None or not chain.current.redirect:
            chain = continuation.attempt = logical.begin(request)
        chain.settled = False
    else:
        chain = logical.begin(request)
    token = _attempt.set(chain)
    try:
        response = send(request, **kwargs)
    except BaseException as error:
        chain = _attempt.get() or chain
        chain.failure, chain.settled = Failure.from_exception(error, "headers"), True
        try:
            if chain.current is not None:
                chain.current.finish(error=error, stage="headers")
            chain.finish()
        except BaseException as secondary:
            report_secondary_failure(error, secondary, "HTTP observation")
        finally:
            if chain.response is not None:
                close_response(chain.response, primary_error=error)
        raise
    else:
        chain = _attempt.get() or chain
        chain.settled = True
        chain.response = None
        chain.finish()
        return response
    finally:
        _attempt.reset(token)


def observed_http_request(
    method: str, url: str, *, session: requests.Session | None,
    headers: dict[str, str], **kwargs: Any,
) -> requests.Response:
    """Observe dispatches and optionally suppress inherited auth for one identity-aware chain.

    The internal suppress_implicit_auth option retains environment/proxy handling
    and explicit request headers without changing a borrowed session's auth policy.
    Only the terminal wrapper restores its consumed dispatch capability; debug
    output can reenter after this observer returns but before that wrapper exits.
    """
    suppress_implicit_auth = kwargs.pop("suppress_implicit_auth", False)

    def dispatch(owned: requests.Session) -> requests.Response:
        """Use a request-local session view only when identity material requires isolation."""
        if suppress_implicit_auth:
            from regshape.libs.auth._token import _IdentityAuth, _identity_session

            return _identity_session(owned).request(
                method, url, headers=headers, **{**kwargs, "auth": _IdentityAuth(headers)},
            )
        return owned.request(method, url, headers=headers, **kwargs)

    scope = current_report_scope()
    if scope is None:
        with _ObservationSuspension():
            if session is not None:
                return dispatch(session)
            if suppress_implicit_auth:
                with requests.Session() as owned:
                    return dispatch(owned)
            return requests.request(method, url, headers=headers, **kwargs)
    # Each wrapper invocation is a new orchestration boundary. Only Requests'
    # recursive Session.send calls, not HTTP calls made inside hooks, share hops.
    enclosing = _attempt.get()
    logical_token = None
    redirect_token = _redirect_chain.set(None) if enclosing is not None else None
    logical = _logical.get()
    if logical is not None and (
        (enclosing is not None and logical is enclosing.logical)
        or logical is not _registry_dispatch.get()
    ):
        logical_token = _logical.set(_LogicalCall(scope))
    _registry_dispatch.set(None)
    token = _attempt.set(None)
    try:
        if session is not None:
            from regshape.libs.transport.download import _DownloadSession

            send_function = getattr(session.send, "__func__", None)
            if send_function is not _ObservedSession.send and send_function is not _DownloadSession.send:
                raise RequestReportError("report_coverage")
            if not isinstance(session.get_adapter(url), ObservedHTTPAdapter):
                raise RequestReportError("report_coverage")
            return dispatch(session)
        with _ObservedSession() as owned:
            return dispatch(owned)
    finally:
        _attempt.reset(token)
        if redirect_token is not None:
            _redirect_chain.reset(redirect_token)
        if logical_token is not None:
            _logical.reset(logical_token)
