"""Complete OCI pulls and verified snapshots, independent of the CLI.

Pulls and snapshots accept optional local-work observations whose typed contracts
live in :mod:`regshape.libs.validation`, separate from artifact receipt progress.
"""

from regshape.libs.artifacts.archive import ArchiveSnapshot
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
from regshape.libs.errors import ArtifactError
from regshape.libs.blobs.download import DownloadOptions, DownloadStats, DownloadStatus

__all__ = [
    "ArchiveSnapshot", "ArtifactError", "ArtifactFormat", "ArtifactLimits",
    "ArtifactPhase", "ArtifactPhaseCallback", "ArtifactProgress", "ArtifactProgressCallback", "ArtifactPullResult",
    "DirectorySnapshot", "preflight_artifact_pull", "pull_artifact", "snapshot_layout",
    "DownloadOptions",
    "DownloadStats", "DownloadStatus",
]
