"""Inspect one pinned metadata hierarchy without receiving layer/subject payloads.

The shared iterative walker retains descriptor occurrences separately from its
invocation-private verified content cache. Public results own plain metadata,
never transport, temporary files or payload bytes. Existing receivers own
authentication, retry, cancellation and integrity; no descriptor URL is followed.
"""

from __future__ import annotations

import math
import re
import tempfile
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, TypeVar
from uuid import uuid4

from regshape.libs._pull_report import PullReport, blob_group
from regshape.libs.artifacts.filters import FilterMatch, FilterQuery, MetadataLevel
from regshape.libs.artifacts.graph import (
    ACCEPT,
    INDEX_TYPES,
    MANIFEST_TYPES,
    Edge,
    ParsedDocument,
    descriptor,
    embedded_bytes,
    parse_document,
    strict_json,
)
from regshape.libs.artifacts.models import ArtifactLimits, ArtifactProgressCallback
from regshape.libs.artifacts.operations import _Observers, _registry
from regshape.libs.artifacts.storage import SafeDirectory
from regshape.libs.blobs.download import (
    DownloadOptions,
    DownloadStatus,
    resolve_download_options,
)
from regshape.libs.blobs.operations import _get_blob_with_context
from regshape.libs.errors import ArtifactError
from regshape.libs.manifests.download import (
    _download_manifest_with_context,
    _validate_inputs,
)
from regshape.libs.models.descriptor import Descriptor, Platform
from regshape.libs.refs import format_ref, reject_unsafe_reference
from regshape.libs.transport import RegistryClient
from regshape.libs.transport.observation import AssetBinding

_CONFIG_TYPES = (
    "application/vnd.oci.image.config.v1+json",
    "application/vnd.docker.container.image.v1+json",
)
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*", re.ASCII)
_Result = TypeVar("_Result")
_ExclusionReason = Literal["attestation", "non-image", "unsupported-media-type"]
"""Closed non-candidate classifications used in platform discovery."""
SourceState = Literal["available", "unfetched", "unsupported", "not-applicable"]
"""Whether a namespace is known, not yet read, opaque, or inapplicable to an index."""


@dataclass(frozen=True)
class InspectionLimits(ArtifactLimits):
    """Positive metadata budgets; inherited graph/JSON bounds remain unchanged.

    The aggregate counts each received or used embedded content address once.
    Unreceived config/layer sizes do not reserve metadata bytes.
    """

    max_total_bytes: int = 64 * 1024 * 1024
    max_config_bytes: int = 16 * 1024 * 1024


