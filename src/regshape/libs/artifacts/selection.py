"""Select one pinned image and fence its required subjects before layer receipt.

The public selector is pure. Pull integration borrows the invocation's scanner,
transport, observers and private files; only selected metadata enters the output
store. Original image bytes and content addresses are never rewritten.
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from typing import Any

from regshape.libs.artifacts.filters import FilterMatch, FilterQuery, MetadataLevel
from regshape.libs.artifacts.graph import INDEX_TYPES, MANIFEST_TYPES, Edge, descriptor
from regshape.libs.artifacts.inspection import (
    ArtifactInspectionResult,
    InspectionLimits,
    PlatformCandidate,
    PlatformDiscoveryResult,
    _Content,
    _exclusion,
    _merge_claims,
    _MetadataLimitError,
    _platform,
    _platform_fields,
    _platform_result,
    _Scanner,
)
from regshape.libs.artifacts.models import ArtifactLimits
from regshape.libs.artifacts.storage import ContentStore
from regshape.libs.errors import ArtifactError, ArtifactSelectionError
from regshape.libs.models.descriptor import Descriptor, Platform
from regshape.libs.refs import format_ref


@dataclass(frozen=True)
class PlatformSelector:
    """Explicit normalized image platform; omitted optional fields impose no constraint.

    OS, architecture and variant are ASCII tokens normalized to lowercase. No
    aliases, host inference or default variant apply. OS version is a nonempty
    case-sensitive literal when supplied.
    """

    os: str
    architecture: str
    variant: str | None = None
    os_version: str | None = None

    def __post_init__(self) -> None:
        """Validate caller-supplied values before effects, without echoing unsafe input."""
        wire = {"os": self.os, "architecture": self.architecture}
        if self.variant is not None:
            wire["variant"] = self.variant
        if self.os_version is not None:
            wire["os.version"] = self.os_version
        try:
            normalized = _platform_fields(wire)
        except ArtifactError:
            raise ValueError("Invalid platform selector") from None
        object.__setattr__(self, "os", normalized["os"])
        object.__setattr__(self, "architecture", normalized["architecture"])
        object.__setattr__(self, "variant", normalized.get("variant"))

    @classmethod
    def parse(cls, value: str, *, os_version: str | None = None) -> PlatformSelector:
        """Parse exactly OS/ARCH[/VARIANT]; reject lists, empty tokens and aliases."""
        if not isinstance(value, str):
            raise ValueError("Platform must be OS/ARCH[/VARIANT]")  # noqa: TRY004 - public usage contract
        parts = value.split("/")
        if len(parts) not in (2, 3):
            raise ValueError("Platform must be OS/ARCH[/VARIANT]")
        return cls(parts[0], parts[1], parts[2] if len(parts) == 3 else None, os_version)

    def to_dict(self) -> dict[str, Any]:
        """Return the requested selector shape, retaining nullable optional constraints."""
        return {
            "os": self.os, "architecture": self.architecture,
            "variant": self.variant, "os_version": self.os_version,
        }


@dataclass(frozen=True)
class ArtifactSelectionResult:
    """Selected image attribution, excluding discovery-only content from published counts.

    Metadata counters describe examined addresses absent from the stored selected
    closure. Nested Descriptor/Platform mappings are owned values, not deeply
    immutable resources; no raw filters, payload bytes or handles are retained.
    """

    source_root: Descriptor
    manifest: Descriptor
    requested: PlatformSelector | None
    filter_count: int
    platform: Platform
    field_evidence: dict[str, str]
    metadata_objects: int
    metadata_bytes: int
    scope: str = "selected-image-closure"

    def to_dict(self) -> dict[str, Any]:
        """Serialize only safe identities, platform evidence and aggregate metadata costs."""
        return {
            "source_root": self.source_root.to_dict(), "manifest": self.manifest.to_dict(),
            "requested": None if self.requested is None else self.requested.to_dict(),
            "filter_count": self.filter_count, "platform": self.platform.to_dict(),
            "field_evidence": dict(self.field_evidence),
            "metadata_objects": self.metadata_objects, "metadata_bytes": self.metadata_bytes,
            "scope": self.scope,
        }


def _matches(platform: Platform, selector: PlatformSelector) -> bool:
    """Match known fields; missing requested optional evidence is explicitly incomplete."""
    known = _platform_fields(platform.to_dict())
    if known.get("os") != selector.os or known.get("architecture") != selector.architecture:
        return False
    requested = {"variant": selector.variant, "os.version": selector.os_version}
    if any(value is not None and key in known and known[key] != value for key, value in requested.items()):
        return False
    if any(value is not None and key not in known for key, value in requested.items()):
        raise ArtifactSelectionError("incomplete")
    return True


def _possible_platform(value: dict[str, Any], selector: PlatformSelector) -> bool:
    """Reject only known descriptor mismatches before a combined query reads deeper metadata."""
    known = _platform_fields(value.get("platform", {}))
    requested = {
        "os": selector.os, "architecture": selector.architecture,
        "variant": selector.variant, "os.version": selector.os_version,
    }
    return not any(
        expected is not None and key in known and known[key] != expected
        for key, expected in requested.items()
    )


def select_platform(
    discovery: PlatformDiscoveryResult, selector: PlatformSelector,
) -> PlatformCandidate:
    """Return one distinct matching image, never the first of multiple matches.

    This performs no I/O. Discovery must be complete, including required indexed
    OS/architecture evidence; explicitly requested unknown optional fields raise
    ``incomplete``. Compatible repeated occurrences retain their provenance.

    :raises ValueError: For invalid argument types.
    :raises ArtifactSelectionError: For incomplete, absent or ambiguous matches.
    """
    if not isinstance(discovery, PlatformDiscoveryResult) or not isinstance(selector, PlatformSelector):
        raise ValueError("Selection requires platform discovery and a platform selector")  # noqa: TRY004
    if not discovery.complete:
        raise ArtifactSelectionError("incomplete")
    matches = {
        candidate.manifest.digest: candidate
        for candidate in discovery.platforms if _matches(candidate.platform, selector)
    }
    if not matches:
        raise ArtifactSelectionError("no-match")
    if len(matches) != 1:
        raise ArtifactSelectionError("ambiguous", tuple(matches))
    return next(iter(matches.values()))


def _selection_policy(
    limits: ArtifactLimits, platform: PlatformSelector | None,
    filters: FilterQuery | None, metadata: MetadataLevel | None,
    inspection_limits: InspectionLimits | None,
) -> InspectionLimits | None:
    """Validate selection policy locally and narrow every inherited metadata budget.

    Explicit metadata budgets cannot exceed the whole-pull byte limit. An
    omitted budget is narrowed automatically. Supplying InspectionLimits passes
    its entire policy, including the default aggregate limit, not a partial
    override. Selection-only policy requires a selector or nonempty filters.
    """
    if platform is not None and not isinstance(platform, PlatformSelector):
        raise ValueError("platform must be PlatformSelector")
    if filters is not None and not isinstance(filters, FilterQuery):
        raise ValueError("filters must be FilterQuery")
    if inspection_limits is not None and not isinstance(inspection_limits, InspectionLimits):
        raise ValueError("inspection_limits must be InspectionLimits")
    selected = platform is not None or filters is not None and filters.condition_count > 0
    if not selected:
        if metadata is not None or inspection_limits is not None:
            raise ValueError("Metadata selection policy requires a platform or filter")
        return None
    query = FilterQuery(()) if filters is None else filters
    query.validate_metadata(metadata)
    budget = InspectionLimits() if inspection_limits is None else inspection_limits
    if inspection_limits is not None and budget.max_total_bytes > limits.max_total_bytes:
        raise ValueError("Metadata byte budget exceeds the whole-pull byte budget")
    return replace(budget, **{
        field.name: min(getattr(budget, field.name), getattr(limits, field.name))
        for field in fields(ArtifactLimits)
    })


def preflight_artifact_selection(
    *, limits: ArtifactLimits | None = None, platform: PlatformSelector | None = None,
    filters: FilterQuery | None = None, metadata: MetadataLevel | None = None,
    inspection_limits: InspectionLimits | None = None,
) -> None:
    """Validate selection-only policy without native-storage, credential or registry effects.

    :raises ValueError: For invalid types, source ceilings or metadata/global budget conflicts.
    """
    policy = ArtifactLimits() if limits is None else limits
    if not isinstance(policy, ArtifactLimits):
        raise ValueError("limits must be ArtifactLimits")  # noqa: TRY004
    _selection_policy(policy, platform, filters, metadata, inspection_limits)


def _scan_result(scanner: _Scanner, root: _Content, reference: str) -> ArtifactInspectionResult:
    """Project image-eligible matches without another root resolution or opaque non-image blockers."""
    eligible = tuple(
        item for item in scanner.occurrences
        if _exclusion(item.descriptor, item.manifest) is None
    )
    matched = dict.fromkeys(
        item.descriptor["digest"] for item in eligible if item.match == FilterMatch.MATCH
    )
    return ArtifactInspectionResult(
        format_ref(scanner.client.config.registry, scanner.repo, reference),
        format_ref(scanner.client.config.registry, scanner.repo, root.edge.digest),
        Descriptor(root.edge.media_type, root.edge.digest, root.edge.size),
        not any(
            item.match == FilterMatch.UNRESOLVED and item.descriptor["digest"] not in matched
            for item in eligible
        ),
        tuple(format_ref(scanner.client.config.registry, scanner.repo, digest) for digest in matched),
        tuple(scanner.occurrences), tuple(scanner.issues),
    )


def _verified_image(
    scanner: _Scanner, edge: Edge, claims: dict[str, Any], *, subject: bool = False,
) -> tuple[_Content, Platform, dict[str, str]]:
    """Verify image/config identity and merge compatible fields before any layer can run.

    Required config OS/architecture may not be supplied by a descriptor fallback.
    Subject failures retain their scope classification; transport, observer and
    receipt errors propagate with their existing identities.
    """
    failure = "subject-scope" if subject else "unsupported-image"
    if edge.media_type not in MANIFEST_TYPES:
        raise ArtifactSelectionError(failure)
    scanner.reserve(edge)
    content = scanner.receive(edge)
    wire = {"mediaType": edge.media_type}
    if _exclusion(wire, content.value) is not None:
        raise ArtifactSelectionError(failure)
    config_edge = descriptor(content.value["config"], document=False, role="config")
    scanner.reserve(config_edge)
    config = scanner.receive(config_edge)
    known = _platform_fields(config.value, config=True)
    if _platform(known) is None:
        raise ArtifactSelectionError("subject-scope" if subject else "incomplete")
    try:
        merged = _merge_claims(claims, known)
    except ArtifactError:
        raise ArtifactSelectionError("subject-scope" if subject else "config-mismatch") from None
    effective = _platform(merged)
    if effective is None:
        raise ArtifactSelectionError("subject-scope" if subject else "incomplete")
    return content, effective, {
        key: "config" if key in known else "index-descriptor" for key in merged
    }


def _prepare_selection(
    scanner: _Scanner, reference: str, platform: PlatformSelector | None,
    store: ContentStore, limits: ArtifactLimits,
) -> tuple[Edge, ArtifactSelectionResult, dict[str, str], ArtifactLimits]:
    """Pin, select, verify and fence image subjects; copy only allowed metadata to output.

    Return the selected root, attribution, cached receipt sources and graph
    budgets reduced by discovery-only metadata. No layers are received here.
    """
    if platform is not None and scanner.query.condition_count:
        selected_platform = platform
        scanner.candidate_filter = lambda value: _possible_platform(value, selected_platform)
    source_root = scanner.root(reference)
    scanner.walk(source_root)
    result = _scan_result(scanner, source_root, reference)
    if not result.complete:
        raise ArtifactSelectionError("incomplete")
    source_claims: dict[str, dict[str, Any]] = {}
    for occurrence in result.occurrences:
        if _exclusion(occurrence.descriptor, occurrence.manifest) is not None:
            continue
        digest = occurrence.descriptor["digest"]
        source_claims[digest] = _merge_claims(
            source_claims.get(digest, {}),
            _platform_fields(occurrence.descriptor.get("platform", {})),
        )
    matched = tuple(item for item in result.occurrences if item.match == FilterMatch.MATCH)
    if platform is not None:
        all_platforms = _platform_result(result)
        discovery = _platform_result(replace(result, occurrences=tuple(
            item for item in result.occurrences
            if item.descriptor["mediaType"] in INDEX_TYPES or item.match == FilterMatch.MATCH
        ))) if scanner.query.condition_count else all_platforms
        if scanner.query.condition_count:
            digest_platforms = {item.manifest.digest: item.platform for item in all_platforms.platforms}
            discovery = replace(discovery, platforms=tuple(
                replace(item, platform=digest_platforms[item.manifest.digest])
                for item in discovery.platforms
            ))
        candidate = select_platform(discovery, platform)
        claims = _platform_fields(candidate.platform.to_dict())
        occurrences = candidate.occurrences
    else:
        candidates = {
            item.descriptor["digest"]: item for item in matched
            if _exclusion(item.descriptor, item.manifest) is None
        }
        if not candidates:
            raise ArtifactSelectionError("no-match")
        if len(candidates) != 1:
            raise ArtifactSelectionError("ambiguous", tuple(candidates))
        digest = next(iter(candidates))
        occurrences = tuple(item for item in matched if item.descriptor["digest"] == digest)
        claims = source_claims[digest]
    chosen_digest = occurrences[0].descriptor["digest"]
    root_occurrence = next(
        (
            item for item in result.occurrences
            if item.descriptor["digest"] == chosen_digest and "data" in item.descriptor
        ),
        occurrences[0],
    )
    root = descriptor(root_occurrence.descriptor, document=True)
    content, effective, evidence = _verified_image(scanner, root, claims)
    has_subject = "subject" in content.value
    config = scanner.cache[content.value["config"]["digest"]].value
    if platform is not None and not _matches(effective, platform):
        raise ArtifactSelectionError("config-mismatch")
    if not any(
        scanner.query.evaluate(descriptor=item.descriptor, manifest=content.value, config=config)
        == FilterMatch.MATCH for item in occurrences
    ):
        raise ArtifactSelectionError("no-match")
    allowed: set[str] = set()
    visiting: set[str] = set()
    checked_manifests: set[str] = set()
    closure: dict[str, Edge] = {}
    stack = [(root, content, 0, False)]
    while stack:
        current, current_content, depth, exiting = stack.pop()
        if exiting:
            visiting.remove(current.digest)
            checked_manifests.add(current.digest)
            continue
        if current.digest in visiting or depth > scanner.limits.max_depth:
            raise ArtifactSelectionError("subject-scope")
        if current.digest in checked_manifests:
            continue
        parsed = current_content.parsed
        if parsed is None or depth + 1 > scanner.limits.max_depth:
            raise ArtifactSelectionError("subject-scope")
        for closure_edge in (current, *parsed.children):
            previous = closure.get(closure_edge.digest)
            if previous is not None and (
                previous.size != closure_edge.size or previous.media_type != closure_edge.media_type
                or previous.document != closure_edge.document
            ):
                raise ArtifactSelectionError("subject-scope")
            closure[closure_edge.digest] = closure_edge
        visiting.add(current.digest)
        allowed.add(current.digest)
        allowed.add(current_content.value["config"]["digest"])
        allowed.update(
            item["digest"] for item in current_content.value["layers"]
            if item["digest"] in scanner.cache
        )
        stack.append((current, current_content, depth, True))
        subject = current_content.value.get("subject")
        if subject is not None:
            if _exclusion(subject, None) is not None:
                raise ArtifactSelectionError("subject-scope")
            subject_edge = descriptor(subject, document=True)
            try:
                subject_claims = _merge_claims(
                    source_claims.get(subject_edge.digest, {}),
                    _platform_fields(subject.get("platform", {})),
                )
            except ArtifactError:
                raise ArtifactSelectionError("subject-scope") from None
            try:
                subject_content, subject_platform, _ = _verified_image(
                    scanner, subject_edge, subject_claims, subject=True,
                )
            except _MetadataLimitError:
                raise ArtifactSelectionError("subject-scope") from None
            try:
                _merge_claims(effective.to_dict(), subject_platform.to_dict())
            except ArtifactError:
                raise ArtifactSelectionError("subject-scope") from None
            if subject_platform.to_dict().keys() != effective.to_dict().keys():
                raise ArtifactSelectionError("subject-scope")
            stack.append((subject_edge, subject_content, depth + 1, False))
    if 1 + scanner.edges + sum(
        len(item.parsed.children) for digest, item in scanner.cache.items()
        if item.parsed is not None and digest not in scanner.walked_documents
    ) > scanner.limits.max_edges:
        if has_subject:
            raise ArtifactSelectionError("subject-scope")
        raise ArtifactError("Selection metadata exceeds max_edges")
    sources: dict[str, str] = {}
    for digest in allowed:
        filename, source = scanner.files[digest]
        cached = scanner.cache[digest]
        store.put(digest, scanner.staging.read_bytes(
            filename, scanner.limits.max_manifest_bytes if cached.edge.document else scanner.limits.max_config_bytes,
        ))
        sources[digest] = source
    extra = [item for digest, item in scanner.cache.items() if digest not in allowed]
    extra_bytes = sum(item.edge.size for item in extra)
    if extra_bytes + sum(item.size for item in closure.values()) > limits.max_total_bytes:
        if has_subject:
            raise ArtifactSelectionError("subject-scope")
        raise ArtifactError("Selected closure exceeds max_total_bytes")
    if len(extra) + len(closure) > limits.max_objects:
        if has_subject:
            raise ArtifactSelectionError("subject-scope")
        raise ArtifactError("Selected closure exceeds max_objects")
    if extra_bytes >= limits.max_total_bytes or len(extra) >= limits.max_objects:
        raise ArtifactError("Selection metadata exhausts whole-pull budget")
    remaining = replace(
        limits, max_total_bytes=limits.max_total_bytes - extra_bytes,
        max_objects=limits.max_objects - len(extra),
    )
    selected = Descriptor(root.media_type, root.digest, root.size, platform=effective)
    return root, ArtifactSelectionResult(
        result.root, selected, platform, scanner.query.condition_count, effective, evidence,
        len(extra), extra_bytes,
    ), sources, remaining
