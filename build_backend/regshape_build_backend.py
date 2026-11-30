"""Setuptools-backed PEP 517/660 hooks preserving frozen RegShape build identity.

Ordinary builds run in private source/output staging. Editable wheels target the
real checkout, but generated identity is written only into output metadata. The
shared, dependency-free schema validator is loaded by path so an installed older
RegShape cannot supply the build's validation rules.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import os
import re
import runpy
import shutil
import tarfile
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from email.parser import BytesParser
from pathlib import Path

from setuptools import build_meta as _setuptools
from setuptools.config.pyprojecttoml import read_configuration

_ROOT = Path(__file__).resolve().parent.parent
_RECORD = "regshape-build.json"
_MARKER = "regshape-sdist.json"
_STAGE_PREFIX = ".regshape-build-"
_SCHEMA = runpy.run_path(str(_ROOT / "src/regshape/_build_metadata.py"))
_VALIDATE = _SCHEMA["validate_record"]
_MAX_RECORD_BYTES: int = _SCHEMA["MAX_RECORD_BYTES"]
_DEV = b'{"schema_version":1,"kind":"dev","date":null,"run_number":null,"run_attempt":null,"run_id":null,"source_commit":null}\n'


class BuildMetadataError(ValueError):
    """A source bundle, release input or prepared metadata is invalid/conflicting."""


def _validate_record(raw: bytes) -> bytes:
    """Return original bytes after shared validation, or raise a build-time error."""
    try:
        _VALIDATE(raw)
    except ValueError as error:
        raise BuildMetadataError(str(error)) from error
    return raw


def _json(raw: bytes) -> dict[str, object]:
    """Read an unambiguous JSON object for the archive marker, rejecting duplicates."""
    marker = json.loads(raw)
    if not isinstance(marker, dict):
        raise BuildMetadataError("The source marker must be a JSON object.")
    # Comparing a reparse with marker would hide duplicate keys with equal values.
    decoded = json.loads(raw, object_pairs_hook=list)
    if len({key for key, _ in decoded}) != len(decoded):
        raise BuildMetadataError("The source marker contains duplicate fields.")
    return marker


def _read(path: Path, limit: int | None = _MAX_RECORD_BYTES) -> bytes:
    """Read regular metadata, bounded for identity records and unbounded when None.

    Missing, unreadable, nonregular or explicitly oversized inputs fail.
    Opaque/package metadata has no record-specific size restriction.
    """
    if not path.is_file() or path.is_symlink():
        raise BuildMetadataError(f"Missing or nonregular build metadata: {path.name}.")
    with path.open("rb") as stream:
        raw = stream.read() if limit is None else stream.read(limit + 1)
    if limit is not None and len(raw) > limit:
        raise BuildMetadataError(f"Build metadata exceeds its size limit: {path.name}.")
    return raw


def _project_version() -> str:
    """Return the version setuptools reads from this project's static configuration."""
    config = read_configuration(str(_ROOT / "pyproject.toml"), expand=False)
    return str(config["project"]["version"])


def _check_package(raw: bytes, version: str) -> None:
    """Require one RegShape Name/Version matching setuptools' configured version."""
    message = BytesParser().parsebytes(raw)
    names = message.get_all("Name", [])
    if (
        len(names) != 1
        or names[0].lower() != "regshape"
        or message.get_all("Version") != [version]
        or len(message.get_all("Metadata-Version", [])) != 1
        or message.defects
    ):
        raise BuildMetadataError("RegShape package/version metadata is inconsistent.")


def _frozen_record(version: str) -> bytes | None:
    """Validate the exact source bundle format, irrespective of Git availability.

    Neither generated file means fresh source. Partial bundles, unsupported
    markers/digests, missing backend and mismatched PKG-INFO fail explicitly.
    A copied valid bundle is frozen input, not attested source provenance.
    """
    record_path, marker_path = _ROOT / _RECORD, _ROOT / _MARKER
    if not os.path.lexists(record_path) and not os.path.lexists(marker_path):
        return None
    raw = _validate_record(_read(record_path))
    try:
        marker = _json(_read(marker_path))
    except (UnicodeError, ValueError, RecursionError) as error:
        raise BuildMetadataError("Invalid RegShape source archive marker.") from error
    if marker != {
        "format": "regshape-sdist-v1",
        "build_record_sha256": hashlib.sha256(raw).hexdigest(),
    }:
        raise BuildMetadataError(
            "Unsupported source archive marker or build-record digest."
        )
    _check_package(_read(_ROOT / "PKG-INFO", None), version)
    _read(_ROOT / "build_backend/regshape_build_backend.py", None)
    return raw


