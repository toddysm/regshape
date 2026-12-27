#!/usr/bin/env python3

"""
:mod:`regshape.cli.tag` - CLI commands for OCI tag operations
=============================================================

.. module:: regshape.cli.tag
   :platform: Unix, Windows
   :synopsis: Click command group providing ``list`` and ``delete``
              subcommands for OCI image tag operations.

.. moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import click
import requests

from regshape.cli.formatting import (
    emit_error,
    emit_json,
    emit_list,
    reference_error_context,
    reference_error_exit_code,
)
from regshape.cli.options import artifact_option
from regshape.cli.telemetry import telemetry_options
from regshape.libs.decorators.scenario import track_scenario
from regshape.libs.errors import (
    AuthError,
    ReferenceValidationError,
    TagError,
)
from regshape.libs.refs import format_ref, parse_artifact_ref, reject_tag_and_digest
from regshape.libs.tags import (
    delete_tag,
    list_tags,
    list_tags_all,
    validate_tag_reference,
)
from regshape.libs.transport import RegistryClient, TransportConfig

# ===========================================================================
# Public Click group
# ===========================================================================

@click.group()
def tag():
    """Manage OCI artifact tags (list, delete)."""
    pass


# ===========================================================================
# tag list
# ===========================================================================

@tag.command("list")
@telemetry_options
@artifact_option(
    metavar="REPOSITORY",
    help_text=(
        "Repository reference — registry must be embedded "
        "(e.g. registry/repo or registry/repo:tag). "
        "Any tag or digest suffix is ignored for list operations."
    ),
    default_tag=False,
)
@click.option(
    "--n",
    "page_size",
    type=int,
    default=None,
    metavar="COUNT",
    help="Tags requested per page; with --all, must be positive (default: 100).",
)
@click.option(
    "--last",
    default=None,
    metavar="TAG",
    help=(
        "Return tags lexicographically after this value. "
        "Used together with --n to page through results."
    ),
)
@click.option(
    "--all",
    "fetch_all",
    is_flag=True,
    default=False,
    help="Retrieve all remaining pages (default: one page only).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    help="Output the full TagList as a JSON object instead of one tag per line.",
)
@click.option(
    "--output",
    "-o",
    type=click.Path(),
    default=None,
    help="Write output to this file instead of stdout.",
)
@click.pass_context
@track_scenario("tag list")
def tag_list(
    ctx: click.Context,
    image_ref: str,
    page_size: int | None,
    last: str | None,
    fetch_all: bool,
    as_json: bool,
    output: str | None,
) -> None:
    """List tags for REPOSITORY.

    REPOSITORY must embed the registry (``registry/repo`` or
    ``registry/repo:tag``). Any tag or digest suffix is ignored — only the
    registry and repository namespace are used.  Credentials are resolved
    automatically from the credential store populated by ``auth login``.

    Use ``--n`` and ``--last`` for one-page requests, or ``--all`` to retrieve
    every remaining page after the optional cursor. All-pages mode uses 100
    tags per request by default and rejects non-positive page sizes. Use
    ``--json`` for the full response object instead of one tag per line.
    No results are emitted until the entire requested traversal succeeds.
    Credential-construction and operation failures share the formatted boundary.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    if fetch_all and page_size is not None and page_size <= 0:
        raise click.BadParameter("must be positive with --all", param_hint="--n")

    try:
        target = parse_artifact_ref(image_ref)
    except ValueError as exc:
        emit_error(
            reference_error_context(image_ref, exc, option="--artifact"), str(exc),
            exit_code=reference_error_exit_code(exc),
        )
    registry, repo = target.registry, target.repository

    try:
        client = RegistryClient(TransportConfig(registry=registry, insecure=insecure))
        operation = list_tags_all if fetch_all else list_tags
        result = operation(
            client=client,
            repo=repo,
            page_size=page_size,
            last=last,
        )
    except (AuthError, TagError, requests.exceptions.RequestException) as exc:
        emit_error(image_ref, exc)

    if as_json:
        emit_json(result.to_dict(), output)
    else:
        emit_list(result.tags, output)


# ===========================================================================
# tag delete
# ===========================================================================

@tag.command("delete")
@telemetry_options
@artifact_option(
    help_text=(
        "Artifact reference with embedded registry and tag "
        "(e.g. registry/repo:tag). Digest references are rejected."
    ),
)
@click.pass_context
@track_scenario("tag delete")
def delete(ctx, image_ref):
    """Delete the tag identified by ARTIFACT.

    ARTIFACT names a tag (``registry/repo:tag``). Without a tag, ``latest`` is
    deleted and a warning is printed on stderr. Digest references, including a
    tag combined with a digest, are rejected with exit code 2 before
    credential lookup; to delete a manifest by digest use ``manifest delete``.  Whether the manifest stays addressable by
    digest afterwards depends on the registry.  Credentials
    are resolved automatically from the credential store populated by
    ``auth login``.
    Credential-construction failures exit 1 through the formatted boundary.
    """
    insecure = ctx.obj.get("insecure", False) if ctx.obj else False

    try:
        target = parse_artifact_ref(image_ref)
    except ValueError as exc:
        emit_error(
            reference_error_context(image_ref, exc, option="--artifact"), str(exc),
            exit_code=reference_error_exit_code(exc),
        )
    try:
        reject_tag_and_digest(target, "tag delete")
        validate_tag_reference(target.reference)
    except ReferenceValidationError as exc:
        emit_error(image_ref, str(exc), exit_code=2)
    registry, repo, reference = target.registry, target.repository, target.reference

    try:
        client = RegistryClient(TransportConfig(registry=registry, insecure=insecure))
        delete_tag(
            client=client,
            repo=repo,
            tag=reference,
        )
    except ReferenceValidationError as exc:
        emit_error(image_ref, str(exc), exit_code=2)
    except (AuthError, TagError, requests.exceptions.RequestException) as exc:
        emit_error(image_ref, exc)

    click.echo(f"Deleted tag: {format_ref(registry, repo, reference)}")


# ===========================================================================
# Internal helpers — output and error
# ===========================================================================
