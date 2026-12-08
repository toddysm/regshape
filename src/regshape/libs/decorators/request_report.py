"""Framework-neutral scoped request-report records, accounting and streaming JSON.

Observers explicitly supply lifecycle facts; this module never sends requests,
reads bodies, retries or publishes assets. Unsafe capture/export publishes
non-secret warnings, not report bodies. Completed detail
lives in the private SQLite store. Only constant-size invocation accounting and
active scope handles live here. Collector lifetime bounds report/iterator lifetime.
"""

from __future__ import annotations

from asyncio import CancelledError as AsyncCancelledError
from collections.abc import Iterator, Mapping
from concurrent.futures import CancelledError
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar, Token
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timezone
import hmac
import json
import math
import os
import re
import sqlite3
import time
from types import TracebackType
from typing import Literal, TypeVar
from urllib.parse import urlsplit

import requests

from regshape.libs._http import report_secondary_failure
from regshape.libs.decorators._request_report_store import ReportStore
from regshape.libs.decorators.sanitization import (
    ReportURLContext, URLRedaction, sanitize_report_location, sanitize_report_text,
    sanitize_report_url, validate_url_redaction,
)
from regshape.libs.decorators.streams import TextOutput
from regshape.libs.errors import ArtifactError, RegShapeError, RequestReportError

Direction = Literal["pull", "push"]
Category = Literal["authentication", "discovery", "asset"]
GroupKind = Literal["unknown", "index", "manifest", "config", "layer", "content", "blob"]
DigestSource = Literal["requested", "descriptor", "response_header", "verified"]
Stage = Literal["dispatch", "headers", "body", "operation", "collection", "export", "cleanup"]
Reason = Literal["initial", "authentication", "retry", "range_restart"]
CallAnnotation = Literal["missing_blob", "already_present", "mounted", "mount_not_accepted"]
BodyState = Literal["complete", "incomplete", "not_received", "unknown"]
ChainState = Literal["complete", "blocked", "failed", "cancelled", "incomplete"]
_T = TypeVar("_T", bound="_Record")
_active_scope: ContextVar[ReportScope | None] = ContextVar("request_report_scope", default=None)


def current_report_scope() -> ReportScope | None:
    """Return a same-policy explicit capability; safe reentry cannot borrow unsafe storage.

    Explicit safe collectors remain usable independently of automatic telemetry
    verbosity, preserving caller-owned worker reporting. Unsafe telemetry-off
    capabilities are never exposed.
    """
    scope = _active_scope.get()
    if scope is None:
        return None
    from regshape.libs.decorators import get_telemetry_config

    config = get_telemetry_config()
    mode = scope._inv.collector._url_redaction
    return scope if config.url_redaction == mode and (mode == "safe" or config.verbosity > 0) else None


_ENUM_VALUES: dict[str, set[str | None]] = {
    "direction": {"pull", "push"},
    "outcome": {"succeeded", "failed", "cancelled"},
    "category": {"authentication", "discovery", "asset"},
    "kind": {None, "unknown", "index", "manifest", "config", "layer", "content", "blob"},
    "digest_source": {None, "requested", "descriptor", "response_header", "verified"},
    "reason": {"initial", "authentication", "retry", "range_restart"},
    "body_state": {"complete", "incomplete", "not_received", "unknown"},
    "chain_state": {"complete", "blocked", "failed", "cancelled", "incomplete"},
    "annotation": {None, "missing_blob", "already_present", "mounted", "mount_not_accepted"},
}


def _count(value: int, *, minimum: int = 0) -> int:
    """Reject booleans and noninteger/negative counts without echoing input."""
    if type(value) is not int or value < minimum:
        raise ValueError("Invalid request-report count")
    return value


def _seconds(value: float) -> float:
    """Validate finite nonnegative monotonic seconds, retaining microseconds."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Invalid request-report duration")
    if not math.isfinite(value) or value < 0:
        raise ValueError("Invalid request-report duration")
    return round(value, 6)


def _timestamp(value: float | None) -> float:
    """Sample or validate a captured perf_counter timestamp without rounding its precision."""
    now = time.perf_counter() if value is None else value
    _seconds(now)
    return now


@dataclass(frozen=True, slots=True)
class _Record:
    """Shared scalar validation for immutable public records, including unknown nulls."""

    def __post_init__(self) -> None:
        """Validate scalars; sanitized URL fields use the spool budget rather than a string cap."""
        for field in fields(self):
            value = getattr(self, field.name)
            if field.name in _ENUM_VALUES and value not in _ENUM_VALUES[field.name]:
                raise ValueError("Invalid request-report classification")
            if field.name == "status" and value is not None:
                _count(value)
                if not 100 <= value <= 599:
                    raise ValueError("Invalid request-report response status")
            if value is not None and field.name.endswith("_s"):
                _seconds(value)
            if value is not None and (
                field.name.endswith("_bytes") or field.name.endswith("_count")
                or field.name in {"ordinal", "sequence", "hop", "attempt", "related_call_attempt", "chunk_index",
                                  "assets_uploaded", "assets_already_present"}
            ):
                _count(value, minimum=1 if field.name in {"sequence", "attempt", "related_call_attempt"} else 0)
            if field.name in {"verified", "complete", "publication_uncertain"} and type(value) is not bool:
                raise ValueError("Invalid request-report boolean")
            if isinstance(value, float):
                _seconds(value)
            elif type(value) is int:
                _count(value)
            elif isinstance(value, str) and field.name not in {
                "original_endpoint", "endpoint", "redirect_target", "final_endpoint", "last_endpoint",
                "source", "destination",
            } and len(value) > 32768:
                raise ValueError("Request-report metadata exceeds its record limit")


@dataclass(frozen=True, slots=True)
class Failure(_Record):
    """Safe classification only; no exception messages, headers or payloads."""

    code: str
    stage: Stage
    publication_uncertain: bool = False

    def __post_init__(self) -> None:
        """Accept only trusted classifications, not arbitrary supplied exception names/text."""
        _Record.__post_init__(self)
        if self.code not in {
            "OperationError", "KeyboardInterrupt", "CancelledError", "TimeoutError",
            "ConnectionError", "OSError", "RegShapeError", "ValueError",
            "spool_allocation", "spool_limit", "spool_write", "spool_read",
            "spool_cleanup", "report_export", "report_coverage",
        } or self.stage not in {"dispatch", "headers", "body", "operation", "collection", "export", "cleanup"}:
            raise ValueError("Invalid request-report failure classification")

    @classmethod
    def from_exception(
        cls, error: BaseException, stage: Stage, *, publication_uncertain: bool = False,
    ) -> Failure:
        """Classify trusted types, distinguishing Requests timeouts before connection errors."""
        if isinstance(error, RequestReportError):
            code = error.code
        elif isinstance(error, requests.exceptions.Timeout):
            code = "TimeoutError"
        elif isinstance(error, requests.exceptions.ConnectionError):
            code = "ConnectionError"
        else:
            code = "OperationError"
            for kind in (KeyboardInterrupt, CancelledError, AsyncCancelledError, TimeoutError, ConnectionError,
                         OSError, RegShapeError, ValueError):
                if isinstance(error, kind):
                    code = kind.__name__
                    break
        return cls(code, stage, publication_uncertain)


@dataclass(frozen=True, slots=True)
class Operation(_Record):
    """Top-level identity/outcome; failure does not imply remote publication rollback."""

    id: str
    name: str
    direction: Direction
    source: str | None
    destination: str | None
    outcome: Literal["succeeded", "failed", "cancelled"]
    failure: Failure | None
    started_at: str


@dataclass(frozen=True, slots=True)
class Scope(_Record):
    """Nested operation interval in seconds relative to the top-level operation."""

    id: str
    parent_id: str | None
    name: str
    started_offset_s: float
    finished_offset_s: float | None = None


@dataclass(frozen=True, slots=True)
class Group(_Record):
    """One asset/auth/discovery identity; descriptor occurrences are iterated separately."""

    id: str
    category: Category
    name: str
    kind: GroupKind | None
    digest: str | None
    digest_source: DigestSource | None
    verified: bool


@dataclass(frozen=True, slots=True)
class Reference(_Record):
    """One descriptor occurrence, preserving zero-based ordinals and shared roles."""

    parent_group_id: str | None
    ordinal: int | None
    role: Literal["root", "manifest", "subject", "config", "layer", "content", "blob"]
    platform: str | None


@dataclass(frozen=True, slots=True)
class Range(_Record):
    """Inclusive entity byte interval; None is an open end, not a zero-length range."""

    start: int
    end: int | None

    def __post_init__(self) -> None:
        """Reject reversed ranges and invalid integer offsets."""
        _count(self.start)
        if self.end is not None and _count(self.end) < self.start:
            raise ValueError("Invalid request-report range")


@dataclass(frozen=True, slots=True)
class Call(_Record):
    """One logical-call attempt, optionally linked to an opaque upload and zero-based chunk.

    Upload IDs are invocation-local scope IDs, never registry session tokens.
    Annotations describe actual existence/mount responses, not operation failure.
    """

    id: str
    scope_id: str
    group_id: str
    attempt: int
    reason: Reason
    related_call_id: str | None
    related_call_attempt: int | None
    range: Range | None
    original_endpoint: str
    final_endpoint: str | None = None
    last_endpoint: str | None = None
    chain_state: ChainState = "incomplete"
    redirect_response_s: float | None = None
    chain_headers_s: float | None = None
    chain_elapsed_s: float | None = None
    upload_id: str | None = None
    chunk_index: int | None = None
    annotation: CallAnnotation | None = None


@dataclass(frozen=True, slots=True)
class Request(_Record):
    """One physical dispatch/hop; missing terminal facts stay explicitly unknown."""

    sequence: int
    call_id: str
    attempt: int
    hop: int
    method: str
    endpoint: str
    status: int | None
    failure: Failure | None
    started_offset_s: float
    headers_s: float | None = None
    full_response_s: float | None = None
    elapsed_s: float | None = None
    body_state: BodyState = "unknown"
    sent_body_bytes: int | None = None
    received_body_bytes: int | None = None
    redirect_to_sequence: int | None = None
    redirect_target: str | None = None


@dataclass(frozen=True, slots=True)
class Summary(_Record):
    """Invocation intervals/counters; unknown asset and byte totals are not zero."""

    operation_elapsed_s: float
    remote_elapsed_s: float
    logical_call_count: int
    request_attempt_count: int
    authentication_request_count: int
    redirect_hop_count: int
    unique_endpoint_count: int | None
    assets_uploaded: int | None
    assets_already_present: int | None
    verified_download_bytes: int | None
    acknowledged_upload_bytes: int | None
    sent_body_bytes: int | None
    received_body_bytes: int | None


@dataclass(frozen=True, slots=True)
class Collection(_Record):
    """Detail coverage independent from the actual operation's result/outcome."""

    complete: bool
    missing_request_count: int
    failure: Failure | None


