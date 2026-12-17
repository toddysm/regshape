#!/usr/bin/env python3

"""
:mod:`regshape.libs.transport.middleware` - Transport Middleware Protocol  
=====================================================================

.. module:: regshape.libs.transport.middleware
   :platform: Unix, Windows
   :synopsis: Defines the middleware protocol for the transport pipeline.
              Middleware components can inspect and modify both requests
              and responses as they flow through the pipeline. Authentication
              validates the actual 401 issuer before negotiating credentials.
              Pooled retries opt into Retry-After without changing legacy timing.

.. moduleauthor:: ToddySM <toddysm@gmail.com>
"""

from abc import ABC
from collections.abc import Mapping
from typing import Callable, Protocol

from regshape.libs._http import ClosingResponse, close_response
from regshape.libs.auth import registryauth
from regshape.libs.errors import AuthError
from regshape.libs.transport.body import _UploadBody
from regshape.libs.transport.models import RegistryRequest, RegistryResponse
from regshape.libs.transport.observation import (
    ObservedRedirectChain, authentication_retry, observe_authentication,
)
from regshape.libs.transport.urls import (
    MAX_REDIRECTS,
    REDIRECT_STATUSES,
    require_authentication_origin,
    resolve_registry_url,
)


class Middleware(Protocol):
    """Protocol for transport layer middleware.
    
    Middleware components receive a RegistryRequest and a next_handler 
    callable, and must return a RegistryResponse. This allows each 
    middleware to:
    
    1. Inspect/modify the request before calling next_handler 
    2. Call next_handler to continue the pipeline
    3. Inspect/modify the response before returning it
    
    Example middleware implementation:
    
        class LoggingMiddleware:
            def __call__(self, request, next_handler):
                print(f"Request: {request.method} {request.url}")
                response = next_handler(request)  
                print(f"Response: {response.status_code}")
                return response
    """
    
    def __call__(
        self, 
        request: RegistryRequest,
        next_handler: Callable[[RegistryRequest], RegistryResponse]
    ) -> RegistryResponse:
        """Process a request through this middleware.
        
        :param request: The outgoing HTTP request
        :param next_handler: Callable to continue the middleware pipeline
        :returns: The HTTP response (may be modified by this middleware)
        """
        ...


class BaseMiddleware(ABC):
    """Abstract base class for middleware implementations.
    
    Provides a structured approach to middleware development with 
    separate hooks for request preprocessing, response postprocessing,
    and error handling.
    """
    
    def __call__(
        self,
        request: RegistryRequest, 
        next_handler: Callable[[RegistryRequest], RegistryResponse]
    ) -> RegistryResponse:
        """Run hooks, closing an unbuffered response if postprocessing prevents handoff."""
        processed_request = request
        try:
            # Allow subclasses to modify the request
            processed_request = self.process_request(request)
            
            # Continue the pipeline
            response = next_handler(processed_request)
            
            # Allow subclasses to modify the response  
            processed_response = self._process_response(processed_request, response)
            
            return processed_response
            
        except Exception as exc:
            # Allow subclasses to handle errors
            return self.handle_error(processed_request, exc)
    
    def _process_response(
        self, request: RegistryRequest, response: RegistryResponse,
    ) -> RegistryResponse:
        """Guard response-hook ownership; secondary close failures preserve the hook error."""
        try:
            return self.process_response(request, response)
        except BaseException as error:
            if response.body is None:
                close_response(response.raw_response, primary_error=error)
            raise

    def process_request(self, request: RegistryRequest) -> RegistryRequest:
        """Hook for request preprocessing.
        
        Subclasses can override this to inspect/modify the request
        before it continues through the pipeline.
        
        :param request: The incoming request
        :returns: The processed request (may be modified)
        """
        return request
    
    def process_response(
        self, 
        request: RegistryRequest, 
        response: RegistryResponse
    ) -> RegistryResponse:
        """Hook for response postprocessing.
        
        Subclasses can override this to inspect/modify the response
        after it returns from the pipeline.
        
        :param request: The processed request (after :meth:`process_request`)
        :param response: The response from downstream middleware
        :returns: The processed response (may be modified)
        """
        return response
    
    def handle_error(
        self, 
        request: RegistryRequest, 
        error: Exception
    ) -> RegistryResponse:
        """Hook for error handling.
        
        Subclasses can override this to handle errors that occur
        in downstream middleware. Default behavior is to re-raise.
        
        :param request: The processed request (after :meth:`process_request`)
        :param error: The exception that occurred
        :returns: A response (if error can be recovered)
        :raises: Re-raises the error if not handled
        """
        raise error


