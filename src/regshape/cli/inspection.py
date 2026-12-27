"""Thin metadata-query/platform views and shared selected-pull option validation.

Library preflight runs before telemetry or credential construction. These
adapters render owned SDK values only; traversal, matching and config
interpretation remain in the library.
"""

from collections.abc import Callable
from functools import wraps
from typing import Any, TypedDict, TypeVar

import click
import requests

from regshape.cli.formatting import emit_error, emit_json, emit_text
from regshape.cli.options import artifact_option
from regshape.cli.progress import ProgressDisplay
from regshape.cli.request_report import _text, request_reporting
from regshape.cli.telemetry import telemetry_options
from regshape.libs.artifacts import (
    ArtifactInspectionResult,
    ArtifactLimits,
    ArtifactProgress,
    FilterQuery,
    InspectionLimits,
    MetadataLevel,
    PlatformDiscoveryResult,
    PlatformSelector,
    compile_filters,
    discover_platforms,
    inspect_artifact,
    preflight_artifact_inspection,
    preflight_artifact_selection,
)
from regshape.libs.decorators.output import flush_telemetry
from regshape.libs.decorators.scenario import track_scenario
from regshape.libs.errors import (
    ArtifactError,
    AuthError,
    BlobError,
    ManifestError,
    ReferenceValidationError,
    UnsafeReferenceError,
    safe_error_message,
)
from regshape.libs.refs import ArtifactReference, parse_artifact_ref
from regshape.libs.transport import RegistryClient, TransportConfig

_F = TypeVar("_F", bound=Callable[..., Any])
_DEFAULTS = InspectionLimits()
InspectionResult = ArtifactInspectionResult | PlatformDiscoveryResult


class SelectionOptions(TypedDict, total=False):
    """Validated optional SDK selection keywords; absent keys retain full-pull defaults."""

    platform: PlatformSelector
    filters: FilterQuery
    metadata: MetadataLevel
    inspection_limits: InspectionLimits


def parse_source(value: str) -> ArtifactReference:
    """Parse a registry-qualified source without echoing unsafe URL/userinfo input."""
    try:
        return parse_artifact_ref(value)
    except (UnsafeReferenceError, ReferenceValidationError) as error:
        raise click.BadParameter(str(error), param_hint="--artifact") from error
    except ValueError as error:
        raise click.BadParameter(
            "Artifact must embed a registry and repository.", param_hint="--artifact",
        ) from error


def _single_option(ctx: click.Context, param: click.Parameter, values: tuple[str, ...]) -> str | None:
    """Reject repeated platform/version options, including identical repetitions, without values."""
    if len(values) > 1:
        raise click.BadParameter("May only be specified once.", ctx=ctx, param=param)
    return values[0] if values else None


def selection_flags(func: _F) -> _F:
    """Attach selected-pull controls while retaining omitted-versus-explicit metadata ceilings."""
    options = [
        click.option("--platform", "platform_value", multiple=True, callback=_single_option,
                     help="Select one OS/ARCH[/VARIANT]; no host or variant inference."),
        click.option("--os-version", multiple=True, callback=_single_option,
                     help="Exact case-sensitive OS version; requires --platform."),
        click.option("--filter", "filter_conditions", multiple=True, help="AND one metadata filter condition."),
        click.option("--metadata", type=click.Choice([level.value for level in MetadataLevel]),
                     help="Cumulative filter ceiling; omitted infers the necessary depth."),
        click.option("--max-config-bytes", type=click.IntRange(min=1),
                     default=_DEFAULTS.max_config_bytes, show_default=True,
                     help="Selected metadata config cap; does not constrain unfiltered pulls."),
        click.option("--max-metadata-bytes", type=click.IntRange(min=1), default=None,
                     help="Selected metadata total, default 64 MiB, bounded by the whole-pull limit."),
    ]
    for option in reversed(options):
        func = option(func)
    return func


def pull_selection_options(
    *, platform_value: str | None, os_version: str | None, filter_conditions: tuple[str, ...],
    metadata: str | None, max_config_bytes: int, max_metadata_bytes: int | None,
    limits: ArtifactLimits,
) -> SelectionOptions:
    """Compile selection policy before effects; leave unfiltered pulls free of config caps."""
    query = compile_filters(filter_conditions)
    level = MetadataLevel(metadata) if metadata is not None else None
    query.validate_metadata(level)
    if os_version is not None and platform_value is None:
        raise ValueError("--os-version requires --platform")
    platform = PlatformSelector.parse(platform_value, os_version=os_version) if platform_value is not None else None
    if platform is None and not query.condition_count:
        if level is not None or max_metadata_bytes is not None:
            raise ValueError("--metadata and --max-metadata-bytes require a platform or filter")
        return {}
    result: SelectionOptions = {
        "inspection_limits": InspectionLimits(
            max_manifest_bytes=limits.max_manifest_bytes,
            max_objects=limits.max_objects, max_edges=limits.max_edges, max_depth=limits.max_depth,
            max_total_bytes=(
                min(_DEFAULTS.max_total_bytes, limits.max_total_bytes)
                if max_metadata_bytes is None else max_metadata_bytes
            ),
            max_config_bytes=max_config_bytes,
        ),
    }
    if platform is not None:
        result["platform"] = platform
    if query.condition_count:
        result["filters"] = query
    if level is not None:
        result["metadata"] = level
    preflight_artifact_selection(limits=limits, **result)
    return result