def _plain(value: object) -> object:
    """Project a bounded record to JSON primitives, rounding seconds consistently."""
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, float):
        return _seconds(value)
    return value


def _decode(kind: type[_T], raw: str) -> _T:
    """Read owned records, ignoring additive fields within the current private layout."""
    data = json.loads(raw)
    if data.get("failure") is not None:
        data["failure"] = Failure(**data["failure"])
    if data.get("range") is not None:
        data["range"] = Range(**data["range"])
    return kind(**{field.name: data[field.name] for field in fields(kind) if field.name in data})


@dataclass(frozen=True)
class _Array:
    """A single-pass JSON array whose items are never collected into a list."""

    items: Iterator[object]


def _write_json(output: TextOutput, value: object, indent: int | None, depth: int = 0) -> None:
    """Write bounded primitives or lazy arrays; propagate the original sink exception."""
    if is_dataclass(value) and not isinstance(value, (type, _Array)):
        value = _plain(value)
    if isinstance(value, Mapping):
        mapping = True
        items: Iterator[tuple[object, object]] = iter(value.items())
    elif isinstance(value, _Array):
        mapping = False
        items = ((None, item) for item in value.items)
    else:
        _emit(output, json.dumps(value, ensure_ascii=True, allow_nan=False))
        return
    opening, closing = ("{", "}") if mapping else ("[", "]")
    _emit(output, opening)
    count = 0
    for key, item in items:
        if count:
            _emit(output, ",")
        if indent is not None:
            _emit(output, "\n" + " " * (indent * (depth + 1)))
        if mapping:
            _emit(output, json.dumps(key) + (": " if indent is not None else ":"))
        _write_json(output, item, indent, depth + 1)
        count += 1
    if count and indent is not None:
        _emit(output, "\n" + " " * (indent * depth))
    _emit(output, closing)


def _emit(output: TextOutput, text: str) -> None:
    """Detect short writes without flushing, closing or retrying a borrowed sink."""
    if output.write(text) != len(text):
        raise RequestReportError("report_export", "export")