# Type alias for the next handler function signature
NextHandler = Callable[[RegistryRequest], RegistryResponse]


class MiddlewarePipeline:
    """Manages and executes a pipeline of middleware components.
    
    The pipeline processes requests through middleware in FIFO order,
    with each middleware having the opportunity to modify the request
    before passing it to the next middleware, and modify the response
    on the way back.
    
    Example usage:
    
        pipeline = MiddlewarePipeline()
        pipeline.add_middleware(AuthMiddleware())
        pipeline.add_middleware(LoggingMiddleware())
        
        # Execute pipeline with a terminal handler
        response = pipeline.execute(request, terminal_handler)
    """
    
    def __init__(self):
        """Initialize empty middleware pipeline."""
        self._middleware: list[Middleware] = []
    
    def add_middleware(self, middleware: Middleware) -> None:
        """Add middleware to the end of the pipeline.
        
        Middleware is executed in the order it's added (FIFO).
        
        :param middleware: Middleware component to add
        """
        self._middleware.append(middleware)
    
    def insert_middleware(self, index: int, middleware: Middleware) -> None:
        """Insert middleware at a specific position in the pipeline.
        
        Out-of-range indexes are clamped: a large positive index appends
        to the end, and a large negative index prepends to the beginning.
        
        :param index: Position to insert at (0 = first to execute)
        :param middleware: Middleware component to insert
        """
        self._middleware.insert(index, middleware)
    
    def remove_middleware(self, middleware: Middleware) -> None:
        """Remove middleware from the pipeline.
        
        :param middleware: Middleware component to remove
        :raises ValueError: If middleware is not in pipeline
        """
        self._middleware.remove(middleware)
    
    def clear_middleware(self) -> None:
        """Remove all middleware from the pipeline."""
        self._middleware.clear()
    
    def get_middleware_count(self) -> int:
        """Get the number of middleware components in the pipeline."""
        return len(self._middleware)
    
    def execute(
        self,
        request: RegistryRequest,
        terminal_handler: Callable[[RegistryRequest], RegistryResponse]
    ) -> RegistryResponse:
        """Execute the request through the middleware pipeline.
        
        The pipeline processes middleware in FIFO order, with each
        middleware having the opportunity to modify the request/response.
        
        :param request: The initial request to process
        :param terminal_handler: Final handler that produces the response
        :returns: The response after processing through all middleware
        """
        if not self._middleware:
            # No middleware, call terminal handler directly
            return terminal_handler(request)
        
        # Build the handler chain by wrapping each middleware
        handler = terminal_handler
        
        # Work backwards through middleware list to build proper chain
        for middleware in reversed(self._middleware):
            handler = self._create_middleware_handler(middleware, handler)
        
        # Execute the chain starting with the first middleware
        return handler(request)
    
    def _create_middleware_handler(
        self,
        middleware: Middleware,
        next_handler: NextHandler
    ) -> NextHandler:
        """Create a handler that wraps middleware with the next handler.
        
        :param middleware: The middleware to wrap
        :param next_handler: The handler to call next
        :returns: A new handler that executes middleware then next_handler
        """
        def wrapped_handler(request: RegistryRequest) -> RegistryResponse:
            return middleware(request, next_handler)
        
        return wrapped_handler


# Concrete Middleware Implementations
# ===================================


import logging
import time
from dataclasses import dataclass, field, replace
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Optional

import requests.exceptions

# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _get_header_ci(headers: Mapping[str, str], name: str, default: str = "") -> str:
    """Case-insensitive header lookup.

    ``RegistryResponse.headers`` is a mapping whose keys preserve
    the original casing from the server (e.g. ``Www-Authenticate`` from
    Azure Container Registry).  This helper performs a case-insensitive
    search so that header checks work regardless of server casing.
    """
    # Fast path — exact match
    value = headers.get(name)
    if value is not None:
        return value
    # Slow path — case-insensitive scan
    lower_name = name.lower()
    for key, value in headers.items():
        if key.lower() == lower_name:
            return value
    return default


