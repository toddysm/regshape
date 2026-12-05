"""Attach pull-operation and graph facts to the existing bounded request ledger.

No payloads, graph copies or transport decisions live here. Reporting is opt-in;
receivers supply verified byte counts. Shared document attribution also serves
pushes, using descriptor occurrences rather than endpoint guesses for roles.
"""

from contextlib import AbstractContextManager, ExitStack
import logging
import re
import sys
from typing import TYPE_CHECKING, Literal

from regshape.libs.decorators.request_report import (
    DigestSource, GroupKind, Reference, ReportScope, current_report_scope, request_report_scope,
)
from regshape.libs.decorators import get_telemetry_config
from regshape.libs.decorators.sanitization import sanitize_report_location
from regshape.libs.refs import format_ref
from regshape.libs.models.mediatype import INDEX_MEDIA_TYPES, MANIFEST_MEDIA_TYPES, OCI_IMAGE_CONFIG
from regshape.libs.transport.observation import AssetBinding, current_report_asset

if TYPE_CHECKING:
    from regshape.libs.artifacts.graph import Edge, ParsedDocument
    from regshape.libs.transport import RegistryClient

_DIGEST = re.compile(r"(?:sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128})")


def known_digest(value: str | None) -> str | None:
    """Accept representable identities without tightening legacy receiver input contracts."""
    if value and _DIGEST.fullmatch(value):
        return value
    if value and ":" in value:
        logging.getLogger(__name__).warning("Unrepresentable content digest omitted from request report")
    return None


def blob_group(digest: str) -> str | None:
    """Reuse a descriptor-declared group, or declare a role-unknown requested Blob."""
    scope = current_report_scope()
    if scope is None:
        return None
    identity = known_digest(digest)
    return scope.add_group(
        "Blob", kind="blob", digest=identity,
        digest_source="requested" if identity is not None else None,
    )


def verified_download(digest: str, size: int) -> None:
    """Retain actual hash success even when later observers or publication fail."""
    scope = current_report_scope()
    if scope is not None:
        blob_group(digest)
        scope.record_verified_download(digest, size)


