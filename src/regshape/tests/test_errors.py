"""Regression coverage for optional causes in shared library diagnostics."""

import pytest

from regshape.libs.errors import ArtifactError, BlobError, RegShapeError


@pytest.mark.parametrize("error_type", [RegShapeError, ArtifactError, BlobError])
@pytest.mark.parametrize(
    ("cause", "expected"),
    [
        (None, "Operation failed"),
        ("disk full", "Operation failed : disk full"),
        ("", "Operation failed : "),
        ("None", "Operation failed : None"),
    ],
)
def test_optional_error_cause(
    error_type: type[RegShapeError],
    cause: str | None,
    expected: str,
) -> None:
    """Omit only an absent cause, preserving explicit text and the message attribute."""
    error = error_type("Operation failed", cause)
    assert str(error) == error.message == expected
