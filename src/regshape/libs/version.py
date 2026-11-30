"""Read installed package/build identity locally, only when requested.

One selected distribution supplies both the package version and build record.
No checkout, process build environment, credential store or network is consulted.
Packaging owns record creation; this module validates it without modifying it.
"""

from __future__ import annotations

import json
import lzma
import os
import re
import stat
import zipfile
import zlib
from dataclasses import dataclass
from datetime import date
from importlib import metadata
from pathlib import Path
from typing import IO, Literal

from regshape.libs.errors import VersionInfoError

__all__ = ["VersionInfo", "get_version_info"]

_BUILD_RECORD = "regshape-build.json"
_MAX_RECORD_BYTES = 16 * 1024
_READ_ERRORS = (
    OSError,
    zipfile.BadZipFile,
    RuntimeError,
    EOFError,
    ValueError,
    zlib.error,
    lzma.LZMAError,
)
_INVALID_METADATA = (
    "Invalid RegShape build metadata. Reinstall RegShape in this Python environment."
)
_UNAVAILABLE_METADATA = "RegShape package metadata is unavailable. Install RegShape in this Python environment."
_FIELDS = {
    "schema_version",
    "kind",
    "date",
    "run_number",
    "run_attempt",
    "run_id",
    "source_commit",
}


@dataclass(frozen=True, slots=True)
class VersionInfo:
    """Immutable installed identity returned by :func:`get_version_info`.

    ``build_number`` is ``release.YYYYMMDD.RUN.ATTEMPT``, ``dev`` or ``unknown``.
    Validated release results carry the full recorded commit; dev/unknown
    results carry no release commit. ``run_id`` is optional diagnostic metadata,
    not a build number or proof of origin.
    """

    version: str
    build_number: str
    build_kind: Literal["release", "dev", "unknown"]
    source_commit: str | None = None
    run_id: str | None = None


def _invalid(detail: str) -> VersionInfoError:
    """Construct a metadata error with stable guidance and a safe diagnostic."""
    return VersionInfoError(_INVALID_METADATA, detail)


