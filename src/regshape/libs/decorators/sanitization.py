#!/usr/bin/env python3

"""
:mod: `sanitization` - Header and request-report metadata sanitization
==========================================================================

    module:: sanitization
    :platform: Unix, Windows
    :synopsis: Shared utilities for redacting sensitive HTTP header values
               before they are written to any telemetry or debug output.
               Contextual URL disclosure is shared by report collection and
               URL-valued headers. No helper dispatches HTTP requests.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime
from collections.abc import Mapping
from typing import Dict, Literal
from urllib.parse import SplitResult, unquote_plus, urlsplit, urlunsplit

from regshape.libs.refs import parse_artifact_ref, validate_digest

# Headers whose values must never appear in logs.
SENSITIVE_HEADERS: frozenset[str] = frozenset({
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "x-auth-token",
    "x-registry-auth",
    "x-amz-security-token",
    "x-goog-api-key",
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

_REPOSITORY = re.compile(
    r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
    r"(?:/[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*)*"
)
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_MEDIA_TYPE = re.compile(r"[A-Za-z0-9!#$&^_.+-]+/[A-Za-z0-9!#$&^_.+-]+")
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_TOKEN_PATHS = {"/token", "/oauth2/token", "/oauth2/v2.0/token"}
_QUERY_REASONS = {
    **dict.fromkeys((
        "password", "passwd", "pwd", "client_secret", "secret", "api_key", "apikey",
        "key", "auth", "authorization", "proxy_authorization", "credential", "credentials",
        "token", "access_token", "refresh_token", "id_token", "identity_token", "bearer_token",
        "assertion", "client_assertion", "code", "code_verifier", "x-amz-security-token",
        "x-goog-security-token", "x-amz-credential", "x-goog-credential", "googleaccessid",
        "awsaccesskeyid",
    ), "credential"),
    **dict.fromkeys((
        "sig", "signature", "x-amz-signature", "x-goog-signature", "policy", "key-pair-id",
    ), "signature"),
    **dict.fromkeys(("account", "user", "username", "login", "client_id"), "identity"),
    **dict.fromkeys((
        "_state", "state", "session", "session_id", "sessionid", "upload_id", "uploadid",
    ), "session"),
}
_URL_REDACTION_MARKER = re.compile(
    r"<redacted:(?:" + "|".join(sorted(set(_QUERY_REASONS.values()) | {
        "upload-session", "path-credential", "unclassified-segment", "unclassified", "parameter-name",
    })) + r")>"
)
_PUBLIC_QUERY_NAMES = {
    "service", "scope", "grant_type", "offline_token", "n", "last", "digest", "mount",
    "from", "artifacttype", "x-amz-algorithm", "x-amz-date", "x-amz-expires",
    "x-amz-signedheaders", "x-goog-algorithm", "x-goog-date", "x-goog-expires",
    "x-goog-signedheaders", "sv", "st", "se", "sp", "sr", "spr",
}
_SIGNED_HEADERS = {
    "host", "content-type", "content-length", "content-md5", "range",
    "x-amz-content-sha256", "x-amz-date", "x-amz-security-token",
    "x-goog-content-sha256", "x-goog-date",
}
URLRedaction = Literal["safe", "unsafe"]
_ASCII_CONTROLS = {code: f"\\u{code:04x}" for code in (*range(32), 127)}


def validate_url_redaction(value: URLRedaction) -> URLRedaction:
    """Reject unsupported disclosure modes without reflecting caller-controlled text."""
    if value not in ("safe", "unsafe"):
        raise ValueError("Invalid URL redaction mode.")
    return value


def _escape_controls(value: str) -> str:
    """Represent terminal controls and bidi characters without removing URL components."""
    if value.isascii():
        return value.translate(_ASCII_CONTROLS)
    return "".join(
        f"\\u{ord(char):04x}"
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in value
    )


def _normalized_host(host: str) -> str:
    """Normalize address/DNS case without conflating case-sensitive IPv6 zone identifiers."""
    address, separator, zone = host.partition("%")
    return address.lower() + separator + zone


def _endpoint(value: str) -> tuple[SplitResult, str]:
    """Parse HTTP/scoped-IPv6 authorities without silently accepting stripped controls or bracket suffixes."""
    if (
        not isinstance(value, str) or (value and ord(value[0]) <= 0x20)
        or value != value.lstrip() or any(c in value for c in "\r\n\t")
    ):
        raise ValueError("Invalid request-report endpoint")
    parsed = None
    host = None
    port = None
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        parsed = None
    if (
        parsed is None or parsed.scheme.lower() not in {"http", "https"} or not host
        or not re.fullmatch(r"[a-zA-Z0-9._:-]+(?:%[a-zA-Z0-9._~-]+)?", host)
        or ("%" in host and ":" not in host) or "\\" in parsed.netloc
    ):
        raise ValueError("Invalid request-report endpoint")
    host_literal = f"[{host}]" if ":" in host else host
    if re.fullmatch(
        re.escape(host_literal) + r"(?::[0-9]+)?",
        parsed.netloc.rsplit("@", 1)[-1], re.IGNORECASE,
    ) is None:
        raise ValueError("Invalid request-report endpoint")
    host = _normalized_host(host)
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    return parsed, authority


def _origin(parsed: SplitResult) -> tuple[str, str | None, int]:
    """Compare normalized origins with case-sensitive IPv6 zones, never path spelling."""
    return (parsed.scheme.lower(), _normalized_host(parsed.hostname) if parsed.hostname else None,
            parsed.port if parsed.port is not None else (443 if parsed.scheme.lower() == "https" else 80))


def _is_digest(value: str) -> bool:
    """Use the shared supported-digest validator without exposing rejected input."""
    try:
        validate_digest(value)
    except ValueError:
        return False
    return True


@dataclass(frozen=True, slots=True)
class ReportURLContext:
    """Operation-owned public evidence, not trust inferred from a URL's shape.

    ``origin`` is an HTTP/HTTPS origin without userinfo or a trailing slash.
    Registry selectors require a repository; storage requires a known digest.
    ``public_last`` must come from an explicit public selector or an actual
    current-page item, never from an unverified Link continuation. Only that
    scalar is carried; the sanitizer keeps no cursor history.
    Invalid fields/combinations raise a fixed ValueError without echoing input.

    :param repository: Known public registry repository, also permitted in authentication scope.
    :param reference: Registry manifest tag or complete supported digest; requires repository.
    :param digest: Known supported blob/storage or referrer-subject digest; required for storage.
    :param service: Known public registry service identity, for authentication only.
    :param mount_from: Public mount-source repository; requires registry repository and digest.
    :param artifact_type: Explicitly selected referrer media type without parameters; requires repository.
    :param public_last: Proven public tag cursor, or repository cursor for catalog context.
    """

    kind: Literal["registry", "authentication", "storage"]
    origin: str
    repository: str | None = None
    reference: str | None = None
    digest: str | None = None
    service: str | None = None
    mount_from: str | None = None
    artifact_type: str | None = None
    public_last: str | None = None

    def __post_init__(self) -> None:
        """Validate provenance shape before it can authorize any URL disclosure."""
        invalid = False
        try:
            parsed, _ = _endpoint(self.origin)
            if (
                self.kind not in {"registry", "authentication", "storage"}
                or parsed.path or parsed.query or parsed.fragment
                or "@" in parsed.netloc or "?" in self.origin or "#" in self.origin
            ):
                raise ValueError
            values = (self.repository, self.reference, self.digest, self.service,
                      self.mount_from, self.artifact_type, self.public_last)
            if any(value is not None and (not isinstance(value, str) or not value) for value in values):
                raise ValueError
            for repository in (self.repository, self.mount_from):
                if repository is not None and _REPOSITORY.fullmatch(repository) is None:
                    raise ValueError
            if self.reference is not None and (
                self.repository is None
                or not (_TAG.fullmatch(self.reference) or _is_digest(self.reference))
            ):
                raise ValueError
            if self.digest is not None and not _is_digest(self.digest):
                raise ValueError
            if self.service is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]*", self.service):
                raise ValueError
            if self.artifact_type is not None and _MEDIA_TYPE.fullmatch(self.artifact_type) is None:
                raise ValueError
            if self.kind == "storage":
                if self.digest is None or any(value is not None for value in (
                    self.repository, self.reference, self.service, self.mount_from,
                    self.artifact_type, self.public_last,
                )):
                    raise ValueError
            elif self.kind == "authentication":
                if any(value is not None for value in (
                    self.reference, self.digest, self.mount_from, self.artifact_type, self.public_last,
                )):
                    raise ValueError
            else:
                if self.service is not None or (
                    (self.mount_from is not None or self.artifact_type is not None)
                    and self.repository is None
                ) or (self.mount_from is not None and self.digest is None):
                    raise ValueError
                if self.public_last is not None:
                    grammar = _TAG if self.repository is not None else _REPOSITORY
                    if grammar.fullmatch(self.public_last) is None:
                        raise ValueError
        except (ValueError, TypeError):
            invalid = True
        if invalid:
            raise ValueError("Invalid request-report URL context")


def _url_path(path: str, context: ReportURLContext | None) -> tuple[str, str]:
    """Return display path and a finite endpoint class; unknown segments never grant trust."""
    if path in {"/", "/v2/"}:
        return path, ""
    if path in _TOKEN_PATHS:
        return path, "authentication" if context is not None and context.kind == "authentication" else ""
    if context is not None and context.kind == "registry":
        if context.repository is None and path == "/v2/_catalog":
            return path, "catalog"
        if context.repository is not None:
            base = f"/v2/{context.repository}"
            if context.reference is not None and path == f"{base}/manifests/{context.reference}":
                return path, "manifest"
            if path == base + "/tags/list":
                return path, "tags"
            if context.digest is not None:
                if path == f"{base}/blobs/{context.digest}":
                    return path, "blob"
            subject = (
                context.reference if context.reference is not None and ":" in context.reference
                else context.digest
            )
            if subject is not None and path == f"{base}/referrers/{subject}":
                return path, "referrers"
            uploads = base + "/blobs/uploads"
            if path in {uploads, uploads + "/"}:
                return path, "upload"
            if path.startswith(uploads + "/"):
                return uploads + "/<redacted:upload-session>", "upload"
    if context is not None and context.kind == "storage" and context.digest is not None:
        algorithm, digest = context.digest.split(":", 1)
        suffix = f"/docker/registry/v2/blobs/{algorithm}/{digest[:2]}/{digest}/data"
        if path in {suffix, "/registry-v2" + suffix}:
            return path, "storage"
        parts = path.split("/")
        if len(parts) == 4 and parts[1] == "download" and parts[2] and parts[3] == digest:
            return f"/download/<redacted:path-credential>/{digest}", "storage"
    known_digest = None if context is None else context.digest
    return "/".join(
        segment if not segment or (
            known_digest is not None and segment in {known_digest, known_digest.split(":", 1)[1]}
        ) else "<redacted:unclassified-segment>"
        for segment in path.split("/")
    ), ""


def _decoded(value: str) -> str | None:
    """Decode one query layer strictly; controls, broken escapes and nested encoding are unclassified."""
    if re.search(r"%(?![0-9A-Fa-f]{2})", value):
        return None
    try:
        decoded = unquote_plus(value, errors="strict")
    except UnicodeError:
        return None
    if "%" in decoded or any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs"} or char.isspace() for char in decoded
    ):
        return None
    return decoded


def _signing_value(name: str, value: str) -> bool:
    """Validate only finite, noncredential signing metadata on a proven storage template."""
    if name in {"x-amz-algorithm", "x-goog-algorithm"}:
        return value in (
            {"AWS4-HMAC-SHA256", "AWS4-ECDSA-P256-SHA256"}
            if name == "x-amz-algorithm" else {"GOOG4-RSA-SHA256", "GOOG4-HMAC-SHA256"}
        )
    if name in {"x-amz-expires", "x-goog-expires"}:
        return bool(re.fullmatch(r"[0-9]{1,6}", value)) and int(value) <= 604800
    if name in {"x-amz-signedheaders", "x-goog-signedheaders"}:
        return bool(value) and all(header in _SIGNED_HEADERS for header in value.split(";"))
    if name in {"x-amz-date", "x-goog-date", "sv", "st", "se"}:
        try:
            if name in {"x-amz-date", "x-goog-date"}:
                if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", value) is None:
                    return False
                datetime.strptime(value, "%Y%m%dT%H%M%SZ")
            elif name == "sv":
                if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
                    return False
                date.fromisoformat(value)
            else:
                if re.fullmatch(
                    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                    r"(?:\.[0-9]+)?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value,
                ) is None:
                    return False
                datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return False
        return True
    if name == "sp":
        return bool(re.fullmatch(r"[racwdxltmeopiy]+", value)) and len(set(value)) == len(value)
    if name == "sr":
        return value in {"b", "c", "bs", "bv", "d", "f", "s"}
    return name == "spr" and value in {"https", "https,http"}


def _public_query(name: str, value: str, route: str, context: ReportURLContext | None) -> bool:
    """Require both endpoint semantics and equality/grammar for each disclosed query value."""
    if context is None:
        return False
    if route == "authentication":
        if name == "service":
            return context.service is not None and value == context.service
        if name == "scope":
            return context.repository is not None and re.fullmatch(
                re.escape("repository:" + context.repository + ":") + r"(?:pull|push|delete)(?:,(?:pull|push|delete))*",
                value,
            ) is not None
        if name == "grant_type":
            return value in {"password", "refresh_token", "client_credentials",
                             "authorization_code", "urn:ietf:params:oauth:grant-type:token-exchange"}
        return name == "offline_token" and value in {"true", "false"}
    if route in {"tags", "catalog"}:
        if name == "n":
            return bool(re.fullmatch(r"[0-9]+", value)) and any(char != "0" for char in value)
        if name == "last":
            grammar = _TAG if route == "tags" else _REPOSITORY
            return value == context.public_last and grammar.fullmatch(value) is not None
    if route == "upload":
        if name in {"digest", "mount"}:
            return context.digest is not None and value == context.digest
        return name == "from" and context.mount_from is not None and value == context.mount_from
    if route == "referrers":
        return name == "artifacttype" and context.artifact_type is not None and value == context.artifact_type
    return route == "storage" and _signing_value(name, value)


def _url_query(query: str, route: str, context: ReportURLContext | None) -> str:
    """Preserve empty slots, pair order, duplicates and approved encoding; redact unknown names/values."""
    result = []
    for pair in query.split("&"):
        if not pair:
            result.append("")
            continue
        raw_name, _, raw_value = pair.partition("=")
        name, value = _decoded(raw_name), _decoded(raw_value)
        key = "" if name is None else name.lower()
        if key in _QUERY_REASONS:
            result.append(f"{raw_name}=<redacted:{_QUERY_REASONS[key]}>")
        elif key in _PUBLIC_QUERY_NAMES:
            shown = raw_value if value is not None and _public_query(key, value, route, context) else "<redacted:unclassified>"
            result.append(f"{raw_name}={shown}")
        else:
            result.append("<redacted:parameter-name>=<redacted:unclassified>")
    return "&".join(result)


def redact_header_value(
    name: str, value: str | bytes, *, url_context: ReportURLContext | None = None,
    base_url: str | None = None,
    url_redaction: URLRedaction = "safe",
) -> str:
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

    URL-valued headers use the contextual policy. Malformed structured values
    become a fixed marker. ``base_url`` must be the actual prepared URL when
    resolving relative targets; a context origin alone is not a request base.
    Other headers retain only validated protocol metadata from the finite
    diagnostic allowlist. Unknown values are redacted; media-type extensions
    are omitted even when their syntax is valid.
    Requests byte-valued headers are decoded with HTTP's Latin-1 mapping before
    applying the same validation; the original request headers are not changed.

    :param name: Header name (case-insensitive).
    :type name: str
    :param value: Raw header value.
    :type value: str | bytes
    :param url_context: Operation-owned public evidence for structured URL/header fields.
    :param base_url: Actual prepared URL for resolving relative header targets, when available.
    :param url_redaction: Disclosure mode for URL values only; other protections remain active.
    :returns: Safe value suitable for logging.
    :rtype: str
    """
    validate_url_redaction(url_redaction)
    if isinstance(value, bytes):
        value = value.decode("latin-1")
    name_lower = name.lower()
    if name_lower in {"location", "content-location", "link", "www-authenticate"}:
        return _url_header(name_lower, value, url_context, base_url, url_redaction)
    if name_lower not in SENSITIVE_HEADERS:
        return _metadata_header(name_lower, value, base_url)
    if name_lower not in {"authorization", "proxy-authorization"}:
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


