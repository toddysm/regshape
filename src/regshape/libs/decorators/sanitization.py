#!/usr/bin/env python3

"""
:mod: `sanitization` - Header and request-report metadata sanitization
==========================================================================

    module:: sanitization
    :platform: Unix, Windows
    :synopsis: Shared utilities for redacting sensitive HTTP header values
               before they are written to any telemetry or debug output.
               Used by both the ``@debug_call`` decorator and the
               ``_debug_http`` helper in ``cli/auth.py``.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import re
import unicodedata
from typing import Dict
from urllib.parse import urlsplit, urlunsplit

from regshape.libs.refs import parse_artifact_ref

# Headers whose values must never appear in logs.
SENSITIVE_HEADERS: frozenset[str] = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
})

# Known HTTP authentication scheme names (RFC 7235 / IANA registry).
# Only schemes in this list are preserved when redacting auth headers.
# Comparison is case-insensitive; extend as new schemes are encountered.
_AUTH_SCHEMES: frozenset[str] = frozenset({
    "basic",
    "bearer",
    "digest",
    "ntlm",
    "negotiate",
    "aws4-hmac-sha256",
})


def redact_header_value(name: str, value: str) -> str:
    """
    Return a safe representation of a single header value for logging.

    ``Authorization`` and ``Proxy-Authorization`` headers retain the scheme
    token (e.g., ``Bearer``, ``Basic``) for diagnostic utility while the
    credentials are replaced with ``<redacted>``.

    The scheme token is only preserved when **both** conditions hold:

    * The value contains a space separator (i.e. it is not a bare token).
    * The extracted scheme matches a name in ``_AUTH_SCHEMES``
      (case-insensitive).

    If either condition fails the entire value is replaced with
    ``<redacted>`` so that bare credentials are never leaked.
    ``Cookie`` and ``Set-Cookie`` values are always fully redacted.

    Non-sensitive headers are returned unchanged.

    :param name: Header name (case-insensitive).
    :type name: str
    :param value: Raw header value.
    :type value: str
    :returns: Safe value suitable for logging.
    :rtype: str
    """
    name_lower = name.lower()
    if name_lower not in SENSITIVE_HEADERS:
        return value
    if name_lower in ("cookie", "set-cookie"):
        return "<redacted>"
    # authorization / proxy-authorization: keep only the scheme token.
    # Security: require (a) a real space separator so that a bare credential
    # with no space is never treated as a scheme, and (b) the token must be
    # a known auth scheme name so that an unknown/long credential token is
    # not exposed even when a space happens to be present.
    scheme, sep, _ = value.partition(" ")
    if sep and scheme.lower() in _AUTH_SCHEMES:
        return f"{scheme} <redacted>"
    return "<redacted>"


def redact_headers(headers: Dict[str, str]) -> Dict[str, str]:
    """
    Return a copy of *headers* with sensitive values redacted.

    Iterates over all entries and applies :func:`redact_header_value` to
    each one, producing a new dict that is safe to pass to any logging or
    print statement.

    :param headers: Original headers dict.
    :type headers: dict[str, str]
    :returns: New dict with sensitive values replaced.
    :rtype: dict[str, str]
    """
    return {k: redact_header_value(k, v) for k, v in headers.items()}


def sanitize_report_text(value: str) -> str:
    """Escape terminal controls/bidi and reject oversized metadata, never truncate.

    Embedded URLs are treated conservatively, not accepted as arbitrary labels.
    The 4096-character input limit bounds individual SQLite/JSON records.
    """
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("Invalid request-report text")
    value = re.sub(r"https?://[^\s]+", lambda match: sanitize_report_url(match[0]), value,
                   flags=re.IGNORECASE)
    return "".join(
        f"\\u{ord(char):04x}"
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in value
    )


def sanitize_report_url(value: str, *, registry_path: bool = False) -> str:
    """Remove credentials, query names/values, fragments and unproven opaque paths.

    ``registry_path`` may only be set by an observer with validated registry
    operation metadata. Even then upload identifiers are replaced. This is not
    a signed-path recognizer; foreign paths are always redacted by default.
    Raw URL length is not restricted: discarded query/path data must not prevent
    observation of a transport-accepted request. Retained metadata uses the
    collector's existing spool budget.
    """
    if not isinstance(value, str):
        raise ValueError("Invalid request-report endpoint")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
            raise ValueError
        host = parsed.hostname.lower()
        port = parsed.port
    except ValueError:
        raise ValueError("Invalid request-report endpoint") from None
    host = "".join(
        char if char.isascii() and (char.isalnum() or char in ".-:") else "_"
        for char in host
    )
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    path = parsed.path or "/"
    if path not in {"/", "/v2/", "/token", "/oauth2/token", "/oauth2/v2.0/token"}:
        if registry_path and path.startswith("/v2/"):
            path = re.sub(r"(/blobs/uploads)(?:/.*)?$", r"\1/<session>", path)
        else:
            path = "/<redacted-path>"
    path = "".join(
        f"\\u{ord(char):04x}"
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in path
    )
    return urlunsplit((parsed.scheme.lower(), authority, path,
                       "<redacted>" if parsed.query or "?" in value.split("#")[0] else "", ""))


def sanitize_report_location(value: str | None) -> str | None:
    """Keep sanitized HTTP origins or validated registry references; redact opaque locations.

    Local/unrecognized paths retain no segments. Import the shared metadata-only
    component validator lazily to avoid decorator initialization cycles.
    Apply the retained-label limit after discarding query and fragment data.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid request-report location")
    if re.match(r"https?://", value, re.IGNORECASE):
        return sanitize_report_url(value)
    label = value.split("#", 1)[0].split("?", 1)[0]
    if len(label) > 4096:
        raise ValueError("Invalid request-report location")
    try:
        if label.startswith((".", "~")):
            raise ValueError("Local path")
        registry, repository, reference = parse_artifact_ref(label)
        from regshape.libs.components import validate_component_source

        validate_component_source(registry, repository, reference)
    except ValueError:
        label = "/<redacted-path>"
    return sanitize_report_text(label) + (
        "?<redacted>" if "?" in value.split("#")[0] else ""
    )
