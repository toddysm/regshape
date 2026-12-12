"""Click telemetry options; delegate configuration and resource lifetime to the library."""

from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar

import click

from regshape.cli.request_report import (
    activate_reporting,
    bind_reporting_log,
    reporting_telemetry_failed,
)
from regshape.libs.decorators import TelemetryConfig, telemetry_session

_R = TypeVar("_R")


def telemetry_options(func: Callable[..., _R]) -> Callable[..., _R]:
    """Attach shared telemetry and explicit unsafe-URL options to a leaf command.

    Consume telemetry keywords, read the root ``log_file`` context value, and
    execute the callback in a library-owned telemetry session. Verbosity zero
    disables all four feature flags without forwarding them to the callback.
    Keep the command configuration active for outer result/warning cleanup.
    Opted-in request-report commands retain a collector outside result/warning
    cleanup; telemetry log ownership and pre-result finalization are unchanged.
    Restore the caller's configuration at the outer command boundary; marked
    commands delegate restoration to the reporting adapter after deferred output.

    :param func: Command callback, which need not accept telemetry options.
    :returns: Callback with the unchanged option names, defaults and help text.
        Callback and diagnostic errors propagate through library cleanup.
    """
    @click.option(
        "--unsafe-urls",
        is_flag=True,
        default=False,
        help=(
            "Disable all URL redaction in diagnostic output, including logs. "
            "WARNING: URLs may contain live credentials and signed access tokens."
        ),
    )
    @click.option(
        "--telemetry-verbosity", "-tv",
        type=click.IntRange(0, 2),
        default=1,
        help="Verbosity level for telemetry output (0=off, 1=normal, 2=verbose).",
    )
    @click.option(
        "--telemetry-format",
        type=click.Choice(["text", "json"], case_sensitive=False),
        default="text",
        help="Telemetry output format: text or json.",
    )
    @click.option(
        "--metrics",
        is_flag=True,
        default=False,
        help="Display aggregate performance metrics.",
    )
    @click.option(
        "--debug-calls",
        is_flag=True,
        default=False,
        help="Print request/response headers for each HTTP call.",
    )
    @click.option(
        "--time-scenarios",
        is_flag=True,
        default=False,
        help="Print execution time for multi-step workflows.",
    )
    @click.option(
        "--time-methods",
        is_flag=True,
        default=False,
        help="Print execution time for individual method calls.",
    )
    @wraps(func)
    def wrapper(
        *args: Any,
        time_methods: bool = False,
        time_scenarios: bool = False,
        debug_calls: bool = False,
        metrics: bool = False,
        telemetry_format: str = "text",
        telemetry_verbosity: int = 1,
        unsafe_urls: bool = False,
        **kwargs: Any,
    ) -> _R:
        """Map flags into a managed config and expose suppressed cleanup failures to reports."""
        ctx = click.get_current_context()
        enabled = telemetry_verbosity > 0
        config = TelemetryConfig(
            time_methods_enabled=enabled and time_methods,
            time_scenarios_enabled=enabled and time_scenarios,
            debug_calls_enabled=enabled and debug_calls,
            metrics_enabled=enabled and metrics,
            verbosity=telemetry_verbosity,
            output_format=telemetry_format,
            log_file_path=ctx.obj.get("log_file") if ctx.obj else None,
            url_redaction="unsafe" if enabled and unsafe_urls else "safe",
        )
        reporting_owns_context = activate_reporting(config)
        callback_error: BaseException | None = None
        try:
            with telemetry_session(config, restore_config=not reporting_owns_context):
                bind_reporting_log(config)
                try:
                    return func(*args, **kwargs)
                except BaseException as error:
                    callback_error = error
                    raise
        except BaseException as error:
            if error is not callback_error:
                reporting_telemetry_failed()
            raise
        finally:
            if config.cleanup_failed:
                reporting_telemetry_failed()

    return wrapper