def _media_header(name: str, value: str) -> str:
    """Validate media syntax, retaining only Content-Type charset or Accept quality.

    Unknown parameter names and values are omitted. Malformed structure fails
    the whole header; syntax alone never authorizes extension disclosure.
    """
    result = []
    for item in _header_parts(value, ","):
        parts = _header_parts(item, ";")
        media = parts[0]
        major, separator, minor = media.partition("/")
        if (
            not separator or _TOKEN.fullmatch(major) is None
            or _TOKEN.fullmatch(minor) is None
            or ("*" in media and not (name == "accept" and (
                media == "*/*" or (major != "*" and minor == "*")
            )))
        ):
            raise ValueError("Invalid media header")
        seen = set()
        for parameter in parts[1:]:
            key, raw = _header_attribute(parameter)
            if key in seen:
                raise ValueError("Invalid media header")
            seen.add(key)
            if name == "content-type" and key == "charset" and raw.lower() in {"utf-8", "us-ascii"}:
                media += "; charset=" + raw.lower()
            elif name == "accept" and key == "q" and re.fullmatch(r"(?:0(?:\.[0-9]{0,3})?|1(?:\.0{0,3})?)", raw):
                media += "; q=" + raw
        result.append(media)
    if name == "content-type" and len(result) != 1:
        raise ValueError("Invalid media header")
    return ", ".join(result)


