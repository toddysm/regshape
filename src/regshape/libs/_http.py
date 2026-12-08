"""Shared response sizing, ownership and secondary-failure diagnostics.

Error-detail/chunk helpers operate only on existing operation error bodies;
other helpers never consume response bodies. None renders terminal output.
Keeping them outside the transport package avoids decorator/client import cycles.
"""

import logging
from collections.abc import Iterable, Iterator, Mapping
from types import TracebackType
from typing import Literal

import requests

from regshape.libs._logging import emit_log
from regshape.libs.errors import safe_error_message

logger = logging.getLogger(__name__)

_OCI_ERROR_CODES = frozenset({
    "BLOB_UNKNOWN", "BLOB_UPLOAD_INVALID", "BLOB_UPLOAD_UNKNOWN", "DIGEST_INVALID",
    "MANIFEST_BLOB_UNKNOWN", "MANIFEST_INVALID", "MANIFEST_UNKNOWN",
    "MANIFEST_UNVERIFIED", "NAME_INVALID", "NAME_UNKNOWN", "SIZE_INVALID",
    "TAG_INVALID", "UNAUTHORIZED", "DENIED", "UNSUPPORTED", "TOOMANYREQUESTS",
})


def safe_request_error(error: requests.exceptions.RequestException) -> requests.exceptions.RequestException:
    """Construct the same Requests failure class without raw messages, fields or chains.

    Callers raise the result only after leaving the raw handler. JSON decoding's
    special constructor receives an empty document, never the remote payload.
    """
    message = safe_error_message(error)
    if isinstance(error, requests.exceptions.JSONDecodeError):
        return requests.exceptions.JSONDecodeError(message, "", 0)
    return type(error)(message)


def safe_error_chunks(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Yield existing error-body chunks lazily, detaching Requests failures after their handler.

    Preserve chunk boundaries and exception classes for the caller's existing
    bounds, retry policy and read-failure precedence. No raw fields or chains
    accompany a transport failure. Response lifetime remains with the caller;
    successful entity streams are not routed through this error-only boundary.
    """
    failure = None
    try:
        yield from chunks
    except requests.exceptions.RequestException as error:
        failure = safe_request_error(error)
    if failure is not None:
        raise failure


def registry_error_detail(response: requests.Response) -> str:
    """Return HTTP status and a recognized OCI code, never free-form payload text.

    Keep the existing error-body read and its failure precedence, but translate
    Requests read failures outside their handler without retaining raw chains.
    Unknown/vendor codes, messages and details are intentionally not disclosed.
    """
    from regshape.libs.models.error import OciErrorResponse

    failure = None
    try:
        _ = response.content
    except requests.exceptions.RequestException as error:
        failure = safe_request_error(error)
    if failure is not None:
        raise failure
    errors = OciErrorResponse.from_response(response).errors
    code = errors[0].code if errors and errors[0].code in _OCI_ERROR_CODES else None
    return f"HTTP {response.status_code}" + (f"; {code}" if code else "")


def download_total(headers: Mapping[str, str]) -> int | None:
    """Return a length comparable with consumed bytes, or None for unusable metadata."""
    if headers.get("Content-Encoding", "identity").strip().lower() != "identity":
        return None
    if headers.get("Transfer-Encoding"):
        return None
    raw = headers.get("Content-Length", "").strip()
    if not raw.isascii() or not raw.isdecimal():
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def report_secondary_failure(
    primary: BaseException,
    secondary: BaseException,
    context: str,
) -> None:
    """Log a secondary failure without replacing the active primary exception.

    Only exception types are logged. If logging itself fails, re-raise the
    primary and let Python retain secondary context without replacing its cause.
    """
    try:
        emit_log(logger, logging.ERROR,
            "%s failed (%s); preserving the original error",
            context,
            type(secondary).__name__,
            method="error",
        )
    except BaseException:  # noqa: BLE001 - preserve the active primary error and its cause
        raise primary


def close_response(
    response: requests.Response,
    *,
    primary_error: BaseException | None = None,
) -> None:
    """Close an owned response; propagate a sole close failure, preserve an active error."""
    try:
        response.close()
    except BaseException as error:
        if primary_error is None:
            raise
        report_secondary_failure(primary_error, error, "Response cleanup")


class ClosingResponse:
    """Own a response without assigning attributes on caller exceptions.

    A class-based exit also supports immutable exceptions: generator context
    managers restore their traceback with a Python attribute assignment.
    """

    def __init__(self, response: requests.Response) -> None:
        """Take ownership of an acquired response; do not read its body."""
        self.response = response

    def __enter__(self) -> requests.Response:
        """Expose the owned response for bounded-scope consumption."""
        return self.response

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Close on every exit and preserve an active operation/cancellation error."""
        close_response(self.response, primary_error=exc)
        return False
