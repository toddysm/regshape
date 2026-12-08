#!/usr/bin/env python3

"""
:mod: `call_details` - Decorator for logging HTTP request/response details
===========================================================================

    module:: call_details
    :platform: Unix, Windows
    :synopsis: Provides the ``@debug_call`` decorator and the
               :func:`format_curl_debug` helper. When ``--debug-calls`` is
               enabled, prints each HTTP round-trip in ``curl -v`` style to
               stderr for every HTTP call made through the transport layer.

               Emits safe URL/header metadata, elapsed time and size metrics.
               Raw payload previews and server reason phrases are suppressed.
    moduleauthor:: ToddySM <toddysm@gmail.com>
"""

import functools
import inspect
import json
import sys
import time
from datetime import datetime, timezone
from typing import IO, Optional
from urllib.parse import urlparse

import requests

from regshape.libs._http import close_response, safe_request_error
from regshape.libs.decorators.sanitization import (
    ReportURLContext, URLRedaction, redact_headers, sanitize_report_url, validate_url_redaction,
)
from regshape.libs.decorators.streams import TextOutput

def format_curl_debug(
    method: str,
    url: str,
    req_headers: dict,
    status_code: int,
    reason: str,
    resp_headers: dict,
    out: TextOutput | None = None,
    *,
    elapsed: Optional[float] = None,
    resp_body: Optional[bytes] = None,
    req_content_length: Optional[int] = None,
    verbosity: int = 1,
    log_file: IO | None = None,
    url_context: ReportURLContext | None = None,
    url_redaction: URLRedaction = "safe",
) -> None:
    """
    Print one HTTP round-trip in ``curl -v`` style.

    The ``* Connected to`` line is always emitted using the host and port
    parsed from *url*. Request lines are prefixed with ``>``, response lines
    with ``<``, and each block is terminated by a bare ``>`` / ``<`` separator.
    URLs and headers use the explicitly selected disclosure policy, including
    direct calls. Raw response previews and reason phrases are never emitted.

    :param method: HTTP method string (e.g. ``"GET"``).
    :param url: Full request URL (scheme + host + path + query).
    :param req_headers: Request headers dict.
    :param status_code: HTTP response status code.
    :param reason: Ignored; retained for call compatibility.
    :param resp_headers: Response headers dict.
    :param out: Writable stream for output. Defaults to ``sys.stderr``.
    :param elapsed: Per-call elapsed time in seconds, or ``None``.
    :param resp_body: Already available bytes; never emitted as a preview.
    :param req_content_length: Request body content-length, or ``None``.
    :param verbosity: Ignored; retained for call compatibility.
    :param log_file: Secondary log file stream, or ``None``.
    :param url_context: Optional operation-owned public URL evidence.
    :param url_redaction: Explicit unsafe disclosure warns before output, including the log.
    """
    from regshape.libs.decorators.output import telemetry_write

    if out is None:
        out = sys.stderr

    _debug_warning(url_redaction, out, log_file, json_format=False)
    shown, safe_req, safe_resp, authentication = _debug_metadata(
        url, req_headers, resp_headers, url_context, url_redaction,
    )
    parsed = None
    try:
        parsed = urlparse(shown)
        host = parsed.hostname
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError:
        parsed = None
    if parsed is None:
        raise ValueError("Invalid request-report endpoint")
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"

    # Connection info
    telemetry_write(f"* Connected to {host} port {port}", out, log_file)
    if url_redaction == "unsafe":
        telemetry_write(f"* URL: {shown}", out, log_file)

    # Request block
    telemetry_write(f"> {method} {path} HTTP/1.1", out, log_file)
    telemetry_write(f"> Host: {host}", out, log_file)
    for key, value in safe_req.items():
        if key.lower() != "host":
            telemetry_write(f"> {key}: {value}", out, log_file)
    if req_content_length is not None and not authentication:
        # Only add Content-Length line if not already in headers
        if not any(k.lower() == "content-length" for k in safe_req):
            telemetry_write(f"> Content-Length: {req_content_length}", out, log_file)
    telemetry_write(">", out, log_file)

    # Response block
    status_line = f"< HTTP/1.1 {status_code}"
    telemetry_write(status_line, out, log_file)
    for key, value in safe_resp.items():
        telemetry_write(f"< {key}: {value}", out, log_file)
    telemetry_write("<", out, log_file)

    # Per-call elapsed time
    if elapsed is not None:
        telemetry_write(f"* Elapsed: {elapsed:.3f}s", out, log_file)

    # Separator between calls
    telemetry_write("", out, log_file)