def _protocol_date(value: str) -> bool:
    """Accept only a complete HTTP IMF-fixdate, not a date with arbitrary suffixes."""
    if re.fullmatch(
        r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun), [0-9]{2} "
        r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) "
        r"[0-9]{4} [0-9]{2}:[0-9]{2}:[0-9]{2} GMT", value,
    ) is None:
        return False
    try:
        datetime.strptime(value, "%a, %d %b %Y %H:%M:%S GMT")
    except ValueError:
        return False
    return True


def _metadata_header(name: str, value: str, base: str | None) -> str:
    """Disclose only explicitly validated protocol values, without reading payloads."""
    valid = False
    try:
        if any(unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value):
            raise ValueError("Invalid diagnostic header")
        if name in {"content-type", "accept"}:
            return _media_header(name, value)
        if name == "host" and base is not None:
            parsed, _ = _endpoint(base)
            host, _ = _endpoint(parsed.scheme + "://" + value)
            valid = (
                not host.path and not host.query and not host.fragment
                and "@" not in value and _origin(host) == _origin(parsed)
            )
        elif name == "content-length":
            valid = re.fullmatch(r"[0-9]+", value) is not None
        elif name == "range":
            valid = re.fullmatch(r"bytes=(?:[0-9]+-[0-9]*|-[0-9]+)(?:, *(?:[0-9]+-[0-9]*|-[0-9]+))*", value) is not None
        elif name == "content-range":
            valid = re.fullmatch(r"bytes (?:[0-9]+-[0-9]+/(?:[0-9]+|\*)|\*/[0-9]+)", value) is not None
        elif name == "docker-content-digest":
            valid = _is_digest(value)
        elif name == "docker-distribution-api-version":
            valid = value == "registry/2.0"
        elif name == "date":
            valid = _protocol_date(value)
        elif name == "retry-after":
            valid = re.fullmatch(r"[0-9]+", value) is not None or _protocol_date(value)
    except ValueError:
        valid = False
    return value if valid else "<redacted:unclassified>"


