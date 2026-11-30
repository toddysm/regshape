"""Exercise installed identity, strict metadata failures and fresh-process isolation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile
from dataclasses import FrozenInstanceError, asdict
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

import pytest

from regshape.libs.errors import RegShapeError, VersionInfoError
from regshape.libs.version import get_version_info


def _release(**changes: object) -> dict[str, object]:
    """Return a synthetic complete release record with caller-specified mutations."""
    record: dict[str, object] = {
        "schema_version": 1,
        "kind": "release",
        "date": "20261127",
        "run_number": 142,
        "run_attempt": 2,
        "run_id": "987654321",
        "source_commit": "0123456789abcdef0123456789abcdef01234567",
    }
    record.update(changes)
    return record


def _installed(
    root: Path,
    raw: bytes | None,
    version: str | None = "9.8.7",
) -> metadata.PathDistribution:
    """Create actual local distribution metadata, intentionally without RECORD."""
    directory = root / "regshape-9.8.7.dist-info"
    directory.mkdir(parents=True)
    text = "Metadata-Version: 2.1\nName: regshape\n"
    if version is not None:
        text += f"Version: {version}\n"
    (directory / "METADATA").write_text(text, encoding="utf-8")
    if raw is not None:
        (directory / "regshape-build.json").write_bytes(raw)
    return metadata.PathDistribution(directory)


@pytest.mark.parametrize(
    "record,expected",
    [
        (
            _release(),
            {
                "version": "9.8.7",
                "build_number": "release.20261127.142.2",
                "build_kind": "release",
                "source_commit": "0123456789abcdef0123456789abcdef01234567",
                "run_id": "987654321",
            },
        ),
        (
            _release(date="20240229", run_id=None),
            {
                "version": "9.8.7",
                "build_number": "release.20240229.142.2",
                "build_kind": "release",
                "source_commit": "0123456789abcdef0123456789abcdef01234567",
                "run_id": None,
            },
        ),
        (
            {
                "schema_version": 1,
                "kind": "dev",
                "date": None,
                "run_number": None,
                "run_attempt": None,
                "source_commit": None,
                "run_id": None,
            },
            {
                "version": "9.8.7",
                "build_number": "dev",
                "build_kind": "dev",
                "source_commit": None,
                "run_id": None,
            },
        ),
        (
            {"schema_version": 1, "kind": "dev"},
            {
                "version": "9.8.7",
                "build_number": "dev",
                "build_kind": "dev",
                "source_commit": None,
                "run_id": None,
            },
        ),
        (
            None,
            {
                "version": "9.8.7",
                "build_number": "unknown",
                "build_kind": "unknown",
                "source_commit": None,
                "run_id": None,
            },
        ),
    ],
)
def test_installed_identity(
    tmp_path: Path,
    record: dict[str, object] | None,
    expected: dict[str, object],
) -> None:
    """Report each supported identity without requiring an installed file manifest."""
    raw = None if record is None else json.dumps(record).encode()
    distribution = _installed(tmp_path, raw)
    with patch.object(metadata, "distribution", return_value=distribution) as select:
        info = get_version_info()
    select.assert_called_once_with("regshape")
    assert asdict(info) == expected
    with pytest.raises(FrozenInstanceError):
        info.version = "changed"  # type: ignore[misc]


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("schema_version", "1"),
        ("schema_version", 1.0),
        ("schema_version", 2),
        ("schema_version", None),
        ("kind", "unknown"),
        ("kind", "RELEASE"),
        ("kind", None),
        ("kind", []),
        ("date", "20260229"),
        ("date", "20261131"),
        ("date", "00000101"),
        ("date", "2026-11-27"),
        ("date", "２０２６１１２７"),
        ("date", "20261127\n"),
        ("date", 20261127),
        ("date", None),
        ("run_number", 0),
        ("run_number", -1),
        ("run_number", True),
        ("run_number", 1.5),
        ("run_number", "142"),
        ("run_number", None),
        ("run_attempt", 0),
        ("run_attempt", -2),
        ("run_attempt", False),
        ("run_attempt", 2.0),
        ("run_attempt", "2"),
        ("run_attempt", None),
        ("source_commit", None),
        ("source_commit", "a" * 39),
        ("source_commit", "a" * 41),
        ("source_commit", "A" * 40),
        ("source_commit", "g" * 40),
        ("source_commit", "a" * 40 + "\n"),
        ("source_commit", 123),
        ("source_commit", ""),
        ("run_id", 123),
        ("run_id", ""),
        ("run_id", "1\n2"),
        ("run_id", "1\x1b[0m"),
        ("run_id", "1\u202e2"),
        ("version", "spoofed"),
    ],
)
def test_invalid_release_field(tmp_path: Path, field: str, value: object) -> None:
    """Reject type, schema, date, integer, commit and output-injection violations."""
    distribution = _installed(tmp_path, json.dumps(_release(**{field: value})).encode())
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError) as caught,
    ):
        get_version_info()
    assert isinstance(caught.value, RegShapeError)
    assert str(caught.value) == (
        "Invalid RegShape build metadata. Reinstall RegShape in this Python environment."
    )
    assert caught.value.detail


@pytest.mark.parametrize(
    "field",
    [
        "schema_version",
        "kind",
        "date",
        "run_number",
        "run_attempt",
        "source_commit",
    ],
)
def test_missing_release_field(tmp_path: Path, field: str) -> None:
    """A missing required release field is an explicit error, not unavailable identity."""
    record = _release()
    del record[field]
    distribution = _installed(tmp_path, json.dumps(record).encode())
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError),
    ):
        get_version_info()


@pytest.mark.parametrize(
    "field,value",
    [
        ("date", "20261127"),
        ("run_number", 1),
        ("run_attempt", 1),
        ("source_commit", "a" * 40),
        ("source_commit", False),
    ],
)
def test_dev_cannot_retain_release_identity(
    tmp_path: Path,
    field: str,
    value: object,
) -> None:
    """Reject development records containing any non-null release-only field."""
    record = {"schema_version": 1, "kind": "dev", field: value}
    distribution = _installed(tmp_path, json.dumps(record).encode())
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError, match="Invalid RegShape build metadata"),
    ):
        get_version_info()


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"{",
        b"[]",
        b"null",
        b"1",
        b"\xff",
        b'{"schema_version":1,"schema_version":1,"kind":"dev"}',
        b'{"schema_version":1,"kind":"dev","run_id":null,"run_id":"other"}',
        b'{"schema_version":1,"kind":"dev","run_id":NaN}',
        b'{"schema_version":1,"kind":"dev","run_id":Infinity}',
        b"[" * 2000 + b"]" * 2000,
    ],
)
def test_malformed_record(tmp_path: Path, raw: bytes) -> None:
    """Malformed, duplicate, nonstandard JSON and excessive nesting cannot succeed."""
    distribution = _installed(tmp_path, raw)
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError),
    ):
        get_version_info()


def test_record_size_boundary(tmp_path: Path) -> None:
    """Accept exactly 16 KiB of JSON and reject a record one byte over the limit."""
    raw = json.dumps(_release()).encode()
    record_path = tmp_path / "regshape-9.8.7.dist-info" / "regshape-build.json"
    distribution = _installed(tmp_path, raw + b" " * (16384 - len(raw)))
    with patch.object(metadata, "distribution", return_value=distribution):
        assert get_version_info().build_kind == "release"
        with record_path.open("ab") as stream:
            stream.write(b" ")
        with pytest.raises(VersionInfoError) as caught:
            get_version_info()
    assert "16 KiB" in caught.value.detail


@pytest.mark.parametrize("error", [PermissionError("denied"), OSError("read failure")])
def test_unreadable_existing_record(tmp_path: Path, error: OSError) -> None:
    """Preserve read failure causes rather than treating existing metadata as absent."""
    distribution = _installed(tmp_path, json.dumps(_release()).encode())
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        patch("regshape.libs.version.os.open", side_effect=error),
        pytest.raises(VersionInfoError) as caught,
    ):
        get_version_info()
    assert caught.value.__cause__ is error
    assert "could not be read" in caught.value.detail


def test_directory_record_is_invalid(tmp_path: Path) -> None:
    """An existing directory at the record name is not an absent build record."""
    distribution = _installed(tmp_path, None)
    (tmp_path / "regshape-9.8.7.dist-info" / "regshape-build.json").mkdir()
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError),
    ):
        get_version_info()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO safety is Unix-specific")
def test_fifo_record_is_rejected_without_waiting(tmp_path: Path) -> None:
    """A nonregular record must fail promptly, without waiting for a pipe writer."""
    _installed(tmp_path, None)
    os.mkfifo(tmp_path / "regshape-9.8.7.dist-info" / "regshape-build.json")
    script = (
        "import sys; from pathlib import Path; from importlib import metadata; "
        "from regshape.libs.version import get_version_info; "
        "from regshape.libs.errors import VersionInfoError; "
        "metadata.distribution=lambda name: metadata.PathDistribution(Path(sys.argv[1])); "
        "\ntry: get_version_info()\n"
        "except VersionInfoError as error: assert 'regular file' in error.detail\n"
        "else: raise AssertionError('FIFO reported an identity')"
    )
    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "regshape-9.8.7.dist-info")],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
        check=True,
        timeout=10,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("version", [None, "", "   "])
def test_missing_installed_version(tmp_path: Path, version: str | None) -> None:
    """An installed metadata directory without a usable version cannot report success."""
    distribution = _installed(tmp_path, None, version)
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError) as caught,
    ):
        get_version_info()
    assert str(caught.value) == (
        "RegShape package metadata is unavailable. Install RegShape in this Python environment."
    )


@pytest.mark.parametrize("version", ["9.8.7\x1b[0m", "9.8.7\u202e"])
def test_installed_version_cannot_inject_output(tmp_path: Path, version: str) -> None:
    """Reject installed version control characters before constructing caller output."""
    distribution = _installed(tmp_path, None, version)
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError) as caught,
    ):
        get_version_info()
    assert "output controls" in caught.value.detail


def test_missing_distribution() -> None:
    """Missing distribution selection preserves its cause and actionable guidance."""
    error = metadata.PackageNotFoundError("regshape")
    with (
        patch.object(metadata, "distribution", side_effect=error),
        pytest.raises(VersionInfoError) as caught,
    ):
        get_version_info()
    assert caught.value.__cause__ is error
    assert "Install RegShape in this Python environment." in str(caught.value)


@pytest.mark.skipif(
    os.name == "nt", reason="Creating symlinks may require Windows privileges"
)
def test_dangling_record_is_not_unknown(tmp_path: Path) -> None:
    """An existing broken record link must not masquerade as legacy absent metadata."""
    distribution = _installed(tmp_path, None)
    record = tmp_path / "regshape-9.8.7.dist-info" / "regshape-build.json"
    record.symlink_to(tmp_path / "missing.json")
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        pytest.raises(VersionInfoError),
    ):
        get_version_info()


def test_selected_distribution_owns_both_values(tmp_path: Path) -> None:
    """A competing install and checkout record cannot supply half of the identity."""
    first = _installed(tmp_path / "first", json.dumps(_release()).encode(), "9.8.7")
    _installed(tmp_path / "second", b'{"schema_version":1,"kind":"dev"}', "8.7.6")
    (tmp_path / "regshape-build.json").write_text('{"kind":"dev"}', encoding="utf-8")
    with (
        patch.object(metadata, "distribution", return_value=first) as select,
        patch.object(metadata, "version", side_effect=AssertionError("mixed lookup")),
    ):
        info = get_version_info()
    assert (info.version, info.build_number) == ("9.8.7", "release.20261127.142.2")
    select.assert_called_once_with("regshape")


@pytest.mark.parametrize(
    "member_kind",
    [
        "plain",
        "encrypted",
        "unsupported",
        "bad-deflate",
        "bad-lzma",
        "bad-crc",
    ],
)
@pytest.mark.parametrize("filename", ["METADATA", "regshape-build.json"])
def test_zip_distribution(tmp_path: Path, member_kind: str, filename: str) -> None:
    """Read local ZIP identity or normalize encrypted/unsupported/corrupt member failures."""
    archive_path = tmp_path / "installed.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            "regshape-9.8.7.dist-info/METADATA", "Name: regshape\nVersion: 9.8.7\n"
        )
        archive.writestr(
            "regshape-9.8.7.dist-info/regshape-build.json", json.dumps(_release())
        )
    with zipfile.ZipFile(archive_path) as archive:
        member = archive.getinfo(f"regshape-9.8.7.dist-info/{filename}")
        if member_kind == "encrypted":
            member.flag_bits |= 1
        elif member_kind == "unsupported":
            member.compress_type = 999
        elif member_kind == "bad-deflate":
            member.compress_type = zipfile.ZIP_DEFLATED
        elif member_kind == "bad-lzma":
            member.compress_type = zipfile.ZIP_LZMA
        elif member_kind == "bad-crc":
            member.CRC ^= 1
        distribution = metadata.PathDistribution(
            zipfile.Path(archive, "regshape-9.8.7.dist-info/")
        )
        with patch.object(metadata, "distribution", return_value=distribution):
            if member_kind == "plain":
                assert get_version_info().build_number == "release.20261127.142.2"
            else:
                with pytest.raises(VersionInfoError) as caught:
                    get_version_info()
                if filename == "METADATA":
                    assert "Install RegShape" in str(caught.value)
                else:
                    assert "Reinstall RegShape" in str(caught.value)
                if filename == "regshape-build.json" and member_kind in (
                    "unsupported",
                    "bad-lzma",
                ):
                    assert "compression" in caught.value.detail
                else:
                    assert caught.value.__cause__ is not None


@pytest.mark.parametrize(
    "compression",
    [
        zipfile.ZIP_STORED,
        zipfile.ZIP_DEFLATED,
        zipfile.ZIP_BZIP2,
        zipfile.ZIP_LZMA,
    ],
)
@pytest.mark.parametrize("forged_size", [False, True])
def test_archive_limits_before_decompression(
    tmp_path: Path,
    compression: int,
    forged_size: bool,
) -> None:
    """Reject oversized headers and unsafe codecs before opening build-record payloads.

    Forged small headers remain bounded for stored/DEFLATE reads and cannot
    enable BZIP2/LZMA's internally unbounded decompression.
    """
    archive_path = tmp_path / "oversized.zip"
    filename = "regshape-9.8.7.dist-info/regshape-build.json"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            "regshape-9.8.7.dist-info/METADATA",
            "Name: regshape\nVersion: 9.8.7\n",
        )
        archive.writestr(
            filename,
            json.dumps(_release()).encode() + b" " * 16385,
            compress_type=compression,
        )
    with zipfile.ZipFile(archive_path) as archive:
        if forged_size:
            archive.getinfo(filename).file_size = 100
        distribution = metadata.PathDistribution(
            zipfile.Path(archive, "regshape-9.8.7.dist-info/"),
        )
        with (
            patch.object(metadata, "distribution", return_value=distribution),
            patch.object(archive, "open", wraps=archive.open) as opener,
            pytest.raises(VersionInfoError) as caught,
        ):
            get_version_info()
        if not forged_size:
            assert "16 KiB" in caught.value.detail
        if not forged_size or compression in (zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA):
            assert all(call.args[0] != filename for call in opener.call_args_list)


@pytest.mark.parametrize(
    "record,build,kind,commit,run_id",
    [
        (
            _release(),
            "release.20261127.142.2",
            "release",
            "0123456789abcdef0123456789abcdef01234567",
            "987654321",
        ),
        ({"schema_version": 1, "kind": "dev"}, "dev", "dev", None, None),
        (None, "unknown", "unknown", None, None),
    ],
)
def test_fresh_process_isolation_and_runtime_environment(
    tmp_path: Path,
    record: dict[str, object] | None,
    build: str,
    kind: str,
    commit: str | None,
    run_id: str | None,
) -> None:
    """Prove lazy CLI-free imports and local reporting unaffected by changed build inputs."""
    _installed(tmp_path, None if record is None else json.dumps(record).encode())
    script = '''
import importlib.abc, json, os, socket, subprocess, sys
from dataclasses import asdict
from importlib import metadata
sys.path.insert(0, sys.argv[1])
original_selection = metadata.distribution
selections = []

def forbidden(*args, **kwargs):
    """Fail on a runtime side effect or build-environment lookup."""
    raise AssertionError("identity reporting attempted a prohibited side effect")

def selected(name):
    """Count selections to ensure imports do not eagerly resolve identity."""
    selections.append(name)
    return original_selection(name)

class NoAdapters(importlib.abc.MetaPathFinder):
    """Reject imports of command adapters and credential/transport/daemon code."""
    def find_spec(self, fullname, path=None, target=None):
        """Fail if reporting tries to import an unrelated operational dependency."""
        if fullname.split(".")[0] == "click" or any(
            fullname == prefix or fullname.startswith(prefix + ".")
            for prefix in ("regshape.cli", "regshape.libs.auth",
                           "regshape.libs.transport", "regshape.libs.docker")
        ):
            forbidden()

class NoBuildEnvironment(dict):
    """Make reads of runtime build inputs fail without blocking local metadata I/O."""
    def __getitem__(self, key):
        """Reject build-input indexing while allowing ordinary environment access."""
        if key == "CI" or key.startswith(("GITHUB_", "REGSHAPE_BUILD")):
            forbidden()
        return super().__getitem__(key)
    def get(self, key, default=None):
        """Reject build-input get calls, including those with defaults."""
        if key == "CI" or key.startswith(("GITHUB_", "REGSHAPE_BUILD")):
            forbidden()
        return super().get(key, default)

sys.meta_path.insert(0, NoAdapters())
metadata.distribution = selected
os.getenv = forbidden
socket.create_connection = forbidden
socket.socket.connect = forbidden
subprocess.Popen = forbidden
import regshape
import regshape.libs
from regshape.libs.version import get_version_info
assert selections == []
assert not any(name == "click" or name.startswith("regshape.cli") for name in sys.modules)
os.environ = NoBuildEnvironment(os.environ)
os.environ.update(GITHUB_RUN_NUMBER="999", GITHUB_RUN_ATTEMPT="99",
                  GITHUB_SHA="f" * 40, REGSHAPE_BUILD_KIND="release", CI="true")
first = asdict(get_version_info())
os.environ.update(GITHUB_RUN_NUMBER="1", GITHUB_RUN_ATTEMPT="1",
                  GITHUB_SHA="e" * 40, REGSHAPE_BUILD_KIND="dev", CI="false")
second = asdict(get_version_info())
assert selections == ["regshape", "regshape"]
assert first == second
print(json.dumps(first))
'''
    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
        check=True,
        timeout=15,
        capture_output=True,
        text=True,
    )
    assert json.loads(completed.stdout) == {
        "version": "9.8.7",
        "build_number": build,
        "build_kind": kind,
        "source_commit": commit,
        "run_id": run_id,
    }