def _inspection_options(func: _F) -> _F:
    """Attach inspection-specific budgets, separate from pull's whole-content defaults."""
    for name in reversed(("max_manifest_bytes", "max_config_bytes", "max_objects", "max_depth", "max_total_bytes")):
        func = click.option(
            "--" + name.replace("_", "-"), type=click.IntRange(min=1),
            default=getattr(_DEFAULTS, name), show_default=True,
        )(func)
    func = click.option("--no-progress", is_flag=True, help="Disable interactive metadata progress.")(func)
    return click.option("--json", "json_output", is_flag=True, help="Print structured query output.")(func)


class _InspectionCommandFailure(Exception):
    """Carry expected SDK failures through telemetry/display cleanup before stderr emission."""


class _MetadataObserver:
    """Track display callback failures so their original exception identity survives cleanup."""

    def __init__(self, display: ProgressDisplay) -> None:
        """Borrow one renderer without owning its streams."""
        self.display = display
        self.error: BaseException | None = None

    def observe(self, event: ArtifactProgress) -> None:
        """Forward artifact metadata progress and retain a raised sink exception unchanged."""
        try:
            self.display.observe(event)
        except BaseException as error:
            self.error = error
            raise


def _platform_text(result: PlatformDiscoveryResult) -> str:
    """Render full identities, optional platform fields, provenance and occurrence diagnostics."""
    prefix = result.resolved_reference.rsplit("@", 1)[0]
    evidence = (
        "no resolved image platform evidence" if not result.platforms else
        "verified image config" if result.platforms[0].evidence == "config" else
        "index descriptors; image configs not checked"
    )
    lines = [
        f"Artifact: {result.source}", f"Resolved: {result.resolved_reference}",
        f"Root type: {result.root.media_type}", f"Platform metadata: {evidence}", "",
        "PLATFORM  OS VERSION  OS FEATURES  EVIDENCE",
    ]
    for item in result.platforms:
        p = item.platform
        label = f"{p.os}/{p.architecture}" + (f"/{p.variant}" if p.variant else "")
        wire = p.to_dict()
        features = ", ".join(_text(value) for value in wire.get("os.features", ())) or "-"
        lines.extend([
            f"{label}  {_text(wire['os.version']) if 'os.version' in wire else '-'}  {features}  {item.evidence}",
            f"  Manifest: {prefix}@{item.manifest.digest}",
        ])
        for occurrence in item.occurrences:
            lines.append(
                f"  Occurrence: parent={occurrence.parent_digest or '-'} "
                f"ordinal={occurrence.ordinal} path={list(occurrence.path)}"
            )
    for excluded in result.excluded:
        lines.append(f"Excluded: {prefix}@{excluded.manifest.digest} ({excluded.reason})")
        for occurrence in excluded.occurrences:
            lines.append(f"  Occurrence: parent={occurrence.parent_digest or '-'} path={list(occurrence.path)}")
    for issue in result.issues:
        identity = f"{prefix}@{issue.digest}" if issue.digest else "-"
        lines.append(f"Unresolved: {identity} path={issue.path} {issue.code}: {_text(issue.message)}")
    lines.extend([
        "", (f"{len(result.platforms)} platform candidates; {len(result.excluded)} excluded entries; "
             f"{len(result.issues)} unresolved entries."), "Layers downloaded: 0",
    ])
    return "\n".join(lines)


