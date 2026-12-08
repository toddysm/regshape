"""Borrowed telemetry text contract and invocation-owned notice marking for worker bridges."""

from contextvars import ContextVar
from typing import Protocol

diagnostic_notice: ContextVar[bool] = ContextVar("telemetry_diagnostic_notice", default=False)


class TextOutput(Protocol):
    """A borrowed text destination; telemetry does not seek, read, or close it."""

    def write(self, text: str, /) -> int | None:
        """Write text; callers do not depend on a returned character count."""
        ...

    def flush(self) -> None:
        """Flush pending output without taking ownership of the destination."""
        ...