def redact_headers(
    headers: Mapping[str, str | bytes], *, url_context: ReportURLContext | None = None,
    base_url: str | None = None,
    url_redaction: URLRedaction = "safe",
) -> Dict[str, str]:
    """
    Return a copy of *headers* with sensitive values redacted.

    Iterates over all entries and applies :func:`redact_header_value` to
    each one, producing a new dict that is safe to pass to any logging or
    print statement.

    :param headers: Original headers dict.
    :type headers: Mapping[str, str | bytes]
    :param url_context: Public evidence passed unchanged to each URL-valued header.
    :param base_url: Actual prepared request URL, not a guessed context origin.
    :param url_redaction: Explicit invocation mode, never inferred from URL contents.
    :returns: New dict with sensitive values replaced.
    :rtype: dict[str, str]
    """
    return {
        k: redact_header_value(k, v, url_context=url_context, base_url=base_url,
                               url_redaction=url_redaction)
        for k, v in headers.items()
    }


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


def sanitize_report_url(
    value: str, *, registry_path: bool = False,
    url_context: ReportURLContext | None = None,
    url_redaction: URLRedaction = "safe",
) -> str:
    """Disclose only public components proven by same-origin operation context.

    Legacy ``registry_path=True`` alone no longer authorizes unvalidated paths.
    With context it must agree with a registry origin, or a fixed ValueError
    is raised. Userinfo/fragments are discarded; unknown segments/query names
    receive reason markers. The same context makes sanitization idempotent.
    Raw URL length is not restricted: discarded query/path data must not prevent
    observation of a transport-accepted request. Retained metadata uses the
    collector's existing spool budget. Explicit ``unsafe`` mode bypasses component
    classification entirely, retaining the observed spelling with control escaping only.
    """
    validate_url_redaction(url_redaction)
    if url_redaction == "unsafe":
        if not isinstance(value, str):
            raise ValueError("Invalid request-report endpoint")
        return _escape_controls(value)
    parsed, authority = _endpoint(value)
    if type(registry_path) is not bool or (
        url_context is not None and not isinstance(url_context, ReportURLContext)
    ):
        raise ValueError("Invalid request-report URL context")
    context = url_context
    matches = context is not None and _origin(parsed) == _origin(urlsplit(context.origin))
    if registry_path and context is not None and (context.kind != "registry" or not matches):
        raise ValueError("Conflicting request-report URL context")
    if not matches:
        context = None
    path, route = _url_path(parsed.path or "/", context)
    has_query = "?" in value.split("#", 1)[0]
    query = _url_query(parsed.query, route, context) if has_query else ""
    path = "".join(
        f"\\u{ord(char):04x}"
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} else char
        for char in path
    )
    shown = urlunsplit((parsed.scheme.lower(), authority, path, query, ""))
    return shown + "?" if has_query and not query else shown


