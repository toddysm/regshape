"""Attribute push facts to the bounded request ledger without changing publication policy.

Bindings originate at registry call sites, not progress events or local Docker
traffic. Body-reader callbacks run within their actual client call; nested
supported operations install their own attribution. Upload IDs are local scope
IDs, never raw session URLs. Acknowledgements survive later callback/cleanup errors.
"""

from contextlib import AbstractContextManager, ExitStack
from collections.abc import Callable
import hashlib
import sys
from typing import TYPE_CHECKING, Literal

from regshape.libs._pull_report import declare_document, known_digest
from regshape.libs.decorators import get_telemetry_config
from regshape.libs.decorators.request_report import (
    GroupKind, Range, Reference, ReportScope, current_report_scope, request_report_scope,
)
from regshape.libs.models.mediatype import INDEX_MEDIA_TYPES, MANIFEST_MEDIA_TYPES
from regshape.libs.transport.observation import AssetBinding, current_report_asset

if TYPE_CHECKING:
    from regshape.libs.layout.operations import LayoutPushPlan


class PushReport(AbstractContextManager["PushReport"]):
    """Own a push interval, aggregating nested uploads into the same invocation.

    Reporting is opt-in and never owns clients, responses, sources or callbacks.
    Acknowledgements are supplied only after existing operation checks succeed;
    no diagnostic probes, retries, writes or rollback actions are introduced.
    """

    def __init__(self, name: str, *, destination: str | Callable[[], str], source: str | None = None) -> None:
        """Retain labels, evaluating a destination supplier only when reporting is enabled."""
        self.name, self.destination, self.source = name, destination, source
        self.scope: ReportScope | None = None
        self._blob_root = False

    def __enter__(self) -> "PushReport":
        """Begin an enabled or lazily acquired report before preparation; initialize root totals."""
        self.stack = ExitStack()
        try:
            config = get_telemetry_config()
            if (config.request_report_collector is None and config.request_report_factory is None
                    and current_report_scope() is None):
                return self
            self.scope = self.stack.enter_context(request_report_scope(
                self.name, "push", source=self.source,
                destination=self.destination() if callable(self.destination) else self.destination,
            ))
            if self.scope is not None and self.scope.record.parent_id is None:
                self.scope.record_asset_totals(
                    assets_uploaded=0, assets_already_present=0, acknowledged_upload_bytes=0,
                )
            return self
        except BaseException:
            self.stack.__exit__(*sys.exc_info())
            raise

    def __exit__(self, exc_type, exc, traceback) -> Literal[False]:
        """Include owned cleanup and preserve the original operation/cancellation exception."""
        self.stack.__exit__(exc_type, exc, traceback)
        return False

    def blob(
        self, digest: str, *, upload: bool = False, chunk_index: int | None = None,
        start: int | None = None, end: int | None = None,
        purpose: Literal["check", "mount"] | None = None, publication: bool = False,
        restart_of: tuple[str, int] | None = None,
    ) -> AssetBinding:
        """Bind one actual blob request, reusing graph roles when the digest is known.

        All requests in this upload share its scope ID even when Location rotates.
        PATCH offsets are inclusive and chunk ordinals are zero-based. Unknown
        standalone blob roles remain Blob; no URL-derived config/layer labels.
        *restart_of* records a ``range_restart`` related to an earlier
        ``(call_id, attempt)``, as read from a prior binding's ``call``.
        """
        group = None
        if self.scope is not None:
            identity = known_digest(digest)
            group = self.scope.add_group(
                "Blob", kind="blob", digest=identity,
                digest_source="requested" if identity is not None else None,
            )
            if self.scope.record.parent_id is None and not self._blob_root:
                self.scope.add_reference(group, Reference(None, None, "blob", None))
                self._blob_root = True
        return AssetBinding(
            self.scope, group, upload_id=(
                self.scope.record.id if upload and self.scope is not None else None
            ), chunk_index=chunk_index,
            byte_range=None if start is None else Range(start, end), purpose=purpose,
            publication=publication, restart_of=restart_of,
        )

    def manifest(
        self, body: bytes, reference: str, media_type: str, *,
        registry: str, repo: str, expected_digest: str | None,
    ) -> tuple[str | None, AssetBinding]:
        """Identify exact submitted bytes without parsing legacy input or changing strict checks.

        Strict expected digests have already been verified by the caller. Legacy
        bodies use their computed SHA-256 identity, not an unverified tag/header.
        Internal selector bindings prevent aliases from adding duplicate roots.
        """
        digest, group = None, None
        if self.scope is not None:
            digest = expected_digest or "sha256:" + hashlib.sha256(body).hexdigest()
            kind: GroupKind = (
                "index" if media_type in INDEX_MEDIA_TYPES else
                "manifest" if media_type in MANIFEST_MEDIA_TYPES else "unknown"
            )
            inherited = current_report_asset(self.scope, reference=(registry, repo, reference))
            group = self.scope.add_group(
                f"Root {kind}", kind=kind, digest=digest, digest_source="verified", verified=True,
            )
            if inherited is None:
                self.scope.add_reference(group, Reference(None, None, "root", None))
        return digest, AssetBinding(self.scope, group, publication=True)

    def acknowledge(self, digest: str, size: int | None = None, *, present: bool = False) -> None:
        """Record accepted logical bytes/presence before later observers can fail."""
        if self.scope is not None:
            identity = known_digest(digest)
            if identity is not None:
                self.scope.record_uploaded_asset(identity, size, already_present=present)

    def layout(self, plan: "LayoutPushPlan") -> None:
        """Declare a verified graph once, retaining root occurrences and every incoming edge.

        Uses the existing private snapshot, never the source layout or a registry
        probe. Parsing/verification remains local whole-operation time. Root
        publication aliases later retain separate logical calls, not new assets.
        """
        if self.scope is None:
            return
        from regshape.libs.artifacts.graph import parse_document

        snapshot = plan.snapshot
        if snapshot is None:
            raise RuntimeError("Push plan is not active")
        self._blob_root = True
        for root in snapshot.graph.roots:
            group = self.scope.add_group(
                "Root index" if root.media_type in INDEX_MEDIA_TYPES else "Root manifest",
                kind="index" if root.media_type in INDEX_MEDIA_TYPES else "manifest",
                digest=root.digest, digest_source="verified", verified=True,
            )
            self.scope.add_reference(group, Reference(None, root.ordinal, "root", root.platform))
        for obj in snapshot.graph.objects:
            if obj.kind == "blob":
                continue
            raw = snapshot.store.verify(obj.digest, obj.size, cap=plan.limits.max_manifest_bytes)
            if raw is None:
                raise RuntimeError("Verified document bytes are unavailable")
            parsed = parse_document(raw, plan.limits, media_type=obj.media_type)
            declare_document(self.scope, obj.digest, parsed)
        for obj in snapshot.graph.objects:
            self.scope.add_group(
                "Blob" if obj.kind == "blob" else "Index" if obj.media_type in INDEX_MEDIA_TYPES else "Manifest",
                kind="blob" if obj.kind == "blob" else "index" if obj.media_type in INDEX_MEDIA_TYPES else "manifest",
                digest=obj.digest, digest_source="verified", verified=True,
            )

    def document_binding(self, digest: str, registry: str, repo: str, reference: str) -> AssetBinding:
        """Explicitly permit the internal manifest publisher to reuse this graph occurrence."""
        group = None if self.scope is None else self.scope.add_group(
            "Manifest", kind="manifest", digest=digest, digest_source="verified", verified=True,
        )
        return AssetBinding(self.scope, group, reference=(registry, repo, reference))