def _normalize_www_authenticate(www_auth: str) -> tuple[str, str]:
    """Normalize a WWW-Authenticate header value.

    - Capitalises basic / bearer scheme names so that
      registryauth.authenticate receives the expected casing.
    - Strips whitespace from each comma-separated parameter to prevent parse
      failures when a registry emits
      Bearer realm="...", service="..." (space after the comma).

    :param www_auth: Raw WWW-Authenticate header value.
    :returns: (normalized_www_auth, normalized_scheme) tuple where
        normalized_www_auth is the normalised full value and
        normalized_scheme is the scheme token used to build the
        Authorization header (e.g. "Bearer").
    """
    scheme, sep, params = www_auth.partition(" ")
    normalized_scheme = (
        scheme.capitalize() if scheme.lower() in ("basic", "bearer") else scheme
    )
    if sep and params:
        cleaned_params = ",".join(part.strip() for part in params.split(","))
        normalized_www_auth = f"{normalized_scheme} {cleaned_params}"
    else:
        normalized_www_auth = normalized_scheme
    return normalized_www_auth, normalized_scheme


@dataclass
class RetryConfig:
    """Configuration for retry middleware.

    :param max_retries: Maximum number of retry attempts.
    :param backoff_factor: Multiplier for exponential backoff delay.
    :param status_codes: HTTP status codes that trigger a retry.
    :param exceptions: Exception types that trigger a retry.  Defaults to
        ``requests.exceptions.ConnectionError`` and
        ``requests.exceptions.Timeout`` which are the exceptions actually
        raised by the ``requests`` library on network failures.
    """
    max_retries: int = 3
    backoff_factor: float = 1.0
    status_codes: tuple = (500, 502, 503, 504)
    exceptions: tuple = field(
        default_factory=lambda: (
            requests.exceptions.ConnectionError,
            requests.exceptions.Timeout,
        )
    )