def _inspection_lifetime(
    platforms: bool,
) -> Callable[[Callable[..., InspectionResult]], Callable[..., None]]:
    """Validate before telemetry/credentials and render only after their successful cleanup."""
    def decorate(func: Callable[..., InspectionResult]) -> Callable[..., None]:
        """Wrap one Click callback, preserving its declared options."""
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> None:
            """Produce exactly one complete query document, or a safe nonzero diagnostic."""
            source = parse_source(kwargs["image_ref"])
            try:
                query = compile_filters(kwargs.get("filter_conditions", ()))
                metadata = MetadataLevel(kwargs["metadata"]) if kwargs.get("metadata") is not None else None
                budget = InspectionLimits(**{
                    name: kwargs[name] for name in (
                        "max_manifest_bytes", "max_config_bytes", "max_objects", "max_depth", "max_total_bytes",
                    )
                })
                preflight_artifact_inspection(
                    source.registry, source.repository, source.reference,
                    query=query, metadata=metadata, limits=budget,
                )
            except ValueError as error:
                raise click.BadParameter(str(error), param_hint="metadata options") from None
            try:
                result = func(
                    *args, **kwargs, parsed_source=source, query=query,
                    budget=budget, metadata_level=metadata,
                )
            except _InspectionCommandFailure as error:
                emit_error(kwargs["image_ref"], str(error))
                return
            if platforms:
                if not isinstance(result, PlatformDiscoveryResult):
                    raise TypeError("Platform discovery returned an invalid result")
                emit_json(result.to_dict()) if kwargs["json_output"] else emit_text(_platform_text(result))
                if not result.complete:
                    emit_error(kwargs["image_ref"], "Platform discovery is incomplete; no selection was inferred.")
            else:
                if not isinstance(result, ArtifactInspectionResult):
                    raise TypeError("Artifact inspection returned an invalid result")
                for issue in result.issues:
                    emit_text(
                        f"Diagnostic: {_text(issue.code)} digest={_text(issue.digest)} "
                        f"path={_text(issue.path)}: {_text(issue.message)}",
                        err=True,
                    )
                if not result.complete:
                    emit_error(
                        kwargs["image_ref"],
                        "Artifact inspection is incomplete. No complete result list was emitted.",
                    )
                if kwargs["json_output"]:
                    emit_json(list(result.matching_references))
                else:
                    emit_text("\n".join(result.matching_references) or "No matching artifacts found.")
        return wrapper
    return decorate


def _run_inspection(
    ctx: click.Context, source: ArtifactReference, *, platforms: bool,
    query: FilterQuery, metadata: MetadataLevel | None, budget: InspectionLimits,
    json_output: bool, no_progress: bool,
) -> InspectionResult:
    """Borrow a configured client only after preflight; preserve observer and transport taxonomy."""
    registry, repo, reference = source.registry, source.repository, source.reference
    with ProgressDisplay(disabled=no_progress, structured=json_output) as progress:
        observer = _MetadataObserver(progress)
        try:
            @track_scenario("manifest platforms" if platforms else "artifact inspect")
            def execute() -> InspectionResult:
                """Time client/acquisition work inside the active progress/telemetry lifetime."""
                client = RegistryClient(TransportConfig(
                    registry=registry, insecure=ctx.obj.get("insecure", False) if ctx.obj else False,
                ))
                if platforms:
                    return discover_platforms(
                        client, repo, reference, limits=budget, progress_callback=observer.observe,
                    )
                return inspect_artifact(
                    client, repo, reference, query=query, metadata=metadata,
                    limits=budget, progress_callback=observer.observe,
                )

            result = execute()
        except (ArtifactError, AuthError, ManifestError, BlobError, requests.RequestException, OSError) as error:
            if observer.error is not None or progress.sink_failed:
                raise
            raise _InspectionCommandFailure(safe_error_message(error)) from error
        flush_telemetry()
        progress.finish_preparation()
    return result


@click.command("inspect")
@request_reporting
@_inspection_lifetime(False)
@telemetry_options
@artifact_option(help_text="Inspect a registry-qualified artifact without layer downloads.", legacy_aliases=False)
@_inspection_options
@click.option("--filter", "filter_conditions", multiple=True, help="AND one metadata filter condition.")
@click.option("--metadata", type=click.Choice([level.value for level in MetadataLevel]),
              help="Cumulative source ceiling; omitted infers minimum necessary reads.")
@click.pass_context
def inspect_command(
    ctx: click.Context, json_output: bool, no_progress: bool,
    parsed_source: ArtifactReference, query: FilterQuery, budget: InspectionLimits,
    metadata_level: MetadataLevel | None, **_options: Any,
) -> InspectionResult:
    """List matching full leaf references; complete no-match is a successful empty result."""
    return _run_inspection(
        ctx, parsed_source, platforms=False, query=query, metadata=metadata_level,
        budget=budget, json_output=json_output, no_progress=no_progress,
    )


@click.command("platforms")
@request_reporting
@_inspection_lifetime(True)
@telemetry_options
@artifact_option(help_text="Discover platforms from index descriptors or a direct image config.", legacy_aliases=False)
@_inspection_options
@click.pass_context
def platforms_command(
    ctx: click.Context, json_output: bool, no_progress: bool,
    parsed_source: ArtifactReference, query: FilterQuery, budget: InspectionLimits,
    metadata_level: MetadataLevel | None, **_options: Any,
) -> InspectionResult:
    """Show explicit platform evidence and the pinned root; never infer a host/default platform."""
    return _run_inspection(
        ctx, parsed_source, platforms=True, query=query, metadata=metadata_level,
        budget=budget, json_output=json_output, no_progress=no_progress,
    )
