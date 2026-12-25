"""Complete artifact pulls with shared per-object progress and post-publication results.

Preflight precedes telemetry log creation and credential lookup. Object
receipt/storage, SDK validation, local packaging and publication have distinct lifetimes;
stdout is emitted only after the display and telemetry finish successfully.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

import click
import requests

from regshape.cli.downloads import (
    DownloadWarnings,
    download_options,
    download_policy,
    separate_log_output,
)
from regshape.cli.formatting import emit_error, emit_json, emit_text
from regshape.cli.inspection import (
    SelectionOptions,
    inspect_command,
    pull_selection_options,
    selection_flags,
)
from regshape.cli.inspection import (
    parse_source as _source,
)
from regshape.cli.options import artifact_option
from regshape.cli.progress import ProgressDisplay
from regshape.cli.request_report import request_reporting
from regshape.cli.telemetry import telemetry_options
from regshape.libs.artifacts import (
    ArtifactFormat,
    ArtifactLimits,
    ArtifactPhase,
    ArtifactProgress,
    ArtifactPullResult,
    ArtifactSelectionError,
    preflight_artifact_pull,
    pull_artifact,
)
from regshape.libs.blobs import DownloadOptions
from regshape.libs.decorators.output import flush_telemetry
from regshape.libs.decorators.scenario import track_scenario
from regshape.libs.errors import (
    ArtifactError,
    AuthError,
    BlobError,
    ManifestError,
)
from regshape.libs.refs import ArtifactReference
from regshape.libs.transport import RegistryClient, TransportConfig
from regshape.libs.validation import ValidationProgress

_DEFAULTS = ArtifactLimits()


class _ArtifactCommandFailure(Exception):
    """Carry a safe expected-operation diagnostic through renderer/scenario cleanup."""


class _ArtifactObservers:
    """Forward observations to the shared renderer and identify caller-owned sink errors.

    Filesystem errors from the operation are formatted by the command; errors
    thrown by these synchronous callbacks must retain their original identity.
    """

    def __init__(self, display: ProgressDisplay) -> None:
        """Borrow one display and start with no failed callback."""
        self.display = display
        self.error: BaseException | None = None

    def observe(self, event: ArtifactProgress) -> None:
        """Forward object bytes/states without wrapping an observer exception."""
        try:
            self.display.observe(event)
        except BaseException as error:
            self.error = error
            raise

    def phase(self, event: ArtifactPhase) -> None:
        """Forward local phases while distinguishing their sink from operation-owned I/O."""
        try:
            self.display.artifact_phase(event)
        except BaseException as error:
            self.error = error
            raise

    def validation(self, event: ValidationProgress) -> None:
        """Forward SDK acceptance/work while preserving the original callback failure."""
        try:
            self.display.observe_validation(event)
        except BaseException as error:
            self.error = error
            raise


def _result_data(result: ArtifactPullResult) -> dict[str, Any]:
    """Serialize only completed result fields, using the descriptor's wire representation."""
    return result.to_dict()


