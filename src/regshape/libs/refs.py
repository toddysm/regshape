#!/usr/bin/env python3

"""
:mod:`regshape.libs.refs` - OCI artifact reference utilities
==========================================================

.. module:: regshape.libs.refs
   :platform: Unix, Windows
   :synopsis: Typed repository, artifact and blob references, with helpers for
              safely parsing, classifying, validating and formatting them. The
              tuple-returning image-named parser is deprecated.

.. moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import re
import unicodedata
import warnings
from dataclasses import dataclass, field

from regshape.libs.errors import ReferenceValidationError, UnsafeReferenceError

_DIGEST = re.compile(r"(?:sha256:[0-9a-f]{64}|sha512:[0-9a-f]{128})")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_BARE_ALGORITHM = re.compile(r"(?:sha[0-9]{1,3})?", re.IGNORECASE)
_DEFAULT_TAG = "latest"


@dataclass(frozen=True)
class RepositoryReference:
    """Name a repository without selecting any content in it.

    :param registry: Registry authority as supplied, including any port.
    :param repository: Repository path, which may be nested.
    """

    registry: str
    repository: str

    def __str__(self) -> str:
        """Return ``registry/repository``."""
        return f"{self.registry}/{self.repository}"


@dataclass(frozen=True)
class ArtifactReference:
    """Name a manifest or index by tag, by digest, or by a tag pinned to a digest.

    Parsers always set *tag*, *digest* or both. Construction itself does not
    validate, so conformance tools can represent deliberately invalid targets.

    :param registry: Registry authority as supplied, including any port.
    :param repository: Repository path, without the tag or digest.
    :param tag: Tag, or ``None`` when only a digest was supplied.
    :param digest: Digest, or ``None`` when only a tag applies.
    :param tag_defaulted: Whether *tag* was filled in because the input named
        neither a tag nor a digest. Ignored by equality: ``repo`` and
        ``repo:latest`` name the same target.
    """

    registry: str
    repository: str
    tag: str | None
    digest: str | None
    tag_defaulted: bool = field(default=False, compare=False)

    @property
    def reference(self) -> str:
        """Token that selects the content in a request: the digest when present, else the tag.

        :raises ValueError: If the object was constructed with neither.
        """
        token = self.digest if self.digest is not None else self.tag
        if token is None:
            raise ValueError("Artifact reference has neither a tag nor a digest")
        return token

    def __str__(self) -> str:
        """Return the canonical form, showing both the tag and digest when both are set."""
        tag = f":{self.tag}" if self.tag is not None else ""
        digest = f"@{self.digest}" if self.digest is not None else ""
        return f"{self.registry}/{self.repository}{tag}{digest}"


@dataclass(frozen=True)
class BlobReference:
    """Name one blob; blobs are content-addressed and never have a tag.

    :param registry: Registry authority as supplied, including any port.
    :param repository: Repository path.
    :param digest: Blob digest.
    """

    registry: str
    repository: str
    digest: str

    def __str__(self) -> str:
        """Return ``registry/repository@digest``."""
        return f"{self.registry}/{self.repository}@{self.digest}"


def is_digest(reference: str) -> bool:
    """Classify a parsed tag-or-digest token without validating its content.

    A colon identifies a digest-shaped token because OCI tags cannot contain
    colons. Unsupported algorithms and malformed payloads still classify as
    digests so callers cannot accidentally resolve them as tags. Pass the
    parser's final token, not a full registry/repository reference.

    :param reference: Parsed tag or ``algorithm:encoded`` token.
    :returns: Whether the token has digest shape; use :func:`validate_digest`
        when a supported, complete digest is required.
    """
    return ":" in reference


def validate_digest(reference: str) -> str:
    """Return a supported digest unchanged, or reject it without side effects.

    Accept only lowercase SHA-256 with 64 hexadecimal characters or SHA-512
    with 128. No whitespace, case normalization or truncation is performed.
    Digest validation is separate from the parsers' unsafe-input guard.

    :param reference: Parsed ``algorithm:hex`` token.
    :returns: The original validated token.
    :raises ReferenceValidationError: If the algorithm, payload or type is invalid.
    """
    if not isinstance(reference, str) or reference.partition(":")[0] not in {"sha256", "sha512"}:
        raise ReferenceValidationError("digest references must use sha256 or sha512")
    if _DIGEST.fullmatch(reference) is None:
        raise ReferenceValidationError("Digest must be lowercase sha256:64-hex or sha512:128-hex")
    return reference


def reject_unsafe_reference(value: str) -> None:
    """Reject URL/userinfo syntax, whitespace and control/format characters without echoing input.

    An ``@`` is allowed only after the registry/repository path and before a
    colon-bearing digest token without slashes. This is a safety boundary, not
    full registry, repository, tag or digest validation. Reject leading slashes
    and single-slash URL schemes as well as ordinary ``scheme://`` URLs.

    :param value: Unmodified registry/repository reference, optionally qualified.
    :raises UnsafeReferenceError: If empty/non-string, slash-prefixed, URL/userinfo-like, or
        containing whitespace, Unicode control/format characters (including
        C0/C1 and bidi overrides), backslashes, ``?``, ``#`` or ``%``.
        Diagnostics never include the supplied value.
    """
    if (
        not isinstance(value, str) or not value or value.startswith("/") or ":/" in value
        or value.count("@") > 1 or "@" in value.split("/", 1)[0]
        or ("@" in value and (
            ":" not in value.rsplit("@", 1)[1] or "/" in value.rsplit("@", 1)[1]
        ))
        or any(char.isspace() or unicodedata.category(char) in {"Cc", "Cf"} for char in value)
        or any(char in value for char in "\\?#%")
    ):
        raise UnsafeReferenceError("Use a registry/repository tag or digest, not a URL.")


def _split_reference(value: str) -> tuple[str, str, str | None, str | None]:
    """Split a reference into registry, repository, tag and digest without validating them.

    The digest follows the last ``@``. A tag follows the last ``:`` only when no
    ``/`` comes after it, so registry ports are never mistaken for tags.

    :param value: Reference that has passed, or deliberately skipped, the safety guard.
    :returns: Four parts, with ``None`` for an absent tag or digest.
    :raises ValueError: If the registry or repository cannot be determined.
    """
    path, marker, digest = value.rpartition("@")
    if not marker:
        path = value
    before, colon, after = path.rpartition(":")
    tag = None
    if colon and "/" not in after and (not marker or "/" in before):
        path, tag = before, after

    registry, _, repository = path.partition("/")
    if not ("." in registry or ":" in registry or registry.lower() == "localhost"):
        raise ValueError(
            f"Cannot determine registry from {value!r}: "
            "embed the registry in the reference (e.g. acr.io/repo:tag)"
        )
    if not repository:
        raise ValueError(f"Cannot determine repository from {value!r}")
    return registry, repository, tag, digest if marker else None


def _reject_malformed_pin(value: str) -> None:
    """Classify an empty or bare-algorithm digest as malformed, not unsafe.

    The safety guard alone would report a truncated ``repo@sha256`` as URL-like
    input. This applies only to a single ``@`` after an otherwise safe target, and
    only to SHA-style names; any other token could be a host after user
    information and stays unsafe. Neither kind of rejected input may be echoed.

    :raises ReferenceValidationError: For an otherwise safe reference whose digest
        is missing its value.
    """
    if not isinstance(value, str):
        return
    target, marker, digest = value.rpartition("@")
    if not marker or "@" in target or _BARE_ALGORITHM.fullmatch(digest) is None:
        return
    try:
        reject_unsafe_reference(target)
        _split_reference(target)
    except ValueError:
        return
    validate_digest(digest)


def _validate_repository_separator(repository: str) -> None:
    """Reject a colon left in the repository of a digest reference, such as a second tag.

    :raises ReferenceValidationError: If the repository contains a colon.
    """
    if ":" in repository:
        raise ReferenceValidationError("Repository must not contain a colon; use one tag after the repository")


def parse_artifact_ref(artifact_ref: str, *, strict: bool = True) -> ArtifactReference:
    """Parse a manifest or index reference with an embedded registry.

    Supported forms, where the repository may be nested::

        registry.io/repo            (tag defaults to "latest")
        registry.io/repo:tag
        registry.io/repo@sha256:<hex>
        registry.io/repo:tag@sha256:<hex>
        localhost:5000/repo:tag

    The first path component is the registry when it contains a dot or colon, or
    equals ``localhost`` case-insensitively. Its spelling is retained. In the
    combined form the digest selects the content and the tag is only a label;
    whether the tag still points to that digest is not checked.

    :param artifact_ref: Reference with an embedded registry and repository.
    :param strict: Reject unsafe input, a digest that is empty or only names an
        algorithm and, in the combined form, any malformed tag or digest. Another
        tag or digest on its own is left for the operation to validate. ``False``
        skips these checks for intentional conformance testing; it does not make
        an invalid reference safe.
    :returns: The parsed reference. ``tag_defaulted`` reports an omitted tag.
    :raises UnsafeReferenceError: If strict parsing rejects unsafe input,
        without echoing it.
    :raises ReferenceValidationError: If a strict reference has a digest without a
        value, a malformed part in the combined form, or a colon left in the
        repository of a digest reference, without echoing it.
    :raises ValueError: If the registry or repository cannot be determined.
    """
    if strict:
        _reject_malformed_pin(artifact_ref)
        reject_unsafe_reference(artifact_ref)
    registry, repository, tag, digest = _split_reference(artifact_ref)
    if strict and digest is not None:
        _validate_repository_separator(repository)
    if strict and tag is not None and digest is not None:
        if _TAG.fullmatch(tag) is None:
            raise ReferenceValidationError("Tag must be a valid OCI tag of at most 128 characters")
        validate_digest(digest)
    defaulted = tag is None and digest is None
    return ArtifactReference(
        registry, repository, _DEFAULT_TAG if defaulted else tag, digest, tag_defaulted=defaulted,
    )


def parse_image_ref(image_ref: str, *, strict: bool = True) -> tuple[str, str, str]:
    """Parse a reference into a ``(registry, repository, reference)`` tuple.

    .. deprecated:: 0.2
       Use :func:`parse_artifact_ref`. This function is removed in 0.3. The tuple
       cannot report an omitted tag or keep a tag beside a digest.

    :param image_ref: Reference with an embedded registry and repository.
    :param strict: Passed to :func:`parse_artifact_ref`.
    :returns: Registry, repository, and the digest when present, otherwise the
        tag, which defaults to ``"latest"``.
    :raises UnsafeReferenceError: As :func:`parse_artifact_ref`.
    :raises ReferenceValidationError: As :func:`parse_artifact_ref`.
    :raises ValueError: As :func:`parse_artifact_ref`.
    """
    warnings.warn(
        "parse_image_ref is deprecated in 0.2 and will be removed in 0.3; use parse_artifact_ref",
        DeprecationWarning, stacklevel=2,
    )
    parsed = parse_artifact_ref(image_ref, strict=strict)
    return parsed.registry, parsed.repository, parsed.reference


def parse_repository_ref(value: str, *, strict: bool = True) -> RepositoryReference:
    """Parse a plain registry/repository without a tag or digest suffix.

    Preserve registry ports and nested repository paths. Trailing slashes are
    rejected, matching the existing blob CLI; no stripping or normalization is
    performed. This helper does not validate the complete OCI repository grammar.

    :param value: Registry and repository path, with no tag/digest qualifier.
    :param strict: Reject unsafe input by default; ``False`` bypasses only that
        safety guard, not the plain-repository check, for SDK conformance tests.
    :returns: The parsed repository.
    :raises UnsafeReferenceError: If strict parsing rejects unsafe input,
        without echoing it.
    :raises ValueError: If a tag/digest or trailing slash is present, or the
        registry/repository cannot be determined.
    """
    if strict:
        reject_unsafe_reference(value)
    registry, repository, tag, digest = _split_reference(value)
    if tag is not None or digest is not None or value.endswith("/"):
        raise ValueError("Repository must be a plain 'registry/repository' without a tag or digest")
    return RepositoryReference(registry, repository)


def parse_blob_ref(value: str, *, strict: bool = True) -> BlobReference:
    """Parse a fully qualified ``registry/repository@digest`` blob reference.

    :param value: Reference with an embedded registry, repository and digest.
    :param strict: Reject unsafe input, a colon in the repository, and unsupported
        or malformed digests. ``False`` skips these checks for intentional
        conformance testing; a digest is still required, and a tag or trailing
        slash is still rejected.
    :returns: The parsed blob reference.
    :raises UnsafeReferenceError: If strict parsing rejects unsafe input,
        without echoing it.
    :raises ReferenceValidationError: If a tag or trailing slash is present, or the
        digest is missing. In strict mode, also if the digest is malformed or the
        repository contains a colon. The input is not echoed.
    :raises ValueError: If the registry or repository cannot be determined.
    """
    if strict:
        _reject_malformed_pin(value)
        reject_unsafe_reference(value)
    registry, repository, tag, digest = _split_reference(value)
    if tag is not None or not digest or repository.endswith("/"):
        raise ReferenceValidationError(
            "Blob reference must be registry/repository@digest, without a tag or trailing slash"
        )
    if strict:
        _validate_repository_separator(repository)
        validate_digest(digest)
    return BlobReference(registry, repository, digest)


def reject_tag_and_digest(reference: ArtifactReference, operation: str) -> None:
    """Reject a combined reference for an operation that writes or deletes one target.

    :param reference: Parsed target.
    :param operation: Trusted operation name used in the diagnostic.
    :raises ReferenceValidationError: If both a tag and a digest are present.
    """
    if reference.tag is not None and reference.digest is not None:
        raise ReferenceValidationError(f"{operation} does not accept a tag and a digest together")


def format_ref(registry: str, repo: str, reference: str) -> str:
    """Return a canonical OCI reference string.

    Uses ``@`` for digest-shaped tokens and ``:`` for tags, according to
    :func:`is_digest`. Formatting does not validate algorithms or payloads;
    unsupported and malformed digest tokens retain their digest separator.

    :param registry: Registry hostname (e.g. ``acr.example.io``).
    :param repo: Repository name (e.g. ``myrepo/myimage``).
    :param reference: Tag or digest string.
    :returns: Canonical reference, e.g. ``acr.io/repo:tag`` or
              ``acr.io/repo@sha256:abc...``.
    """
    sep = "@" if is_digest(reference) else ":"
    return f"{registry}/{repo}{sep}{reference}"
