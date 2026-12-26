"""Shared artifact-reference options; resolve aliases and warn before command side effects."""

from collections.abc import Callable
from functools import partial, wraps
from typing import Any, TypeVar

import click

from regshape.cli.formatting import emit_warning
from regshape.libs.refs import parse_artifact_ref, parse_blob_ref

_F = TypeVar("_F", bound=Callable[..., object])
_R = TypeVar("_R")
_DEFAULT_TAG_NOTICE = "Without a tag or digest, 'latest' is used with a warning."
_DEFAULT_PUSH_TAG_NOTICE = "Without a tag, 'latest' is used with a warning."
_LEGACY_NOTICE = (
    "Legacy --image-ref / -i: Deprecated in 0.2; use --artifact / -a. "
    "Retained for compatibility."
)
_CONFLICT = "Conflicting reference options. Supply one artifact reference."
_BLOB_FORM = "--artifact registry/repository@digest"


def _warn_defaulted_tag(reference: str) -> None:
    """Warn when the library would default this target's tag; leave invalid input to the command."""
    try:
        target = parse_artifact_ref(reference)
    except ValueError:
        return
    if target.tag_defaulted:
        emit_warning(f"no tag given; using '{target.tag}'.")


def _resolve_artifact_reference(
    ctx: click.Context,
    param: click.Parameter,
    values: tuple[str, ...],
    *,
    default_tag: bool,
) -> str | None:
    """Collapse identical raw values without resolving remote references.

    :param default_tag: Whether the command uses the default tag for a target
        that names neither a tag nor a digest, and so must say so. Help and shell
        completion never warn.
    :returns: The single target string; ``None`` only for incomplete resilient
        help/completion parsing.
    :raises click.MissingParameter: If normal parsing supplies no value.
    :raises click.UsageError: If any supplied values differ, without echoing them.
    """
    if not values:
        if ctx.resilient_parsing:
            return None
        raise click.MissingParameter(ctx=ctx, param=param)
    reference = values[0]
    if any(value != reference for value in values):
        raise click.UsageError(_CONFLICT, ctx=ctx)
    if default_tag and not ctx.resilient_parsing:
        _warn_defaulted_tag(reference)
    return reference


def artifact_option(
    *,
    help_text: str,
    metavar: str = "ARTIFACT",
    legacy_aliases: bool = True,
    default_tag: bool = True,
) -> Callable[[_F], _F]:
    """Declare one required target with preferred and legacy option spellings.

    All enabled spellings feed the existing ``image_ref`` callback parameter as a
    string. Repeated identical targets are accepted; different targets produce
    a usage error before the command callback runs. Reference grammar and
    operation-specific restrictions remain the caller's responsibility.

    :param help_text: Operation-specific target semantics, preceding the
        legacy-only deprecation notice.
    :param metavar: Displayed value label; repository-only commands may supply
        ``"REPOSITORY"``.
    :param legacy_aliases: Include legacy spellings and their notice by default;
        new resource commands opt out without changing selector conflict handling.
    :param default_tag: Warn on stderr when the target has neither a tag nor a
        digest. Commands that need only a repository, or that require a digest,
        pass ``False``.
    :returns: A Click decorator preserving the decorated callable's type.
    """
    notices = [help_text]
    if default_tag:
        notices.append(_DEFAULT_TAG_NOTICE)
    if legacy_aliases:
        notices.append(_LEGACY_NOTICE)
    return click.option(
        "--artifact", "-a",
        *(("--image-ref", "-i") if legacy_aliases else ()),
        "image_ref",
        required=True,
        multiple=True,
        type=click.STRING,
        callback=partial(_resolve_artifact_reference, default_tag=default_tag),
        metavar=metavar,
        help=" ".join(notices),
    )