class AuthMiddleware(BaseMiddleware):
    """Middleware that implements the full OCI authentication cycle.

    On the first request the middleware lets the call through without
    injecting an ``Authorization`` header (matching the behaviour of the
    legacy ``_legacy_authenticate_and_retry`` path).  When the registry
    replies with **401 Unauthorized** and a ``WWW-Authenticate`` header,
    the middleware:

    1. Requires the actual 401 response to originate at the configured registry,
       then parses and normalises the challenge via
       :func:`_normalize_www_authenticate`.
    2. Calls :func:`registryauth.authenticate` to perform the actual
       token / credential exchange (Basic base64 encoding *or* Bearer
       token fetch, including the anonymous-token flow when no
       credentials are supplied).
    3. Retries the request with the resulting ``Authorization`` header.

    This supports Basic, Bearer (authenticated), and Bearer (anonymous)
    registry flows.

    :param username: Username for authentication, or ``None``.
    :param password: Password for authentication, or ``None``.
    :param registry: Registry hostname, used only in error messages.
    :param base_url: Configured registry origin for validating 401 issuers and
        probe redirects. When omitted, an absolute original request URL can
        supply the origin; relative requests cannot establish a trusted origin.
    :param identity_token: Keyword-only separate identity snapshot, taking Bearer precedence.
    """

    def __init__(
        self,
        username: Optional[str] = None,
        password: Optional[str] = None,
        registry: str = "<unknown>",
        base_url: Optional[str] = None,
        *,
        identity_token: str | None = None,
    ) -> None:
        """Retain separate credential material and validate identity input before any dispatch."""
        from regshape.libs.auth._token import _validate_identity_token

        _validate_identity_token(identity_token)
        self._username = username
        self._password = password
        self._identity_token = identity_token
        self._registry = registry
        self._base_url = base_url

    # -- Override __call__ to get access to next_handler for the retry ------

    def __call__(
        self,
        request: RegistryRequest,
        next_handler: Callable[[RegistryRequest], RegistryResponse],
    ) -> RegistryResponse:
        """Verify challenge origin before credentials/fallback, closing discarded responses.

        Off-origin successes still pass through. Every 401, including an auth
        retry or redirected probe, requires the configured issuer; a registry-
        issued external token realm remains valid. Rejected responses are closed.
        Identity-aware requests/probes/retries suppress inherited HTTP credentials.
        A request to a delegated upload origin validates its 401 against that
        origin, keeps the origin on the retry, and accepts a Bearer realm only
        when it is credential-free and on the registry or upload origin, or on
        the realm origin advertised by the registry's own ``/v2/`` challenge.
        Its password/ACR token exchanges do not follow redirects.
        """
        processed_request = request
        try:
            processed_request = self.process_request(request)
            if self._identity_token is not None:
                processed_request = replace(processed_request, suppress_implicit_auth=True)
            response = next_handler(processed_request)
        except Exception as exc:
            return self.handle_error(processed_request, exc)

        if response.status_code != 401:
            return response

        # ---- 401 handling ------------------------------------------------
        probed_registry_challenge: str | None = None
        origin = processed_request.origin or self._base_url or processed_request.url
        require_authentication_origin(response.raw_response, origin)
        with ClosingResponse(response.raw_response):
            www_auth = _get_header_ci(response.headers, "WWW-Authenticate")
        if not www_auth:
            # Some registries (e.g. ACR) only return WWW-Authenticate on
            # the /v2/ endpoint.  Fall back to a /v2/ probe to obtain the
            # challenge, then retry the original request.
            www_auth = self._probe_v2_challenge(
                next_handler, processed_request, self._base_url,
            )
            probed_registry_challenge = www_auth
            if not www_auth:
                raise AuthError(
                    "Authentication failed",
                    f"registry {self._registry!r} returned 401 without "
                    "a WWW-Authenticate header",
                )

        auth_scheme = www_auth.split(" ", 1)[0]
        delegated_bearer = processed_request.origin is not None and auth_scheme.lower() == "bearer"
        if delegated_bearer:
            self._require_delegated_realm(
                next_handler, processed_request, www_auth,
                registry_challenge=probed_registry_challenge,
            )
        if auth_scheme.lower() == "basic" and (
            self._username is None or self._password is None
        ):
            raise AuthError(
                "Authentication failed",
                "Registry requested Basic authentication but no credentials "
                f"are available for {self._registry!r}. "
                "Run 'regshape auth login' first.",
            )

        normalized_www_auth, normalized_scheme = _normalize_www_authenticate(
            www_auth
        )
        if self._identity_token is None and delegated_bearer:
            # The realm was vouched for above; a redirect could still carry
            # credentials (or an ACR refresh token body) to another origin.
            auth_value = registryauth.authenticate(
                normalized_www_auth, self._username, self._password, restrict_redirects=True,
            )
        elif self._identity_token is None:
            auth_value = registryauth.authenticate(normalized_www_auth, self._username, self._password)
        else:
            auth_value = registryauth.authenticate(
                normalized_www_auth, self._username, self._password,
                identity_token=self._identity_token,
                base_url=self._base_url or origin,
                timeout=processed_request.timeout if processed_request.timeout is not None else 30,
            )

        # Build the retry request with the negotiated Authorization header.
        retry_headers = dict(processed_request.headers)
        retry_headers["Authorization"] = f"{normalized_scheme} {auth_value}"
        retry_request = RegistryRequest(
            method=processed_request.method,
            url=processed_request.url,
            headers=retry_headers,
            body=processed_request.body,
            stream=processed_request.stream,
            params=processed_request.params,
            timeout=processed_request.timeout,
            allow_redirects=processed_request.allow_redirects,
            response_hook=processed_request.response_hook,
            suppress_implicit_auth=processed_request.suppress_implicit_auth,
            origin=processed_request.origin,
        )

        authentication_retry()
        retried = next_handler(retry_request)
        if retried.status_code == 401:
            require_authentication_origin(retried.raw_response, origin)
        return retried

    # -- Private helpers ---------------------------------------------------

    def _require_delegated_realm(
        self,
        next_handler: Callable[[RegistryRequest], RegistryResponse],
        request: RegistryRequest,
        www_auth: str,
        *,
        registry_challenge: str | None = None,
    ) -> None:
        """Reject a delegated upload host's Bearer realm unless the registry vouches for it.

        The realm must be credential-free HTTPS (HTTP only for an insecure
        registry) and on the registry origin, the upload origin, or the realm
        origin from the registry's own ``/v2/`` challenge. *registry_challenge*
        is that challenge when the caller already probed it (so it is not
        fetched again); otherwise it is probed only when needed. The rejected
        realm never appears in the error.

        :raises AuthError: ``Upload origin requested an untrusted token realm``.
        """
        from regshape.libs.auth._token import _validate_token_realm
        from regshape.libs.transport.urls import normalized_origin

        def rejected() -> AuthError:
            """Return the single, realm-free rejection error."""
            return AuthError("Upload origin requested an untrusted token realm")

        realm = registryauth._parse_auth_header(www_auth).get("realm", "")
        try:
            _validate_token_realm(realm, self._base_url)
            realm_origin = normalized_origin(realm)
        except (AuthError, ValueError):
            raise rejected() from None
        trusted = {request.origin}
        if self._base_url:
            trusted.add(normalized_origin(self._base_url))
        if realm_origin in trusted:
            return
        if registry_challenge is None:
            registry_challenge = self._probe_v2_challenge(
                next_handler, replace(request, origin=None), self._base_url,
            )
        if registry_challenge.split(" ", 1)[0].lower() == "bearer":
            registry_realm = registryauth._parse_auth_header(registry_challenge).get("realm", "")
            try:
                if normalized_origin(registry_realm) == realm_origin:
                    return
            except ValueError:
                pass
        raise rejected()

    @staticmethod
    def _probe_v2_challenge(
        next_handler: Callable[[RegistryRequest], RegistryResponse],
        original_request: RegistryRequest,
        base_url: Optional[str] = None,
    ) -> str:
        """Return the base-endpoint challenge and close the final probe.

        Legacy callers retain the empty-string result for a non-401 or missing
        header; response ownership and redirect validation are delegated to the
        shared probe helper.
        """
        probe_response = AuthMiddleware._probe_v2_response(
            next_handler, original_request, base_url,
        )
        with ClosingResponse(probe_response.raw_response):
            if probe_response.status_code == 401:
                return _get_header_ci(probe_response.headers, "WWW-Authenticate")
            return ""

    @staticmethod
    @observe_authentication
    def _probe_v2_response(
        next_handler: Callable[[RegistryRequest], RegistryResponse],
        original_request: RegistryRequest,
        base_url: str | None = None,
        *,
        stream: bool = False,
    ) -> RegistryResponse:
        """Issue ``GET /v2/`` to obtain a ``WWW-Authenticate`` challenge.

        Some registries only return the challenge header on the ``/v2/``
        base endpoint rather than on every 401 response.  This helper
        sends a lightweight probe so that the caller can still negotiate
        authentication. The probe inherits the original redirect policy so
        an unvalidated redirect cannot introduce a foreign challenge. Every 401
        issuer is checked against the trusted origin, including when Requests
        followed redirects automatically. When
        automatic redirects are disabled, follow only validated same-origin
        targets, with cycle detection and a 30-hop limit. Optional response hooks
        are retained on probes; a rejecting hook may abort before redirect handling.

        :param stream: Keep the final response unbuffered even without a response
            hook, allowing a pooled caller to transfer it to its outer retry owner.
        :returns: The final response, owned by the caller. This helper closes
            intermediate manual redirects and invalid responses. A response hook
            or ``stream=True`` keeps probe bodies unbuffered.
        :raises AuthError: For unsafe, malformed, or non-terminating probe redirects.
        """
        probe = RegistryRequest(
            method="GET",
            url="/v2/",
            headers={},
            timeout=original_request.timeout,
            allow_redirects=original_request.allow_redirects,
            response_hook=original_request.response_hook,
            suppress_implicit_auth=original_request.suppress_implicit_auth,
            stream=stream or original_request.response_hook is not None,
        )
        origin = base_url or original_request.url
        if original_request.allow_redirects:
            probe_response = next_handler(probe)
            if probe_response.status_code == 401:
                require_authentication_origin(probe_response.raw_response, origin)
            return probe_response

        try:
            current_url = resolve_registry_url(origin, "/v2/", origin)
        except ValueError:
            raise AuthError("Cannot safely resolve the authentication probe origin") from None
        visited: set[str] = set()
        redirects = 0
        observation = ObservedRedirectChain()
        while True:
            if current_url in visited:
                raise AuthError("Authentication probe redirect cycle detected")
            visited.add(current_url)
            probe_response = observation.send(next_handler, probe)
            if probe_response.status_code == 401:
                require_authentication_origin(probe_response.raw_response, origin)
            try:
                response_url = resolve_registry_url(
                    origin, probe_response.raw_response.url or current_url, current_url,
                )
            except ValueError:
                with ClosingResponse(probe_response.raw_response):
                    raise AuthError("Unsafe authentication probe response origin") from None
            if probe_response.status_code not in REDIRECT_STATUSES:
                return probe_response
            with ClosingResponse(probe_response.raw_response):
                if redirects >= MAX_REDIRECTS:
                    raise AuthError("Authentication probe redirect limit exceeded")
                location = _get_header_ci(probe_response.headers, "Location")
                if not location:
                    raise AuthError("Authentication probe redirect is missing Location")
                try:
                    current_url = resolve_registry_url(origin, location, response_url)
                except ValueError:
                    raise AuthError("Unsafe authentication probe redirect") from None
            probe = replace(probe, url=current_url)
            redirects += 1


