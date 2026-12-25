#!/usr/bin/env python3

"""
:mod:`regshape.cli.blob` - CLI commands for OCI blob operations
===============================================================

.. module:: regshape.cli.blob
   :platform: Unix, Windows
   :synopsis: Click command group providing head, get, delete, upload,
              and mount subcommands for OCI blob operations.

.. moduleauthor:: ToddySM <toddysm@gmail.com>
"""

from collections.abc import Callable
from functools import wraps
from typing import Any

import click
import requests

from regshape.cli.downloads import DownloadWarnings, download_options, download_policy, separate_file_log
from regshape.cli.formatting import emit_error, emit_json, reference_error_context
from regshape.cli.progress import ProgressDisplay
from regshape.cli.telemetry import telemetry_options
from regshape.cli.request_report import request_reporting
from regshape.libs.blobs import (
    delete_blob,
    get_blob,
    head_blob,
    mount_blob_result,
    upload_blob_chunked_result,
    upload_blob_stream_result,
)
from regshape.libs.decorators.scenario import track_scenario
from regshape.libs.errors import AuthError, BlobError
from regshape.libs.models.blob import BlobInfo
from regshape.libs.refs import parse_repository_ref
from regshape.libs.transport import RegistryClient, TransportConfig

# ===========================================================================
# Public Click group
# ===========================================================================


@click.group()
def blob():
    """Manage OCI blobs (head, get, delete, upload, mount)."""
    pass


# ===========================================================================
# blob head
# ===========================================================================


@blob.command("head")
@telemetry_options
@click.option(
    "--repo",
    "-r",
    required=True,
    metavar="REPO",
    help="Repository in 'registry/name' format (e.g. registry.io/myrepo).",
)
@click.option(
    "--digest",
    "-d",
    required=True,
    metavar="DIGEST",
    help="Blob digest in 'algorithm:hex' format (e.g. sha256:abc...).",
)
@click.pass_context
@track_scenario("blob head")
def blob_head(ctx, repo, digest):
    """Check blob existence and retrieve metadata without downloading content.

    Issues a HEAD request to the registry for the blob identified by REPO
    and DIGEST.  Credentials are resolved automatically from the credential
    store populated by ``auth login``.
    Credential-construction and operation failures share the formatted boundary.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    try:
        target = parse_repository_ref(repo)
    except ValueError as exc:
        emit_error(reference_error_context(repo, exc, option="--repo"), str(exc))

    try:
        client = RegistryClient(TransportConfig(registry=target.registry, insecure=insecure))
        info = head_blob(client=client, repo=target.repository, digest=digest)
    except (AuthError, BlobError, requests.exceptions.RequestException) as exc:
        emit_error(f"{repo}@{digest}", exc)

    emit_json(info.to_dict())


# ===========================================================================
# blob get
# ===========================================================================


def _after_blob_telemetry(func: Callable[..., BlobInfo]) -> Callable[..., None]:
    """Keep the original blob JSON outside cleanup, followed by any deferred warning."""
    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> None:
        """Await all transfer/telemetry cleanup before output and warning delivery."""
        with DownloadWarnings() as warnings:
            info = func(*args, **kwargs, download_warnings=warnings)
            try:
                emit_json(info.to_dict())
            except BaseException:
                warnings.result_failed()
                raise
    return wrapper


@blob.command("get")
@request_reporting
@separate_file_log("output")
@_after_blob_telemetry
@telemetry_options
@click.option("--no-progress", is_flag=True, default=False, help="Disable interactive transfer progress.")
@download_options
@click.option(
    "--repo",
    "-r",
    required=True,
    metavar="REPO",
    help="Repository in 'registry/name' format.",
)
@click.option(
    "--digest",
    "-d",
    required=True,
    metavar="DIGEST",
    help="Blob digest (e.g. sha256:abc...).",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    default=None,
    metavar="PATH",
    help="File path to write blob content to. Omit to verify without saving.",
)
@click.option(
    "--chunk-size",
    type=click.IntRange(min=1),
    default=65536,
    show_default=True,
    metavar="BYTES",
    help="Streaming I/O buffer bytes (not HTTP range size).",
)
@click.pass_context
@track_scenario("blob get")
def blob_get(
    ctx: click.Context, repo: str, digest: str, output: str | None,
    chunk_size: int, no_progress: bool, download_warnings: DownloadWarnings,
    concurrency: int, ranges_per_blob: int, range_size: int, sequential: bool,
    legacy_transport: bool, download_retries: int | None, scratch_dir: str | None,
) -> BlobInfo:
    """Download a blob and verify its digest.

    The blob content is streamed from the registry and the SHA-256 digest is
    verified against DIGEST. When --output is supplied the streamed content
    is written to the specified file path; otherwise it is not saved locally.

    The --chunk-size option controls the size of streaming chunks used when
    downloading the blob, not HTTP ranges. Pooled downloads default to four
    global slots and one full stream per blob; --ranges-per-blob above one
    enables eligible ranged receipt. --sequential keeps pooled transport while
    --legacy-transport bypasses it. Credentials are resolved automatically.
    Credential-construction failures exit 1 without emitting a blob result.

    \f
    :param download_warnings: Invocation collector owned outside telemetry/output.
    :param concurrency: Global pooled request ceiling.
    :param ranges_per_blob: Per-blob committed-prefix window.
    :param range_size: Maximum bytes per range spool.
    :param sequential: Select pooled C=W=1 without overriding explicit ceilings.
    :param legacy_transport: Retain the original client with no new status observer.
    :param download_retries: Optional pooled budget, including zero.
    :param scratch_dir: Existing trusted root for private bounded range scratch.
    :returns: Verified blob metadata after progress cleanup, for the outer result writer.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False
    policy = download_policy(
        ctx, concurrency=concurrency, ranges_per_blob=ranges_per_blob,
        range_size=range_size, sequential=sequential, legacy_transport=legacy_transport,
        download_retries=download_retries, scratch_dir=scratch_dir,
    )

    try:
        target = parse_repository_ref(repo)
    except ValueError as exc:
        emit_error(reference_error_context(repo, exc, option="--repo"), str(exc))

    try:
        client = RegistryClient(TransportConfig(registry=target.registry, insecure=insecure))
        with ProgressDisplay(disabled=no_progress) as progress:
            download_warnings.display = progress
            info = get_blob(
                client=client,
                repo=target.repository,
                digest=digest,
                output_path=output,
                chunk_size=chunk_size,
                progress_callback=progress.observe,
                download_options=policy,
                download_status_callback=None if legacy_transport else download_warnings.observe,
            )
    except (AuthError, BlobError, requests.exceptions.RequestException, OSError) as exc:
        if download_warnings.display is not None and download_warnings.display.sink_failed:
            raise
        if isinstance(exc, BlobError) and exc.status_code == 429:
            emit_error(
                f"{repo}@{digest}",
                f"{exc}; registry throttled the download. Adjust --download-retries "
                "or reduce --concurrency/--ranges-per-blob (or use --sequential).",
            )
        emit_error(f"{repo}@{digest}", exc)

    return info