def _resolve_blob_target(
    artifacts: tuple[str, ...], repo: str | None, digest: str | None,
) -> tuple[str, str]:
    """Reduce the preferred or deprecated blob spelling to a repository and digest.

    Values given through the deprecated options pass through without new
    validation, so existing scripts keep their behavior and diagnostics. A
    complete deprecated pair writes one deprecation warning to stderr.

    :param artifacts: Every ``--artifact`` value, in order.
    :param repo: Deprecated ``registry/repository`` value.
    :param digest: Deprecated digest value.
    :returns: ``registry/repository`` and the blob digest.
    :raises click.UsageError: For a missing, incomplete, mixed, conflicting or
        malformed target.
    """
    if artifacts:
        if repo is not None or digest is not None:
            raise click.UsageError("--artifact cannot be combined with --repo or --digest.")
        if any(value != artifacts[0] for value in artifacts):
            raise click.UsageError(_CONFLICT)
        try:
            target = parse_blob_ref(artifacts[0])
        except ValueError as error:
            raise click.BadParameter(str(error), param_hint="--artifact") from error
        return f"{target.registry}/{target.repository}", target.digest
    if repo is None and digest is None:
        raise click.UsageError("Missing option '--artifact' / '-a'.")
    if repo is None or digest is None:
        raise click.UsageError(f"--repo and --digest must be used together. Prefer {_BLOB_FORM}.")
    emit_warning(f"--repo and --digest are deprecated in 0.2 and will be removed in 0.4; use {_BLOB_FORM}.")
    return repo, digest


def blob_target_options(function: Callable[..., _R]) -> Callable[..., _R]:
    """Declare one blob target as ``--artifact`` or the deprecated ``--repo`` with ``--digest``.

    Apply directly below the command decorator, so an unusable target fails
    before request reporting, telemetry, credentials or registry access. Using
    the deprecated pair warns once on stderr at the same point.

    :param function: Command callback receiving ``repo`` as
        ``registry/repository`` and ``digest``.
    :returns: Callback with the three options, preserving the original result.
    """
    @click.option("--artifact", "-a", "artifacts", multiple=True, metavar="ARTIFACT",
                  help="Blob reference with embedded registry and digest (registry/repo@sha256:...). "
                       "Required unless --repo and --digest are given.")
    @click.option("--repo", "-r", metavar="REPO",
                  help="Deprecated in 0.2, removed in 0.4; use --artifact. Repository as 'registry/name'.")
    @click.option("--digest", "-d", metavar="DIGEST",
                  help="Deprecated in 0.2, removed in 0.4; use --artifact. Blob digest.")
    @wraps(function)
    def wrapper(
        *args: Any, artifacts: tuple[str, ...], repo: str | None, digest: str | None, **kwargs: Any,
    ) -> _R:
        """Resolve the target once, then run the unchanged command."""
        repo, digest = _resolve_blob_target(artifacts, repo, digest)
        return function(*args, repo=repo, digest=digest, **kwargs)
    return wrapper


def push_destination_options(
    *, default_tag: bool,
) -> Callable[[Callable[..., _R]], Callable[..., _R]]:
    """Declare one push destination as ``--artifact`` or the deprecated ``--dest``.

    Apply directly below the command decorator, so a missing or conflicting
    destination fails before Docker, layout, credential or registry access. The
    destination's own syntax is still checked by the command. Using ``--dest``
    warns once on stderr at the same point.

    :param default_tag: Warn when the destination has no tag and the command uses
        ``latest``. Layout push passes ``False``: it keeps the layout's own tag.
    :returns: Decorator passing the destination to the command as ``dest``.
    """
    def decorate(function: Callable[..., _R]) -> Callable[..., _R]:
        """Add both options while preserving the command's result."""
        @click.option("--artifact", "-a", "artifacts", multiple=True, metavar="ARTIFACT",
                      help="Destination with embedded registry (registry/repo or registry/repo:tag)."
                      + (f" {_DEFAULT_PUSH_TAG_NOTICE}" if default_tag else
                         " Without a tag, each root keeps its recorded tag, or its digest if it has none."))
        @click.option("--dest", "-d", "destinations", multiple=True, metavar="ARTIFACT",
                      help="Deprecated in 0.2, removed in 0.3; use --artifact.")
        @wraps(function)
        def wrapper(
            *args: Any, artifacts: tuple[str, ...], destinations: tuple[str, ...], **kwargs: Any,
        ) -> _R:
            """Accept matching repeats of either spelling, then run the unchanged command."""
            values = artifacts + destinations
            if not values:
                raise click.UsageError("Missing option '--artifact' / '-a'.")
            if any(value != values[0] for value in values):
                raise click.UsageError(_CONFLICT)
            if destinations:
                emit_warning("--dest is deprecated in 0.2 and will be removed in 0.3; use --artifact.")
            if default_tag:
                _warn_defaulted_tag(values[0])
            return function(*args, dest=values[0], **kwargs)
        return wrapper
    return decorate