class LoggingMiddleware(BaseMiddleware):
    """Middleware that logs HTTP requests and responses.
    
    Supports configurable log levels and detailed request/response logging.
    """
    
    def __init__(self, logger_name: str = "regshape.transport", level: int = logging.INFO):
        """Initialize logging middleware.
        
        :param logger_name: Name of the logger to use
        :param level: Logging level (DEBUG, INFO, WARNING, ERROR)
        """
        self.logger = logging.getLogger(logger_name)
        self.level = level
    
    def process_request(self, request: RegistryRequest) -> RegistryRequest:
        """Log selected-mode URLs and protected headers only when existing logging is enabled."""
        from regshape.libs._logging import emit_log
        from regshape.libs.decorators import get_telemetry_config

        config = get_telemetry_config()
        if self.logger.isEnabledFor(self.level) and (config.url_redaction == "safe" or config.verbosity > 0):
            from regshape.libs.decorators.sanitization import redact_header_value, redact_headers

            config.validate_url_mode()
            config.warn_unsafe_urls(self.logger, log_level=self.level)
            shown = redact_header_value("Location", request.url, url_redaction=config.url_redaction)
            emit_log(
                self.logger, self.level,
                f"HTTP Request: {request.method} {shown}",
                extra={
                    'method': request.method,
                    'url': shown,
                    'headers': redact_headers(
                        request.headers,
                        base_url=request.url if request.url.startswith(("http://", "https://")) else None,
                        url_redaction=config.url_redaction,
                    ),
                    'has_body': request.body is not None
                }
            )
        
        return request
    
    def process_response(self, request: RegistryRequest, response: RegistryResponse) -> RegistryResponse:
        """Log status, selected-mode URL and available length without payloads or reasons."""
        from regshape.libs._logging import emit_log
        from regshape.libs.decorators import get_telemetry_config
        from regshape.libs.decorators.sanitization import redact_header_value

        config = get_telemetry_config()
        if self.logger.isEnabledFor(self.level) and (config.url_redaction == "safe" or config.verbosity > 0):
            config.validate_url_mode()
            config.warn_unsafe_urls(self.logger, log_level=self.level)
            shown = redact_header_value("Location", request.url, url_redaction=config.url_redaction)
            emit_log(
                self.logger, self.level,
                f"HTTP Response: {response.status_code} for {request.method} {shown}",
                extra={
                    'status_code': response.status_code,
                    'method': request.method,
                    'url': shown,
                    'content_length': len(response.body) if response.body is not None else None
                }
            )
        
        return response
    
    def handle_error(self, request: RegistryRequest, error: Exception) -> RegistryResponse:
        """Log selected-mode URL and fixed failure metadata, preserving the original exception."""
        from regshape.libs._logging import emit_log
        from regshape.libs.decorators import get_telemetry_config
        from regshape.libs.decorators.sanitization import redact_header_value

        config = get_telemetry_config()
        if self.logger.isEnabledFor(logging.ERROR) and (config.url_redaction == "safe" or config.verbosity > 0):
            config.validate_url_mode()
            config.warn_unsafe_urls(self.logger, log_level=logging.ERROR)
            shown = redact_header_value("Location", request.url, url_redaction=config.url_redaction)
            emit_log(self.logger, logging.ERROR,
                f"HTTP Error for {request.method} {shown}",
                extra={
                    'method': request.method,
                    'url': shown,
                    'error_type': type(error).__name__,
                    'error_message': "HTTP request processing failed"
                },
                method="error",
            )
        
        # Re-raise the error after logging
        raise error