# ===========================================================================
# blob delete
# ===========================================================================


@blob.command("delete")
@telemetry_options
@click.option(
    "--repo",
    "-r",
    required=True,
    metavar="REPO",
    help="Repository in 'registry/name' format.",
)
@click.option(
    "--digest",
    "-d",
    required=True,
    metavar="DIGEST",
    help="Blob digest to delete (e.g. sha256:abc...).",
)
@click.pass_context
@track_scenario("blob delete")
def blob_delete(ctx, repo, digest):
    """Delete a blob from the registry.

    Issues DELETE to the registry for the blob identified by REPO and DIGEST.
    The registry returns 202 Accepted on success.

    Warning: deleting a blob may break manifests that reference it if the
    registry does not enforce referential integrity.
    Credential-construction and operation failures share the formatted boundary.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    try:
        target = parse_repository_ref(repo)
    except ValueError as exc:
        emit_error(reference_error_context(repo, exc, option="--repo"), str(exc))

    try:
        client = RegistryClient(TransportConfig(registry=target.registry, insecure=insecure))
        delete_blob(client=client, repo=target.repository, digest=digest)
    except (AuthError, BlobError, requests.exceptions.RequestException) as exc:
        emit_error(f"{repo}@{digest}", exc)

    emit_json({"digest": digest, "status": "deleted"})


# ===========================================================================
# blob upload
# ===========================================================================


@blob.command("upload")
@request_reporting
@separate_file_log("source_file", source=True)
@telemetry_options
@click.option("--no-progress", is_flag=True, default=False, help="Disable interactive transfer progress.")
@click.option(
    "--repo",
    "-r",
    required=True,
    metavar="REPO",
    help="Repository in 'registry/name' format.",
)
@click.option(
    "--file",
    "-f",
    "source_file",
    required=True,
    type=click.Path(exists=True),
    metavar="FILE",
    help="Local file to upload.",
)
@click.option(
    "--digest",
    "-d",
    required=True,
    metavar="DIGEST",
    help="Expected digest of the blob (e.g. sha256:abc...).",
)
@click.option(
    "--media-type",
    default="application/octet-stream",
    show_default=True,
    metavar="MIMETYPE",
    help="Content-Type for the blob.",
)
@click.option(
    "--chunked",
    is_flag=True,
    default=False,
    help="Use chunked (streaming) upload protocol instead of monolithic.",
)
@click.option(
    "--chunk-size",
    type=int,
    default=65536,
    show_default=True,
    metavar="BYTES",
    help="Chunk size in bytes (chunked mode only).",
)
@click.option(
    "--max-offset-recoveries",
    type=click.IntRange(0, 100),
    default=3,
    show_default=True,
    metavar="INTEGER",
    help="Offset reconciliations allowed per upload session; 0 fails fast (requires --chunked).",
)
@click.option(
    "--final-chunk-in-put/--no-final-chunk-in-put",
    default=False,
    show_default=True,
    help="Send the last chunk on the closing PUT instead of a PATCH (requires --chunked).",
)
@click.pass_context
@track_scenario("blob upload")
def blob_upload(
    ctx, repo, source_file, digest, media_type, chunked, chunk_size, max_offset_recoveries,
    final_chunk_in_put, no_progress,
):
    """Upload a blob to a repository.

    By default streams a monolithic upload (POST + PUT) from the file.
    With --chunked the chunked registry protocol is used
    (POST + N×PATCH + PUT), which is suitable for large blobs.

    Both modes verify the confirmed digest returned by the registry against
    DIGEST before reporting success.  Credentials are resolved automatically.
    Credential-construction failures exit 1 without emitting an upload result.
    --max-offset-recoveries and --[no-]final-chunk-in-put require --chunked.
    """
    # Both options require --chunked even when given as their default values.
    for name, flag in (
        ("max_offset_recoveries", "--max-offset-recoveries"),
        ("final_chunk_in_put",
         "--final-chunk-in-put" if final_chunk_in_put else "--no-final-chunk-in-put"),
    ):
        if not chunked and ctx.get_parameter_source(name) == click.core.ParameterSource.COMMANDLINE:
            raise click.UsageError(f"{flag} requires --chunked", ctx=ctx)
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    try:
        target = parse_repository_ref(repo)
    except ValueError as exc:
        emit_error(reference_error_context(repo, exc, option="--repo"), str(exc))
    try:
        client = RegistryClient(TransportConfig(registry=target.registry, insecure=insecure))
        with ProgressDisplay(disabled=no_progress) as progress, open(source_file, "rb") as fh:
            if chunked:
                result = upload_blob_chunked_result(
                    client=client, repo=target.repository, source=fh, digest=digest,
                    content_type=media_type, chunk_size=chunk_size,
                    progress_callback=progress.observe,
                    max_offset_recoveries=max_offset_recoveries,
                    final_chunk_in_put=final_chunk_in_put,
                )
            else:
                result = upload_blob_stream_result(
                    client=client, repo=target.repository, source=fh, digest=digest,
                    content_type=media_type, progress_callback=progress.observe,
                )
    except OSError as exc:
        emit_error(source_file, exc)
    except (AuthError, BlobError, requests.exceptions.RequestException) as exc:
        emit_error(f"{repo}@{digest}", exc)

    emit_json(result.to_dict())


# ===========================================================================
# blob mount
# ===========================================================================


@blob.command("mount")
@request_reporting
@telemetry_options
@click.option(
    "--repo",
    "-r",
    required=True,
    metavar="REPO",
    help="Destination repository in 'registry/name' format.",
)
@click.option(
    "--digest",
    "-d",
    required=True,
    metavar="DIGEST",
    help="Blob digest to mount (e.g. sha256:abc...).",
)
@click.option(
    "--from-repo",
    required=True,
    metavar="SOURCE_REPO",
    help="Source repository name (without registry prefix) to mount from.",
)
@click.pass_context
@track_scenario("blob mount")
def blob_mount(ctx, repo, digest, from_repo):
    """Mount a blob from another repository without a data transfer.

    Requests a cross-repository blob mount from FROM_REPO into REPO.  A 201
    Created response indicates success.  A 202 Accepted response means the
    registry does not support mounting or cannot access the source; in that
    case the command exits 1 and directs you to use 'blob upload' instead.
    Credential-construction and operation failures share the formatted boundary.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    try:
        target = parse_repository_ref(repo)
    except ValueError as exc:
        emit_error(reference_error_context(repo, exc, option="--repo"), str(exc))
    try:
        client = RegistryClient(TransportConfig(registry=target.registry, insecure=insecure))
        result = mount_blob_result(
            client=client,
            repo=target.repository,
            digest=digest,
            from_repo=from_repo,
        )
    except (AuthError, BlobError, requests.exceptions.RequestException) as exc:
        emit_error(f"{repo}@{digest}", exc)

    emit_json(result.to_dict())
