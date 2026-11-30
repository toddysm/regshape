"""Verify build identity selection and real isolated packaging/install lifecycles.

All archives, generated metadata and installations live in pytest temporary
paths. Build isolation downloads only the declared backend dependencies.
"""

from __future__ import annotations

import base64
import csv
import hashlib
import importlib.util
import io
import json
import multiprocessing
import os
import shutil
import subprocess
import sys
import tarfile
import venv
import zipfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from multiprocessing.synchronize import Barrier
from pathlib import Path
from types import ModuleType

import pytest
from build import BuildBackendException, ProjectBuilder
from build.env import DefaultIsolatedEnv

_ROOT = Path(__file__).resolve().parents[3]
_RELEASE = {
    "schema_version": 1,
    "kind": "release",
    "date": "20261127",
    "run_number": 142,
    "run_attempt": 2,
    "run_id": "987654321",
    "source_commit": "0123456789abcdef0123456789abcdef01234567",
}
_INPUTS = {
    "REGSHAPE_BUILD_KIND": "release",
    **{
        f"REGSHAPE_BUILD_{key.upper()}": str(value)
        for key, value in _RELEASE.items()
        if key not in ("schema_version", "kind")
    },
}


def _environment(**inputs: str) -> dict[str, str]:
    """Keep process/tool paths but discard inherited build/CI/Python identity inputs."""
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("REGSHAPE_BUILD_", "GITHUB_", "PYTHON")) and key != "CI"
    }
    return {**environment, **inputs}


