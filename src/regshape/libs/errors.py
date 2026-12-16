#!/usr/bin/env python3

"""
:mod: `errors` - Module defining all errors returned by the libraries
=====================================================================

    module:: errors
    :platform: Unix, Windows
    :synopsis: Module defining all errors and exceptions returned by the libraries
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from regshape.libs.layout.inspection_models import InspectionDiagnostic


def safe_error_message(error: BaseException, *, operation: str = "Registry request") -> str:
    """Render transport failures by fixed classification, never by Requests prose.

    ``operation`` is a trusted library/command label, not a remote value.
    Non-transport errors retain their already constructed domain messages.
    ConnectionError precedes Timeout, matching authentication's existing
    ConnectTimeout precedence. No request, response or exception is retained.
    Import Requests only when rendering, keeping exception/version imports
    available to dependency-free build identity checks.
    """
    import requests

    if not isinstance(error, requests.exceptions.RequestException):
        return str(error)
    if isinstance(error, requests.exceptions.ConnectionError):
        reason = "connection error"
    elif isinstance(error, requests.exceptions.Timeout):
        reason = "timeout"
    else:
        reason = "request error"
    return f"{operation} failed: {reason}."


class RegShapeError(Exception):
    """
    A base error class from which all other errors inherit.

    It is not recommended to do a generic catch for this class but to handle
    individual errors.
    """
    def __init__(self, message: str | None = None, cause: str | None = None, *args: object) -> None:
        """Format the message, appending cause text only when it is supplied.

        ``None`` omits the cause and separator; explicit strings, including an
        empty string, retain the existing ``message : cause`` format.
        """
        self.message = str(message) if cause is None else f"{message} : {cause}"
        super().__init__(self.message, *args)

class AuthError(RegShapeError):
    """
    Error caused by authentication failure.
    """
    pass


class IdentityTokenError(AuthError):
    """Invalid identity material prevents fallback to another stored identity.

    Helper retrieval and resolution use sanitized messages without credential
    values. Catch this before ordinary helper ``AuthError`` fallback.
    """


class RequestReportError(RegShapeError):
    """Reporting failed without changing the underlying operation's outcome.

    Only fixed codes are accepted; paths, URLs and original exception messages
    are deliberately not retained. ``stage`` identifies the failing boundary.
    """

    def __init__(self, code: str, stage: str = "collection") -> None:
        """Create a safe diagnostic, rejecting unrecognized classifications."""
        if code not in {
            "spool_allocation", "spool_limit", "spool_write", "spool_read",
            "spool_cleanup", "report_export", "report_coverage",
        } or stage not in {"collection", "export", "cleanup"}:
            raise ValueError("Invalid request-report error classification")
        self.code = code
        self.stage = stage
        super().__init__(f"Request reporting failed ({code}, {stage})")


class CredentialNotFoundError(AuthError):
    """A helper returned Docker's standardized nonzero missing-credential response.

    Read-only alias resolution may continue; other helper faults remain AuthError.
    """


class VersionInfoError(RegShapeError):
    """Installed identity could not be read or validated.

    The message contains caller-ready install/reinstall guidance. ``detail``
    describes the failure without echoing untrusted metadata; the exception
    chain retains an underlying read or parse error when applicable.
    """

    def __init__(self, message: str, detail: str) -> None:
        """Retain guidance and diagnostic detail without legacy absent-cause text."""
        self.message = message
        self.detail = detail
        Exception.__init__(self, message)


class CredentialStoreError(AuthError):
    """Credential persistence failed after successful login verification.

    :param error: The original storage-layer authentication error.
    :ivar error: Original error, retained for storage-specific CLI rendering.
    """

    def __init__(self, error: AuthError) -> None:
        """Retain the storage error and add the failed operation's context."""
        self.error = error
        super().__init__("Could not store credentials", str(error))


class ManifestError(RegShapeError):
    """
    Error caused by a malformed, unknown, or unprocessable manifest.
    """
    pass


class ReferenceValidationError(ValueError):
    """A reference violates a library operation's input contract before HTTP.

    Unlike registry/domain failures, this is a caller usage error. The CLI
    renders its message unchanged and maps it to exit code 2.
    """


