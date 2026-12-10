"""Complete artifact pulls with shared per-object progress and post-publication results.

Preflight precedes telemetry log creation and credential lookup. Object
receipt/storage, SDK validation, local packaging and publication have distinct lifetimes;
stdout is emitted only after the display and telemetry finish successfully.
"""

from collections.abc import Callable
from dataclasses import fields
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
    UnsafeReferenceError,
)
from regshape.libs.refs import parse_artifact_ref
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
    data = {field.name: getattr(result, field.name) for field in fields(result)}
    data["root"] = result.root.to_dict()
    data["output_format"] = result.output_format.value
    return data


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
            preflight_artifact_pull(
                *source, kwargs["output"], output_format=selected_format, limits=limits,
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
            )
            try:
                if kwargs["json_output"]:
                    emit_json(_result_data(result))
                else:
                    emit_text(
                        "Downloaded complete artifact.\n"
                        f"Source: {result.source}\n"
                        f"Resolved: {result.resolved_reference}\n"
                        f"Output: {result.output_path}\n"
                        f"Format: {result.output_format.value}\n"
                        f"Objects: {result.indexes} indexes, {result.manifests} manifests, {result.blobs} blobs\n"
                        f"Shared references reused: {result.reused_references}"
                    )
            except BaseException:
                warnings.result_failed()
                raise
    return wrapper


def _source(value: str) -> tuple[str, str, str]:
    """Parse a shared selector without echoing URL/userinfo-like invalid inputs.

    Shared parsing owns unsafe-input rejection; full tag/digest/repository/
    authority validation belongs to library preflight.
    """
    try:
        return parse_artifact_ref(value)
    except UnsafeReferenceError as error:
        raise click.BadParameter(str(error), param_hint="--artifact") from error
    except ValueError as error:
        raise click.BadParameter(
            "Artifact must embed a registry and repository.", param_hint="--artifact",
        ) from error


@click.group()
def artifact() -> None:
    """Download complete OCI artifacts, including every platform and explicit subject."""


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
@download_options
@click.pass_context
def pull(
    ctx: click.Context, image_ref: str, output: str, output_format: str,
    max_manifest_bytes: int, max_objects: int, max_depth: int, max_total_bytes: int,
    max_archive_bytes: int, max_archive_input_bytes: int,
    json_output: bool, no_progress: bool,
    download_warnings: DownloadWarnings,
    parsed_source: tuple[str, str, str], policy: DownloadOptions,
    limits: ArtifactLimits, selected_format: ArtifactFormat,
    concurrency: int, ranges_per_blob: int, range_size: int, sequential: bool,
    legacy_transport: bool, download_retries: int | None, scratch_dir: str | None,
) -> ArtifactPullResult:
    """Pull all indexes, manifests, configs, layers and explicit subjects without extraction.

    Native safe publication supports Linux and macOS only and requires a trusted
    private namespace: exclude hostile same-user/privileged access. Windows fails
    closed. The destination must be new under an existing, safe, trusted parent.
    Reverse referrer discovery and platform selection are not performed.

    \f
    :param download_warnings: Invocation collector owned outside telemetry/result output.
    :param parsed_source: Registry/repository/reference validated before telemetry setup.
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
    :returns: Complete publication for the outer post-telemetry result writer.
    """
    registry, repo, reference = parsed_source
    try:
        with ProgressDisplay(
            disabled=no_progress, structured=json_output, total_blobs=None,
            validation=True, single_row=True,
        ) as progress:
            download_warnings.display = progress
            result = _pull_with_progress(
                ctx, registry, repo, reference, output, selected_format, limits, progress,
                download_warnings, policy,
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
        )
    except (ArtifactError, AuthError, BlobError, ManifestError, OSError) as error:
        if observers.error is not None:
            raise
        message = (
            f"Transport failed ({type(error).__name__})"
            if isinstance(error, requests.RequestException)
            else str(error)
        )
        raise _ArtifactCommandFailure(message) from error
    progress.finish_preparation()
    return result