def _read_record(distribution: metadata.Distribution) -> bytes | None:
    """Read at most 16 KiB plus a sentinel byte from the selected metadata location.

    Only a missing file returns ``None``. Unreadable, nonregular, oversized or
    unsupported-provider records raise :class:`VersionInfoError`. Filesystem
    reads use nonblocking opens where available to reject special files without
    waiting on a FIFO. Zip-backed distribution records use bounded archive reads.
    Only stored/DEFLATE build members are accepted; BZIP2/LZMA cannot enforce
    the output bound internally, even when their headers claim small sizes.
    """
    if not isinstance(distribution, metadata.PathDistribution):
        raise _invalid(
            "The installed metadata provider does not support bounded reads."
        )
    # read_text suppresses permission/directory failures and cannot bound reads.
    # PathDistribution's location keeps this read tied to the selected version,
    # including installations without RECORD; compatibility is tested on 3.10-3.12.
    location = distribution._path / _BUILD_RECORD
    try:
        stream: IO[bytes]
        if isinstance(location, Path):
            descriptor = os.open(location, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            stream = os.fdopen(descriptor, "rb")
        elif isinstance(location, zipfile.Path):
            try:
                member = location.root.getinfo(location.at)
            except KeyError:
                return None
            if member.file_size > _MAX_RECORD_BYTES:
                raise _invalid("The build record exceeds the 16 KiB size limit.")
            if member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise _invalid(
                    "ZIP build record compression must be stored or DEFLATE."
                )
            stream = location.open("rb")
        else:
            raise _invalid("The installed metadata location is unsupported.")
        with stream:
            if isinstance(location, Path) and not stat.S_ISREG(
                os.fstat(stream.fileno()).st_mode
            ):
                raise _invalid("The build record is not a regular file.")
            raw = stream.read(_MAX_RECORD_BYTES + 1)
    except FileNotFoundError as error:
        if isinstance(location, Path):
            try:
                location.lstat()
            except FileNotFoundError:
                if location.parent.is_dir():
                    return None
            except OSError as inspection_error:
                raise _invalid(
                    "The build record could not be inspected."
                ) from inspection_error
            raise _invalid(
                "The build record or its metadata location could not be read."
            ) from error
        return None
    except _READ_ERRORS as error:
        raise _invalid("The build record could not be read.") from error
    if len(raw) > _MAX_RECORD_BYTES:
        raise _invalid("The build record exceeds the 16 KiB size limit.")
    return raw


def _unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON keys rather than silently selecting the last value."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise _invalid("The build record contains duplicate fields.")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    """Reject non-JSON numeric constants accepted by Python's default decoder."""
    raise _invalid("The build record contains a non-JSON numeric value.")


def _diagnostic_text(value: object, field: str) -> str | None:
    """Accept a null or nonempty printable diagnostic string, never output controls."""
    if value is None:
        return None
    if not isinstance(value, str) or not value or not value.isprintable():
        raise _invalid(
            f"The {field} field must be null or a nonempty printable string."
        )
    return value


def _parse_record(raw: bytes, version: str) -> VersionInfo:
    """Validate schema 1 and kind-specific fields before constructing an identity.

    Release date/run/attempt/commit are required. Dev may omit nullable fields
    but cannot retain release identity. Duplicate/unknown fields, invalid JSON,
    unsupported schemas and inconsistent scalar values raise VersionInfoError.
    """
    try:
        record = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_reject_constant,
        )
    except (UnicodeError, ValueError, RecursionError) as error:
        raise _invalid("The build record is not valid UTF-8 JSON.") from error
    if not isinstance(record, dict):
        raise _invalid("The build record must be a JSON object.")
    schema = record.get("schema_version")
    if type(schema) is not int:
        raise _invalid("The schema_version field must be an integer.")
    if schema != 1:
        raise _invalid("The build record schema version is unsupported.")
    if record.keys() - _FIELDS:
        raise _invalid("The build record contains unsupported fields.")
    run_id = _diagnostic_text(record.get("run_id"), "run_id")
    kind = record.get("kind")
    if kind == "dev":
        if any(
            record.get(field) is not None
            for field in (
                "date",
                "run_number",
                "run_attempt",
                "source_commit",
            )
        ):
            raise _invalid("A development record must not contain release identity.")
        return VersionInfo(version, "dev", "dev", run_id=run_id)
    if kind != "release":
        raise _invalid("The kind field must be release or dev.")
    build_date = record.get("date")
    if not isinstance(build_date, str) or not re.fullmatch(r"[0-9]{8}", build_date):
        raise _invalid("A release date must use YYYYMMDD.")
    try:
        date(int(build_date[:4]), int(build_date[4:6]), int(build_date[6:]))
    except ValueError as error:
        raise _invalid("The release date is not a valid UTC calendar date.") from error
    run_number = record.get("run_number")
    run_attempt = record.get("run_attempt")
    for field, value in (("run_number", run_number), ("run_attempt", run_attempt)):
        if type(value) is not int or value <= 0:
            raise _invalid(f"The release {field} field must be a positive integer.")
    source_commit = record.get("source_commit")
    if not isinstance(source_commit, str) or not re.fullmatch(
        r"[0-9a-f]{40}", source_commit
    ):
        raise _invalid(
            "A release source_commit must be 40 lowercase hexadecimal characters."
        )
    return VersionInfo(
        version,
        f"release.{build_date}.{run_number}.{run_attempt}",
        "release",
        source_commit,
        run_id,
    )


def get_version_info() -> VersionInfo:
    """Return the installed version and validated originating build identity.

    Distribution selection follows ``importlib.metadata`` in this interpreter.
    The same selected distribution supplies both values, even when source imports
    come from another checkout. An absent record returns ``unknown`` with no
    commit; invalid/unreadable records never fall back to unknown.

    :returns: An immutable release, dev or unknown identity, read afresh each call.
    :raises VersionInfoError: Package metadata is unavailable, or the build
        record is unreadable, oversized, malformed or unsupported. ``str(error)``
        gives install/reinstall guidance; ``error.detail`` gives a safe reason.
    """
    try:
        distribution = metadata.distribution("regshape")
        version = distribution.metadata.get("Version")
    except (metadata.PackageNotFoundError, *_READ_ERRORS) as error:
        raise VersionInfoError(
            _UNAVAILABLE_METADATA, "The installed package version could not be read."
        ) from error
    if not isinstance(version, str) or not version.strip():
        raise VersionInfoError(
            _UNAVAILABLE_METADATA, "The installed package version is missing."
        )
    if not version.isprintable():
        raise _invalid("The installed package version contains output controls.")
    raw = _read_record(distribution)
    if raw is None:
        return VersionInfo(version, "unknown", "unknown")
    return _parse_record(raw, version)