def _fresh_record() -> bytes:
    """Use only explicitly opted-in, fully captured release inputs; never a clock/Git.

    REGSHAPE_BUILD_KIND=release opts in. DATE, RUN_NUMBER, RUN_ATTEMPT and
    SOURCE_COMMIT use the REGSHAPE_BUILD_ prefix; RUN_ID is optional. Generic
    CI/GITHUB variables alone have no effect. Invalid opted-in values fail.
    """
    kind = os.environ.get("REGSHAPE_BUILD_KIND")
    if kind is None or kind == "dev":
        return _DEV
    if kind != "release":
        raise BuildMetadataError("REGSHAPE_BUILD_KIND must be release or dev.")
    numbers: dict[str, int] = {}
    for field in ("run_number", "run_attempt"):
        value = os.environ.get(f"REGSHAPE_BUILD_{field.upper()}", "")
        if not re.fullmatch(r"[1-9][0-9]*", value):
            raise BuildMetadataError(
                f"Release {field} must be a positive decimal integer."
            )
        numbers[field] = int(value)
    raw = (
        json.dumps(
            {
                "schema_version": 1,
                "kind": "release",
                "date": os.environ.get("REGSHAPE_BUILD_DATE"),
                **numbers,
                "run_id": os.environ.get("REGSHAPE_BUILD_RUN_ID"),
                "source_commit": os.environ.get("REGSHAPE_BUILD_SOURCE_COMMIT"),
            },
            separators=(",", ":"),
        ).encode()
        + b"\n"
    )
    return _validate_record(raw)


def _prepared(directory: str, version: str) -> dict[str, bytes]:
    """Read supplied .dist-info (or its parent), validating package and build record.

    Unknown metadata files, including nested files, are preserved byte-for-byte.
    RECORD is regenerated for the final wheel. Missing/ambiguous inputs fail.
    """
    path = Path(directory).resolve()
    if not path.name.endswith(".dist-info"):
        candidates = list(path.glob("*.dist-info"))
        if len(candidates) != 1:
            raise BuildMetadataError(
                "Expected exactly one prepared .dist-info directory."
            )
        path = candidates[0]
    files = {
        item.relative_to(path).as_posix(): (
            _read(item) if item == path / _RECORD else _read(item, None)
        )
        for item in path.rglob("*")
        if not item.is_dir()
    }
    if "METADATA" not in files or _RECORD not in files:
        raise BuildMetadataError(
            "Prepared metadata is missing METADATA or build record."
        )
    _check_package(files["METADATA"], version)
    _validate_record(files[_RECORD])
    return files


def _select(
    version: str,
    metadata_directory: str | None,
    editable: bool,
) -> tuple[bytes, dict[str, bytes] | None]:
    """Prefer prepared bytes, then frozen source, then fresh inputs; editables are dev.

    Prepared/source conflicts fail. Environment inputs are not reconsidered once
    metadata has been prepared. Editable preparation discards inherited release
    identity, and final editable construction rejects non-dev prepared records.
    """
    frozen = _frozen_record(version)
    prepared = _prepared(metadata_directory, version) if metadata_directory else None
    if prepared is not None:
        raw = prepared[_RECORD]
        if editable:
            if _VALIDATE(raw)["kind"] != "dev":
                raise BuildMetadataError(
                    "Editable prepared metadata must use dev identity."
                )
        elif frozen is not None and frozen != raw:
            raise BuildMetadataError(
                "Prepared and frozen source build records conflict."
            )
        return raw, prepared
    return (
        _DEV if editable else frozen if frozen is not None else _fresh_record()
    ), None


@contextmanager
def _staged_source() -> Iterator[Path]:
    """Stage ordinary builds without copying live stages under an in-tree TMPDIR.

    The .regshape-build-* namespace is reserved in the chosen temporary parent,
    so overlapping builds exclude each other's stages before copying starts.
    The caller's cwd is restored on failure; temporary sources/outputs are removed.
    """
    original = Path.cwd()
    with tempfile.TemporaryDirectory(prefix=_STAGE_PREFIX) as directory:
        temporary = Path(directory).resolve()
        stage = temporary / "source"
        ignore_generated = shutil.ignore_patterns(
            ".git",
            ".venv",
            "venv",
            "__pycache__",
            ".pytest_cache",
            ".mypy_cache",
            ".ruff_cache",
            "build",
            "dist",
            "*.egg-info",
        )

        def ignore(source_directory: str, names: list[str]) -> set[str]:
            """Exclude generated files and all reserved sibling stages in the temp parent."""
            excluded = set(ignore_generated(source_directory, names))
            if Path(source_directory).resolve() == temporary.parent:
                excluded.update(
                    name for name in names if name.startswith(_STAGE_PREFIX)
                )
            return excluded

        shutil.copytree(
            _ROOT,
            stage,
            ignore=ignore,
        )
        try:
            os.chdir(stage)
            yield Path(directory)
        finally:
            os.chdir(original)