def _run(arguments: list[str], cwd: Path, inputs: dict[str, str] | None = None) -> str:
    """Run bounded build/install commands, retaining combined diagnostics on failure."""
    result = subprocess.run(
        arguments,
        check=False,
        cwd=cwd,
        env=_environment(**(inputs or {})),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=180,
    )
    assert result.returncode == 0, result.stdout
    return result.stdout


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """Copy real package inputs into a clean, synthetic Git checkout."""
    root = tmp_path / "source"
    root.mkdir()
    for name in ("pyproject.toml", "MANIFEST.in", "README.md", "LICENSE"):
        shutil.copy2(_ROOT / name, root / name)
    shutil.copytree(
        _ROOT / "build_backend",
        root / "build_backend",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copytree(
        _ROOT / "src/regshape",
        root / "src/regshape",
        ignore=shutil.ignore_patterns("tests", "__pycache__"),
    )
    _run(["git", "init", "-q"], root)
    _run(["git", "add", "."], root)
    return root


def _load_backend(source: Path) -> ModuleType:
    """Load the copied backend without relying on process import search order."""
    spec = importlib.util.spec_from_file_location(
        "regshape_build_backend",
        source / "build_backend/regshape_build_backend.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def backend(source: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import the copied backend directly and clear identity-related environment."""
    module = _load_backend(source)
    monkeypatch.chdir(source)
    for key in os.environ:
        if key.startswith(("REGSHAPE_BUILD_", "GITHUB_")) or key == "CI":
            monkeypatch.delenv(key)
    return module


def _bundle(source: Path, record: dict[str, object] | None = None) -> bytes:
    """Write a complete synthetic frozen bundle, intentionally without provenance."""
    raw = json.dumps(record or _RELEASE, indent=2).encode() + b"\n"
    (source / "regshape-build.json").write_bytes(raw)
    (source / "regshape-sdist.json").write_text(
        json.dumps(
            {
                "format": "regshape-sdist-v1",
                "build_record_sha256": hashlib.sha256(raw).hexdigest(),
            }
        ),
        encoding="utf-8",
    )
    (source / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: regshape\nVersion: 0.1.1\n",
        encoding="utf-8",
    )
    return raw


def _prepare_fixture(source: Path, raw: bytes) -> Path:
    """Create prepared metadata with a nested custom field that must survive a wheel."""
    directory = source.parent / "prepared/regshape-0.1.1.dist-info"
    directory.mkdir(parents=True)
    (directory / "METADATA").write_bytes(
        b"Metadata-Version: 2.1\nName: regshape\nVersion: 0.1.1\n",
    )
    (directory / "WHEEL").write_bytes(
        b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    )
    (directory / "regshape-build.json").write_bytes(raw)
    (directory / "custom").mkdir()
    (directory / "custom/opaque").write_bytes(b"retain\x00exact bytes\r\n")
    return directory


def test_fresh_identity_requires_explicit_opt_in(
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generic CI/GitHub values cannot manufacture release identity."""
    for key, value in {
        "CI": "true",
        "GITHUB_SHA": "f" * 40,
        "GITHUB_RUN_NUMBER": "999",
        **_INPUTS,
    }.items():
        if key != "REGSHAPE_BUILD_KIND":
            monkeypatch.setenv(key, value)
    assert json.loads(backend._fresh_record())["kind"] == "dev"
    monkeypatch.setenv("REGSHAPE_BUILD_KIND", "release")
    assert json.loads(backend._fresh_record()) == _RELEASE


@pytest.mark.parametrize(
    "key,value",
    [
        ("REGSHAPE_BUILD_KIND", "other"),
        ("REGSHAPE_BUILD_DATE", None),
        ("REGSHAPE_BUILD_DATE", "20260229"),
        ("REGSHAPE_BUILD_RUN_NUMBER", None),
        ("REGSHAPE_BUILD_RUN_NUMBER", "0"),
        ("REGSHAPE_BUILD_RUN_ATTEMPT", "-1"),
        ("REGSHAPE_BUILD_RUN_ATTEMPT", "1.5"),
        ("REGSHAPE_BUILD_SOURCE_COMMIT", None),
        ("REGSHAPE_BUILD_SOURCE_COMMIT", "abc1234"),
        ("REGSHAPE_BUILD_SOURCE_COMMIT", "F" * 40),
        ("REGSHAPE_BUILD_RUN_ID", "bad\nvalue"),
    ],
)
def test_invalid_release_inputs_fail(
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    value: str | None,
) -> None:
    """Explicit release opt-in cannot fall back to dev for missing/invalid fields."""
    for name, item in _INPUTS.items():
        monkeypatch.setenv(name, item)
    if value is None:
        monkeypatch.delenv(key)
    else:
        monkeypatch.setenv(key, value)
    with pytest.raises(backend.BuildMetadataError):
        backend._fresh_record()


def test_frozen_and_prepared_precedence(
    source: Path,
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Frozen/prepared exact bytes survive a downstream environment and Git checkout."""
    raw = _bundle(source)
    monkeypatch.setenv("REGSHAPE_BUILD_KIND", "release")
    monkeypatch.setenv("REGSHAPE_BUILD_SOURCE_COMMIT", "e" * 40)
    assert backend._select("0.1.1", None, False) == (raw, None)
    prepared = _prepare_fixture(source, raw)
    assert backend._select("0.1.1", str(prepared.parent), False)[0] == raw
    (prepared / "regshape-build.json").write_bytes(backend._DEV)
    with pytest.raises(backend.BuildMetadataError, match="conflict"):
        backend._select("0.1.1", str(prepared), False)


@pytest.mark.parametrize(
    "mutation",
    [
        "record-only",
        "marker-only",
        "digest",
        "format",
        "name",
        "version",
        "duplicate-name",
        "duplicate-marker",
        "backend",
        "record-schema",
        "oversized",
    ],
)
def test_invalid_frozen_bundles_fail(
    source: Path,
    backend: ModuleType,
    mutation: str,
) -> None:
    """Partial/invalid source bundles fail rather than being stamped as fresh builds."""
    _bundle(source)
    if mutation == "record-only":
        (source / "regshape-sdist.json").unlink()
    elif mutation == "marker-only":
        (source / "regshape-build.json").unlink()
    elif mutation in ("digest", "format"):
        path = source / "regshape-sdist.json"
        marker = json.loads(path.read_bytes())
        marker["format" if mutation == "format" else "build_record_sha256"] = "invalid"
        path.write_text(json.dumps(marker), encoding="utf-8")
    elif mutation in ("name", "version", "duplicate-name"):
        path = source / "PKG-INFO"
        text = path.read_text(encoding="utf-8")
        text = (
            text.replace("regshape", "another")
            if mutation == "name"
            else (
                text.replace("0.1.1", "9.9.9")
                if mutation == "version"
                else text + "Name: regshape\n"
            )
        )
        path.write_text(text, encoding="utf-8")
    elif mutation == "duplicate-marker":
        (source / "regshape-sdist.json").write_text(
            '{"format":"regshape-sdist-v1","format":"regshape-sdist-v1"}',
            encoding="utf-8",
        )
    elif mutation == "backend":
        (source / "build_backend/regshape_build_backend.py").unlink()
    elif mutation == "record-schema":
        _bundle(source, {**_RELEASE, "schema_version": 2})
    else:
        (source / "regshape-build.json").write_bytes(b" " * (16 * 1024 + 1))
    with pytest.raises(backend.BuildMetadataError):
        backend._select("0.1.1", None, False)


def test_prepared_identity_and_editable_boundary(
    source: Path,
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prepared wheel identity ignores new inputs; editable identity must remain dev."""
    raw = json.dumps(_RELEASE).encode()
    prepared = _prepare_fixture(source, raw)
    monkeypatch.setenv("REGSHAPE_BUILD_KIND", "invalid")
    assert backend._select("0.1.1", str(prepared), False)[0] == raw
    with pytest.raises(backend.BuildMetadataError, match="dev identity"):
        backend._select("0.1.1", str(prepared), True)
    _bundle(source)
    assert json.loads(backend._select("0.1.1", None, True)[0])["source_commit"] is None


@pytest.mark.parametrize("missing", ["METADATA", "regshape-build.json"])
def test_incomplete_prepared_metadata_fails(
    source: Path,
    backend: ModuleType,
    missing: str,
) -> None:
    """Supplied incomplete metadata cannot silently be replaced by regenerated files."""
    prepared = _prepare_fixture(source, backend._DEV)
    (prepared / missing).unlink()
    with pytest.raises(backend.BuildMetadataError, match="missing"):
        backend._select("0.1.1", str(prepared), False)


@pytest.mark.parametrize("name", ["METADATA", "custom/large-sbom"])
def test_large_prepared_metadata_is_preserved(
    source: Path,
    backend: ModuleType,
    name: str,
) -> None:
    """Valid package descriptions and opaque prepared files have no 1 MiB size cap."""
    prepared = _prepare_fixture(source, backend._DEV)
    path = prepared / name
    content = (path.read_bytes() + b"\n\n" if path.exists() else b"") + b"x" * (
        1024 * 1024 + 1
    )
    path.write_bytes(content)
    assert backend._prepared(str(prepared), "0.1.1")[name] == content


@pytest.mark.parametrize("kind", ["sdist", "wheel", "editable"])
def test_dependency_hooks_do_not_stamp(
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    source: Path,
    kind: str,
) -> None:
    """Discovery delegates all settings even when opted-in release inputs are invalid."""
    monkeypatch.setenv("REGSHAPE_BUILD_KIND", "invalid")
    calls = []

    def dependency_hook(settings: dict | None) -> list[str]:
        """Record delegated settings without constructing package metadata."""
        calls.append(settings)
        return ["synthetic-dependency"]

    monkeypatch.setattr(
        backend._setuptools, f"get_requires_for_build_{kind}", dependency_hook
    )
    hook = getattr(backend, f"get_requires_for_build_{kind}")
    assert hook({"key": "value"}) == ["synthetic-dependency"]
    assert calls == [{"key": "value"}]
    assert not (source / "regshape-build.json").exists()
    assert not (source / "regshape-sdist.json").exists()


@pytest.mark.parametrize("prepared_metadata", [False, True])
def test_wheel_stamping_preserves_zip_metadata(
    source: Path,
    backend: ModuleType,
    tmp_path: Path,
    prepared_metadata: bool,
) -> None:
    """Carried timestamps/modes survive stamping; generated entries use stable defaults."""
    wheel = tmp_path / "regshape-0.1.1-py3-none-any.whl"
    root = "regshape-0.1.1.dist-info"
    entries = {
        "regshape/tool.py": b"#!/usr/bin/env python3\n",
        f"{root}/METADATA": b"Metadata-Version: 2.1\nName: regshape\nVersion: 0.1.1\n",
        f"{root}/WHEEL": b"Wheel-Version: 1.0\nTag: py3-none-any\n",
        f"{root}/RECORD": b"",
    }
    original = {}
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.comment = b"retained archive comment"
        for name, data in entries.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (
                0o100755 if name.endswith("tool.py") else 0o100644
            ) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            info.comment = b"retained member comment"
            info.extra = b"\x34\x12\x02\x00ab"
            archive.writestr(info, data)
            original[name] = (
                info.date_time,
                info.create_system,
                info.external_attr,
                info.compress_type,
                info.comment,
                info.extra,
            )
    prepared = None
    if prepared_metadata:
        directory = _prepare_fixture(source, backend._DEV)
        prepared = {
            path.relative_to(directory).as_posix(): path.read_bytes()
            for path in directory.rglob("*")
            if path.is_file()
        }
    backend._stamp_wheel(wheel, backend._DEV, prepared, "0.1.1")
    assert _wheel_record(wheel) == backend._DEV
    with zipfile.ZipFile(wheel) as archive:
        assert archive.comment == b"retained archive comment"
        for name in entries:
            if name.endswith("/RECORD"):
                continue
            info = archive.getinfo(name)
            assert (
                info.date_time,
                info.create_system,
                info.external_attr,
                info.compress_type,
                info.comment,
                info.extra,
            ) == original[name]
        generated = [f"{root}/regshape-build.json", f"{root}/RECORD"]
        if prepared_metadata:
            generated.append(f"{root}/custom/opaque")
        for name in generated:
            info = archive.getinfo(name)
            assert info.date_time == (1980, 1, 1, 0, 0, 0)
            assert info.create_system == 3
            assert info.external_attr >> 16 == 0o100644
            assert info.compress_type == zipfile.ZIP_DEFLATED


@pytest.mark.parametrize(
    "missing", ["PKG-INFO", "build_backend/regshape_build_backend.py"]
)
def test_missing_sdist_members_raise_build_error(
    backend: ModuleType,
    tmp_path: Path,
    missing: str,
) -> None:
    """Missing required archive members give typed diagnostics without publishing changes."""
    archive = tmp_path / "regshape-0.1.1.tar.gz"
    entries = {
        "PKG-INFO": b"Metadata-Version: 2.1\nName: regshape\nVersion: 0.1.1\n",
        "build_backend/regshape_build_backend.py": b"# synthetic backend\n",
        "src/regshape.egg-info/SOURCES.txt": b"PKG-INFO\n",
    }
    with tarfile.open(archive, "w:gz") as output:
        for name, data in entries.items():
            if name != missing:
                info = tarfile.TarInfo(f"regshape-0.1.1/{name}")
                info.size = len(data)
                output.addfile(info, io.BytesIO(data))
    before = archive.read_bytes()
    with pytest.raises(
        backend.BuildMetadataError, match="Source archive lacks"
    ) as error:
        backend._stamp_sdist(archive, backend._DEV, "0.1.1")
    assert isinstance(error.value.__cause__, KeyError)
    assert archive.read_bytes() == before


@pytest.fixture(
    scope="module",
    params=["setuptools==68.0.0", "setuptools>=68"],
    ids=["minimum-setuptools", "current-setuptools"],
)
def isolated_environment(
    request: pytest.FixtureRequest,
) -> Iterator[DefaultIsolatedEnv]:
    """Exercise real isolation with both minimum-supported and current setuptools."""
    with DefaultIsolatedEnv() as environment:
        environment.install([request.param, "wheel"])
        yield environment


@pytest.mark.parametrize("relative", ["", ".tmp"])
def test_staging_with_temporary_directory_inside_source(
    source: Path,
    backend: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    relative: str,
) -> None:
    """In-tree temporary directories cannot recursively copy the active staging tree."""
    temporary_root = source / relative
    temporary_root.mkdir(exist_ok=True)
    monkeypatch.setattr(backend.tempfile, "tempdir", str(temporary_root))
    with backend._staged_source() as temporary:
        assert temporary.parent == temporary_root.resolve()
        assert Path.cwd() == temporary / "source"
        assert not (temporary / "source" / relative / temporary.name).exists()
        assert (temporary / "source/pyproject.toml").read_bytes() == (
            source / "pyproject.toml"
        ).read_bytes()
    assert Path.cwd() == source
    assert not temporary.exists()
    _assert_source_unchanged(source)


def _overlapping_stage(source: Path, temporary_root: Path, barrier: Barrier) -> None:
    """Hold two independent processes' stages live during both source snapshots."""
    module = _load_backend(source)
    original = module.tempfile.TemporaryDirectory

    @contextmanager
    def synchronized_directory(prefix: str) -> Iterator[str]:
        """Create both temporary directories before either process can copy source."""
        with original(prefix=prefix, dir=str(temporary_root)) as directory:
            barrier.wait(timeout=30)
            yield directory
            barrier.wait(timeout=30)

    module.tempfile.TemporaryDirectory = synchronized_directory
    os.chdir(source)
    with module._staged_source() as temporary:
        assert (temporary / "source/pyproject.toml").read_bytes() == (
            source / "pyproject.toml"
        ).read_bytes()
        assert not list((temporary / "source").rglob(".regshape-build-*"))


@pytest.mark.parametrize(
    "relatives", [("", ""), (".tmp", ".tmp"), ("", ".tmp"), (".tmp-one", ".tmp-two")]
)
def test_concurrent_staging_inside_checkout(
    source: Path, relatives: tuple[str, str]
) -> None:
    """Concurrent builds exclude all live stages even with different temporary parents."""
    temporary_roots = [source / relative for relative in relatives]
    for temporary_root in temporary_roots:
        temporary_root.mkdir(exist_ok=True)
    context = multiprocessing.get_context("spawn")
    barrier = context.Barrier(2)
    processes = [
        context.Process(
            target=_overlapping_stage, args=(source, temporary_root, barrier)
        )
        for temporary_root in temporary_roots
    ]
    try:
        for process in processes:
            process.start()
        for process in processes:
            process.join(timeout=60)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=10)
    _assert_source_unchanged(source)


def _builder(
    source: Path, environment: DefaultIsolatedEnv, inputs: dict[str, str] | None = None
) -> ProjectBuilder:
    """Use the isolated interpreter with a clean environment for every frontend hook."""

    def runner(
        cmd: Sequence[str],
        cwd: str | None = None,
        extra_environ: Mapping[str, str] | None = None,
    ) -> None:
        """Forward pyproject-hooks' interpreter environment plus only explicit inputs."""
        _run(
            list(cmd),
            Path(cwd) if cwd else source,
            {**(inputs or {}), **(extra_environ or {})},
        )

    return ProjectBuilder.from_isolated_env(environment, source, runner=runner)


def _wheel_record(wheel: Path) -> bytes:
    """Verify all wheel hashes/sizes and return the exact installed build-record bytes."""
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        record_name = next(name for name in names if name.endswith(".dist-info/RECORD"))
        rows = list(csv.reader(io.StringIO(archive.read(record_name).decode())))
        assert {row[0] for row in rows} == set(names)
        for name, digest, size in rows:
            if name == record_name:
                assert (digest, size) == ("", "")
            else:
                raw = archive.read(name)
                expected = base64.urlsafe_b64encode(
                    hashlib.sha256(raw).digest()
                ).rstrip(b"=")
                assert digest == "sha256=" + expected.decode()
                assert size == str(len(raw))
        return archive.read(record_name.rsplit("/", 1)[0] + "/regshape-build.json")


def _assert_source_unchanged(source: Path) -> None:
    """Compare every original source byte through Git, ignoring only generated files."""
    assert not _run(["git", "diff", "--name-only"], source).strip()
    assert not _run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=D"], source
    ).strip()
    assert not (source / "regshape-build.json").exists()
    assert not (source / "regshape-sdist.json").exists()


def _install_and_uninstall(
    wheel: Path,
    tmp_path: Path,
    expected: dict,
    editable_source: Path | None = None,
) -> None:
    """Use real pip install, local SDK reporting, installed RECORD and pip uninstall."""
    directory = tmp_path / "installed"
    venv.EnvBuilder(with_pip=True).create(directory)
    python = directory / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    arguments = (
        ["--no-index", str(wheel)]
        if editable_source is None
        else ["-e", str(editable_source)]
    )
    _run(
        [str(python), "-m", "pip", "install", "--no-deps", *arguments],
        tmp_path,
        _INPUTS,
    )
    result = _run(
        [
            str(python),
            "-c",
            (
                "import json; from dataclasses import asdict; "
                "from importlib.metadata import distribution; "
                "from regshape.libs.version import get_version_info; "
                "d=distribution('regshape'); "
                "assert any(str(p).endswith('.dist-info/regshape-build.json') for p in d.files); "
                "print(json.dumps(asdict(get_version_info())))"
            ),
        ],
        tmp_path,
        {"GITHUB_SHA": "e" * 40, "REGSHAPE_BUILD_KIND": "invalid"},
    )
    info = json.loads(result)
    assert info["version"] == "0.1.1"
    assert info["build_kind"] == expected["kind"]
    assert info["source_commit"] == expected["source_commit"]
    assert info["build_number"] == (
        f"release.{expected['date']}.{expected['run_number']}.{expected['run_attempt']}"
        if expected["kind"] == "release"
        else "dev"
    )
    record_path = Path(
        _run(
            [
                str(python),
                "-c",
                (
                    "from importlib.metadata import distribution; d=distribution('regshape'); "
                    "print(next(d.locate_file(p) for p in d.files "
                    "if str(p).endswith('.dist-info/regshape-build.json')))"
                ),
            ],
            tmp_path,
        ).strip()
    )
    assert record_path.is_file()
    _run([str(python), "-m", "pip", "uninstall", "-y", "regshape"], tmp_path)
    assert not record_path.exists()
    _run(
        [
            str(python),
            "-c",
            (
                "from importlib.metadata import distributions; "
                "assert not any(d.metadata['Name']=='regshape' for d in distributions())"
            ),
        ],
        tmp_path,
    )


@pytest.mark.parametrize("release", [False, True])
def test_isolated_direct_wheel(
    source: Path,
    isolated_environment: DefaultIsolatedEnv,
    tmp_path: Path,
    release: bool,
) -> None:
    """Direct isolated wheels install the chosen dev/release identity and uninstall cleanly."""
    temporary_root = source / ".tmp"
    temporary_root.mkdir()
    inputs = _INPUTS if release else {"CI": "true"}
    builder = _builder(
        source,
        isolated_environment,
        {
            **inputs,
            "TMPDIR": str(temporary_root),
            "SOURCE_DATE_EPOCH": "315532800",
        },
    )
    wheel = Path(builder.build("wheel", str(tmp_path / "wheels")))
    record = json.loads(_wheel_record(wheel))
    with zipfile.ZipFile(wheel) as archive:
        assert all(
            info.date_time == (1980, 1, 1, 0, 0, 0) for info in archive.infolist()
        )
    if release:
        assert record == _RELEASE
    else:
        assert record["kind"] == "dev"
    _install_and_uninstall(wheel, tmp_path, record)
    _assert_source_unchanged(source)


def test_isolated_prepared_wheel(
    source: Path,
    isolated_environment: DefaultIsolatedEnv,
    tmp_path: Path,
) -> None:
    """Separate frontend processes preserve all prepared files under changed build inputs."""
    temporary_root = source / ".tmp"
    temporary_root.mkdir()
    builder = _builder(
        source,
        isolated_environment,
        {
            **_INPUTS,
            "TMPDIR": str(temporary_root),
        },
    )
    prepared_path = builder.prepare("wheel", str(tmp_path / "metadata"))
    assert prepared_path is not None
    metadata = Path(prepared_path)
    (metadata / "custom").mkdir()
    (metadata / "custom/exact").write_bytes(b"opaque\x00bytes\r\n" * 100000)
    package_metadata = metadata / "METADATA"
    package_metadata.write_bytes(
        package_metadata.read_bytes() + b"\n\n" + b"x" * (1024 * 1024 + 1)
    )
    before = {
        path.relative_to(metadata).as_posix(): path.read_bytes()
        for path in metadata.rglob("*")
        if path.is_file()
    }
    downstream = _builder(
        source,
        isolated_environment,
        {
            **_INPUTS,
            "REGSHAPE_BUILD_DATE": "20261201",
            "REGSHAPE_BUILD_RUN_NUMBER": "999",
            "REGSHAPE_BUILD_SOURCE_COMMIT": "e" * 40,
        },
    )
    wheel = Path(
        downstream.build(
            "wheel", str(tmp_path / "wheels"), metadata_directory=str(metadata)
        )
    )
    assert _wheel_record(wheel) == before["regshape-build.json"]
    with zipfile.ZipFile(wheel) as archive:
        for name, raw in before.items():
            assert archive.read(metadata.name + "/" + name) == raw
    _install_and_uninstall(wheel, tmp_path, _RELEASE)
    _assert_source_unchanged(source)


def _unpack(archive: Path, destination: Path) -> Path:
    """Extract a locally built sdist and verify the backend, marker and inventory paths."""
    with tarfile.open(archive, "r:gz") as source:
        root = source.getmembers()[0].name.split("/")[0]
        for name in (
            "PKG-INFO",
            "regshape-build.json",
            "regshape-sdist.json",
            "build_backend/regshape_build_backend.py",
        ):
            assert source.getmember(root + "/" + name).isfile()
        # These are generated test artifacts; do not extract untrusted archives.
        (
            source.extractall(destination, filter="data")
            if sys.version_info >= (3, 12)
            else source.extractall(destination)
        )
    root_path = destination / root
    raw = (root_path / "regshape-build.json").read_bytes()
    marker = json.loads((root_path / "regshape-sdist.json").read_bytes())
    assert marker["build_record_sha256"] == hashlib.sha256(raw).hexdigest()
    inventory = next(root_path.glob("src/*.egg-info/SOURCES.txt")).read_text(
        encoding="utf-8"
    )
    assert "regshape-build.json\n" in inventory
    assert "regshape-sdist.json\n" in inventory
    return root_path


def test_isolated_source_round_trips(
    source: Path,
    isolated_environment: DefaultIsolatedEnv,
    tmp_path: Path,
) -> None:
    """Sdist-to-sdist-to-wheel retains exact originating bytes despite downstream CI."""
    temporary_root = source / ".tmp"
    temporary_root.mkdir()
    archive = Path(
        _builder(
            source,
            isolated_environment,
            {
                **_INPUTS,
                "TMPDIR": str(temporary_root),
            },
        ).build("sdist", str(tmp_path / "first"))
    )
    unpacked = _unpack(archive, tmp_path / "unpacked")
    raw = (unpacked / "regshape-build.json").read_bytes()
    assert json.loads(raw) == _RELEASE
    # A copied valid bundle inside a Git checkout is still frozen input.
    _run(["git", "init", "-q"], unpacked)
    downstream = _builder(
        unpacked, isolated_environment, {"REGSHAPE_BUILD_KIND": "invalid"}
    )
    second = Path(downstream.build("sdist", str(tmp_path / "second")))
    rebuilt = _unpack(second, tmp_path / "rebuilt")
    assert (rebuilt / "regshape-build.json").read_bytes() == raw
    wheel = Path(
        _builder(rebuilt, isolated_environment).build("wheel", str(tmp_path / "wheels"))
    )
    assert _wheel_record(wheel) == raw
    _install_and_uninstall(wheel, tmp_path, _RELEASE)
    _assert_source_unchanged(source)
    (rebuilt / "regshape-build.json").write_bytes(raw + b" ")
    with pytest.raises(BuildBackendException):
        _builder(rebuilt, isolated_environment).build(
            "wheel", str(tmp_path / "invalid")
        )
    assert not list((tmp_path / "invalid").glob("*.whl"))


def test_isolated_editable_overrides_release(
    source: Path,
    isolated_environment: DefaultIsolatedEnv,
    tmp_path: Path,
) -> None:
    """Prepared editable wheels keep dev/null identity and point at persistent source."""
    _bundle(source)
    builder = _builder(source, isolated_environment, _INPUTS)
    metadata = builder.prepare("editable", str(tmp_path / "metadata"))
    assert metadata is not None
    prepared = Path(metadata) / "regshape-build.json"
    assert json.loads(prepared.read_bytes())["kind"] == "dev"
    custom = Path(metadata) / "large-sbom"
    custom.write_bytes(b"editable\x00metadata\r\n" * 100000)
    wheel = Path(
        builder.build("editable", str(tmp_path / "wheels"), metadata_directory=metadata)
    )
    assert _wheel_record(wheel) == prepared.read_bytes()
    _install_and_uninstall(wheel, tmp_path, json.loads(prepared.read_bytes()), source)
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read(Path(metadata).name + "/large-sbom") == custom.read_bytes()
        assert any(
            str(source / "src").encode() in archive.read(name)
            for name in archive.namelist()
            if name.endswith(".pth")
        )
    assert not _run(["git", "diff", "--name-only"], source).strip()


def test_standard_build_frontend(source: Path, tmp_path: Path) -> None:
    """The build CLI's default isolated sdist-then-wheel flow uses one supplied capture."""
    destination = tmp_path / "dist"
    _run([sys.executable, "-m", "build", "--outdir", str(destination)], source, _INPUTS)
    archive = next(destination.glob("*.tar.gz"))
    unpacked = _unpack(archive, tmp_path / "unpacked")
    raw = (unpacked / "regshape-build.json").read_bytes()
    assert json.loads(raw) == _RELEASE
    assert _wheel_record(next(destination.glob("*.whl"))) == raw
    _assert_source_unchanged(source)