def _header_parts(value: str, separator: str, *, unsafe: bool = False) -> list[str]:
    """Split structure; unsafe URI/quoted controls are escaped later, never emitted literally."""
    parts = []
    start = 0
    marker_end = 0
    quoted = escaped = bracket = False
    for index, char in enumerate(value):
        if index < marker_end:
            continue
        if unicodedata.category(char) in {"Cc", "Cf", "Cs"} and not (unsafe and (bracket or quoted)):
            raise ValueError("Invalid URL header")
        if escaped:
            escaped = False
        elif quoted and char == "\\":
            escaped = True
        elif char == '"':
            quoted = not quoted
        elif not quoted:
            if char == "<":
                if bracket:
                    marker = _URL_REDACTION_MARKER.match(value, index)
                    if marker is None:
                        raise ValueError("Invalid URL header")
                    marker_end = marker.end()
                    continue
                bracket = True
            elif char == ">":
                if not bracket:
                    raise ValueError("Invalid URL header")
                bracket = False
            elif char == separator and not bracket:
                parts.append(value[start:index].strip())
                start = index + 1
    if quoted or escaped or bracket:
        raise ValueError("Invalid URL header")
    parts.append(value[start:].strip())
    if any(not part for part in parts):
        raise ValueError("Invalid URL header")
    return parts


