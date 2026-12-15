"""Complete OCI pulls and verified snapshots, independent of the CLI.

Pulls and snapshots accept optional local-work observations whose typed contracts
live in :mod:`regshape.libs.validation`, separate from artifact receipt progress.
Pure typed metadata conditions live in :mod:`regshape.libs.artifacts.filters`;
they do not perform registry discovery or change existing pull behavior.
"""

from regshape.libs.artifacts.archive import ArchiveSnapshot
from regshape.libs.artifacts.filters import (
    FilterMatch,
    FilterQuery,
    MetadataLevel,
    compile_filters,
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
from regshape.libs.blobs.download import DownloadOptions, DownloadStats, DownloadStatus
from regshape.libs.errors import ArtifactError, FilterValidationError

__all__ = [
    "ArchiveSnapshot",
    "ArtifactError",
    "ArtifactFormat",
    "ArtifactLimits",
    "ArtifactPhase",
    "ArtifactPhaseCallback",
    "ArtifactProgress",
    "ArtifactProgressCallback",
    "ArtifactPullResult",
    "DirectorySnapshot",
    "DownloadOptions",
    "DownloadStats",
    "DownloadStatus",
    "FilterMatch",
    "FilterQuery",
    "FilterValidationError",
    "MetadataLevel",
    "compile_filters",
    "preflight_artifact_pull",
    "pull_artifact",
    "snapshot_layout",
]