def _after_telemetry(func: Callable[..., ArtifactPullResult]) -> Callable[..., None]:
    """Preflight before telemetry; delay stdout until telemetry/display scopes close.

    :param func: Command callback wrapped by ``telemetry_options`` returning a
        completed pull; Click must supply its ``json_output`` keyword.
    :returns: Callback emitting one result. Output errors propagate unchanged;
        the library has already transferred complete output ownership to the user.
    """
    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        """Validate before opening logs; emit results and deferred warnings after cleanup.

        :raises click.BadParameter: For invalid source syntax or download policy.
        :raises click.ClickException: For rejected destinations or filesystem preflight failures.
        """
        policy = download_policy(
            click.get_current_context(), concurrency=kwargs["concurrency"],
            ranges_per_blob=kwargs["ranges_per_blob"], range_size=kwargs["range_size"],
            sequential=kwargs["sequential"], legacy_transport=kwargs["legacy_transport"],
            download_retries=kwargs["download_retries"], scratch_dir=kwargs["scratch_dir"],
        )
        source = _source(kwargs["image_ref"])
        limits = ArtifactLimits(
            max_manifest_bytes=kwargs["max_manifest_bytes"], max_objects=kwargs["max_objects"],
            max_depth=kwargs["max_depth"], max_total_bytes=kwargs["max_total_bytes"],
            max_archive_bytes=kwargs["max_archive_bytes"],
            max_archive_input_bytes=kwargs["max_archive_input_bytes"],
        )
        selected_format = ArtifactFormat(kwargs["output_format"])
        try:
            selection_kwargs = pull_selection_options(
                platform_value=kwargs["platform_value"], os_version=kwargs["os_version"],
                filter_conditions=kwargs["filter_conditions"], metadata=kwargs["metadata"],
                max_config_bytes=kwargs["max_config_bytes"],
                max_metadata_bytes=kwargs["max_metadata_bytes"], limits=limits,
            )
            preflight_artifact_pull(
                source.registry, source.repository, source.reference, kwargs["output"],
                output_format=selected_format, limits=limits,
                **selection_kwargs,
            )
        except ValueError as error:
            raise click.BadParameter(str(error)) from error
        except (ArtifactError, OSError) as error:
            raise click.ClickException(str(error)) from error
        try:
            separate_log_output(kwargs["output"])
        except (OSError, RuntimeError) as error:
            emit_error("--log-file", f"Cannot inspect log/output separation: {error}")
        with DownloadWarnings(artifact=True) as warnings:
            result = func(
                *args, **kwargs, download_warnings=warnings, parsed_source=source,
                policy=policy, limits=limits, selected_format=selected_format,
                selection_kwargs=selection_kwargs,
            )
            try:
                if kwargs["json_output"]:
                    emit_json(_result_data(result))
                else:
                    selection = result.selection
                    selected_text = ""
                    if selection is not None:
                        platform = selection.platform
                        label = f"{platform.os}/{platform.architecture}" + (
                            f"/{platform.variant}" if platform.variant else ""
                        )
                        selected_text = (
                            f"Selected: {result.resolved_reference.rsplit('@', 1)[0]}@{result.root.digest}\n"
                            f"Platform: {label}\n"
                            "Scope: selected image closure; original index not retained\n"
                        )
                    emit_text(
                        ("Downloaded selected platform image.\n" if selection is not None
                         else "Downloaded complete artifact.\n") +
                        f"Source: {result.source}\n"
                        f"Resolved: {result.resolved_reference}\n"
                        + selected_text +
                        f"Output: {result.output_path}\n"
                        f"Format: {result.output_format.value}\n"
                        f"Objects: {result.indexes} indexes, {result.manifests} manifests, {result.blobs} blobs\n"
                        f"Shared references reused: {result.reused_references}"
                    )
            except BaseException:
                warnings.result_failed()
                raise
    return wrapper


@click.group()
def artifact() -> None:
    """Inspect metadata and download complete or explicitly selected OCI images."""


@artifact.command("pull")
@request_reporting
@_after_telemetry
@telemetry_options
@artifact_option(help_text="Complete artifact source (registry/repo:tag or registry/repo@sha256:...).")
@click.option("--output", "-o", required=True, type=click.Path(),
              help="New OCI directory or gzip-tar path; parent must exist. Never overwrites.")
@click.option("--format", "output_format", type=click.Choice([item.value for item in ArtifactFormat]),
              default="oci", show_default=True, help="Explicit output format; suffixes do not select it.")
@click.option("--max-manifest-bytes", type=click.IntRange(min=1), default=_DEFAULTS.max_manifest_bytes,
              show_default=True, help="Maximum bytes per manifest/index, including the local wrapper.")
@click.option("--max-objects", type=click.IntRange(min=1), default=_DEFAULTS.max_objects,
              show_default=True, help="Maximum distinct content addresses.")
@click.option("--max-depth", type=click.IntRange(min=1), default=_DEFAULTS.max_depth,
              show_default=True, help="Maximum graph depth; selected root is depth zero.")
@click.option("--max-total-bytes", type=click.IntRange(min=1), default=_DEFAULTS.max_total_bytes,
              show_default=True, help="Maximum unique content bytes, excluding generated metadata.")
@click.option("--max-archive-bytes", type=click.IntRange(min=1), default=_DEFAULTS.max_archive_bytes,
              show_default=True, help="Maximum expanded tar bytes for archive output.")
@click.option("--max-archive-input-bytes", type=click.IntRange(min=1), default=_DEFAULTS.max_archive_input_bytes,
              show_default=True, help="Maximum compressed gzip bytes for archive output.")