def _header_attribute(value: str, *, allow_flag: bool = False) -> tuple[str, str]:
    """Validate attributes before omission; Link extensions may be valueless token flags."""
    name, separator, raw = value.partition("=")
    name, raw = name.strip(), raw.strip()
    if _TOKEN.fullmatch(name) is None or (not separator and not allow_flag):
        raise ValueError("Invalid URL header")
    if not separator:
        return name.lower(), ""
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        if re.fullmatch(r'"(?:[^"\\]|\\.)*"', raw) is None:
            raise ValueError("Invalid URL header")
        return name.lower(), re.sub(r"\\(.)", r"\1", raw[1:-1])
    if _TOKEN.fullmatch(raw) is None:
        raise ValueError("Invalid URL header")
    return name.lower(), raw


def _header_url(
    value: str, context: ReportURLContext | None, base: str | None,
    url_redaction: URLRedaction,
) -> str:
    """Resolve safe header targets; unsafe targets retain their observed reference spelling."""
    if url_redaction == "unsafe":
        return sanitize_report_url(value, url_redaction=url_redaction)
    if not value or ord(value[0]) <= 0x20 or any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs"} for char in value
    ):
        raise ValueError("Invalid URL header")
    if base is not None:
        from regshape.libs.transport.urls import _resolve_reference

        _endpoint(base)
        query_source = base if value.startswith("#") else value
        empty_query = "?" in query_source.split("#", 1)[0] and not urlsplit(query_source).query
        value = _resolve_reference(base, value)
        if empty_query:
            value += "?"
    return sanitize_report_url(value, url_context=context)


