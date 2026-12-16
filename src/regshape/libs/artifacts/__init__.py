"""Complete OCI pulls and verified snapshots, independent of the CLI.

Pulls and snapshots accept optional local-work observations whose typed contracts
live in :mod:`regshape.libs.validation`, separate from artifact receipt progress.
Pure typed metadata conditions live in :mod:`regshape.libs.artifacts.filters`;
bounded metadata discovery lives in :mod:`regshape.libs.artifacts.inspection`.
Explicit image selection reuses that scanner within the pull's pinned lifetime;
omitting selectors preserves existing full-graph behavior.
"""

from regshape.libs.artifacts.archive import ArchiveSnapshot
from regshape.libs.artifacts.filters import (
    FilterMatch,
    FilterQuery,
    MetadataLevel,
    compile_filters,
)
from regshape.libs.artifacts.inspection import (
    ArtifactInspectionResult,
    InspectionIssue,
    InspectionLimits,
    MetadataOccurrence,
    PlatformCandidate,
    PlatformDiscoveryResult,
    PlatformExclusion,
    discover_platforms,
    inspect_artifact,
    preflight_artifact_inspection,
)
from regshape.libs.artifacts.models import (
    ArtifactFormat,
    ArtifactLimits,
    ArtifactPhase,
    ArtifactPhaseCallback,
    ArtifactProgress,
    ArtifactProgressCallback,
    ArtifactPullResult,
)
from regshape.libs.artifacts.operations import (
    DirectorySnapshot,
    preflight_artifact_pull,
    pull_artifact,
    snapshot_layout,
)
from regshape.libs.artifacts.selection import (
    ArtifactSelectionResult,
    PlatformSelector,
    preflight_artifact_selection,
    select_platform,
)
from regshape.libs.blobs.download import DownloadOptions, DownloadStats, DownloadStatus
from regshape.libs.errors import (
    ArtifactError,
    ArtifactSelectionError,
    FilterValidationError,
)

__all__ = [
    "ArchiveSnapshot",
    "ArtifactError",
    "ArtifactFormat",
    "ArtifactInspectionResult",
    "ArtifactLimits",
    "ArtifactPhase",
    "ArtifactPhaseCallback",
    "ArtifactProgress",
    "ArtifactProgressCallback",
    "ArtifactPullResult",
    "ArtifactSelectionError",
    "ArtifactSelectionResult",
    "DirectorySnapshot",
    "DownloadOptions",
    "DownloadStats",
    "DownloadStatus",
    "FilterMatch",
    "FilterQuery",
    "FilterValidationError",
    "InspectionIssue",
    "InspectionLimits",
    "MetadataLevel",
    "MetadataOccurrence",
    "PlatformCandidate",
    "PlatformDiscoveryResult",
    "PlatformExclusion",
    "PlatformSelector",
    "compile_filters",
    "discover_platforms",
    "inspect_artifact",
    "preflight_artifact_inspection",
    "preflight_artifact_pull",
    "preflight_artifact_selection",
    "pull_artifact",
    "select_platform",
    "snapshot_layout",
]
