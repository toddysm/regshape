"""Shared artifact-reference options; resolve aliases and warn before command side effects."""

from collections.abc import Callable
from functools import partial
from typing import TypeVar

import click

from regshape.cli.formatting import emit_warning
from regshape.libs.refs import parse_artifact_ref

_F = TypeVar("_F", bound=Callable[..., object])
_DEFAULT_TAG_NOTICE = "Without a tag or digest, 'latest' is used with a warning."
_LEGACY_NOTICE = (
    "Legacy --image-ref / -i: Deprecated in 0.2; use --artifact / -a. "
    "Retained for compatibility."
)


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
        raise click.UsageError(
            "Conflicting reference options. Supply one artifact reference.",
            ctx=ctx,
        )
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