@click.option("--json", "json_output", is_flag=True, help="Print completed result JSON; disable progress.")
@click.option("--no-progress", is_flag=True, help="Disable interactive transfer and local validation progress.")
@selection_flags
@download_options
@click.pass_context
def pull(
    ctx: click.Context, image_ref: str, output: str, output_format: str,
    max_manifest_bytes: int, max_objects: int, max_depth: int, max_total_bytes: int,
    max_archive_bytes: int, max_archive_input_bytes: int,
    json_output: bool, no_progress: bool,
    download_warnings: DownloadWarnings,
    parsed_source: ArtifactReference, policy: DownloadOptions,
    limits: ArtifactLimits, selected_format: ArtifactFormat,
    concurrency: int, ranges_per_blob: int, range_size: int, sequential: bool,
    legacy_transport: bool, download_retries: int | None, scratch_dir: str | None,
    platform_value: str | None, os_version: str | None, filter_conditions: tuple[str, ...],
    metadata: str | None, max_config_bytes: int, max_metadata_bytes: int | None,
    selection_kwargs: SelectionOptions,
) -> ArtifactPullResult:
    """Pull all indexes, manifests, configs, layers and explicit subjects without extraction.

    Native safe publication supports Linux and macOS only and requires a trusted
    private namespace: exclude hostile same-user/privileged access. Windows fails
    closed. The destination must be new under an existing, safe, trusted parent.
    Reverse referrer discovery is not performed. Explicit selectors/filters
    narrow one image through library-owned pinned selection.

    \f
    :param download_warnings: Invocation collector owned outside telemetry/result output.
    :param parsed_source: Typed source validated before telemetry setup.
    :param policy: Shared download controls validated before telemetry setup.
    :param limits: Pull budgets validated by library preflight before opening logs.
    :param selected_format: Explicit format validated before opening logs.
    :param concurrency: Shared object/range request ceiling, default four.
    :param ranges_per_blob: Per-blob committed-prefix window, default one full stream.
    :param range_size: Maximum bytes per range spool, not a streaming buffer size.
    :param sequential: Pooled one-at-a-time acquisition; conflicts with explicit ceilings.
    :param legacy_transport: Original serial transport, incompatible with pooled controls.
    :param download_retries: Pooled retry override, including zero to disable.
    :param scratch_dir: Existing trusted range-scratch root; default uses private staging.
    :param selection_kwargs: Library selection policy validated before telemetry/credentials.
    :param platform_value: Optional explicit platform, parsed by the library before effects.
    :param os_version: Optional exact platform OS version.
    :param filter_conditions: Raw conditions compiled before telemetry; never printed.
    :param metadata: Optional cumulative source ceiling.
    :param max_config_bytes: Inspection-only cap, ignored for unfiltered pulls.
    :param max_metadata_bytes: Optional explicit metadata total, distinct from whole-pull bytes.
    :returns: Complete publication for the outer post-telemetry result writer.
    """
    registry, repo, reference = parsed_source.registry, parsed_source.repository, parsed_source.reference
    try:
        with ProgressDisplay(
            disabled=no_progress, structured=json_output, total_blobs=None,
            validation=True, single_row=True,
        ) as progress:
            download_warnings.display = progress
            result = _pull_with_progress(
                ctx, registry, repo, reference, output, selected_format, limits, progress,
                download_warnings, policy,
                selection_kwargs=selection_kwargs,
            )
            flush_telemetry()
            progress.finish_preparation()
        return result
    except _ArtifactCommandFailure as error:
        if progress.sink_failed and error.__cause__ is not None:
            raise error.__cause__
        emit_error(image_ref, str(error))
        raise AssertionError("emit_error must exit") from error


@track_scenario("artifact pull")
def _pull_with_progress(
    ctx: click.Context, registry: str, repo: str, reference: str, output: str,
    output_format: ArtifactFormat, limits: ArtifactLimits, progress: ProgressDisplay,
    download_warnings: DownloadWarnings,
    policy: DownloadOptions,
    selection_kwargs: SelectionOptions | None = None,
) -> ArtifactPullResult:
    """Format expected operation failures while retaining callback/diagnostic error identity.

    Client creation follows preflight. Only the operation boundary catches
    filesystem/domain errors; scenario, final-display and result sinks remain
    outside it. A failed observer also disables operation-error formatting, so a
    secondary notification failure cannot replace the original operation error.
    Transport exception messages can contain signed redirect queries,
    so their command diagnostic includes only the exception type.

    :param download_warnings: Safe status sink kept active even when redraws are suppressed.
    :param policy: Preflighted SDK transport/scheduling/retry/scratch controls.
    :param selection_kwargs: Optional typed policy; omitted preserves existing full-graph calls.
    """
    observers = _ArtifactObservers(progress)
    try:
        client = RegistryClient(TransportConfig(
            registry=registry, insecure=ctx.obj.get("insecure", False) if ctx.obj else False,
        ))
        result = pull_artifact(
            client, repo, reference, output, output_format=output_format, limits=limits,
            progress_callback=observers.observe, phase_callback=observers.phase,
            validation_callback=observers.validation,
            download_options=policy,
            download_status_callback=None if policy.transport == "legacy" else download_warnings.observe,
            **(selection_kwargs or {}),
        )
    except (ArtifactError, AuthError, BlobError, ManifestError, OSError) as error:
        if observers.error is not None:
            raise
        message = (
            f"Transport failed ({type(error).__name__})"
            if isinstance(error, requests.RequestException)
            else str(error)
        )
        if isinstance(error, ArtifactSelectionError):
            if error.candidates:
                message += "\nCandidates: " + ", ".join(error.candidates)
            if error.reason in ("ambiguous", "no-match", "incomplete"):
                message += "\nRefine filters/platform, variant or OS version, or pull an exact image digest."
            message += "\nNo output was published."
        raise _ArtifactCommandFailure(message) from error
    progress.finish_preparation()
    return result


artifact.add_command(inspect_command)