@dataclass(frozen=True)
class InspectionIssue:
    """Safe diagnostic with a stable code and optional source location.

    Messages contain no condition literals, annotation values or config contents.
    """

    code: str
    message: str
    digest: str | None = None
    path: tuple[int, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the specialized JSON issue shape, retaining nullable locations."""
        return {
            "code": self.code, "message": self.message, "digest": self.digest,
            "path": list(self.path) if self.path is not None else None,
        }


@dataclass(frozen=True)
class MetadataOccurrence:
    """One source-ordered descriptor context with separate metadata namespaces.

    Root path is empty and parent/ordinal are null. Indexes and opaque entries
    have no leaf match state. Missing keys in available mappings are known
    absent; unavailable sources remain None. Nested mappings are owned values,
    not deeply immutable, and verified content may be shared across occurrences.
    """

    parent_digest: str | None
    ordinal: int | None
    path: tuple[int, ...]
    descriptor: dict[str, Any]
    manifest: dict[str, Any] | None
    config: dict[str, Any] | None
    source_states: dict[str, SourceState]
    match: FilterMatch | None

    def to_dict(self) -> dict[str, Any]:
        """Serialize platform occurrence provenance without exposing document contents."""
        return {
            "parent_digest": self.parent_digest, "ordinal": self.ordinal,
            "path": list(self.path), "platform": self.descriptor.get("platform"),
        }


@dataclass(frozen=True)
class ArtifactInspectionResult:
    """Completed scan, including incomplete candidates rather than a partial-success claim.

    Matching references are fully qualified, unique leaf identities in first
    matching occurrence order. Occurrences include structural indexes/opaque
    entries; only supported leaves have a FilterMatch.
    """

    source: str
    resolved_reference: str
    root: Descriptor
    complete: bool
    matching_references: tuple[str, ...]
    occurrences: tuple[MetadataOccurrence, ...]
    issues: tuple[InspectionIssue, ...]


@dataclass(frozen=True)
class PlatformCandidate:
    """One distinct image digest with compatible known normalized platform claims.

    Evidence is index-descriptor for indexed leaves and config for a direct
    root. Optional absent fields stay unknown; occurrences retain original claims.
    Descriptor/Platform are existing mutable value types, not borrowed resources.
    """

    manifest: Descriptor
    platform: Platform
    evidence: Literal["index-descriptor", "config"]
    occurrences: tuple[MetadataOccurrence, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return OCI wire values with optional unknown fields omitted."""
        return {
            "manifest": self.manifest.to_dict(), "platform": self.platform.to_dict(),
            "evidence": self.evidence,
            "occurrences": [item.to_dict() for item in self.occurrences],
        }


@dataclass(frozen=True)
class PlatformExclusion:
    """Known non-image, attestation or unsupported entry, not an image candidate."""

    manifest: Descriptor
    occurrences: tuple[MetadataOccurrence, ...]
    reason: _ExclusionReason

    def to_dict(self) -> dict[str, Any]:
        """Return the specialized exclusion shape with all source occurrences."""
        return {
            "manifest": self.manifest.to_dict(), "reason": self.reason,
            "occurrences": [item.to_dict() for item in self.occurrences],
        }


@dataclass(frozen=True)
class PlatformDiscoveryResult:
    """Version-one platform view; complete=False forbids conclusive platform selection."""

    source: str
    resolved_reference: str
    root: Descriptor
    complete: bool
    platforms: tuple[PlatformCandidate, ...]
    excluded: tuple[PlatformExclusion, ...]
    issues: tuple[InspectionIssue, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize diagnostics even when discovery is incomplete, without raw configs."""
        return {
            "schema_version": 1, "source": self.source,
            "resolved_reference": self.resolved_reference, "root": self.root.to_dict(),
            "complete": self.complete,
            "platforms": [item.to_dict() for item in self.platforms],
            "excluded": [item.to_dict() for item in self.excluded],
            "issues": [item.to_dict() for item in self.issues],
        }


def _platform_fields(value: Any, *, config: bool = False) -> dict[str, Any]:
    """Validate/normalize present OCI platform fields, preserving missing fields.

    Config-only optional null fields mean absence; descriptor claims stay strict.
    Invalid present types/tokens raise ArtifactError, without echoing metadata.
    """
    if not isinstance(value, dict):
        raise ArtifactError("Platform metadata must be an object")
    if config:
        value = {
            key: field for key, field in value.items()
            if field is not None or key not in ("variant", "os.version", "os.features")
        }
    tokens: dict[str, Any] = {}
    for key in ("os", "architecture", "variant"):
        if key in value:
            token = value[key]
            if not isinstance(token, str) or _TOKEN.fullmatch(token) is None:
                raise ArtifactError("Platform tokens must be nonempty ASCII tokens")
            tokens[key] = token.lower()
    if "os.version" in value and (
        not isinstance(value["os.version"], str) or not value["os.version"]
    ):
        raise ArtifactError("Platform OS version must be a nonempty string")
    if "os.features" in value and (
        not isinstance(value["os.features"], list)
        or not all(isinstance(item, str) and item for item in value["os.features"])
    ):
        raise ArtifactError("Platform OS features must be strings")
    for key in ("os.version", "os.features"):
        if key in value:
            tokens[key] = value[key]
    return tokens


def _platform(value: Any) -> Platform | None:
    """Return a normalized Platform, or None when either required field is missing."""
    fields = _platform_fields(value)
    if "os" not in fields or "architecture" not in fields:
        return None
    return Platform.from_dict(fields)


def _value_descriptor(value: dict[str, Any]) -> Descriptor:
    """Copy validated wire claims into an existing Descriptor, preserving partial claims in occurrences."""
    platform = _platform(value["platform"]) if "platform" in value else None
    return Descriptor(
        value["mediaType"], value["digest"], value["size"], platform=platform,
        annotations=dict(value["annotations"]) if "annotations" in value else None,
        artifact_type=value.get("artifactType"),
        urls=list(value["urls"]) if "urls" in value else None,
    )


@dataclass(frozen=True)
class _Content:
    """Verified parsed metadata cache entry; no open files or unbounded raw body retention."""

    edge: Edge
    value: dict[str, Any]
    parsed: ParsedDocument | None


class _MetadataLimitError(ArtifactError):
    """An exhausted scanner budget, distinct from caller/transport/observer errors."""


def _document_number(value: str) -> float:
    """Keep structural extension numbers JSON-serializable or reject unsupported overflow safely."""
    number = float(value)
    if not math.isfinite(number):
        raise ArtifactError("Structural metadata number exceeds supported range")
    return number


class _Scanner:
    """One invocation's walker/cache/budget state inside owned staging and borrowed transport."""

    def __init__(
        self, client: RegistryClient, repo: str, limits: InspectionLimits,
        query: FilterQuery, platforms: bool, staging: SafeDirectory, staging_path: Path,
        observers: _Observers, report: PullReport, download_options: DownloadOptions | None = None,
        *, retain_files: bool = False,
        candidate_filter: Callable[[dict[str, Any]], bool] | None = None,
    ) -> None:
        """Borrow contexts, optional retained files and a conclusive cheap candidate predicate."""
        self.client, self.repo, self.limits, self.query = client, repo, limits, query
        self.platforms, self.staging, self.staging_path = platforms, staging, staging_path
        self.observers, self.report = observers, report
        self.download_options = download_options
        self.retain_files = retain_files
        self.candidate_filter = candidate_filter
        self.files: dict[str, tuple[str, str]] = {}
        self.embedded: dict[str, Edge] = {}
        self.cache: dict[str, _Content] = {}
        self.addresses: dict[str, tuple[int, str]] = {}
        self.total_bytes = 0
        self.edges = 0
        self.walked_documents: set[str] = set()
        self.occurrences: list[MetadataOccurrence] = []
        self.issues: list[InspectionIssue] = []

    def reserve(self, edge: Edge) -> None:
        """Bound distinct examined addresses and reject contradictory declarations, even on skipped edges."""
        previous = self.addresses.get(edge.digest)
        declaration = (edge.size, edge.media_type)
        if previous is not None and previous != declaration:
            raise ArtifactError("Conflicting descriptor declarations for one digest")
        if previous is None:
            if len(self.addresses) >= self.limits.max_objects:
                raise _MetadataLimitError("Inspection exceeds max_objects")
            self.addresses[edge.digest] = declaration

    def inline(self, edge: Edge) -> bytes | None:
        """Verify every encountered embedded descriptor without interpreting layer payloads.

        Raw caps apply to document/config data; base64's expansion is bounded by
        the containing JSON body, not an accidental smaller encoded-data cap.
        """
        cap = self.limits.max_config_bytes if edge.role == "config" else self.limits.max_manifest_bytes
        if edge.data is not None and (edge.document or edge.role == "config") and edge.size > cap:
            raise _MetadataLimitError("Embedded metadata exceeds individual byte cap")
        encoded_cap = max(self.limits.max_manifest_bytes, self.limits.max_config_bytes) * 4 // 3 + 4
        return embedded_bytes(edge, replace(self.limits, max_manifest_bytes=encoded_cap))

    def accept(self, edge: Edge, raw: bytes, header: str = "") -> _Content:
        """Parse one verified body and charge it once; inspect all declared edges before filtering."""
        cap = self.limits.max_manifest_bytes if edge.document else self.limits.max_config_bytes
        value = strict_json(
            raw, self.limits, cap, parse_float=_document_number if edge.document else Decimal,
        )
        parsed = parse_document(
            raw, self.limits, media_type=edge.media_type, header=header,
            allow_unsupported_entries=True,
        ) if edge.document else None
        if edge.size > self.limits.max_total_bytes - self.total_bytes:
            raise _MetadataLimitError("Inspection exceeds max_total_bytes")
        self.total_bytes += edge.size
        content = _Content(edge, value, parsed)
        self.cache[edge.digest] = content
        if parsed is not None:
            if "annotations" in value and (
                not isinstance(value["annotations"], dict)
                or not all(isinstance(item, str) for item in value["annotations"].values())
            ):
                raise ArtifactError("Document annotations must be string pairs")
            for child in parsed.children:
                self.reserve(child)
                self.inline(child)
                if child.data is not None:
                    self.embedded.setdefault(child.digest, child)
            for child in value.get("manifests", ()):
                if "platform" in child:
                    _platform(child["platform"])
            self.report.document(edge, parsed)
        return content

    def receive(self, edge: Edge) -> _Content:
        """Reuse verified content or receive one bounded pinned manifest/recognized config.

        Containing-document acceptance has already checked each inline claim,
        including corrupt duplicate descriptors. Cache hits need no repeat decode.
        """
        if edge.digest in self.cache:
            return self.cache[edge.digest]
        if edge.data is None and edge.digest in self.embedded:
            edge = replace(edge, data=self.embedded[edge.digest].data)
        inline = self.inline(edge)
        cap = self.limits.max_manifest_bytes if edge.document else self.limits.max_config_bytes
        if edge.size > cap:
            raise _MetadataLimitError("Inspection metadata exceeds individual byte cap")
        if edge.size > self.limits.max_total_bytes - self.total_bytes:
            raise _MetadataLimitError("Inspection exceeds max_total_bytes")
        source = "embedded" if inline is not None else "network"
        row = self.observers.row(edge, source)
        row.emit("preparing")
        if inline is not None:
            if self.retain_files:
                filename = "metadata-" + uuid4().hex
                self.staging.write_bytes(filename, inline)
                self.files[edge.digest] = (filename, source)
            self.observers.verified(edge)
            self.observers.observe(edge, source, "received")
            content = self.accept(edge, inline)
        else:
            filename = "metadata-" + uuid4().hex
            header = ""
            if edge.document:
                with AssetBinding(
                    self.report.scope, blob_group(edge.digest),
                    reference=(self.client.config.registry, self.repo, edge.digest),
                ):
                    received = _download_manifest_with_context(
                        self.client, self.repo, edge.digest, ACCEPT, filename,
                        expected_size=edge.size, max_bytes=cap,
                        progress_callback=row.manifest, output_dir_fd=self.staging.fd,
                        on_received=lambda receiver: receiver.handoff(self.staging),
                    )
                header = received.media_type
            else:
                _get_blob_with_context(
                    self.client, self.repo, edge.digest, filename,
                    total_size=edge.size, max_bytes=max(1, edge.size),
                    output_dir_fd=self.staging.fd, progress_callback=row.blob,
                    staging=(self.staging, self.staging_path), transfer_id=row.identity,
                    download_options=self.download_options,
                )
            content = self.accept(
                edge, self.staging.read_bytes(filename, cap),
                header,
            )
            if self.retain_files:
                self.files[edge.digest] = (filename, source)
        self.observers.observe(edge, source, "stored")
        return content

    def root(self, reference: str) -> _Content:
        """Resolve the supplied tag/digest exactly once, retaining verified identity and bytes."""
        filename = "root-" + uuid4().hex
        with AssetBinding(
            self.report.scope, self.report.group,
            reference=(self.client.config.registry, self.repo, reference),
        ):
            received = _download_manifest_with_context(
                self.client, self.repo, reference, ACCEPT, filename,
                max_bytes=min(self.limits.max_manifest_bytes, self.limits.max_total_bytes),
                progress_callback=self.observers.root.manifest, output_dir_fd=self.staging.fd,
                on_received=lambda receiver: receiver.handoff(self.staging),
            )
        raw = self.staging.read_bytes(filename, self.limits.max_manifest_bytes)
        parsed = parse_document(
            raw, self.limits, header=received.media_type, allow_unsupported_entries=True,
        )
        edge = Edge(received.digest, received.size, parsed.media_type, True)
        self.reserve(edge)
        self.observers.root.digest = edge.digest
        self.observers.rows[edge.digest] = self.observers.root
        self.report.manifest(edge.media_type, edge.digest, verified=True, size=edge.size)
        result = self.accept(edge, raw, received.media_type)
        if self.retain_files:
            self.files[edge.digest] = (filename, "network")
        self.observers.observe(edge, "network", "stored")
        return result

    def issue(self, code: str, message: str, edge: Edge, path: tuple[int, ...]) -> None:
        """Append a safe occurrence diagnostic without logging metadata contents."""
        self.issues.append(InspectionIssue(code, message, edge.digest, path))

    def walk(self, root: _Content) -> None:
        """Expand cached validated edges in source order without repeating descriptor validation.

        Original wire claims and paths remain occurrence-specific; subject edges
        have no ordinal and are never traversed. Structural acceptance precedes
        query rejection, even for cached content.
        """
        wire: dict[str, Any] = {
            "mediaType": root.edge.media_type, "digest": root.edge.digest, "size": root.edge.size,
        }
        stack: list[
            tuple[Edge, dict[str, Any], str | None, tuple[int, ...], tuple[str, ...]]
        ] = [(root.edge, wire, None, (), ())]
        while stack:
            edge, value, parent, path, ancestors = stack.pop()
            if len(path) > self.limits.max_depth:
                raise _MetadataLimitError("Inspection exceeds max_depth")
            if edge.digest in ancestors:
                raise ArtifactError("Inspection index cycle")
            manifest = config = None
            states: dict[str, SourceState] = {
                "descriptor": "available", "manifest": "unfetched", "config": "unfetched",
            }
            match = None
            content = None
            if edge.media_type in INDEX_TYPES:
                content = self.receive(edge)
                states["manifest"] = states["config"] = "not-applicable"
            elif edge.media_type in MANIFEST_TYPES:
                match = self.query.evaluate(descriptor=value)
                if self.candidate_filter is not None and not self.candidate_filter(value):
                    match = FilterMatch.NO_MATCH
                if match == FilterMatch.UNRESOLVED or not path:
                    content = self.receive(edge)
                    manifest = content.value
                    states["manifest"] = "available"
                    match = self.query.evaluate(descriptor=value, manifest=manifest)
                    if match == FilterMatch.UNRESOLVED or (
                        self.platforms and not path and _exclusion(value, manifest) is None
                    ):
                        config_edge = descriptor(manifest["config"], document=False, role="config")
                        if config_edge.media_type in _CONFIG_TYPES:
                            config = self.receive(config_edge).value
                            states["config"] = "available"
                            match = self.query.evaluate(descriptor=value, manifest=manifest, config=config)
                        else:
                            states["config"] = "unsupported"
                if match == FilterMatch.UNRESOLVED:
                    self.issue("metadata-unresolved", "Required candidate metadata is unsupported", edge, path)
            else:
                states["manifest"] = states["config"] = "unsupported"
                self.issue("unsupported-media-type", "Unsupported index entry was not fetched", edge, path)
            occurrence = MetadataOccurrence(
                parent, path[-1] if path else None, path, value, manifest, config, states, match,
            )
            self.occurrences.append(occurrence)
            if content is not None and content.parsed is not None:
                self.walked_documents.add(edge.digest)
                self.edges += len(content.parsed.children)
                if self.edges > self.limits.max_edges:
                    raise _MetadataLimitError("Inspection exceeds max_edges")
                if edge.media_type in INDEX_TYPES:
                    children = content.value["manifests"]
                    lineage = (*ancestors, edge.digest)
                    for child_edge in reversed(content.parsed.children):
                        if child_edge.ordinal is None:
                            continue
                        ordinal = child_edge.ordinal
                        stack.append((
                            child_edge, children[ordinal], edge.digest, (*path, ordinal), lineage,
                        ))


def _exclusion(
    value: dict[str, Any], manifest: dict[str, Any] | None,
) -> _ExclusionReason | None:
    """Classify only known non-images; never fetch indexed configs to guess image status."""
    if value["mediaType"] not in MANIFEST_TYPES:
        return "unsupported-media-type"
    if any(
        source.get("annotations", {}).get("vnd.docker.reference.type") == "attestation-manifest"
        for source in (value, manifest or {})
    ):
        return "attestation"
    if value.get("artifactType") is not None or (
        manifest is not None and (
            manifest.get("artifactType") is not None
            or manifest["config"]["mediaType"] not in _CONFIG_TYPES
        )
    ):
        return "non-image"
    return None


def _merge_claims(first: dict[str, Any], following: dict[str, Any]) -> dict[str, Any]:
    """Combine compatible optional evidence for a digest; conflicting known fields are fatal."""
    merged = dict(first)
    for key, value in following.items():
        if key in merged and (
            set(merged[key]) != set(value) if key == "os.features" else merged[key] != value
        ):
            raise ArtifactError("Conflicting platform claims for one manifest digest")
        merged[key] = value
    return merged


def _platform_result(result: ArtifactInspectionResult) -> PlatformDiscoveryResult:
    """Project the shared walk into typed candidates/exclusions without any further I/O."""
    candidate_occurrences: dict[str, list[MetadataOccurrence]] = {}
    usable: set[str] = set()
    claims: dict[str, dict[str, Any]] = {}
    excluded_occurrences: dict[tuple[str, _ExclusionReason], list[MetadataOccurrence]] = {}
    issues = list(result.issues)
    complete = result.complete
    for occurrence in result.occurrences:
        value = occurrence.descriptor
        if value["mediaType"] in INDEX_TYPES:
            continue
        digest = value["digest"]
        reason = _exclusion(value, occurrence.manifest)
        if reason is not None:
            key = (digest, reason)
            excluded_occurrences.setdefault(key, []).append(occurrence)
            continue
        indexed = bool(occurrence.path)
        fields = _platform_fields(
            value.get("platform", {}) if indexed else occurrence.config or {}, config=not indexed,
        )
        candidate_occurrences.setdefault(digest, []).append(occurrence)
        claims[digest] = _merge_claims(claims.get(digest, {}), fields)
        platform = _platform(fields)
        if platform is None:
            complete = False
            issues.append(InspectionIssue(
                "indexed-platform-incomplete" if indexed else "config-platform-incomplete",
                "Image platform lacks required OS or architecture", digest, occurrence.path,
            ))
        else:
            usable.add(digest)
    candidates = tuple(
        PlatformCandidate(
            _value_descriptor(occurrences[0].descriptor), Platform.from_dict(claims[digest]),
            "index-descriptor" if occurrences[0].path else "config", tuple(occurrences),
        )
        for digest, occurrences in candidate_occurrences.items() if digest in usable
    )
    return PlatformDiscoveryResult(
        result.source, result.resolved_reference, result.root, complete,
        candidates, tuple(
            PlatformExclusion(_value_descriptor(occurrences[0].descriptor), tuple(occurrences), reason)
            for (_, reason), occurrences in excluded_occurrences.items()
        ), tuple(issues),
    )


def preflight_artifact_inspection(
    registry: str, repo: str, reference: str, *,
    query: FilterQuery | None = None, metadata: MetadataLevel | None = None,
    limits: InspectionLimits | None = None,
) -> InspectionLimits:
    """Validate metadata source/query/budgets without credentials, network or filesystem effects.

    :returns: The supplied immutable inspection limits, or their default policy.
    :raises ValueError: For invalid source, query, ceiling or policy types.
    """
    budget = InspectionLimits() if limits is None else limits
    if not isinstance(budget, InspectionLimits):
        raise ValueError("limits must be InspectionLimits")  # noqa: TRY004
    if query is not None and not isinstance(query, FilterQuery):
        raise ValueError("query must be FilterQuery")
    (FilterQuery(()) if query is None else query).validate_metadata(metadata)
    _registry(registry)
    _validate_inputs(repo, reference, ACCEPT, None, None, budget.max_manifest_bytes)
    reject_unsafe_reference(format_ref(registry, repo, reference))
    return budget


def _inspect(
    client: RegistryClient, repo: str, reference: str, *,
    query: FilterQuery | None, metadata: MetadataLevel | None, limits: InspectionLimits | None,
    progress_callback: ArtifactProgressCallback | None, platforms: bool,
    download_options: DownloadOptions | None,
    download_status_callback: Callable[[DownloadStatus], None] | None,
    finish: Callable[[ArtifactInspectionResult], _Result],
) -> _Result:
    """Validate before effects and own report/transport/private-staging through all receipt/cleanup."""
    # Batch imports artifact models during package initialization.
    from regshape.libs.blobs.batch import _coordinated, _guard_observer

    budget = preflight_artifact_inspection(
        client.config.registry, repo, reference, query=query, metadata=metadata, limits=limits,
    )
    query = FilterQuery(()) if query is None else query
    query.validate_metadata(metadata)
    for callback in (progress_callback, download_status_callback):
        if callback is not None and not callable(callback):
            raise TypeError("Inspection observers must be callable")
    source = format_ref(client.config.registry, repo, reference)
    reject_unsafe_reference(source)
    policy = resolve_download_options(
        client, download_options, requires_pooled=download_status_callback is not None,
    )
    observers = _Observers(_guard_observer(progress_callback, set()))
    observers.scope = "metadata"
    try:
        with (
            PullReport("manifest platforms" if platforms else "artifact inspect", client, repo, reference) as report,
            SafeDirectory.open(Path(tempfile.gettempdir()).resolve()) as parent,
            SafeDirectory.private_namespace(parent) as namespace,
            namespace.temporary() as staging,
        ):
            acquisition = (
                nullcontext((client, None)) if policy.transport == "legacy"
                else _coordinated(client, policy, download_status_callback=download_status_callback)
            )
            with acquisition as (worker, _):
                scanner = _Scanner(
                    worker, repo, budget, query, platforms, staging,
                    Path(tempfile.gettempdir()).resolve() / namespace.name / staging.name,
                    observers, report, download_options=policy,
                )
                root = scanner.root(reference)
                scanner.walk(root)
            matched = dict.fromkeys(
                item.descriptor["digest"] for item in scanner.occurrences if item.match == FilterMatch.MATCH
            )
            complete = not any(
                item.match == FilterMatch.UNRESOLVED and item.descriptor["digest"] not in matched
                for item in scanner.occurrences
            )
            return finish(ArtifactInspectionResult(
                source, format_ref(client.config.registry, repo, root.edge.digest),
                Descriptor(root.edge.media_type, root.edge.digest, root.edge.size), complete,
                tuple(format_ref(client.config.registry, repo, digest) for digest in matched),
                tuple(scanner.occurrences), tuple(scanner.issues),
            ))
    except BaseException as error:
        observers.failure(error)
        raise


def inspect_artifact(
    client: RegistryClient, repo: str, reference: str, *,
    query: FilterQuery | None = None, metadata: MetadataLevel | None = None,
    limits: InspectionLimits | None = None, progress_callback: ArtifactProgressCallback | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
) -> ArtifactInspectionResult:
    """Return bounded source-ordered metadata matches below one verified pinned root.

    :param client: Borrowed configured transport; it is never closed here.
    :param repo: Strict relative OCI repository.
    :param reference: Tag resolved once, or lowercase SHA-256/SHA-512 digest.
    :param query: Compiled per-occurrence AND conditions; None enumerates supported leaves.
    :param metadata: Optional cumulative ceiling, not an eager-fetch instruction.
    :param limits: Inspection-specific positive byte/count/depth budgets.
    :param progress_callback: Synchronous immutable artifact observations; raising cancels.
    :param download_options: Existing pooled/range/legacy policy; None inherits client policy.
    :param download_status_callback: Existing pooled status callback; legacy is unsupported.
    :returns: Typed values with explicit completeness/issues, no temporary resources.
    :raises ValueError: For invalid source/query/ceiling/limits/options before effects.
    :raises TypeError: For invalid observers before effects.
    :raises ArtifactError: For malformed metadata, graph/integrity conflicts or exhausted budgets.

    Auth/manifest/blob/transport/I/O failures retain their existing taxonomy.
    Observer exceptions propagate unchanged after owned cleanup. Unsupported
    entries are diagnostics; required opaque config metadata remains unresolved.
    No layer payloads, descriptor URLs, subjects or reverse referrers are fetched.
    Private receipt requires the existing supported Linux/macOS storage boundary.
    """
    return _inspect(
        client, repo, reference, query=query, metadata=metadata, limits=limits,
        progress_callback=progress_callback, platforms=False,
        download_options=download_options, download_status_callback=download_status_callback,
        finish=lambda result: result,
    )


def discover_platforms(
    client: RegistryClient, repo: str, reference: str, *,
    limits: InspectionLimits | None = None, progress_callback: ArtifactProgressCallback | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
) -> PlatformDiscoveryResult:
    """Discover image platforms using indexed descriptor evidence or a direct verified config.

    Indexed missing OS/architecture makes discovery incomplete without any
    sibling-config fallback. Optional absent fields remain unknown. Known
    attestations/non-images and unsupported entries are explicit exclusions.
    Compatible repeated claims share a candidate; conflicting known claims raise
    ArtifactError. Parameters, errors, transport/callback ownership and private
    cleanup follow inspect_artifact. No host inference or image selection occurs.
    """
    return _inspect(
        client, repo, reference, query=None, metadata=None, limits=limits,
        progress_callback=progress_callback, platforms=True,
        download_options=download_options, download_status_callback=download_status_callback,
        finish=_platform_result,
    )