def format_curl_debug_json(
    method: str,
    url: str,
    req_headers: dict,
    status_code: int,
    reason: str,
    resp_headers: dict,
    out: TextOutput | None = None,
    *,
    elapsed: Optional[float] = None,
    resp_body: Optional[bytes] = None,
    req_content_length: Optional[int] = None,
    verbosity: int = 1,
    log_file: IO | None = None,
    url_context: ReportURLContext | None = None,
    url_redaction: URLRedaction = "safe",
) -> None:
    """Emit a single debug_call event as an NDJSON line.

    :param method: HTTP method string.
    :param url: Full request URL.
    :param req_headers: Request headers dict.
    :param status_code: HTTP response status code.
    :param reason: Ignored; retained for call compatibility.
    :param resp_headers: Response headers dict.
    :param out: Writable stream for output.
    :param elapsed: Per-call elapsed time in seconds, or ``None``.
    :param resp_body: Already available bytes, used for size only; ignored for authentication.
    :param req_content_length: Request body content-length, or ``None``.
    :param verbosity: Ignored; retained for call compatibility.
    :param log_file: Secondary log file stream, or ``None``.
    :param url_context: Optional operation-owned public URL evidence.
    :param url_redaction: Explicit unsafe disclosure warns before output, including the log.
    """
    from regshape.libs.decorators.output import telemetry_write

    if out is None:
        out = sys.stderr

    _debug_warning(url_redaction, out, log_file, json_format=True)
    shown, safe_req, safe_resp, authentication = _debug_metadata(
        url, req_headers, resp_headers, url_context, url_redaction,
    )
    body_size = len(resp_body) if resp_body is not None and not authentication else 0

    request_event: dict[str, object] = {
        "method": method,
        "url": shown,
        "headers": safe_req,
    }
    if req_content_length is not None and not authentication:
        request_event["content_length"] = req_content_length
    event = {
        "type": "debug_call",
        "request": request_event,
        "response": {
            "status_code": status_code,
            "reason": "",
            "headers": safe_resp,
            "body_preview": None,
            "body_size": body_size,
        },
        "elapsed_s": round(elapsed, 6) if elapsed is not None else None,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    telemetry_write(json.dumps(event, separators=(",", ":")), out, log_file)


def _debug_warning(
    mode: URLRedaction, output: TextOutput, log_file: IO | None, *, json_format: bool,
) -> None:
    """Warn on direct unsafe formatting; decorated calls reuse the invocation's earlier warning."""
    from regshape.libs.decorators import get_telemetry_config
    from regshape.libs.decorators.output import (
        UNSAFE_URL_WARNING, _require_url_diagnostics, telemetry_write,
    )

    validate_url_redaction(mode)
    if mode != "unsafe":
        return
    config = get_telemetry_config()
    _require_url_diagnostics(config.verbosity)
    if (config.url_redaction == "unsafe" and output is config.output and log_file is config.log_file
            and config.output_format == ("json" if json_format else "text")):
        config.warn_unsafe_urls()
    else:
        message = (
            json.dumps({"type": "warning", "message": UNSAFE_URL_WARNING}, separators=(",", ":"))
            if json_format else UNSAFE_URL_WARNING
        )
        telemetry_write(message, output, log_file)
        output.flush()
        if log_file is not None:
            log_file.flush()


def _debug_metadata(
    url: str, req_headers: dict, resp_headers: dict,
    context: ReportURLContext | None, mode: URLRedaction,
) -> tuple[str, dict, dict, bool]:
    """Apply selected URL policy and unchanged finite non-URL protections before all sinks.

    Explicit authentication traffic retains stronger whole-header suppression,
    including when URL provenance is narrowed after a cross-origin redirect.
    Relative URL headers are resolved against the actual, unsanitized request.
    Return the original authentication decision for body/derived-length suppression.
    """
    from regshape.libs.transport.observation import is_authentication_request, _context_for_url

    authentication = is_authentication_request() or (
        context is not None and context.kind == "authentication"
    )
    shown = sanitize_report_url(url, url_context=context, url_redaction=mode)
    actual_context = _context_for_url(context, url) if mode == "safe" else context
    if actual_context != context:
        context = actual_context
        shown = sanitize_report_url(url, url_context=context, url_redaction=mode)
    if authentication:
        if mode == "safe":
            return shown, {}, {}, True
        req_headers, resp_headers = (
            {key: value for key, value in (headers or {}).items() if key.lower() in {
                "location", "content-location", "link", "www-authenticate",
            }}
            for headers in (req_headers, resp_headers)
        )
    return (
        shown,
        redact_headers(dict(req_headers or {}), url_context=context, base_url=url, url_redaction=mode),
        redact_headers(dict(resp_headers or {}), url_context=context, base_url=url, url_redaction=mode),
        authentication,
    )


def debug_call(func):
    """
    Decorator that prints each HTTP round-trip in ``curl -v`` style when
    ``--debug-calls`` is enabled, and records metrics when ``--metrics`` is
    enabled.

    Records elapsed time and available size metrics without reading response
    bodies for diagnostics. Debug output is metadata-only at every verbosity.

    An acquired streamed HTTP response is closed if post-response diagnostics
    fail before handoff. Cleanup failures never replace the diagnostic exception.
    Explicit authentication traffic emits sanitized endpoint/status/timing only;
    token payloads, reason phrases and challenge/redirect headers never reach debug sinks.
    Destination URL, method, headers and request length come from the same
    prepared request when Requests exposes it after redirects.

    :param func: The function to wrap.
    :type func: callable
    :return: The wrapped function.
    :rtype: callable
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        """Run the request and retain stream ownership until diagnostics complete."""
        # Import here to avoid circular import at module load time
        from regshape.libs.decorators import get_telemetry_config
        from regshape.libs.transport.observation import diagnostic_url_context
        config = get_telemetry_config()
        config.validate_url_mode()

        if config.verbosity == 0 or (not config.debug_calls_enabled and not config.metrics_enabled):
            return func(*args, **kwargs)
        if config.debug_calls_enabled:
            config.warn_unsafe_urls()

        # Extract request details from the bound function arguments
        params = {}
        try:
            sig = inspect.signature(func)
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            params = bound.arguments
            method = params.get('method', 'UNKNOWN')
            url = params.get('url', params.get('path', 'UNKNOWN'))
            req_headers = params.get('headers') or {}

            # If only a relative path was found, try to prepend the base URL
            # from the RegistryClient instance (first positional arg = self).
            if not url.startswith(('http://', 'https://')):
                self_obj = next(iter(params.values()), None)
                base_url = None
                if hasattr(self_obj, 'config') and hasattr(self_obj.config, 'base_url'):
                    base_url = self_obj.config.base_url.rstrip('/')
                elif hasattr(self_obj, 'base_url'):
                    base_url = str(self_obj.base_url).rstrip('/')
                if base_url:
                    url = f"{base_url}{url}"
        except (ValueError, TypeError):
            method, url, req_headers = 'UNKNOWN', 'UNKNOWN', {}

        # Determine request content length from kwargs or bound params
        req_content_length = None
        data = kwargs.get('data') if 'data' in kwargs else params.get('data')
        if data is not None:
            if isinstance(data, (bytes, str)):
                req_content_length = len(data) if isinstance(data, bytes) else len(data.encode('utf-8'))
            else:
                raw_length = next(
                    (value for key, value in req_headers.items() if key.lower() == "content-length"),
                    None,
                )
                if isinstance(raw_length, str) and raw_length.isascii() and raw_length.isdecimal():
                    try:
                        req_content_length = int(raw_length)
                    except ValueError:
                        req_content_length = None

        # Measure elapsed time
        url_context = diagnostic_url_context()
        start = time.perf_counter()
        result = func(*args, **kwargs)
        elapsed = time.perf_counter() - start

        try:
            if hasattr(result, 'status_code') and hasattr(result, 'headers'):
                # Do not consume a streamed body merely to report diagnostics.
                is_streaming = bool(kwargs.get('stream'))
                resp_body = None
                cached_body = getattr(result, "_content", None)
                if not is_streaming and isinstance(cached_body, bytes):
                    resp_body = cached_body

                raw_content_length = result.headers.get('Content-Length')
                resp_content_length = None
                if raw_content_length is not None:
                    try:
                        resp_content_length = int(raw_content_length)
                    except (ValueError, TypeError):
                        pass

                if is_streaming:
                    resp_bytes_received = resp_content_length or 0
                else:
                    resp_bytes_received = resp_content_length or len(resp_body or b"")

                if config.metrics_enabled:
                    config.metrics.record_request(
                        status_code=result.status_code,
                        bytes_sent=req_content_length or 0,
                        bytes_received=resp_bytes_received,
                        elapsed=elapsed,
                    )

                if config.debug_calls_enabled:
                    prepared = getattr(result, "request", None)
                    if (
                        isinstance(prepared, requests.PreparedRequest)
                        and prepared.url is not None and prepared.method is not None
                    ):
                        method, url, req_headers = prepared.method, prepared.url, prepared.headers
                        raw_length = prepared.headers.get("Content-Length")
                        req_content_length = None
                        if raw_length is not None:
                            try:
                                req_content_length = int(raw_length)
                            except (ValueError, TypeError):
                                pass
                    if config.output_format == "json":
                        format_curl_debug_json(
                            method, url, req_headers,
                            result.status_code,
                            "",
                            dict(result.headers),
                            config.output,
                            elapsed=elapsed,
                            resp_body=resp_body,
                            req_content_length=req_content_length,
                            verbosity=config.verbosity,
                            log_file=config.log_file,
                            url_context=url_context,
                            url_redaction=config.url_redaction,
                        )
                    else:
                        format_curl_debug(
                            method, url, req_headers,
                            result.status_code,
                            "",
                            dict(result.headers),
                            config.output,
                            elapsed=elapsed,
                            resp_body=resp_body,
                            req_content_length=req_content_length,
                            verbosity=config.verbosity,
                            log_file=config.log_file,
                            url_context=url_context,
                            url_redaction=config.url_redaction,
                        )
        except BaseException as error:
            if kwargs.get("stream") and isinstance(result, requests.Response):
                close_response(result, primary_error=error)
            raise

        return result
    return wrapper


@debug_call
def http_request(url: str, method: str = "GET", headers: dict | None = None, **kwargs) -> requests.Response:
    """Shared Requests path for diagnostics and opt-in physical lifecycle observation.

    Use this instead of calling ``requests.get`` / ``requests.request``
    directly whenever ``--debug-calls`` output is desired for that call site.

    :param url: Full request URL.
    :param method: HTTP method (default ``"GET"``).
    :param headers: Optional request headers dict.
    :param session: Optional worker-owned Requests Session, supplied in kwargs.
        Uses the same instrumentation and preserves environment/proxy settings.
    :param kwargs: Additional keyword arguments forwarded to
        :func:`requests.request` (e.g. ``timeout``).
    :return: :class:`requests.Response`
    :raises requests.exceptions.RequestException: A sanitized transport failure
        if Requests raises a parsing/argument ValueError with automatic redirects
        disabled. This occurs before telemetry or middleware can log the error.
    """
    from regshape.libs.transport.observation import observed_http_request

    session = kwargs.pop("session", None)
    failure = None
    try:
        return observed_http_request(
            method, url, session=session, headers=headers or {}, **kwargs,
        )
    except requests.exceptions.RequestException as error:
        failure = safe_request_error(error)
    except ValueError:
        if kwargs.get("allow_redirects", True):
            raise
        failure = requests.exceptions.RequestException(
            "Invalid registry request or redirect response"
        )
    raise failure