class RetryMiddleware(BaseMiddleware):
    """Middleware that retries failed requests with exponential backoff.
    
    Retries requests that fail due to network errors or specific HTTP status codes.
    Uses exponential backoff to avoid overwhelming the server.
    """
    
    def __init__(self, config: Optional[RetryConfig] = None, *, honor_retry_after: bool = False):
        """Initialize retry middleware.
        
        :param config: RetryConfig instance, or None for default settings
        :param honor_retry_after: Opt-in pooled-download policy for server-requested
            429/503 delays. Defaults to False to preserve legacy timing behavior.
        """
        self.config = config or RetryConfig()
        self.honor_retry_after = honor_retry_after
    
    def __call__(self, request: RegistryRequest, next_handler: NextHandler) -> RegistryResponse:
        """Retry with configured policy, closing discarded streams before backoff.

        A sole cleanup failure propagates rather than becoming another retry.
        The final successful/exhausted response remains owned by the caller.
        Opt-in pooled 429/503 delays are parsed after response disposal and never
        shorten the configured backoff; malformed directives are diagnosed.
        """
        last_exception = None
        processed_request = request
        
        for attempt in range(self.config.max_retries + 1):
            closing_for_retry = False
            try:
                # Process request through parent hooks
                processed_request = self.process_request(request)
                
                # Execute the request
                response = next_handler(processed_request)
                
                # Check if we should retry based on status code
                if response.status_code in self.config.status_codes and attempt < self.config.max_retries:
                    if response.body is None:
                        closing_for_retry = True
                        close_response(response.raw_response)
                        closing_for_retry = False
                    retry_after = (
                        self._retry_after(response)
                        if self.honor_retry_after and response.status_code in (429, 503)
                        else None
                    )
                    if retry_after is None:
                        self._wait_backoff(attempt)
                    else:
                        self._wait_backoff(attempt, retry_after)
                    continue
                
                # Process response and return
                return self._process_response(processed_request, response)
                
            except self.config.exceptions as exc:
                if closing_for_retry:
                    raise
                if isinstance(processed_request.body, _UploadBody):
                    processed_request.body.raise_if_failed()
                last_exception = exc
                
                if attempt < self.config.max_retries:
                    self._wait_backoff(attempt)
                    continue
                else:
                    return self.handle_error(processed_request, exc)
        
        # This shouldn't be reached, but handle it gracefully
        if last_exception:
            return self.handle_error(processed_request, last_exception)
        
        # Fallback - should never happen
        raise RuntimeError("Retry logic reached unexpected state")
    
    @staticmethod
    def _retry_after(response: RegistryResponse) -> float | None:
        """Parse delay-seconds or an HTTP date after the retry response was disposed.

        Malformed headers emit a sanitized protocol diagnostic and retain normal
        backoff. Delays above 300 seconds fail explicitly rather than hanging
        acquisition or retrying sooner than a valid server directive.

        :returns: Nonnegative delay in seconds, or None for missing/malformed input.
        :raises ValueError: For a delay exceeding the 300-second download limit.
        """
        if not any(key.lower() == "retry-after" for key in response.headers):
            return None
        value = _get_header_ci(response.headers, "Retry-After").strip()
        try:
            if value.isascii() and value.isdecimal():
                significant = value.lstrip("0") or "0"
                if len(significant) > 19:
                    raise OverflowError("Unrepresentable retry delay")
                delay = float(int(significant))
            else:
                date = parsedate_to_datetime(value)
                if date.tzinfo is None:
                    date = date.replace(tzinfo=timezone.utc)
                delay = max(0.0, date.timestamp() - time.time())
        except (TypeError, ValueError):
            from regshape.libs._logging import emit_log

            emit_log(logging.getLogger(__name__), logging.WARNING,
                "Malformed Retry-After on a pooled download; using configured backoff",
                method="warning",
            )
            return None
        except OverflowError:
            raise ValueError("Retry-After exceeds the supported download wait") from None
        if delay > 300:
            raise ValueError("Retry-After exceeds the supported download wait (300-second limit)")
        return delay

    def _wait_backoff(self, attempt: int, retry_after: float = 0.0) -> None:
        """Wait at least the greater of configured backoff and a validated server delay.

        :param attempt: Zero-based retry index.
        :param retry_after: Nonnegative parsed server delay; zero retains legacy timing.
        """
        delay = self.config.backoff_factor * (2 ** attempt)
        if retry_after:
            delay = max(delay, retry_after)
        time.sleep(delay)