class _Invocation:
    """Constant-size accounting for one allocated top-level operation, even after overflow."""

    def __init__(
        self, collector: RequestReportCollector, ordinal: int, name: str,
        direction: Direction, source: str | None, destination: str | None,
    ) -> None:
        """Retain bounded operation identity; unsafe URL locations live only in budgeted storage."""
        self.collector = collector
        self.ordinal = ordinal
        self.operation = Operation(
            f"op-{ordinal}", name, direction,
            source if collector._url_redaction == "safe" else None,
            destination if collector._url_redaction == "safe" else None,
            "succeeded", None, datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        )
        self.started = time.perf_counter()
        self.finished: float | None = None
        self.key = os.urandom(32)
        self.next_id = 0
        self.calls = 0
        self.requests = 0
        self.auth_requests = 0
        self.redirects = 0
        self.missing = 0
        self.first_remote: float | None = None
        self.last_remote: float | None = None
        self.sent: int | None = 0
        self.received: int | None = 0
        self.uploaded: int | None = None
        self.present: int | None = None
        self.verified_bytes: int | None = None
        self.acknowledged_bytes: int | None = None
        self.failure: RequestReportError | None = None
        self.active_requests = 0
        self.active_scopes = 0
        self.publication_uncertain = False

    def identity(self, prefix: str) -> str:
        """Allocate an invocation-local opaque id while holding the collector lock."""
        self.next_id += 1
        return f"{prefix}-{self.next_id}"

    def freeze(self, error: RequestReportError) -> None:
        """Retain only the first safe collection error; detail writes never resume."""
        if self.failure is None:
            self.failure = RequestReportError(error.code, error.stage)

    def label(self, value: str) -> str:
        """Sanitize a caller label, freezing coverage with a bounded marker if expansion exceeds records."""
        shown = sanitize_report_text(value)
        if len(shown) > 32768:
            self.freeze(RequestReportError("report_coverage"))
            return "<redacted:oversized-metadata>"
        return shown

    def get(self, kind: str, key: str) -> tuple[str, str] | None:
        """Resolve detail without a Python cache; read failure freezes observation too."""
        if self.failure is not None:
            return None
        try:
            return self.collector._store.get(self.ordinal, kind, key)
        except RequestReportError as error:
            self.freeze(error)
        except (sqlite3.Error, OSError, ArtifactError):
            self.freeze(RequestReportError("spool_read"))
        except BaseException:
            self.freeze(RequestReportError("spool_read"))
            raise
        return None

    def put(
        self, kind: str, key: str, ordering: str, record: _Record | int,
        *, group_id: str | None = None, extra: tuple[tuple[str, tuple], ...] = (),
    ) -> bool:
        """Freeze detail on failed writes; propagate interruption only after recording incompleteness."""
        if self.failure is not None:
            return False
        try:
            if isinstance(record, Call):
                record = replace(record, group_id=self.resolve_group(record.group_id))
                group_id = record.group_id
            elif group_id is not None:
                group_id = self.resolve_group(group_id)
            if self.failure is not None:
                return False
            data = json.dumps(_plain(record), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            self.collector._store.write([(
                "INSERT INTO records VALUES (?,?,?,?,?,?) ON CONFLICT(operation,kind,key) "
                "DO UPDATE SET ordering=excluded.ordering,data=excluded.data",
                (self.ordinal, kind, key, ordering, data, group_id),
            ), *extra])
            return True
        except RequestReportError as error:
            self.freeze(error)
            return False
        except (sqlite3.Error, OSError, ArtifactError):
            self.freeze(RequestReportError("spool_write"))
            return False
        except BaseException:
            self.freeze(RequestReportError("spool_write"))
            raise

    def resolve_group(self, identity: str, *, retained: bool = False) -> str:
        """Resolve a stable provisional handle to its single canonical digest identity.

        Retained iteration reads aliases even after detail collection freezes;
        its enclosing iterator normalizes and records any storage read failure.
        Observer lookups instead stop with the normal frozen-detail policy.
        """
        alias = self.collector._store.get(self.ordinal, "group_alias", identity) if retained else (
            self.get("group_alias", identity)
        )
        return identity if alias is None else alias[0]

    def rows(
        self, kind: str, record_type: type[_T], group_id: str | None = None,
    ) -> Iterator[_T]:
        """Yield typed detail; read errors freeze collection and propagate to the consumer."""
        try:
            if kind.startswith("reference:"):
                kind = "reference:" + self.resolve_group(kind.split(":", 1)[1], retained=True)
            for raw in self.collector._store.rows(self.ordinal, kind, group_id):
                record = _decode(record_type, raw)
                if isinstance(record, Call):
                    yield replace(record, group_id=self.resolve_group(record.group_id, retained=True))
                elif isinstance(record, Reference) and record.parent_group_id is not None:
                    yield replace(record, parent_group_id=self.resolve_group(
                        record.parent_group_id, retained=True,
                    ))
                else:
                    yield record
        except (RequestReportError, sqlite3.Error, OSError, ArtifactError) as error:
            failure = RequestReportError(error.code, error.stage) if isinstance(
                error, RequestReportError
            ) else RequestReportError("spool_read")
            with self.collector._store.lock:
                self.freeze(failure)
            raise failure from None


class ReportScope:
    """Explicit observer/worker capability for one operation scope.

    Pass ``bind()`` explicitly to worker threads; ContextVars are not implicitly
    copied across workers. Observer methods serialize only metadata writes.
    All children contribute to their root exactly once; scope/result objects
    are not added to existing operation result types.
    URL-recording methods revalidate current unsafe diagnostic eligibility and
    deliver any renewed warning before acquiring the metadata lock.
    """

    def __init__(self, invocation: _Invocation, record: Scope) -> None:
        """Borrow invocation storage; this scope never owns its collector or streams."""
        self._inv = invocation
        self.record = record
        self._finished = False

    def _check(self) -> None:
        """Reject observers after this scope/operation completes or its collector closes."""
        self._inv.collector._check()
        if self._finished:
            raise RuntimeError("Request-report scope is complete")
        if self._inv.finished is not None:
            raise RuntimeError("Request-report operation is complete")

    def _prepare_url_capture(self) -> None:
        """Check lifetime and current unsafe warning/verbosity before metadata locking."""
        self._check()
        self._inv.collector._warn_unsafe_urls()

    def bind(self) -> AbstractContextManager[ReportScope]:
        """Bind this live scope in a worker and restore its prior context on exit.

        Drain workers before their owning scope exits; closed scopes reject
        both new bindings and further observation.
        """
        return _ScopeBinding(self)

    def add_group(
        self, name: str, *, category: Category = "asset", kind: GroupKind | None = None,
        digest: str | None = None, digest_source: DigestSource | None = None, verified: bool = False,
        order: int | None = None,
    ) -> str:
        """Retain a deterministic first truthful identity; repeated digests share one group.

        Unknown identities can be reconciled with ``update_group`` after actual
        response or verification metadata arrives. References are never folded
        into this bounded record. ``order`` is an optional zero-based graph/
        selection ordinal for groups declared by concurrent workers.
        For a shared digest, the earliest supplied ordinal and its label/kind win.
        Repeated declarations strengthen verification but never weaken it.
        Oversized sanitized names freeze collection coverage without rejecting the operation.
        """
        if order is not None:
            _count(order)
        with self._inv.collector._store.lock:
            self._check()
            if category == "authentication":
                return "authentication"
            if category not in {"discovery", "asset"} or kind not in {
                None, "unknown", "index", "manifest", "config", "layer", "content", "blob",
            } or digest_source not in {None, "requested", "descriptor", "response_header", "verified"}:
                raise ValueError("Invalid request-report group")
            _digest(digest)
            if digest is not None:
                existing = self._inv.get("digest", digest)
                if existing:
                    identity = json.loads(existing[1])
                    if order is not None or verified:
                        current = self._inv.get("group", identity)
                        if current is not None:
                            original = _decode(Group, current[1])
                            record, ordering = original, current[0]
                            proposed = ordering if order is None else ordering[0] + f"{order:020}"
                            if proposed < ordering:
                                ordering = proposed
                                record = replace(record,
                                                 name=self._inv.label(name), kind=kind)
                            if verified and not record.verified:
                                record = replace(
                                    record, verified=True,
                                    digest_source=digest_source or record.digest_source,
                                )
                            if ordering != current[0] or record != original:
                                self._inv.put("group", identity, ordering, record)
                    return identity
            if category == "discovery":
                discovery = self._inv.resolve_group("discovery")
                existing = self._inv.get("group", discovery)
                if existing:
                    return discovery
            identity = "discovery" if category == "discovery" else self._inv.identity("group")
            group = Group(identity, category, self._inv.label(name), kind, digest,
                          digest_source, verified)
            ordinal = self._inv.next_id if order is None else order
            ordering = ("1" if category == "discovery" else "2") + f"{ordinal:020}"
            if self._inv.put("group", identity, ordering, group) and digest is not None:
                self._put_digest(digest, identity)
            return identity

    def _put_digest(self, digest: str, group_id: str) -> None:
        """Persist a validated lookup; cancellation freezes detail before propagating unchanged."""
        if self._inv.failure is not None:
            return
        try:
            self._inv.collector._store.write([(
                "INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)",
                (self._inv.ordinal, "digest", digest, digest, json.dumps(group_id)),
            )])
        except RequestReportError as error:
            self._inv.freeze(error)
        except (sqlite3.Error, OSError, ArtifactError):
            self._inv.freeze(RequestReportError("spool_write"))
        except BaseException:
            self._inv.freeze(RequestReportError("spool_write"))
            raise

    def update_group(
        self, group_id: str, *, digest: str, digest_source: DigestSource, verified: bool = False,
    ) -> None:
        """Merge shared identities without weakening known classification or verification.

        Earliest metadata wins unless its kind is an unknown placeholder and
        the other identity has a known kind/name. Existing observer handles
        remain valid aliases of the canonical content address.
        """
        _digest(digest)
        if digest_source not in {"requested", "descriptor", "response_header", "verified"}:
            raise ValueError("Invalid request-report digest source")
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            group_id = self._inv.resolve_group(group_id)
            current = self._required("group", group_id)
            if current is None:
                return
            group = _decode(Group, current[1])
            if group.digest is not None and group.digest != digest:
                raise ValueError("Request-report asset digest changed")
            existing = self._inv.get("digest", digest)
            if existing is not None and json.loads(existing[1]) != group_id:
                canonical = json.loads(existing[1])
                target = self._required("group", canonical)
                if target is None:
                    return
                known = _decode(Group, target[1])
                first = group if current[0] < target[0] else known
                other = known if first is group else group
                classification = (
                    other if first.kind in {None, "unknown"} and other.kind not in {None, "unknown"}
                    else first
                )
                record = replace(
                    first, id=canonical, digest=digest, name=classification.name, kind=classification.kind,
                    digest_source=known.digest_source if known.verified else digest_source,
                    verified=known.verified or verified,
                )
                try:
                    self._inv.collector._store.move_group_details(
                        self._inv.ordinal, group_id, canonical,
                    )
                except RequestReportError as error:
                    self._inv.freeze(error)
                    return
                except (sqlite3.Error, OSError, ArtifactError):
                    self._inv.freeze(RequestReportError("spool_write"))
                    return
                except BaseException:
                    self._inv.freeze(RequestReportError("spool_write"))
                    raise
                self._inv.put("group", canonical, min(current[0], target[0]), record, extra=(
                    ("INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)",
                     (self._inv.ordinal, "group_alias", group_id, canonical, "{}")),
                    ("DELETE FROM records WHERE operation=? AND kind=? AND key=?",
                     (self._inv.ordinal, "group", group_id)),
                ))
                return
            if self._inv.put("group", group_id, current[0], replace(
                group, digest=digest,
                digest_source=group.digest_source if group.verified else digest_source,
                verified=group.verified or verified,
            )) and existing is None:
                self._put_digest(digest, group_id)

    def add_reference(self, group_id: str, reference: Reference) -> None:
        """Append every descriptor occurrence in source order, including repeated uses.

        Unrepresentable observed platform metadata freezes detail with an
        explicit coverage failure, without rejecting the underlying transfer.
        """
        with self._inv.collector._store.lock:
            self._check()
            if reference.role not in {"root", "manifest", "subject", "config", "layer", "content", "blob"}:
                raise ValueError("Invalid request-report reference role")
            if reference.ordinal is not None:
                _count(reference.ordinal)
            if self._inv.failure is not None:
                return
            group_id = self._inv.resolve_group(group_id)
            self._required("group", group_id)
            if reference.parent_group_id is not None:
                parent = self._inv.resolve_group(reference.parent_group_id)
                self._required("group", parent)
                reference = replace(reference, parent_group_id=parent)
            try:
                platform = None if reference.platform is None else sanitize_report_text(reference.platform)
                reference = replace(reference, platform=platform)
            except ValueError:
                self._inv.freeze(RequestReportError("report_coverage"))
                return
            identity = self._inv.identity("reference")
            self._inv.put("reference:" + group_id, identity, f"{self._inv.next_id:020}", reference)

    def describe_group(self, group_id: str, *, kind: GroupKind, name: str | None = None) -> None:
        """Describe an asset without inventing a digest; expanded names freeze coverage, not the operation."""
        if kind not in {"unknown", "index", "manifest", "config", "layer", "content", "blob"}:
            raise ValueError("Invalid request-report group kind")
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            group_id = self._inv.resolve_group(group_id)
            current = self._required("group", group_id)
            if current is not None:
                ordering, raw = current
                record = _decode(Group, raw)
                self._inv.put("group", group_id, ordering, replace(
                    record, name=record.name if name is None else self._inv.label(name), kind=kind,
                ))

    def record_verified_download(self, digest: str, size: int) -> None:
        """Count verified entity bytes once per address, independently of requests/publication.

        Nested receipts contribute to the same disk-backed set. Repeated reads,
        graph verification and range restarts cannot inflate the total. Call only
        after hashing succeeds; HTTP lengths alone are not verification.
        """
        _digest(digest)
        _count(size)
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                self._inv.verified_bytes = None
                return
            identity = self._inv.get("digest", digest)
            if identity is None:
                if self._inv.failure is not None:
                    self._inv.verified_bytes = None
                    return
                raise ValueError("Unresolved request-report download identity")
            group_id = json.loads(identity[1])
            self.update_group(group_id, digest=digest, digest_source="verified", verified=True)
            if self._inv.get("verified_download", digest) is None:
                if self._inv.put("verified_download", digest, digest, size):
                    self._inv.verified_bytes = (self._inv.verified_bytes or 0) + size
            if self._inv.failure is not None:
                self._inv.verified_bytes = None

    def _required(self, kind: str, key: str) -> tuple[str, str] | None:
        """Reject invalid foreign keys; return None only after explicit collection failure."""
        value = self._inv.get(kind, key)
        if value is None and self._inv.failure is None:
            raise ValueError("Unresolved request-report identity")
        return value

    def start_call(
        self, group_id: str, url: str, *, call_id: str | None = None, attempt: int = 1,
        reason: Reason = "initial", related_call_id: str | None = None,
        related_call_attempt: int | None = None, byte_range: Range | None = None,
        registry_path: bool = False,
        upload_id: str | None = None, chunk_index: int | None = None,
        url_context: ReportURLContext | None = None,
    ) -> str:
        """Allocate an attempt before dispatch with explicit retry/cause and URL provenance.

        ``url_context`` authorizes only matching public endpoint components and
        is discarded before storage. Legacy ``registry_path`` alone grants no
        resource-path trust; conflicting hints raise a fixed ValueError.
        """
        _count(attempt, minimum=1)
        if chunk_index is not None:
            _count(chunk_index)
        if reason not in {"initial", "authentication", "retry", "range_restart"}:
            raise ValueError("Invalid request-report retry reason")
        self._prepare_url_capture()
        endpoint = sanitize_report_url(
            url, registry_path=registry_path, url_context=url_context,
            url_redaction=self._inv.collector._url_redaction,
        )
        with self._inv.collector._store.lock:
            self._check()
            group_id = self._inv.resolve_group(group_id)
            if upload_id is not None:
                self._required("scope", upload_id)
            if (related_call_id is None) != (related_call_attempt is None):
                raise ValueError("Incomplete request-report causal identity")
            if related_call_attempt is not None:
                _count(related_call_attempt, minimum=1)
                if self._inv.get("call", f"{related_call_id}:{related_call_attempt}") is None:
                    if self._inv.failure is None:
                        raise ValueError("Unresolved request-report causal identity")
                    related_call_id = related_call_attempt = None
            if group_id != "authentication" and self._inv.failure is None:
                self._required("group", group_id)
            if call_id is None:
                if attempt != 1:
                    raise ValueError("Initial request-report attempt must be one")
                call_id = self._inv.identity("authcall" if group_id == "authentication" else "call")
                self._inv.calls += 1
                logical_order = f"{self._inv.next_id:020}"
            elif self._inv.failure is None:
                first = self._required("call", f"{call_id}:1")
                if attempt <= 1:
                    raise ValueError("Retry attempt must increase")
                self._required("call", f"{call_id}:{attempt - 1}")
                logical_order = first[0].split(":")[0] if first else "0" * 20
                if (first is not None
                        and self._inv.resolve_group(_decode(Call, first[1]).group_id) != group_id):
                    raise ValueError("Request-report retry changed its group")
                if self._inv.get("call", f"{call_id}:{attempt}") is not None:
                    raise ValueError("Duplicate request-report attempt")
            else:
                logical_order = "0" * 20
            record = Call(call_id, self.record.id, group_id, attempt, reason,
                          related_call_id, related_call_attempt, byte_range, endpoint,
                          upload_id=upload_id, chunk_index=chunk_index)
            self._inv.put("call", f"{call_id}:{attempt}",
                          f"{logical_order}:{attempt:020}", record)
            return call_id

    def annotate_call(self, call_id: str, attempt: int, annotation: CallAnnotation) -> None:
        """Attach a known existence/mount outcome to this actual attempt, retaining its status."""
        if annotation not in {"missing_blob", "already_present", "mounted", "mount_not_accepted"}:
            raise ValueError("Invalid request-report call annotation")
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            key = f"{call_id}:{_count(attempt, minimum=1)}"
            retained = self._required("call", key)
            if retained is not None:
                ordering, raw = retained
                self._inv.put("call", key, ordering, replace(
                    _decode(Call, raw), annotation=annotation,
                ))

    def finish_call(
        self, call_id: str, attempt: int, *, state: ChainState,
        final_url: str | None = None, last_url: str | None = None,
        redirect_response_s: float | None = None, chain_headers_s: float | None = None,
        chain_elapsed_s: float | None = None, registry_path: bool = False,
        url_context: ReportURLContext | None = None,
    ) -> None:
        """Retain terminal facts, applying selected URL disclosure and supplied origin context.

        A proposed redirect never implies a dispatched or successful final
        endpoint. Context is not retained and cannot change endpoint equality.
        """
        if state not in {"complete", "blocked", "failed", "cancelled", "incomplete"}:
            raise ValueError("Invalid request-report chain state")
        self._prepare_url_capture()
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            key = f"{call_id}:{_count(attempt, minimum=1)}"
            retained = self._required("call", key)
            if retained is None:
                return
            ordering, raw = retained
            record = _decode(Call, raw)
            self._inv.put("call", key, ordering, replace(
                record, chain_state=state,
                final_endpoint=None if final_url is None else sanitize_report_url(
                    final_url, registry_path=registry_path, url_context=url_context,
                    url_redaction=self._inv.collector._url_redaction),
                last_endpoint=None if last_url is None else sanitize_report_url(
                    last_url, registry_path=registry_path, url_context=url_context,
                    url_redaction=self._inv.collector._url_redaction),
                redirect_response_s=redirect_response_s, chain_headers_s=chain_headers_s,
                chain_elapsed_s=chain_elapsed_s,
            ))

    def start_request(
        self, call_id: str, url: str, method: str, *, attempt: int = 1, hop: int = 0,
        registry_path: bool = False, observed_at: float | None = None,
        url_context: ReportURLContext | None = None,
    ) -> int:
        """Number dispatches under lock, counting failed/interrupted recording as missing detail.

        Safe-mode raw URLs are discarded after keyed endpoint equality is computed.
        HTTP method tokens are retained verbatim without an arbitrary length cap.
        ``observed_at`` is a captured perf_counter timestamp; omitted timestamps
        are sampled at entry, before metadata locking/persistence.
        ``url_context`` affects only the persisted display, never the keyed
        fingerprint computed from the actual prepared URL below. Malformed
        authorities raise fixed errors without retaining raw parser exceptions.
        """
        now = _timestamp(observed_at)
        _count(attempt, minimum=1)
        _count(hop)
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", method):
            raise ValueError("Invalid request-report method")
        self._prepare_url_capture()
        endpoint = sanitize_report_url(
            url, registry_path=registry_path, url_context=url_context,
            url_redaction=self._inv.collector._url_redaction,
        )
        host = port = None
        try:
            parsed = urlsplit(url)
            host, port = parsed.hostname, parsed.port
        except ValueError:
            parsed = None
        if parsed is None or host is None:
            raise ValueError("Invalid request-report endpoint")
        port = port if port is not None else (443 if parsed.scheme.lower() == "https" else 80)
        equality = json.dumps((parsed.scheme.lower(), host.lower(),
                               port, parsed.path or "/"), separators=(",", ":")).encode()
        with self._inv.collector._store.lock:
            self._check()
            invocation = self._inv
            call = invocation.get("call", f"{call_id}:{attempt}") if invocation.failure is None else None
            if call is None and invocation.failure is None:
                raise ValueError("Unresolved request-report call")
            hop_key = f"{call_id}:{attempt}:{hop}"
            if invocation.get("hop", hop_key) is not None:
                raise ValueError("Duplicate physical request-report hop")
            record_call = _decode(Call, call[1]) if call is not None else None
            invocation.requests += 1
            invocation.active_requests += 1
            if (record_call is not None and record_call.group_id == "authentication"
                    or record_call is None and call_id.startswith("authcall-")):
                invocation.auth_requests += 1
            if hop:
                invocation.redirects += 1
            if invocation.first_remote is None or now < invocation.first_remote:
                invocation.first_remote = now
            if invocation.last_remote is None or now > invocation.last_remote:
                invocation.last_remote = now
            sequence = invocation.requests
            request = Request(sequence, call_id, attempt, hop, method, endpoint, None, None,
                              _seconds(now - invocation.started))
            stored = False
            try:
                stored = invocation.put("request", str(sequence),
                                        (call[0] if call else "") + f":{hop:020}", request,
                                        group_id=None if record_call is None else record_call.group_id,
                                        extra=(
                    ("INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)",
                     (invocation.ordinal, "hop", hop_key, hop_key, json.dumps(sequence))),
                    ("INSERT OR IGNORE INTO endpoints VALUES (?,?)",
                     (invocation.ordinal, hmac.digest(invocation.key, equality, "sha256"))),
                ))
            finally:
                if not stored:
                    invocation.missing += 1
            return sequence

    def record_headers(self, sequence: int, status: int | None, *, observed_at: float | None = None) -> None:
        """Record header arrival using a captured perf_counter timestamp, or sample at entry.

        No header values are accepted or retained; metadata persistence cannot
        move the observed arrival boundary. An explicit ``None`` status retains
        arrival timing when the transport's status cannot fit the report schema.
        """
        now = _timestamp(observed_at)
        if status is not None and (type(status) is not int or not 100 <= status <= 599):
            raise ValueError("Invalid request-report response status")
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            retained = self._required("request", str(_count(sequence, minimum=1)))
            if retained is None:
                return
            ordering, raw = retained
            record = _decode(Request, raw)
            if record.headers_s is not None or record.elapsed_s is not None:
                raise ValueError("Request-report headers already recorded or request completed")
            self._inv.put("request", str(sequence), ordering, replace(
                record, status=status,
                headers_s=_seconds(max(
                    0.0, now - self._inv.started - record.started_offset_s)),
            ))

    def finish_request(
        self, sequence: int, *, body_state: BodyState,
        sent_body_bytes: int | None = None, received_body_bytes: int | None = None,
        error: BaseException | None = None, stage: Stage = "body",
        redirect_to_sequence: int | None = None, redirect_target: str | None = None,
        registry_path: bool = False, observed_at: float | None = None,
        url_context: ReportURLContext | None = None,
    ) -> None:
        """Observe completion once, rejecting invalid metadata before mutating accounting.

        ``observed_at`` is the captured perf_counter terminal boundary, sampled
        at entry when omitted; later locking/persistence does not inflate it.
        A redirect target must already be resolved against the actual prepared
        URL; its own context is applied before any accounting or storage.
        """
        now = _timestamp(observed_at)
        _count(sequence, minimum=1)
        if body_state not in {"complete", "incomplete", "not_received", "unknown"}:
            raise ValueError("Invalid request-report body state")
        for count in (sent_body_bytes, received_body_bytes):
            if count is not None:
                _count(count)
        if redirect_to_sequence is not None:
            _count(redirect_to_sequence, minimum=1)
        self._prepare_url_capture()
        failure = None if error is None else Failure.from_exception(error, stage)
        target = None if redirect_target is None else sanitize_report_url(
            redirect_target, registry_path=registry_path, url_context=url_context,
            url_redaction=self._inv.collector._url_redaction)
        with self._inv.collector._store.lock:
            self._check()
            invocation = self._inv
            retained = None
            if invocation.failure is None:
                retained = self._required("request", str(sequence))
                if retained is not None and _decode(Request, retained[1]).elapsed_s is not None:
                    raise ValueError("Request-report dispatch already completed")
            if invocation.active_requests <= 0:
                raise ValueError("Request-report dispatch already completed")
            invocation.active_requests -= 1
            if invocation.last_remote is None or now > invocation.last_remote:
                invocation.last_remote = now
            invocation.sent = _total(invocation.sent, sent_body_bytes)
            invocation.received = _total(invocation.received, received_body_bytes)
            if invocation.failure is not None or retained is None:
                return
            ordering = retained[0]
            record = _decode(Request, retained[1])
            elapsed = _seconds(max(0.0, now - invocation.started - record.started_offset_s))
            invocation.put("request", str(sequence), ordering, replace(
                record, failure=failure,
                elapsed_s=elapsed, full_response_s=elapsed if body_state == "complete" else None,
                body_state=body_state, sent_body_bytes=sent_body_bytes,
                received_body_bytes=received_body_bytes,
                redirect_to_sequence=(
                    record.redirect_to_sequence if redirect_to_sequence is None else redirect_to_sequence
                ),
                redirect_target=record.redirect_target if target is None else target,
            ))

    def record_redirect(
        self, sequence: int, target: str, *, next_sequence: int | None = None,
        registry_path: bool = False,
        url_context: ReportURLContext | None = None,
    ) -> None:
        """Attach a sanitized target and, only after dispatch, the actual next hop.

        Redirect bodies may have reached EOF before the next dispatch; linking
        them must not move their already measured terminal time.
        Supply an absolute resolved target and provenance for that target's
        origin, not inherited registry trust for a foreign destination.
        """
        self._prepare_url_capture()
        target = sanitize_report_url(
            target, registry_path=registry_path, url_context=url_context,
            url_redaction=self._inv.collector._url_redaction,
        )
        if next_sequence is not None:
            _count(next_sequence, minimum=1)
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            retained = self._required("request", str(_count(sequence, minimum=1)))
            if retained is not None:
                ordering, raw = retained
                self._inv.put("request", str(sequence), ordering, replace(
                    _decode(Request, raw), redirect_target=target,
                    redirect_to_sequence=next_sequence,
                ))

    def record_request_failure(
        self, sequence: int, error: BaseException, *, stage: Stage,
    ) -> None:
        """Retain a hook/cleanup failure even when EOF or explicit close preceded it."""
        failure = Failure.from_exception(error, stage)
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            retained = self._required("request", str(_count(sequence, minimum=1)))
            if retained is not None:
                ordering, raw = retained
                self._inv.put("request", str(sequence), ordering, replace(
                    _decode(Request, raw), failure=failure,
                ))

    def record_asset_totals(
        self, *, assets_uploaded: int | None = None, assets_already_present: int | None = None,
        verified_download_bytes: int | None = None, acknowledged_upload_bytes: int | None = None,
    ) -> None:
        """Set top-level deduplicated totals, never inferring verification from HTTP lengths.

        Nested observers must supply facts to their operation's aggregation
        owner, not replace parent totals with a child's partial summary.
        """
        with self._inv.collector._store.lock:
            self._check()
            if self.record.parent_id is not None:
                raise ValueError("Request-report totals belong to the top-level operation")
            values = (assets_uploaded, assets_already_present,
                      verified_download_bytes, acknowledged_upload_bytes)
            for value in values:
                if value is not None:
                    _count(value)
            self._inv.uploaded, self._inv.present, self._inv.verified_bytes, self._inv.acknowledged_bytes = values

    def record_uploaded_asset(
        self, digest: str, size: int | None = None, *, already_present: bool = False,
    ) -> None:
        """Aggregate acknowledged uploads or existing/mounted assets once per content address.

        Call only after the operation's existing acknowledgement checks succeed.
        Sizes are accepted logical payload bytes, never transport/body estimates.
        Unknown uploaded sizes keep the byte total unknown. Uploading an address
        previously skipped promotes it from present to uploaded; root aliases
        remain separate calls but cannot inflate unique asset/byte totals.
        """
        _digest(digest)
        if size is not None:
            _count(size)
        with self._inv.collector._store.lock:
            self._check()
            if self._inv.failure is not None:
                return
            self._required("digest", digest)
            if self._inv.uploaded is None and self._inv.present is None:
                self._inv.uploaded = self._inv.present = self._inv.acknowledged_bytes = 0
            previous = self._inv.get("uploaded_asset", digest)
            if previous is not None and (already_present or json.loads(previous[1]) == 1):
                return
            if self._inv.put("uploaded_asset", digest, digest, 0 if already_present else 1):
                if already_present:
                    self._inv.present = (self._inv.present or 0) + 1
                else:
                    self._inv.uploaded = (self._inv.uploaded or 0) + 1
                    if previous is not None:
                        self._inv.present = (self._inv.present or 0) - 1
                    self._inv.acknowledged_bytes = _total(self._inv.acknowledged_bytes, size)

    def mark_publication_uncertain(self, *, sequence: int | None = None) -> None:
        """Record publication uncertainty and optionally annotate its actual failed dispatch.

        A publisher supplies this decision only for a dispatched mutation with
        no acknowledgement. Never issue a probe to resolve uncertainty.
        """
        with self._inv.collector._store.lock:
            self._check()
            self._inv.publication_uncertain = True
            if sequence is not None and self._inv.failure is None:
                retained = self._required("request", str(_count(sequence, minimum=1)))
                if retained is not None:
                    ordering, raw = retained
                    record = _decode(Request, raw)
                    if record.failure is not None:
                        self._inv.put("request", str(sequence), ordering, replace(
                            record, failure=replace(record.failure, publication_uncertain=True),
                        ))


def _digest(value: str | None) -> None:
    """Accept only actual hex digest identities, never arbitrary secret-bearing labels."""
    if value is not None and not re.fullmatch(
        r"(?:sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128})", value
    ):
        raise ValueError("Invalid request-report digest")


def _total(previous: int | None, count: int | None) -> int | None:
    """Keep unknown observed byte totals unknown across repeated attempts."""
    return None if previous is None or count is None else previous + count


class _ScopeBinding(AbstractContextManager[ReportScope]):
    """Restore a worker's prior ContextVar token without owning/finalizing the operation."""

    def __init__(self, scope: ReportScope) -> None:
        """Borrow an active scope; entering checks that its collector is still live."""
        self.scope = scope
        self.token: Token[ReportScope | None] | None = None

    def __enter__(self) -> ReportScope:
        """Activate this explicit scope in the current thread/task only."""
        with self.scope._inv.collector._store.lock:
            self.scope._check()
            if self.token is not None:
                raise RuntimeError("Request-report binding is already entered")
            self.token = _active_scope.set(self.scope)
        return self.scope

    def __exit__(self, exc_type, exc, traceback) -> Literal[False]:
        """Restore context on success, failure and cancellation."""
        if self.token is None:
            raise RuntimeError("Request-report binding was not entered")
        _active_scope.reset(self.token)
        self.token = None
        return False


class _OperationContext(AbstractContextManager[ReportScope]):
    """Finalize nested/root scope facts while preserving immutable primary exceptions."""

    def __init__(
        self, collector: RequestReportCollector, name: str, direction: Direction,
        source: str | None, destination: str | None, independent: bool,
    ) -> None:
        """Bound sanitized operation labels; oversized expansion becomes explicit lost coverage on entry."""
        self.collector = collector
        self.name = sanitize_report_text(name)
        self.direction = direction
        self.source = sanitize_report_location(source, url_redaction=collector._url_redaction)
        self.destination = sanitize_report_location(destination, url_redaction=collector._url_redaction)
        self.coverage_lost = False
        for field in ("name", "source", "destination"):
            value = getattr(self, field)
            if (field != "name" and collector._url_redaction == "unsafe"
                    and value is not None and re.match(r"https?://", value, re.IGNORECASE)):
                continue
            if value is not None and len(value) > 32768:
                setattr(self, field, "<redacted:oversized-metadata>")
                self.coverage_lost = True
        self.independent = independent
        self.binding: _ScopeBinding

    def __enter__(self) -> ReportScope:
        """Revalidate invocation disclosure before attaching or allocating budgeted operation records."""
        self.collector._check()
        self.collector._warn_unsafe_urls()
        with self.collector._store.lock:
            self.collector._check()
            parent = _active_scope.get()
            parent_id = None
            if (not self.independent and parent is not None
                    and parent._inv.collector is self.collector):
                parent._check()
                invocation = parent._inv
                parent_id = parent.record.id
            else:
                ordinal = self.collector._next_operation + 1
                invocation = _Invocation(self.collector, ordinal, self.name, self.direction,
                                         self.source, self.destination)
                try:
                    data = (
                        json.dumps(_plain(replace(
                            invocation.operation, source=self.source, destination=self.destination,
                        )), ensure_ascii=True, allow_nan=False, separators=(",", ":"))
                        if self.collector._url_redaction == "unsafe" else "{}"
                    )
                    self.collector._store.write([(
                        "INSERT INTO records(operation,kind,key,ordering,data) VALUES (?,?,?,?,?)",
                        (ordinal, "invocation", "root", "0", data),
                    )])
                except RequestReportError as error:
                    invocation.freeze(error)
                except (sqlite3.Error, OSError, ArtifactError):
                    invocation.freeze(RequestReportError("spool_write"))
                self.collector._next_operation = ordinal
                self.collector._invocations[ordinal] = invocation
            self.source = self.destination = None
            if self.coverage_lost:
                invocation.freeze(RequestReportError("report_coverage"))
            identity = invocation.identity("scope")
            record = Scope(identity, parent_id,
                           self.name,
                           _seconds(time.perf_counter() - invocation.started))
            invocation.put("scope", identity, f"{invocation.next_id:020}", record)
            invocation.active_scopes += 1
            self.scope = ReportScope(invocation, record)
            self.binding = _ScopeBinding(self.scope)
            return self.binding.__enter__()

    def __exit__(self, exc_type, exc, traceback) -> Literal[False]:
        """Drain-owned callers finalize here; collection failures never replace the operation."""
        invocation = self.scope._inv
        try:
            with self.collector._store.lock:
                ended = time.perf_counter()
                self.scope._finished = True
                try:
                    invocation.put("scope", self.scope.record.id,
                                   f"{int(self.scope.record.id.split('-')[1]):020}", replace(
                                       self.scope.record,
                                       finished_offset_s=_seconds(ended - invocation.started)))
                except BaseException as error:
                    invocation.freeze(RequestReportError("spool_write"))
                    if exc is None:
                        raise
                    report_secondary_failure(exc, error, "Request-report scope finalization")
                finally:
                    invocation.active_scopes -= 1
                    if self.scope.record.parent_id is None:
                        if invocation.active_requests or invocation.active_scopes:
                            invocation.freeze(RequestReportError("report_coverage"))
                        invocation.finished = ended
                        if exc is not None:
                            cancelled = isinstance(
                                exc, (KeyboardInterrupt, CancelledError, AsyncCancelledError),
                            )
                            invocation.operation = replace(
                                invocation.operation, outcome="cancelled" if cancelled else "failed",
                                failure=Failure.from_exception(
                                    exc, "operation",
                                    publication_uncertain=invocation.publication_uncertain),
                            )
        finally:
            self.binding.__exit__(exc_type, exc, traceback)
        return False


class RequestReport:
    """Read-only completed invocation view; all iteration requires a live collector."""

    def __init__(self, invocation: _Invocation) -> None:
        """Borrow the invocation; only the collector may close/delete its store."""
        self._inv = invocation

    @property
    def operation(self) -> Operation:
        """Combine actual outcome with budget-retained unsafe locations, without a Python URL cache.

        Failed retention leaves locations unknown and collection incomplete.
        Persisted-read failures propagate under the existing frozen-detail policy.
        """
        self._inv.collector._check()
        operation = self._inv.operation
        if self._inv.collector._url_redaction == "unsafe":
            retained = next(self._inv.rows("invocation", Operation), None)
            if retained is None:
                if self._inv.failure is None:
                    error = RequestReportError("spool_read")
                    self._inv.freeze(error)
                    raise error
            else:
                operation = replace(operation, source=retained.source, destination=retained.destination)
        return operation

    @property
    def url_redaction(self) -> URLRedaction:
        """Read stored provenance; failed reads freeze collection before propagating."""
        self._inv.collector._check()
        with self._inv.collector._store.lock:
            try:
                return self._inv.collector.url_redaction
            except RequestReportError as error:
                self._inv.freeze(error)
                raise

    @property
    def collection(self) -> Collection:
        """Return exact missing-dispatch accounting and the first sanitized detail failure."""
        self._inv.collector._check()
        error = self._inv.failure
        return Collection(error is None, self._inv.missing,
                          None if error is None else Failure.from_exception(error, "collection"))

    @property
    def summary(self) -> Summary:
        """Return intervals and proven asset totals, even when detail storage is incomplete."""
        self._inv.collector._check()
        invocation = self._inv
        if invocation.finished is None:
            raise RuntimeError("Request-report operation is not complete")
        first, last = invocation.first_remote, invocation.last_remote
        if first is None:
            remote_elapsed = 0.0
        elif last is None:
            raise RequestReportError("report_coverage")
        else:
            remote_elapsed = _seconds(last - first)
        complete = invocation.failure is None
        endpoints = None
        if complete:
            try:
                endpoints = self._inv.collector._store.count_endpoints(invocation.ordinal)
            except (RequestReportError, sqlite3.Error, OSError, ArtifactError):
                invocation.freeze(RequestReportError("spool_read"))
                complete = False
        return Summary(
            _seconds(invocation.finished - invocation.started),
            remote_elapsed,
            invocation.calls, invocation.requests, invocation.auth_requests, invocation.redirects,
            endpoints, invocation.uploaded, invocation.present, invocation.verified_bytes,
            invocation.acknowledged_bytes,
            invocation.sent if complete else None, invocation.received if complete else None,
        )

    def iter_scopes(self) -> Iterator[Scope]:
        """Yield parent-first immutable scope intervals; lost completion remains null."""
        return self._inv.rows("scope", Scope)

    def iter_groups(self) -> Iterator[Group]:
        """Yield Authentication first, then discovery/assets in retained selection order."""
        self._inv.collector._check()
        yield Group("authentication", "authentication", "Authentication", None, None, None, False)
        yield from self._inv.rows("group", Group)

    def iter_references(self, group_id: str) -> Iterator[Reference]:
        """Yield every descriptor occurrence without storing an array on Group."""
        return self._inv.rows("reference:" + group_id, Reference)

    def iter_calls(self) -> Iterator[Call]:
        """Yield grouped logical-call/attempt ordering, retaining all repeated attempts."""
        for group in self.iter_groups():
            yield from self._inv.rows("call", Call, group.id)

    def iter_requests(self) -> Iterator[Request]:
        """Yield grouped physical hops; sequence still reflects actual dispatch order."""
        for group in self.iter_groups():
            yield from self._inv.rows("request", Request, group.id)

    def ensure_unsafe_warning(self) -> None:
        """Publish current-invocation disclosure notices before a caller's custom export.

        Safe reports emit nothing. Unsafe reports reject verbosity zero and
        propagate notice failures before the caller writes any credential URLs.
        The collector must remain open; no report records are changed.
        """
        self._inv.collector._check()
        self._inv.collector._warn_unsafe_urls()

    def _groups_json(self) -> Iterator[dict]:
        """Stream group dictionaries whose reference arrays remain lazy."""
        for group in self.iter_groups():
            yield {
                **{field.name: _plain(getattr(group, field.name)) for field in fields(group)},
                "references": _Array(self.iter_references(group.id)),
            }

    def write_json(self, output: TextOutput, *, indent: int | None = None) -> None:
        """Stream a schema-2 document with persisted, required URL disclosure provenance.

        Accept the shared writable-text protocol, including coordinating proxies.
        Export can be repeated until collector close. Sink exceptions propagate
        unchanged; short writes raise RequestReportError. Failed sinks are never
        retried. ``indent`` must be None or an integer in [0, 8]. Unsafe exports
        reject telemetry verbosity zero before writing any output.
        """
        self._inv.collector._check()
        if indent is not None and (type(indent) is not int or not 0 <= indent <= 8):
            raise ValueError("Invalid request-report JSON indentation")
        mode = self.url_redaction
        self.ensure_unsafe_warning()
        _write_json(output, {
            "type": "request_report", "schema_version": 2, "url_redaction": mode,
            "operation": self.operation,
            "scopes": _Array(self.iter_scopes()), "groups": _Array(self._groups_json()),
            "calls": _Array(self.iter_calls()), "requests": _Array(self.iter_requests()),
            "summary": self.summary, "collection": self.collection,
        }, indent)


class RequestReportCollector(AbstractContextManager["RequestReportCollector"]):
    """Own bounded selected-mode storage, not HTTP clients or operation/output streams.

    Reporting is opt-in. The default 256 MiB budget includes database/journal
    growth; a 2 MiB SQLite cache and <=256-row safe / <=32-row unsafe pages bound detail caches,
    not total application memory. Constant-size accounting is retained per
    top-level operation until close, even if its detail allocation fails. Existing native
    private-namespace prerequisites apply; unsupported platforms fail visibly.
    Explicit ``url_redaction="unsafe"`` retains credential-bearing URLs. It warns
    before capture and publishes its private spool directory/PID; normal close
    deletes owned files but abrupt termination may leave credential-bearing spools.
    Explicit unsafe capture/export at telemetry verbosity zero raises ValueError.
    """

    def __init__(
        self, *, max_spool_bytes: int = 268435456,
        spool_dir: os.PathLike[str] | None = None,
        url_redaction: URLRedaction = "safe",
    ) -> None:
        """Validate budget/mode, then acquire private storage after any unsafe warning."""
        _count(max_spool_bytes, minimum=1)
        self._url_redaction = validate_url_redaction(url_redaction)
        self._warning_config: tuple[object, object] | None = None
        self._warn_unsafe_urls()
        self._store = ReportStore(max_spool_bytes, spool_dir, url_redaction)
        self._invocations: dict[int, _Invocation] = {}
        self._next_operation = 0
        self._closed = False

    def _check(self) -> None:
        """Reject all report/observer access after close."""
        if self._closed:
            raise RuntimeError("Request-report collector is closed")

    @property
    def url_redaction(self) -> URLRedaction:
        """Read immutable stored provenance while live; no setter is provided."""
        self._check()
        return self._store.url_redaction

    @property
    def spool_directory(self) -> os.PathLike[str]:
        """Return the absolute owned namespace while open, never a protected user-path label."""
        self._check()
        return self._store.path.parent

    def _warn_unsafe_urls(self) -> None:
        """Warn for each invocation generation, rejecting telemetry-off before storage/export."""
        if self._url_redaction != "unsafe":
            return
        from regshape.libs.decorators import get_telemetry_config
        from regshape.libs.decorators.output import (
            UNSAFE_URL_WARNING, _require_url_diagnostics, url_diagnostic,
        )

        config = get_telemetry_config()
        _require_url_diagnostics(config.verbosity)
        generation = config._unsafe_warning.generation
        if (self._warning_config is not None and config is self._warning_config[0]
                and generation is self._warning_config[1]):
            return
        if config.url_redaction == "unsafe":
            config.warn_unsafe_urls()
        else:
            url_diagnostic(UNSAFE_URL_WARNING, warning=True)
        self._warning_config = config, generation

    def __enter__(self) -> RequestReportCollector:
        """Borrow this live collector; acquisition already happened at construction."""
        self._check()
        return self

    def operation(
        self, name: str, direction: Direction, *, source: str | None = None,
        destination: str | None = None, independent: bool = False,
    ) -> AbstractContextManager[ReportScope]:
        """Create a root or nested scope; explicit independence never resets a parent."""
        self._check()
        if direction not in {"pull", "push"}:
            raise ValueError("Invalid request-report direction")
        self._warn_unsafe_urls()
        return _OperationContext(self, name, direction, source, destination, independent)

    def iter_reports(self) -> Iterator[RequestReport]:
        """Yield completed top-level scopes in invocation order, without materializing arrays."""
        with self._store.lock:
            self._check()
            last = self._next_operation
        for ordinal in range(1, last + 1):
            with self._store.lock:
                self._check()
                invocation = self._invocations[ordinal]
                report = RequestReport(invocation) if invocation.finished is not None else None
            if report is not None:
                yield report

    def close(self) -> None:
        """Idempotently destroy ephemeral keys and delete only this collector's spool.

        A sole cleanup failure propagates and can be retried. Collection failures
        are raised by context exit, not close, allowing explicit report inspection.
        """
        with self._store.lock:
            if self._store.closed:
                return
            self._closed = True
            for invocation in self._invocations.values():
                invocation.key = b""
            self._store.close()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Raise sole collection/cleanup failures only after in-lifetime report access.

        An active immutable operation/sink/cancellation exception always wins;
        secondary failures use the repository's type-only diagnostic helper.
        """
        failure = next((inv.failure for inv in self._invocations.values()
                        if inv.failure is not None), None)
        primary = exc if exc is not None else failure
        try:
            self.close()
        except BaseException as cleanup:
            if primary is None:
                raise
            report_secondary_failure(primary, cleanup, "Request-report cleanup")
        if exc is not None and failure is not None:
            report_secondary_failure(exc, failure, "Request-report collection")
        elif failure is not None:
            raise failure
        return False


def request_report_scope(
    name: str, direction: Direction, *, source: str | None = None,
    destination: str | None = None,
) -> AbstractContextManager[ReportScope | None]:
    """Enable an operation from TelemetryConfig, acquiring nothing when reporting is disabled.

    Operations, not telemetry-session exit, choose their reporting boundaries.
    If configured without an existing collector, a caller-owned factory acquires
    one at the first scope, after command preflight. Acquisition is serialized
    per configuration. Callback failures propagate; an acquired collector remains
    installed for caller cleanup even when subsequent mode validation rejects it.
    This helper does not automatically instrument legacy operations or emit text.
    """
    from regshape.libs.decorators import get_telemetry_config

    config = get_telemetry_config()
    config.validate_url_mode()
    if config.verbosity == 0:
        return nullcontext(None)
    collector = config.request_report_collector
    if collector is None and config.request_report_factory is not None:
        with config._request_report_lock:
            collector = config.request_report_collector
            factory = config.request_report_factory
            if collector is None and factory is not None:
                collector = factory()
                config.request_report_collector = collector
                if collector._url_redaction != config.url_redaction:
                    raise ValueError(
                        "URL redaction mode mismatch: collector and telemetry configuration must match."
                    )
    if collector is None:
        parent = current_report_scope()
        collector = (
            parent._inv.collector if parent is not None
            and parent._inv.collector._url_redaction == config.url_redaction else None
        )
    if collector is None:
        return nullcontext(None)
    if collector._url_redaction != config.url_redaction:
        raise ValueError(
            "URL redaction mode mismatch: collector and telemetry configuration must match."
        )
    return collector.operation(name, direction, source=source, destination=destination)