class PullReport(AbstractContextManager["PullReport"]):
    """Own one nested pull interval and its optional root/blob asset binding.

    The outer operation includes preparation, worker draining and publication.
    Manifest helpers inherit only source bindings installed at internal receiver
    call sites, not throughout outer publication/callback lifetimes. Unrelated
    nested calls get their own identities. Raw blobs never invent a config/layer
    role. Existing exceptions and public results remain untouched.
    """

    def __init__(
        self, name: str, client: "RegistryClient", repo: str,
        reference: str | None = None, destination: str | None = None, *,
        blob: bool = False, expected_digest: str | None = None,
    ) -> None:
        """Retain source labels and expected identity; defer scope/binding acquisition until entry."""
        self.name, self.client, self.repo = name, client, repo
        self.reference, self.destination, self.blob = reference, destination, blob
        self.expected_digest = expected_digest
        self.scope: ReportScope | None = None
        self.group: str | None = None
        self.display_reference: str | None = None
        self.root = False
        self.requested: str | None = None
        self.provenance: DigestSource = "requested"

    def __enter__(self) -> "PullReport":
        """Bind an enabled or lazily acquired report asset without changing the transport selector."""
        self.stack = ExitStack()
        try:
            config = get_telemetry_config()
            if (config.request_report_collector is None and config.request_report_factory is None
                    and current_report_scope() is None):
                return self
            self.requested = known_digest(self.reference)
            if self.requested is None:
                self.requested = known_digest(self.expected_digest)
                self.provenance = "descriptor"
            source = (
                f"{self.client.config.registry}/{self.repo}" if self.reference is None
                else format_ref(self.client.config.registry, self.repo, self.reference)
            )
            # Location validation needs a qualified source, not a bare tag/digest.
            self.display_reference = sanitize_report_location(source)
            if self.display_reference is not None and self.reference is not None:
                prefix = source[:len(source) - len(self.reference)]
                self.display_reference = self.display_reference.removeprefix(prefix)
            self.scope = self.stack.enter_context(request_report_scope(
                self.name, "pull", source=source,
                destination=None if self.destination is None else str(self.destination),
            ))
            if self.scope is not None:
                if self.scope.record.parent_id is None:
                    self.scope.record_asset_totals(verified_download_bytes=0)
                if self.reference is not None:
                    selector = (
                        None if self.blob else
                        (self.client.config.registry, self.repo, self.reference)
                    )
                    self.group = blob_group(self.reference) if self.blob else current_report_asset(
                        self.scope, reference=selector,
                    )
                    if self.group is None:
                        self.root = True
                        digest = self.requested
                        self.group = self.scope.add_group(
                            f"Root manifest ({self.display_reference})", kind="unknown", digest=digest,
                            digest_source=self.provenance if digest is not None else None,
                        )
                        self.scope.add_reference(self.group, Reference(None, None, "root", None))
                    elif self.blob and self.scope.record.parent_id is None:
                        self.scope.add_reference(self.group, Reference(None, None, "blob", None))
                    self.stack.enter_context(AssetBinding(self.scope, self.group))
            return self
        except BaseException:
            self.stack.__exit__(*sys.exc_info())
            raise

    def __exit__(self, exc_type, exc, traceback) -> Literal[False]:
        """Finalize only after receivers, owned output and transport contexts settle."""
        self.stack.__exit__(exc_type, exc, traceback)
        return False

    def manifest(self, media_type: str, digest: str | None, *, verified: bool = False,
                 size: int | None = None) -> None:
        """Refine the canonical identity after alias reconciliation, retaining verification.

        Classify after merging so an older placeholder cannot discard the
        received document's known media type. Absent media types never downgrade.
        """
        if self.scope is None or self.group is None:
            return
        media_type = media_type.partition(";")[0].strip().lower()
        kind: GroupKind = (
            "index" if media_type in INDEX_MEDIA_TYPES else
            "manifest" if media_type in MANIFEST_MEDIA_TYPES else "unknown"
        )
        identity = self.requested or known_digest(digest)
        if identity is not None:
            self.scope.update_group(
                self.group, digest=identity,
                digest_source="verified" if verified else
                self.provenance if self.requested is not None else "response_header", verified=verified,
            )
            if verified and size is not None:
                self.scope.record_verified_download(identity, size)
        if kind != "unknown":
            self.scope.describe_group(
                self.group, name=f"Root {kind} ({self.display_reference})" if self.root else None, kind=kind,
            )

    def document(
        self, edge: "Edge", parsed: "ParsedDocument", *, selected: "Edge | None" = None,
    ) -> None:
        """Declare every actual descriptor occurrence before child receipt, including shared uses.

        Index ordinals/platforms and subject/config/content roles come from the
        parsed graph, never endpoint spelling. Reverification must not call this
        hook a second time for the same document.
        Component operations supply ``selected`` to retain only the downloaded
        occurrence, while classification still uses the original manifest.
        """
        declare_document(self.scope, edge.digest, parsed, selected=selected)


def declare_document(
    scope: ReportScope | None, digest: str, parsed: "ParsedDocument", *, selected: "Edge | None" = None,
) -> None:
    """Retain source-ordered descriptor occurrences and truthful image/non-image roles.

    Shared by verified push graphs and pull receivers. Invoke once per unique
    document, not once per publication alias or later local reverification.
    """
    if scope is None:
        return
    parent = scope.add_group(
        "Index" if parsed.media_type in INDEX_MEDIA_TYPES else "Manifest",
        kind="index" if parsed.media_type in INDEX_MEDIA_TYPES else "manifest",
        digest=digest, digest_source="descriptor",
    )
    image = parsed.artifact_type is None and any(
        child.role == "config" and child.media_type in {
            OCI_IMAGE_CONFIG,
            "application/vnd.docker.container.image.v1+json",
        } for child in parsed.children
    )
    for child in (parsed.children if selected is None else (selected,)):
        role = child.role
        kind: GroupKind
        if child.document:
            kind = "index" if child.media_type in INDEX_MEDIA_TYPES else "manifest"
        elif role == "config":
            kind = "config"
        else:
            kind = "layer" if image else "content"
        group = scope.add_group(
            kind.capitalize() + (f" {child.ordinal}" if child.ordinal is not None else ""),
            kind=kind, digest=child.digest, digest_source="descriptor",
        )
        scope.add_reference(group, Reference(
            parent, child.ordinal,
            "subject" if child.document and child.ordinal is None else
            "manifest" if child.document else "config" if role == "config" else
            "layer" if kind == "layer" else "content",
            child.platform,
        ))