def _stamp_wheel(
    wheel: Path,
    raw: bytes,
    prepared: dict[str, bytes] | None,
    version: str,
) -> None:
    """Stamp a private wheel, preserving carried ZIP attributes and rebuilding RECORD.

    New entries and regenerated RECORD use WHEEL's timestamp/compression and
    regular-file mode 0644, retaining setuptools' SOURCE_DATE_EPOCH handling.
    """
    target = wheel.with_suffix(".stamped")
    with (
        zipfile.ZipFile(wheel) as source,
        zipfile.ZipFile(
            target,
            "w",
            compression=zipfile.ZIP_DEFLATED,
        ) as output,
    ):
        names = source.namelist()
        roots = {name.split("/")[0] for name in names if ".dist-info/" in name}
        if len(roots) != 1 or len(names) != len(set(names)):
            raise BuildMetadataError(
                "Expected one unambiguous wheel metadata directory."
            )
        root = roots.pop()
        _check_package(source.read(f"{root}/METADATA"), version)
        wheel_info = source.getinfo(f"{root}/WHEEL")
        files = {
            name: source.read(name)
            for name in names
            if not name.startswith(root + "/")
            or prepared is None
            or name == f"{root}/WHEEL"
        }
        if prepared is not None:
            files.update({f"{root}/{name}": data for name, data in prepared.items()})
        files[f"{root}/{_RECORD}"] = raw
        record_name = f"{root}/RECORD"
        files.pop(record_name, None)

        def entry_info(name: str) -> zipfile.ZipInfo:
            """Retain carried entry attributes; give generated metadata stable defaults."""
            if name in names and name not in (f"{root}/{_RECORD}", record_name):
                return source.getinfo(name)
            info = zipfile.ZipInfo(name, date_time=wheel_info.date_time)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = wheel_info.compress_type
            return info

        output.comment = source.comment
        rows = []
        for name, data in files.items():
            output.writestr(entry_info(name), data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(
                b"="
            )
            rows.append((name, "sha256=" + digest.decode("ascii"), str(len(data))))
        rows.append((record_name, "", ""))
        record = io.StringIO(newline="")
        csv.writer(record, lineterminator="\n").writerows(rows)
        output.writestr(entry_info(record_name), record.getvalue())
    target.replace(wheel)


def _stamp_sdist(archive: Path, raw: bytes, version: str) -> None:
    """Rewrite a private sdist with frozen paths and source-file inventory.

    Missing required archive members raise BuildMetadataError, not raw KeyError.
    """
    target = archive.with_suffix(".stamped")
    with (
        tarfile.open(archive, "r:gz") as source,
        tarfile.open(target, "w:gz") as output,
    ):
        members = source.getmembers()
        roots = {item.name.split("/")[0] for item in members}
        if len(roots) != 1:
            raise BuildMetadataError("Expected one source archive root.")
        root = roots.pop()
        try:
            pkg_info = source.extractfile(f"{root}/PKG-INFO")
        except KeyError as error:
            raise BuildMetadataError("Source archive lacks root PKG-INFO.") from error
        if pkg_info is None:
            raise BuildMetadataError("Source archive lacks root PKG-INFO.")
        _check_package(pkg_info.read(), version)
        try:
            source.getmember(f"{root}/build_backend/regshape_build_backend.py")
        except KeyError as error:
            raise BuildMetadataError(
                "Source archive lacks the build backend."
            ) from error
        inventories = [
            item.name for item in members if item.name.endswith(".egg-info/SOURCES.txt")
        ]
        if len(inventories) != 1:
            raise BuildMetadataError("Expected one source-file inventory.")
        inventory = source.extractfile(inventories[0])
        if inventory is None:
            raise BuildMetadataError("Source-file inventory is not a regular file.")
        paths = set(inventory.read().decode("utf-8").splitlines()) | {_RECORD, _MARKER}
        additions = {
            f"{root}/{_RECORD}": raw,
            f"{root}/{_MARKER}": json.dumps(
                {
                    "format": "regshape-sdist-v1",
                    "build_record_sha256": hashlib.sha256(raw).hexdigest(),
                },
                separators=(",", ":"),
            ).encode()
            + b"\n",
            inventories[0]: ("\n".join(sorted(paths)) + "\n").encode(),
        }
        for item in members:
            if item.name not in additions:
                output.addfile(
                    item, source.extractfile(item) if item.isfile() else None
                )
        for name, data in additions.items():
            item = tarfile.TarInfo(name)
            item.size, item.mode = len(data), 0o644
            output.addfile(item, io.BytesIO(data))
    target.replace(archive)


def build_sdist(sdist_directory: str, config_settings: dict | None = None) -> str:
    """Build a standard named sdist with a validated frozen record in private staging."""
    destination = Path(sdist_directory).resolve()
    version = _project_version()
    raw, _ = _select(version, None, False)
    with _staged_source() as stage:
        name = _setuptools.build_sdist(str(stage / "out"), config_settings)
        archive = stage / "out" / name
        _stamp_sdist(archive, raw, version)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive, destination / name)
    return name


