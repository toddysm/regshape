"""Borrowed telemetry text contracts and mandatory invocation notice delivery."""

from contextvars import ContextVar
from typing import Protocol

diagnostic_notice: ContextVar[bool] = ContextVar("telemetry_diagnostic_notice", default=False)
diagnostic_consumer: ContextVar[bool] = ContextVar("telemetry_diagnostic_consumer", default=False)


def write_notice(destination: "TextOutput", text: str) -> None:
    """Reject explicit short notice writes; None means full acceptance without a character count."""
    written = destination.write(text)
    if written is not None and written != len(text):
        raise OSError("Incomplete URL diagnostic notice write.")


class TextOutput(Protocol):
    """A borrowed text destination; telemetry does not seek, read, or close it."""

    def write(self, text: str, /) -> int | None:
        """Return accepted characters, or None for complete acceptance without a count."""
        ...

    def flush(self) -> None:
        """Flush pending output without taking ownership of the destination."""
        ...