class FilterValidationError(ValueError):
    """Safe filter-usage failure with optional one-based option/UTF-8 positions.

    Only fixed reason codes/messages are retained; keys, literals and source
    snippets must never be supplied to this constructor.
    """

    def __init__(
        self, reason: str, condition_index: int | None = None,
        byte_offset: int | None = None,
    ) -> None:
        """Reject unknown classifications/positions and retain a redacted diagnostic."""
        messages = {
            "syntax": "invalid condition syntax",
            "path": "unsupported metadata path",
            "operator": "operator and value are incompatible with this path",
            "source-ceiling": "condition requires metadata above the permitted level",
            "count-limit": "at most 64 filter conditions are permitted",
            "byte-limit": "combined filter text exceeds 65,536 UTF-8 bytes",
        }
        if not isinstance(reason, str) or reason not in messages:
            raise ValueError("Invalid filter error classification")
        for position in (condition_index, byte_offset):
            if position is not None and (type(position) is not int or position < 1):
                raise ValueError("Filter error positions must be positive integers or None")
        self.reason = reason
        self.condition_index = condition_index
        self.byte_offset = byte_offset
        location = "" if condition_index is None else f" condition {condition_index}"
        if byte_offset is not None:
            location += f" at byte {byte_offset}"
        super().__init__(f"Invalid filter{location}: {messages[reason]}")


class UnsafeReferenceError(ValueError):
    """Reference parsing rejected URL/userinfo syntax or unsafe characters.

    Messages omit the supplied value. Renderers must also omit the raw input
    from their diagnostic context; this error does not prescribe an exit code.
    """


class TagError(RegShapeError):
    """
    Error caused by a malformed or unprocessable tag-list response.
    """
    pass


class BlobError(RegShapeError):
    """
    Error caused by a malformed, missing, or unprocessable blob or upload session.
    """

    def __init__(self, message: str = None, cause: str = None, *args: object,
                 status_code: int = None) -> None:
        super().__init__(message, cause, *args)
        self.status_code = status_code


class CatalogError(RegShapeError):
    """
    Error caused by a malformed or unprocessable catalog response.
    """
    pass


class CatalogNotSupportedError(CatalogError):
    """
    Error raised when the registry does not implement the catalog endpoint.

    Raised by the operations layer when ``GET /v2/_catalog`` returns an HTTP
    status that indicates the endpoint is not available (for example,
    ``404`` or ``405``). Callers can catch this subclass separately to
    distinguish "endpoint not available" from "response was malformed".
    """
    pass


class ReferrerError(RegShapeError):
    """
    Error caused by a malformed or unprocessable referrers response.
    """
    pass


class LayoutError(RegShapeError):
    """
    Error caused by an invalid or inconsistent OCI Image Layout on disk.
    """
    pass


class ArtifactError(RegShapeError):
    """A graph, resource-budget, safe-storage or artifact-publication failure."""


class ArtifactSelectionError(ArtifactError):
    """Safe single-image selection failure; candidates contain only content digests."""

    def __init__(self, reason: str, candidates: tuple[str, ...] = ()) -> None:
        """Retain a closed reason code without exposing filter literals or config contents."""
        messages = {
            "no-match": "No image matches the requested selection",
            "ambiguous": "More than one image matches the requested selection",
            "incomplete": "Required image platform or filter metadata is incomplete",
            "config-mismatch": "Verified image config conflicts with platform evidence",
            "unsupported-image": "Selected content is not a supported image",
            "subject-scope": "Required subject escapes the selected image platform scope",
        }
        if reason not in messages:
            raise ValueError("Invalid artifact selection reason")
        self.reason = reason
        self.candidates = candidates
        self.message = messages[reason]
        Exception.__init__(self, self.message)


class LayoutInspectionError(ArtifactError):
    """No-tree root/platform failure or refusal to materialize oversized output.

    ``diagnostics`` retains nonempty typed causes; no empty success result or
    automatic metadata logging is produced.
    """

    def __init__(self, diagnostics: tuple["InspectionDiagnostic", ...]) -> None:
        """Preserve typed inspection causes without legacy absent-cause text."""
        if not diagnostics:
            raise ValueError("LayoutInspectionError requires diagnostics")
        self.diagnostics = diagnostics
        self.message = "; ".join(f"{item.code}: {item.message}" for item in diagnostics)
        Exception.__init__(self, self.message)


class ComponentError(ArtifactError):
    """Invalid component selection, destination or operation-owned filesystem action.

    Parser, native-storage, receiver and caller-observer errors retain their
    established types. Existing-output conflicts never authorize replacement.
    """

    def __init__(self, message: str | None = None, cause: str | None = None, *args: object) -> None:
        """Retain component detail without appending an absent legacy cause.

        Explicit cause text is preserved; chained exceptions remain separate
        from the caller-facing diagnostic.
        """
        self.message = str(message) if cause is None else f"{message} : {cause}"
        Exception.__init__(self, self.message, *args)


class DockerError(RegShapeError):
    """
    Error caused by a Docker daemon interaction failure.
    """
    pass


class PingError(RegShapeError):
    """A failed registry ping, with a caller-ready transport diagnostic.

    The inherited message and exception chain remain unchanged; ``detail``
    selects the direct cause's text when present.
    """

    @property
    def detail(self) -> str:
        """Return the chained cause's text, or this error's text if unchained."""
        return str(self.__cause__) if self.__cause__ is not None else str(self)