def _prepare(
    metadata_directory: str, config_settings: dict | None, editable: bool
) -> str:
    """Delegate metadata preparation privately, returning its stamped .dist-info name."""
    destination = Path(metadata_directory).resolve()
    version = _project_version()
    raw, _ = _select(version, None, editable)
    hook = (
        _setuptools.prepare_metadata_for_build_editable
        if editable
        else _setuptools.prepare_metadata_for_build_wheel
    )
    with _staged_source() as stage:
        output = stage / "metadata"
        output.mkdir()
        name = hook(str(output), config_settings)
        _check_package(_read(output / name / "METADATA", None), version)
        (output / name / _RECORD).write_bytes(raw)
        destination.mkdir(parents=True, exist_ok=True)
        shutil.copytree(output / name, destination / name)
    return name


def prepare_metadata_for_build_wheel(
    metadata_directory: str,
    config_settings: dict | None = None,
) -> str:
    """Prepare wheel metadata, adding its selected identity without touching source."""
    return _prepare(metadata_directory, config_settings, False)


def prepare_metadata_for_build_editable(
    metadata_directory: str,
    config_settings: dict | None = None,
) -> str:
    """Prepare editable metadata with dev/null identity, ignoring release environment."""
    return _prepare(metadata_directory, config_settings, True)


def _build(
    wheel_directory: str,
    config_settings: dict | None,
    metadata_directory: str | None,
    editable: bool,
) -> str:
    """Construct a private wheel, preserve prepared files and publish only valid output."""
    destination = Path(wheel_directory).resolve()
    metadata_directory = (
        str(Path(metadata_directory).resolve()) if metadata_directory else None
    )
    version = _project_version()
    raw, prepared = _select(version, metadata_directory, editable)
    if editable:
        # Setuptools must encode the real checkout, not a short-lived source copy.
        with tempfile.TemporaryDirectory(prefix="regshape-editable-") as directory:
            name = _setuptools.build_editable(
                directory, config_settings, metadata_directory
            )
            wheel = Path(directory) / name
            _stamp_wheel(wheel, raw, prepared, version)
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wheel, destination / name)
    else:
        with _staged_source() as stage:
            name = _setuptools.build_wheel(
                str(stage / "out"), config_settings, metadata_directory
            )
            wheel = stage / "out" / name
            _stamp_wheel(wheel, raw, prepared, version)
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(wheel, destination / name)
    return name


def build_wheel(
    wheel_directory: str,
    config_settings: dict | None = None,
    metadata_directory: str | None = None,
) -> str:
    """Build a wheel, retaining supplied prepared metadata or the frozen source record."""
    return _build(wheel_directory, config_settings, metadata_directory, False)


def build_editable(
    wheel_directory: str,
    config_settings: dict | None = None,
    metadata_directory: str | None = None,
) -> str:
    """Build an editable wheel pointing at real source, always with dev/null identity."""
    return _build(wheel_directory, config_settings, metadata_directory, True)


def get_requires_for_build_sdist(config_settings: dict | None = None) -> list[str]:
    """Delegate dependency discovery without selecting or stamping build identity."""
    return _setuptools.get_requires_for_build_sdist(config_settings)


def get_requires_for_build_wheel(config_settings: dict | None = None) -> list[str]:
    """Delegate wheel dependency discovery without selecting build identity."""
    return _setuptools.get_requires_for_build_wheel(config_settings)


def get_requires_for_build_editable(config_settings: dict | None = None) -> list[str]:
    """Delegate editable dependency discovery without selecting build identity."""
    return _setuptools.get_requires_for_build_editable(config_settings)
