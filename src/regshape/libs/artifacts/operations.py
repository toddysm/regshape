"""Download complete graphs into safely published OCI directories or gzip-tar.

The client is borrowed, observers are synchronous and terminal-free, and a
successful result means publication completed. Directory/archive snapshots expose
verified private files for consumers; recursive registry push is a separate layer.
"""

from __future__ import annotations

import json
import os
import re
import stat
import tempfile
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Literal, final
from urllib.parse import urlsplit
from uuid import uuid4

from regshape.libs._http import report_secondary_failure
from regshape.libs._pull_report import PullReport, blob_group, verified_download
from regshape.libs.artifacts.archive import ArchiveSnapshot, write_archive
from regshape.libs.artifacts.graph import (
    ACCEPT,
    INDEX_TYPES,
    OCI_INDEX,
    REF_NAME,
    Edge,
    ParsedDocument,
    VerifiedGraph,
    layout_roots,
    parse_document,
    plan_graph,
    verify_graph,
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
from regshape.libs.artifacts.storage import (
    INCOMPLETE,
    ContentStore,
    SafeDirectory,
    require_archive_publication,
    require_safe_filesystem,
)
from regshape.libs.blobs import DownloadOptions, DownloadStatus
from regshape.libs.blobs.download import resolve_download_options
from regshape.libs.blobs.operations import _get_blob_with_context
from regshape.libs.decorators.request_report import current_report_scope
from regshape.libs.errors import ArtifactError
from regshape.libs.manifests import download_manifest
from regshape.libs.manifests.download import _validate_inputs
from regshape.libs.models.descriptor import Descriptor
from regshape.libs.progress import ManifestKind, ManifestProgress, TransferProgress
from regshape.libs.transport import RegistryClient
from regshape.libs.transport.download import DownloadTransport
from regshape.libs.transport.observation import AssetBinding
from regshape.libs.validation import (
    ValidationPhase,
    ValidationProgressCallback,
    _ValidationProgress,
)

_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")

if TYPE_CHECKING:
    from regshape.libs.artifacts.filters import FilterQuery, MetadataLevel
    from regshape.libs.artifacts.inspection import InspectionLimits
    from regshape.libs.artifacts.selection import PlatformSelector


def validate_tag(value: str) -> str:
    """Return a literal valid ASCII publication tag, rejecting rather than sanitizing."""
    if not isinstance(value, str) or _TAG.fullmatch(value) is None:
        raise ArtifactError("Publication tag must match the registry ASCII tag grammar")
    return value


def _registry(registry: str) -> str:
    """Validate a registry authority without constructing a credential-resolving client."""
    if (
        not isinstance(registry, str)
        or any(c.isspace() or ord(c) < 32 for c in registry)
        or any(c in registry for c in "/\\?#%@")
    ):
        raise ValueError("Invalid registry authority")
    parsed = urlsplit("//" + registry)
    if (
        not parsed.hostname or parsed.username is not None or parsed.password is not None
        or parsed.path or parsed.query or parsed.fragment
    ):
        raise ValueError("Registry must be an authority without URL/userinfo components")
    try:
        _ = parsed.port
    except ValueError as error:
        raise ValueError("Invalid registry port") from error
    return registry


def _pull_inputs(
    registry: str, repo: str, reference: str, output_path: str | Path,
    output_format: ArtifactFormat, limits: ArtifactLimits | None,
) -> tuple[Path, ArtifactFormat, ArtifactLimits]:
    """Normalize pull policy/path and reject invalid inputs before any filesystem mutation.

    :returns: Absolute destination, explicit format and validated positive budgets.
    :raises ValueError: For invalid source, path or policy inputs.
    :raises ArtifactError: For unsupported formats/platforms or impossible metadata caps.
    """
    policy = limits if limits is not None else ArtifactLimits()
    if not isinstance(policy, ArtifactLimits):
        raise ValueError("limits must be ArtifactLimits")  # noqa: TRY004 - public input contract
    _validate_inputs(repo, reference, ACCEPT, None, None, policy.max_manifest_bytes)
    _registry(registry)
    try:
        output_format = ArtifactFormat(output_format)
    except (ValueError, TypeError) as error:
        raise ArtifactError("Unsupported artifact output format") from error
    if output_format == ArtifactFormat.OCI_TAR_GZIP:
        require_archive_publication()
        if policy.max_gzip_header_bytes < 10:
            raise ArtifactError("Gzip header exceeds max_gzip_header_bytes")
    if len(b'{"imageLayoutVersion":"1.0.0"}') > policy.max_layout_marker_bytes:
        raise ArtifactError("Generated oci-layout exceeds max_layout_marker_bytes")
    require_safe_filesystem()
    output = Path(output_path).absolute()
    if output.name in ("", ".", "..") or "\x00" in str(output) or "\\" in str(output):
        raise ValueError("Output must name a new directory or archive")
    if ".." in output.parts:
        raise ArtifactError("Parent path components are not supported by safe artifact opens")
    return output, output_format, policy


def _require_new_destination(parent: SafeDirectory, output: Path) -> None:
    """Reject occupied output without mutation, escaping its path for safe diagnostics."""
    if parent.exists(output.name):
        raise ArtifactError(
            f"Artifact destination already exists: {str(output)!r}\n"
            "Existing content was not modified. Choose a new --output path.\n"
            "Artifact pulls do not support overwrite or resume."
        )


def preflight_artifact_pull(
    registry: str, repo: str, reference: str, output_path: str | Path, *,
    output_format: ArtifactFormat = ArtifactFormat.OCI,
    limits: ArtifactLimits | None = None,
    platform: PlatformSelector | None = None,
    filters: FilterQuery | None = None,
    metadata: MetadataLevel | None = None,
    inspection_limits: InspectionLimits | None = None,
) -> None:
    """Validate a pull before credential lookup, without reserving the destination.

    Source/format/budgets are checked first. The destination must be absent under
    an existing safe parent. A temporary private namespace probes native
    no-replace support and trust/ACL policy, then is removed. No registry calls
    occur. This is not a reservation: :func:`pull_artifact` repeats all checks and
    retains its own handles throughout publication to reject subsequent races.

    An existing destination is left unchanged; its diagnostic includes the
    absolute path and guidance to select a new output, not overwrite or resume.

    :raises ValueError: For invalid source, policy or destination syntax.
    :raises ArtifactError: For an existing destination or unsafe/unsupported storage.
    :raises OSError: For filesystem acquisition/probe/cleanup failures.

    Selection arguments follow pull_artifact and are validated without metadata
    receipt. An explicit metadata ceiling never replaces chosen-config checks.
    """
    from regshape.libs.artifacts.selection import _selection_policy

    output, _, policy = _pull_inputs(registry, repo, reference, output_path, output_format, limits)
    _selection_policy(policy, platform, filters, metadata, inspection_limits)
    with SafeDirectory.open(output.parent) as parent:
        _require_new_destination(parent, output)
        with SafeDirectory.private_namespace(parent):
            pass


class _Observation:
    """Mutable invocation-local state that emits only frozen public observations."""

    def __init__(
        self, owner: _Observers, *, digest: str | None = None,
        kind: str = "unknown", role: str | None = None, source: str = "network",
    ) -> None:
        """Reserve a stable logical identity before an unresolved-root request."""
        self.owner = owner
        self.identity = uuid4().hex
        self.digest = digest
        self.kind = kind
        self.role = role
        self.source = source
        self.phase = "preparing"
        self.count = 0
        self.total: int | None = None
        self.attempt = 1

    def emit(self, phase: str) -> None:
        """Deliver the active metadata/content scope with a stable ID; disable failed observers."""
        self.phase = phase
        self.owner.current = self
        callback = self.owner.callback
        if callback is None or self.owner.failed:
            return
        event = ArtifactProgress(
            self.identity, self.kind, phase, self.digest, self.role,
            self.count, self.total, self.attempt, self.source, self.owner.scope,
        )
        delivered = False
        try:
            callback(event)
            delivered = True
        finally:
            if not delivered:
                self.owner.failed = True

    def manifest(self, event: ManifestProgress) -> None:
        """Retain a descriptor-known kind when receipt has no recognized type, without changing identity."""
        if event.kind != ManifestKind.UNKNOWN:
            self.kind = event.kind.value
        self.count, self.total = event.bytes_completed, event.total_bytes
        self.emit(event.phase.value)

    def blob(self, event: TransferProgress) -> None:
        """Adapt verified blob receipt; stored success belongs to graph/storage verification."""
        self.count, self.total = event.bytes_completed, event.total_bytes
        self.attempt = event.attempt
        phase = {"completed": "received", "retrying": "transferring"}.get(
            event.phase.value, event.phase.value,
        )
        self.emit(phase)


class _Observers:
    """Own digest-to-row identity and primary-safe failure notification for one pull."""

    def __init__(self, callback: ArtifactProgressCallback | None) -> None:
        """Reject a non-callable observer before any filesystem or network effect."""
        if callback is not None and not callable(callback):
            raise TypeError("Artifact progress callback must be callable")
        self.callback = callback
        self.failed = False
        self.scope: Literal["content", "metadata"] = "content"
        self.rows: dict[str, _Observation] = {}
        self.root = _Observation(self)
        self.current = self.root

    def row(self, edge: Edge, source: str = "network") -> _Observation:
        """Reuse the first role/identity associated with a unique digest."""
        if edge.digest not in self.rows:
            self.rows[edge.digest] = _Observation(
                self, digest=edge.digest, role=edge.role, source=source,
                kind=("index" if edge.media_type in INDEX_TYPES else "manifest") if edge.document else "blob",
            )
        return self.rows[edge.digest]

    def observe(self, edge: Edge, source: str, phase: str) -> None:
        """Emit graph/storage progress without delaying hash-proof accounting."""
        row = self.row(edge, source)
        row.source = source
        row.kind = ("index" if edge.media_type in INDEX_TYPES else "manifest") if edge.document else "blob"
        row.count = edge.size
        row.total = edge.size
        row.emit(phase)

    def verified(self, edge: Edge) -> None:
        """Retain successful hash proof before later graph/storage progress or parsing can fail."""
        verified_download(edge.digest, edge.size)

    def failure(self, primary: BaseException) -> None:
        """Notify failure once without mutating/replacing immutable caller exceptions."""
        if self.failed or self.current.phase in ("failed", "cancelled", "stored"):
            return
        phase = "cancelled" if isinstance(primary, (KeyboardInterrupt, SystemExit, GeneratorExit)) else "failed"
        try:
            self.current.emit(phase)
        except BaseException as secondary:  # noqa: BLE001 - preserve primary observer/transport error
            report_secondary_failure(primary, secondary, "Artifact failure observer")


def _publish(
    parent: SafeDirectory, staging: SafeDirectory, name: str, wrapper: bytes,
) -> None:
    """Prepare metadata privately, install the held tree exclusively, then remove its marker.

    The complete output is retained after commit even if later handle cleanup or
    caller diagnostics fail. No atomic whole-directory visibility is promised.
    """
    staging.write_bytes(INCOMPLETE, b"Artifact publication incomplete\n")
    staging.write_bytes("oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
    staging.write_bytes(".index-pending", wrapper)
    staging.move_file(".index-pending", staging, "index.json")
    parent.install(staging, name)
    staging.complete(INCOMPLETE)


def pull_artifact(
    client: RegistryClient, repo: str, reference: str, output_path: str | Path, *,
    output_format: ArtifactFormat = ArtifactFormat.OCI,
    limits: ArtifactLimits | None = None,
    progress_callback: ArtifactProgressCallback | None = None,
    phase_callback: ArtifactPhaseCallback | None = None,
    download_options: DownloadOptions | None = None,
    download_status_callback: Callable[[DownloadStatus], None] | None = None,
    validation_callback: ValidationProgressCallback | None = None,
    platform: PlatformSelector | None = None,
    filters: FilterQuery | None = None,
    metadata: MetadataLevel | None = None,
    inspection_limits: InspectionLimits | None = None,
) -> ArtifactPullResult:
    """Pull a complete graph, or one explicitly selected image, into new OCI output.

    :param client: Borrowed configured transport; no credential lookup occurs here.
    :param repo: Strict relative registry repository.
    :param reference: A literal tag or supported SHA-256/SHA-512 digest, fetched once.
    :param output_path: New directory/file destination with an existing no-symlink parent.
    :param output_format: OCI directory (default) or single-member OCI tar-gzip.
    :param limits: Independent policy caps; defaults apply when omitted.
    :param progress_callback: Optional synchronous observer; errors propagate unchanged.
    :returns: Frozen completed-publication record with the original root identity.
    :raises ArtifactError: On existing output, unsupported storage, invalid graph
        or exhausted budgets. An existing destination found before acquisition
        is unchanged and rejected with its absolute path and new-output guidance.
    :raises ValueError: On invalid inputs, before network or filesystem writes.

    Auth/manifest/blob/transport errors retain their taxonomy. Filesystem errors
    propagate as OSError. Owned partial output is cleaned where identity permits;
    cleanup failures report retained staging without masking the primary failure.
    Publication requires a trusted root/effective-user-owned bootstrap path and
    Linux/Darwin native no-replace operations. Callers must exclude hostile
    same-user/privileged access to the private namespace for its entire lifetime;
    permissions cannot establish that caller-controlled trust precondition.

    :param phase_callback: Optional synchronous packaging/publication notification,
        distinct from object bytes. Exceptions propagate unchanged before the
        announced local work and trigger owned cleanup.
    :param download_options: Immutable shared download policy. Supported clients
        use one pooled authentication context from the root through all objects.
        Explicit legacy retains the original client and constructs no pool.
        Pooled C>1 discovers/reserves the full graph before concurrent blob/range
        receipt. Pooled C=1 and legacy retain one-at-a-time graph acquisition.
    :param download_status_callback: Optional caller-thread blob status/metrics
        observer, plus one final operation summary. Requires pooled transport;
        the raised domain/observer exception remains the failure authority.
    :param validation_callback: Optional synchronous local-work observer, separate
        from receipt/phase callbacks. Parallel pulls accept discovered documents
        and each ready stored blob incrementally; serial graph traversal remains
        interleaved. Blob acceptance hashes on the invoking thread while other
        receives may continue. Final graph checks revalidate all descriptors and
        documents and reject mutation/replacement of accepted private blob files
        without rereading their content. Graph scope
        success does not establish packaging/publication success. Archive output
        reports packing integrity in a fresh non-acceptance validation scope.
        Observer exceptions propagate unchanged after required cleanup. Only the
        failed callable is disabled; a distinct healthy receipt observer still receives
        its existing failure/cancellation notification.
    Opt-in request reporting spans preparation through publication/transport
    teardown and retains every graph occurrence, including local embedded assets.

    :param platform: Explicit image platform; None preserves full-graph behavior
        unless nonempty filters request one distinct supported image.
    :param filters: Compiled per-occurrence AND conditions, evaluated on one pin.
    :param metadata: Optional cumulative filter ceiling, not an eager-fetch request.
    :param inspection_limits: Metadata-only caps, narrowed by whole-pull limits;
        defaults to 64 MiB total/16 MiB per config. Selected config and subject
        agreement are mandatory even with descriptor-only scanning.
    """
    from regshape.libs.artifacts.selection import _selection_policy

    policy = resolve_download_options(
        client, download_options, requires_pooled=download_status_callback is not None,
    )
    for callback in (progress_callback, phase_callback, download_status_callback, validation_callback):
        if callback is not None and not callable(callback):
            raise TypeError("Artifact observers must be callable")
    _, _, full_limits = _pull_inputs(
        client.config.registry, repo, reference, output_path, output_format, limits,
    )
    selection_limits = _selection_policy(full_limits, platform, filters, metadata, inspection_limits)
    with PullReport("artifact pull", client, repo, reference, str(output_path)) as report:
        if policy.transport == "legacy":
            if validation_callback is not None:
                from regshape.libs.blobs.batch import _guard_observer

                failures: set[tuple[int, int]] = set()
                progress_callback = _guard_observer(progress_callback, failures)
                phase_callback = _guard_observer(phase_callback, failures)
                validation_callback = _guard_observer(validation_callback, failures)
            return _pull_artifact(
                client, repo, reference, output_path, output_format=output_format,
                limits=limits, progress_callback=progress_callback, phase_callback=phase_callback,
                blob_options=policy, report=report,
                validation_callback=validation_callback,
                platform=platform, filters=filters, inspection_limits=selection_limits,
            )
        from regshape.libs.blobs.batch import _coordinated, _guard_observer

        with _coordinated(
            client, policy, download_status_callback=download_status_callback,
        ) as (worker, coordinator):
            failures = coordinator.transport.observer_failures
            return _pull_artifact(
                worker, repo, reference, output_path, output_format=output_format,
                limits=limits,
                progress_callback=_guard_observer(progress_callback, failures),
                phase_callback=_guard_observer(phase_callback, failures),
                blob_options=None, report=report,
                validation_callback=_guard_observer(validation_callback, failures),
                platform=platform, filters=filters, inspection_limits=selection_limits,
            )


def _pull_artifact(
    client: RegistryClient, repo: str, reference: str, output_path: str | Path, *,
    output_format: ArtifactFormat, limits: ArtifactLimits | None,
    progress_callback: ArtifactProgressCallback | None,
    phase_callback: ArtifactPhaseCallback | None, blob_options: DownloadOptions | None,
    report: PullReport,
    validation_callback: ValidationProgressCallback | None = None,
    platform: PlatformSelector | None = None,
    filters: FilterQuery | None = None,
    inspection_limits: InspectionLimits | None = None,
) -> ArtifactPullResult:
    """Acquire and publish a graph under the already selected borrowed transport.

    :param blob_options: Policy for nested blob calls; None inherits the root
        worker's existing context. Output, observers, limits and errors
        retain pull_artifact's contract.
        Ranged receipts borrow the private staging handle for default scratch;
        an explicit scratch override remains authoritative.

    Pooled C>1 separates discovery/reservation from coordinated blob receipt,
    accepting discovered objects and each promoted blob incrementally. Final
    graph checks still parse all documents and validate every edge, checking
    retained private-file proof instead of rereading accepted blob payloads;
    serial policies keep the original incremental acquisition order.
    ``report`` borrows the outer publication/transport lifetime; its document
    hook runs only during discovery, never during final graph verification.
    Explicit manifest inheritance surrounds only internal receiver calls, not
    outer publication callbacks that may resolve a mutable selector again.

    :param validation_callback: Borrow the caller-thread sink for graph validation
        and a distinct archive-packing lifetime; no progress records when absent.
    :param platform: Normalized optional image constraint, already locally validated.
    :param filters: Optional compiled image conditions; no raw literals are reported.
    :param inspection_limits: Non-null only for explicit single-image selection;
        shares this transport/report lifetime and reserves discovery-only bytes.
    """
    observers = _Observers(progress_callback)
    if phase_callback is not None and not callable(phase_callback):
        raise TypeError("Artifact phase callback must be callable")
    registry = client.config.registry
    output, output_format, policy = _pull_inputs(
        registry, repo, reference, output_path, output_format, limits,
    )
    validation = _ValidationProgress(validation_callback)
    try:
        with validation, SafeDirectory.open(output.parent) as parent:
            _require_new_destination(parent, output)
            with (
                SafeDirectory.private_namespace(parent) as namespace,
                namespace.temporary() as staging,
                ExitStack() as selection_stack,
            ):
                store = ContentStore(staging, writable=True)
                selection = None
                cached_sources: dict[str, str] = {}
                if inspection_limits is not None:
                    from regshape.libs.artifacts.filters import FilterQuery
                    from regshape.libs.artifacts.inspection import _Scanner
                    from regshape.libs.artifacts.selection import _prepare_selection

                    metadata_staging = selection_stack.enter_context(namespace.temporary())
                    scanner = _Scanner(
                        client, repo, inspection_limits, filters if filters is not None else FilterQuery(()),
                        True, metadata_staging,
                        output.parent / namespace.name / metadata_staging.name,
                        observers, report, download_options=blob_options, retain_files=True,
                    )
                    observers.scope = "metadata"
                    root, selection, cached_sources, policy = _prepare_selection(
                        scanner, reference, platform, store, policy,
                    )
                    observers.scope = "content"
                    parsed_root = scanner.cache[root.digest].parsed
                    if parsed_root is None:
                        raise ArtifactError("Selected image has no verified manifest")
                else:
                    root_file = "root-" + uuid4().hex
                    with AssetBinding(
                        report.scope, report.group,
                        reference=(client.config.registry, repo, reference),
                    ):
                        received = download_manifest(
                            client, repo, reference, ACCEPT, root_file,
                            max_bytes=min(policy.max_manifest_bytes, policy.max_total_bytes),
                            progress_callback=observers.root.manifest, output_dir_fd=staging.fd,
                        )
                    staging.register(root_file)
                    parsed_root = parse_document(
                        staging.read_bytes(root_file, policy.max_manifest_bytes), policy,
                        header=received.media_type,
                    )
                    root = Edge(received.digest, received.size, parsed_root.media_type, True)
                    report.manifest(parsed_root.media_type, root.digest, verified=True, size=root.size)
                    observers.root.digest = root.digest
                    observers.rows[root.digest] = observers.root
                    store.promote(root_file, root.digest)

                def acquire(edge: Edge, remaining: int) -> tuple[str, str]:
                    """Receive a reserved object, retaining its artifact row identity for status."""
                    if edge.digest in cached_sources:
                        return cached_sources[edge.digest], ""
                    if edge.digest == root.digest:
                        return "network", received.media_type
                    row = observers.row(edge)
                    filename = "receive-" + uuid4().hex
                    header = ""
                    if edge.document:
                        with AssetBinding(
                            current_report_scope(), blob_group(edge.digest),
                            reference=(client.config.registry, repo, edge.digest),
                        ):
                            result = download_manifest(
                                client, repo, edge.digest, ACCEPT, filename,
                                expected_digest=edge.digest, expected_size=edge.size,
                                max_bytes=min(policy.max_manifest_bytes, remaining),
                                progress_callback=row.manifest, output_dir_fd=staging.fd,
                            )
                        header = result.media_type
                        staging.register(filename)
                    else:
                        _get_blob_with_context(
                            client, repo, edge.digest, filename, total_size=edge.size,
                            max_bytes=max(1, min(edge.size, remaining)),
                            output_dir_fd=staging.fd, progress_callback=row.blob,
                            download_options=blob_options, transfer_id=row.identity,
                            staging=(staging, output.parent / namespace.name / staging.name),
                        )
                    store.promote(filename, edge.digest)
                    return "network", header

                def describe(edge: Edge, parsed: ParsedDocument) -> None:
                    """Report new graph documents once; scanner already attributed cached metadata."""
                    if edge.digest not in cached_sources:
                        report.document(edge, parsed)

                cached_blobs = frozenset(cached_sources)
                context = getattr(client, "_download_context", None)
                if (
                    context is not None and isinstance(context, DownloadTransport)
                    and context.coordinator is not None
                    and context.options.concurrency > 1
                ):
                    # Defer acquisition wiring to break the public SDK blob/artifact import cycle.
                    from regshape.libs.artifacts.download import receive_graph_blobs

                    acceptance_pass = validation.start_pass(
                        ValidationPhase.HASHING, is_acceptance_pass=True,
                    )
                    plan = plan_graph(
                        (root,), store, policy, acquire=acquire, observe=observers.observe,
                        describe=describe, verified=observers.verified,
                        _validation=validation, _pass_id=acceptance_pass,
                        _cached_blobs=frozenset(cached_sources),
                    )
                    validation.set_totals(plan.bytes_reserved, len(plan.objects))

                    def accept_blob(edge: Edge) -> None:
                        """Accept stored bytes once, retaining proof for final graph checks."""
                        validation.start_object(
                            edge.digest, kind="blob",
                            role="config" if edge.role == "config" else (
                                "layer" if edge.role == "layer" else None
                            ),
                            total_bytes=edge.size, pass_id=acceptance_pass,
                        )

                        def counted(count: int) -> None:
                            """Report bytes actually hashed for this promoted blob."""
                            validation.advance(count, digest=edge.digest, pass_id=acceptance_pass)

                        store.verify(
                            edge.digest, edge.size, _remember=True,
                            _count_callback=counted if validation_callback is not None else None,
                        )
                        observers.verified(edge)
                        validation.finish_object(edge.digest, pass_id=acceptance_pass)

                    def blob_progress(event: TransferProgress) -> None:
                        """Route interleaved caller-thread events to each digest's first row."""
                        observers.rows[event.digest].blob(event)

                    receive_graph_blobs(
                        client, repo, plan, store,
                        staging_path=output.parent / namespace.name / staging.name,
                        identity=lambda edge: observers.row(edge).identity,
                        progress_callback=blob_progress, observe=observers.observe,
                        validate=accept_blob,
                        _cached_blobs=cached_blobs,
                    )
                    sources = {item.digest: item.source for item in plan.objects}

                    def verify_progress(edge: Edge, source: str, phase: str) -> None:
                        """Forward final checks with discovery provenance, not another acceptance."""
                        if phase == "verifying":
                            observers.observe(edge, sources[edge.digest], phase)

                    validation.set_phase(ValidationPhase.CHECKING_GRAPH)
                    verified = verify_graph(
                        (root,), store, policy, observe=verify_progress, verified=observers.verified,
                        _verified_blobs=True,
                    )
                    for item in verified.objects:
                        observers.rows[item.digest].emit("stored")
                    graph = replace(verified, objects=tuple(
                        replace(item, source=sources[item.digest]) for item in verified.objects
                    ))
                else:
                    acceptance_pass = validation.start_pass(
                        ValidationPhase.HASHING, is_acceptance_pass=True,
                    )
                    graph = verify_graph(
                        (root,), store, policy, acquire=acquire,
                        observe=observers.observe, embedded_missing=True, describe=describe,
                        verified=observers.verified,
                        _validation=validation, _pass_id=acceptance_pass,
                        _cached_objects=frozenset(cached_sources),
                    )
                validation.set_phase(ValidationPhase.CHECKING_GRAPH)
                validation.finish_pass()
                validation.finish()
                root_descriptor = Descriptor(
                    root.media_type, root.digest, root.size,
                    artifact_type=parsed_root.artifact_type,
                    platform=selection.platform if selection is not None else None,
                )
                if ":" not in reference:
                    root_descriptor.annotations = {REF_NAME: validate_tag(reference)}
                wrapper = json.dumps({
                    "schemaVersion": 2, "mediaType": OCI_INDEX,
                    "manifests": [root_descriptor.to_dict()],
                }, separators=(",", ":")).encode("utf-8")
                if len(wrapper) > policy.max_manifest_bytes:
                    raise ArtifactError("Generated wrapper exceeds max_manifest_bytes")
                parse_document(wrapper, policy, media_type=OCI_INDEX)
                if output_format == ArtifactFormat.OCI:
                    if phase_callback is not None:
                        phase_callback(ArtifactPhase.PUBLISHING)
                    _publish(parent, staging, output.name, wrapper)
                else:
                    if phase_callback is not None:
                        phase_callback(ArtifactPhase.PACKAGING)
                    write_archive(
                        store, graph, wrapper, parent, output.name, policy,
                        phase_callback=phase_callback, validation_callback=validation_callback,
                    )
                result = ArtifactPullResult(
                    source=f"{registry}/{repo}{'@' if ':' in reference else ':'}{reference}",
                    resolved_reference=f"{registry}/{repo}@{selection.source_root.digest if selection is not None else root.digest}",
                    root=root_descriptor, output_path=str(output), output_format=output_format,
                    indexes=sum(item.kind == "index" for item in graph.objects),
                    manifests=sum(item.kind == "manifest" for item in graph.objects),
                    blobs=sum(item.kind == "blob" for item in graph.objects),
                    downloaded_objects=sum(item.source == "network" for item in graph.objects),
                    embedded_objects=sum(item.source == "embedded" for item in graph.objects),
                    reused_references=graph.reused_references,
                    bytes_downloaded=sum(item.size for item in graph.objects if item.source == "network"),
                    bytes_stored=graph.bytes_stored,
                    selection=selection,
                )
            return result
    except BaseException as primary:
        observers.failure(primary)
        raise


@final
class DirectorySnapshot:
    """Context-managed private verified directory snapshot for archive/push consumers.

    Enter reads source metadata once and copies only reachable regular files.
    The source is closed before returning; consumers must read store, never
    reopen source paths. Exit removes the private copy and closes handles.
    Private namespace creation has the same exclusive-control, ownership/ACL
    and native-backend requirements as pull_artifact; the mutable source itself
    need not be trusted.

    Optional validation observations share one lifetime on the context-entry
    thread through context exit; construction may occur on a different thread.
    Copy/hash passes interleave without rereading content for progress. A passed
    object or graph does not establish consumer/cleanup success.
    """

    def __init__(
        self, path: str | Path, *, limits: ArtifactLimits | None = None,
        validation_callback: ValidationProgressCallback | None = None,
    ) -> None:
        """Retain input/policy without effects; reject a non-callable observer.

        :param validation_callback: Optional entry-thread copy/hash and lifecycle
            sink. Overall success follows successful context exit, not entry.
        """
        if validation_callback is not None and not callable(validation_callback):
            raise TypeError("Validation progress callback must be callable")
        self._validation_callback = validation_callback
        self._validation: _ValidationProgress
        self._stack = ExitStack()
        self.path = path
        self.limits = limits if limits is not None else ArtifactLimits()
        if not isinstance(self.limits, ArtifactLimits):
            raise ValueError("limits must be ArtifactLimits")  # noqa: TRY004 - public input contract
        self.parent: SafeDirectory | None = None
        self.namespace: SafeDirectory | None = None
        self.directory: SafeDirectory | None = None
        self.store: ContentStore
        self.graph: VerifiedGraph
        self.wrapper_bytes: bytes

    def __enter__(self) -> DirectorySnapshot:
        """Bind recording to this thread and copy/hash reachable objects.

        Source handles close before return; scope outcome waits for cleanup.
        Consumer errors and late checks can fail after objects have passed.
        """
        self._validation = _ValidationProgress(self._validation_callback)
        try:
            self._stack.enter_context(self._validation)
            require_safe_filesystem()
            with SafeDirectory.open(self.path) as source:
                self.wrapper_bytes, roots = layout_roots(source, self.limits)
                self.parent = self._stack.enter_context(
                    SafeDirectory.open(Path(tempfile.gettempdir()).resolve()),
                )
                self.namespace = self._stack.enter_context(
                    SafeDirectory.private_namespace(self.parent),
                )
                self.directory = self.namespace.temporary()
                self.store = ContentStore(self.directory, writable=True)
                source_store = ContentStore(source)
                copying_pass = self._validation.start_pass(
                    ValidationPhase.COPYING, is_acceptance_pass=False,
                )
                acceptance_pass = self._validation.start_pass(
                    ValidationPhase.HASHING, is_acceptance_pass=True,
                )

                def acquire(edge: Edge, remaining: int) -> tuple[str, str]:
                    """Resume copy work for one reserved source, then resume graph hashing."""
                    if copying_pass is None:
                        self.store.copy_from(source_store, edge.digest, edge.size)
                    else:
                        self._validation.resume_pass(copying_pass)
                        self._validation.start_object(
                            edge.digest,
                            kind=("index" if edge.media_type in INDEX_TYPES else "manifest")
                            if edge.document else "blob",
                            role="config" if edge.role == "config" else (
                                "layer" if edge.role == "layer" else None
                            ),
                            total_bytes=edge.size, pass_id=copying_pass,
                        )

                        def copied(count: int) -> None:
                            """Count only complete writes into this object's private copy."""
                            self._validation.advance(
                                count, digest=edge.digest, pass_id=copying_pass,
                            )

                        self.store.copy_from(
                            source_store, edge.digest, edge.size, _count_callback=copied,
                        )
                        self._validation.finish_object(edge.digest, pass_id=copying_pass)
                        if acceptance_pass is not None:
                            self._validation.resume_pass(acceptance_pass)
                    return "local", ""

                self.graph = verify_graph(
                    roots, self.store, self.limits, acquire=acquire,
                    _validation=self._validation, _pass_id=acceptance_pass,
                )
                if copying_pass is not None:
                    self._validation.resume_pass(copying_pass)
                    self._validation.finish_pass()
                if acceptance_pass is not None:
                    self._validation.resume_pass(acceptance_pass)
                self._validation.set_phase(ValidationPhase.CHECKING_GRAPH)
                self._validation.finish_pass()
                if source.exists(INCOMPLETE):
                    raise ArtifactError("Source became incomplete during snapshot")
                source.verify()
                self.directory.write_bytes("index.json", self.wrapper_bytes)
                self.directory.write_bytes("oci-layout", b'{"imageLayoutVersion":"1.0.0"}')
            return self
        except BaseException as primary:
            self.__exit__(type(primary), primary, primary.__traceback__)
            raise

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Clean owned entries before overall success; preserve consumer/cleanup errors."""
        try:
            self._validation.set_phase(ValidationPhase.CLEANING_UP, primary_error=exc)
        except BaseException as error:
            self._stack.__exit__(type(error), error, error.__traceback__)
            raise
        self._stack.__exit__(exc_type, exc, traceback)
        if exc is None:
            self._validation.finish()
        return False


def snapshot_layout(
    path: str | Path, *, limits: ArtifactLimits | None = None,
    validation_callback: ValidationProgressCallback | None = None,
) -> DirectorySnapshot | ArchiveSnapshot:
    """Select a safe directory/archive snapshot without trusting a filename extension.

    The returned context must be entered before using its store/graph/wrapper
    and must outlive all consumers. Selection is advisory: each context performs
    no-follow type/identity checks again when opening, so replacement cannot
    redirect reads through a symlink. Nonregular/nondirectory sources fail.

    :param validation_callback: Optional synchronous observer forwarded to the
        selected snapshot's single lifetime. Reject non-callables before opens.
    """
    if validation_callback is not None and not callable(validation_callback):
        raise TypeError("Validation progress callback must be callable")
    source = Path(path).absolute()
    with SafeDirectory.open(source.parent) as parent:
        identity = os.stat(source.name, dir_fd=parent.fd, follow_symlinks=False)
        parent.verify()
    if stat.S_ISDIR(identity.st_mode):
        return DirectorySnapshot(source, limits=limits, validation_callback=validation_callback)
    if stat.S_ISREG(identity.st_mode):
        return ArchiveSnapshot(source, limits=limits, validation_callback=validation_callback)
    raise ArtifactError("Layout source must be a regular archive file or directory")
