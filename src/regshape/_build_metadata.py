"""Validate build records for both isolated build tooling and installed reporting.

This dependency-free module does not read files, environment variables or package
metadata. Packaging preserves the original bytes; reporting uses normalized fields.
"""

from __future__ import annotations

import json
import re
from datetime import date
from typing import Literal, TypedDict

MAX_RECORD_BYTES = 16 * 1024
_FIELDS = {
    "schema_version",
    "kind",
    "date",
    "run_number",
    "run_attempt",
    "run_id",
    "source_commit",
}


class BuildRecord(TypedDict):
    """Validated schema-1 fields; dev release-only values are always null."""

    schema_version: int
    kind: Literal["release", "dev"]
    date: str | None
    run_number: int | None
    run_attempt: int | None
    run_id: str | None
    source_commit: str | None


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate keys instead of silently selecting the last JSON value."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("The build record contains duplicate fields.")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    """Reject NaN and infinity, which are not JSON numbers."""
    raise ValueError("The build record contains a non-JSON numeric value.")


def validate_record(raw: bytes) -> BuildRecord:
    """Validate bounded UTF-8 schema-1 JSON, returning normalized nullable fields.

    :raises ValueError: Invalid encoding, size, fields, types or kind consistency.
        Diagnostics do not echo untrusted field values.
    """
    if len(raw) > MAX_RECORD_BYTES:
        raise ValueError("The build record exceeds the 16 KiB size limit.")
    try:
        record = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError("The build record is not valid UTF-8 JSON.") from error
    if not isinstance(record, dict):
        raise ValueError(  # noqa: TRY004 - Invalid serialized value.
            "The build record must be a JSON object."
        )
    schema = record.get("schema_version")
    if type(schema) is not int:
        raise ValueError("The schema_version field must be an integer.")
    if schema != 1:
        raise ValueError("The build record schema version is unsupported.")
    if record.keys() - _FIELDS:
        raise ValueError("The build record contains unsupported fields.")
    run_id = record.get("run_id")
    if run_id is not None and (
        not isinstance(run_id, str) or not run_id or not run_id.isprintable()
    ):
        raise ValueError(
            "The run_id field must be null or a nonempty printable string."
        )
    if record.get("kind") == "dev":
        if any(
            record.get(field) is not None
            for field in (
                "date",
                "run_number",
                "run_attempt",
                "source_commit",
            )
        ):
            raise ValueError("A development record must not contain release identity.")
        return BuildRecord(
            schema_version=1,
            kind="dev",
            date=None,
            run_number=None,
            run_attempt=None,
            source_commit=None,
            run_id=run_id,
        )
    if record.get("kind") != "release":
        raise ValueError("The kind field must be release or dev.")
    build_date = record.get("date")
    if not isinstance(build_date, str) or not re.fullmatch(r"[0-9]{8}", build_date):
        raise ValueError("A release date must use YYYYMMDD.")
    try:
        date(int(build_date[:4]), int(build_date[4:6]), int(build_date[6:]))
    except ValueError as error:
        raise ValueError(
            "The release date is not a valid UTC calendar date."
        ) from error
    run_number, run_attempt = record.get("run_number"), record.get("run_attempt")
    for field, value in (("run_number", run_number), ("run_attempt", run_attempt)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"The release {field} field must be a positive integer.")
    source_commit = record.get("source_commit")
    if not isinstance(source_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}", source_commit
    ):
        raise ValueError(
            "A release source_commit must be 40 lowercase hexadecimal characters."
        )
    return BuildRecord(
        schema_version=1,
        kind="release",
        date=build_date,
        run_number=run_number,
        run_attempt=run_attempt,
        source_commit=source_commit,
        run_id=run_id,
    )