def _url_header(
    name: str, value: str, context: ReportURLContext | None, base: str | None,
    url_redaction: URLRedaction,
) -> str:
    """Apply URL disclosure while protecting opaque realm labels, other attributes and malformed structure."""
    if value == "<redacted:unclassified>":
        return value
    try:
        if name in {"location", "content-location"}:
            return _header_url(value, context, base, url_redaction)
        if name == "link":
            links = []
            for part in _header_parts(value, ",", unsafe=url_redaction == "unsafe"):
                link_attributes = _header_parts(part, ";", unsafe=url_redaction == "unsafe")
                target = link_attributes[0]
                if not target.startswith("<") or not target.endswith(">"):
                    raise ValueError("Invalid URL header")
                shown = "<" + _header_url(target[1:-1], context, base, url_redaction) + ">"
                for attribute in link_attributes[1:]:
                    key, item = _header_attribute(attribute, allow_flag=True)
                    if key == "rel" and item.split() and all(
                        relation in {"next", "prev", "first", "last"} for relation in item.split()
                    ):
                        shown += '; rel="' + " ".join(item.split()) + '"'
                links.append(shown)
            return ", ".join(links)
        scheme, separator, attributes = value.partition(" ")
        if scheme.lower() not in _AUTH_SCHEMES:
            raise ValueError("Invalid URL header")
        if not separator or not attributes.strip(" "):
            return scheme
        shown_attributes = []
        for attribute in _header_parts(attributes, ",", unsafe=url_redaction == "unsafe"):
            key, item = _header_attribute(attribute)
            if key == "realm":
                if url_redaction == "unsafe" and re.match(r"https?://", item, re.IGNORECASE) is None:
                    item = "<redacted:unclassified>"
                shown_attributes.append('realm="' + _header_url(item, context, base, url_redaction) + '"')
            elif key in {"service", "scope"}:
                safe = (
                    context is not None and context.kind == "authentication"
                    and _public_query(key, item, "authentication", context)
                )
                shown_attributes.append(f'{key}="{item if safe else "<redacted:unclassified>"}"')
        return scheme + (" " + ", ".join(shown_attributes) if shown_attributes else "")
    except ValueError:
        return "<redacted:unclassified>"


def sanitize_report_location(
    value: str | None, *, url_redaction: URLRedaction = "safe",
) -> str | None:
    """Keep sanitized HTTP origins or validated registry references; redact opaque locations.

    Local/unrecognized paths retain no segments. Import the shared metadata-only
    component validator lazily to avoid decorator initialization cycles.
    Apply the retained-label limit after discarding query and fragment data.
    Unsafe mode preserves HTTP URL components, never local filesystem labels.
    """
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Invalid request-report location")
    if re.match(r"https?://", value, re.IGNORECASE):
        return sanitize_report_url(value, url_redaction=url_redaction)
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