class CachingMiddleware(BaseMiddleware):
    """Middleware that caches buffered GET responses for immutable content.
    
    Caches responses based on URL, Accept header, query parameters, and
    redirect policy.
    Suitable for registry manifests and blobs that are content-addressed
    and therefore immutable.

    Each cached entry carries a timestamp.  When *ttl* is set, entries
    older than *ttl* seconds are treated as stale and transparently
    re-fetched.  When *ttl* is ``None`` (the default) entries never
    expire — appropriate for content-addressed registry objects.
    Streamed requests bypass cache reads and writes; unbuffered responses are
    never inserted because their live iterators cannot safely be replayed.
    
    :param max_size: Maximum number of cached responses.
    :param ttl: Time-to-live in seconds for cached entries.  ``None``
        means entries never expire.
    """
    
    def __init__(self, max_size: int = 1000, ttl: Optional[float] = None):
        """Initialize caching middleware.
        
        :param max_size: Maximum number of cached responses
        :param ttl: Time-to-live in seconds for cached entries, or
            ``None`` for no expiration (default)
        """
        self.cache: Dict[str, tuple[float, RegistryResponse]] = {}
        self.max_size = max_size
        self.ttl = ttl
    
    def __call__(self, request: RegistryRequest, next_handler: NextHandler) -> RegistryResponse:
        """Reuse buffered responses only; streamed requests keep independent ownership."""
        # Only cache GET requests
        if request.method != "GET" or request.stream:
            return super().__call__(request, next_handler)
        
        cache_key = self._get_cache_key(request)
        
        # Check cache first
        if cache_key in self.cache:
            cached_time, cached_response = self.cache[cache_key]
            if self.ttl is None or (time.monotonic() - cached_time) < self.ttl:
                return cached_response
            # Entry is stale — evict and re-fetch
            del self.cache[cache_key]
        
        # Execute request
        processed_request = self.process_request(request)
        response = next_handler(processed_request)
        processed_response = self._process_response(request, response)
        
        # Cache successful responses for immutable content
        if self._should_cache(processed_response):
            self._add_to_cache(cache_key, processed_response)
        
        return processed_response
    
    def _get_cache_key(self, request: RegistryRequest) -> str:
        """Generate cache key from request.
        
        Includes HTTP method, URL, relevant headers (e.g. Accept),
        query parameters, and redirect policy to avoid collisions between
        requests that can yield different representations.
        """
        # Base components; a delegated origin distinguishes otherwise equal paths.
        method = getattr(request, "method", "")
        url = (getattr(request, "origin", None) or "") + getattr(request, "url", "")

        # Include Accept header if headers are available
        accept = ""
        headers = getattr(request, "headers", None)
        if isinstance(headers, dict):
            accept = headers.get("Accept", "") or ""

        # Include query parameters if present, normalized by sorting
        params_component = ""
        params = getattr(request, "params", None)
        if isinstance(params, dict):
            # Sort for stable ordering so equivalent param sets
            # produce identical cache keys.
            sorted_items = sorted(params.items())
            params_component = "&".join(f"{k}={v}" for k, v in sorted_items)

        redirects = getattr(request, "allow_redirects", True)
        return f"{method}:{url}:accept={accept}:params={params_component}:redirects={redirects}"
    
    def _should_cache(self, response: RegistryResponse) -> bool:
        """Reject live/unbuffered responses before applying existing cacheability rules."""
        if response.body is None:
            return False
        # Cache successful responses
        if not response.ok:
            return False
        
        # Check Cache-Control header
        cache_control = response.headers.get("Cache-Control", "")
        if "no-cache" in cache_control or "no-store" in cache_control:
            return False
        
        # Cache registry content (manifests, blobs) which are immutable
        return True
    
    def _add_to_cache(self, key: str, response: RegistryResponse) -> None:
        """Add response to cache with size limit.

        Each entry is stored as a ``(timestamp, response)`` tuple so
        that TTL expiration can be checked on lookup.
        """
        if len(self.cache) >= self.max_size:
            # Simple LRU: remove oldest entry  
            oldest_key = next(iter(self.cache))
            del self.cache[oldest_key]
        
        self.cache[key] = (time.monotonic(), response)
    
    def clear_cache(self) -> None:
        """Clear all cached responses."""
        self.cache.clear()
    
    def get_cache_size(self) -> int:
        """Get current number of cached responses."""
        return len(self.cache)