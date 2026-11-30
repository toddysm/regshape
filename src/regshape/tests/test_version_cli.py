"""Verify exact root version output, lazy identity lookup and offline execution."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from unittest.mock import patch

import click
import pytest
from click.testing import CliRunner

from regshape.cli.main import regshape
from regshape.libs.version import VersionInfo


def _runner() -> CliRunner:
    """Capture stdout and stderr separately on both minimum and current Click."""
    if "mix_stderr" in inspect.signature(CliRunner).parameters:
        return CliRunner(mix_stderr=False)
    return CliRunner()


def _distribution(
    root: Path,
    version: str,
    record: bytes | None,
) -> metadata.PathDistribution:
    """Create local installed metadata; None deliberately omits the build record."""
    directory = root / "regshape.dist-info"
    directory.mkdir()
    (directory / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: regshape\nVersion: {version}\n",
        encoding="utf-8",
    )
    if record is not None:
        (directory / "regshape-build.json").write_bytes(record)
    return metadata.PathDistribution(directory)


@pytest.mark.parametrize(
    "version,record,stdout,stderr,exit_code",
    [
        (
            "0.2.0",
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "release",
                    "date": "20261127",
                    "run_number": 142,
                    "run_attempt": 1,
                    "source_commit": "9be40dfa9cc45c2708495bd42b9febf24b69d0d2",
                }
            ).encode(),
            (
                "regshape 0.2.0 (build release.20261127.142.1, commit "
                "9be40dfa9cc45c2708495bd42b9febf24b69d0d2)\n"
            ),
            "",
            0,
        ),
        (
            "0.1.1",
            b'{"schema_version":1,"kind":"dev"}',
            "regshape 0.1.1 (build dev, commit unavailable)\n",
            "",
            0,
        ),
        (
            "0.1.1",
            None,
            "regshape 0.1.1 (build unknown, commit unavailable)\n",
            "",
            0,
        ),
        (
            "0.1.1",
            b"invalid json",
            "",
            (
                "Error: Invalid RegShape build metadata. "
                "Reinstall RegShape in this Python environment.\n"
            ),
            1,
        ),
        (
            None,
            None,
            "",
            (
                "Error: RegShape package metadata is unavailable. "
                "Install RegShape in this Python environment.\n"
            ),
            1,
        ),
    ],
    ids=["release", "development", "unknown", "invalid-record", "missing-distribution"],
)
def test_exact_design_samples(
    tmp_path: Path,
    version: str | None,
    record: bytes | None,
    stdout: str,
    stderr: str,
    exit_code: int,
) -> None:
    """Exercise all five section 7A samples through the real library and root flag."""
    selection = (
        patch.object(
            metadata, "distribution", side_effect=metadata.PackageNotFoundError
        )
        if version is None
        else patch.object(
            metadata,
            "distribution",
            return_value=_distribution(tmp_path, version, record),
        )
    )
    with selection:
        result = _runner().invoke(regshape, ["--version"])
    assert result.exit_code == exit_code, result.exception
    assert result.stdout == stdout
    assert result.stderr == stderr


@pytest.mark.parametrize(
    "record",
    [
        (
            b'{"schema_version":1,"kind":"release","date":"20261127",'
            b'"run_number":142,"run_attempt":1}'
        ),
        b'{"schema_version":1,"kind":"dev","source_commit":"stale"}',
        b'{"schema_version":1,"kind":"dev","run_id":"injected\\nline"}',
    ],
)
def test_invalid_identity_is_not_success(tmp_path: Path, record: bytes) -> None:
    """Reject missing release commits, stale dev identity and output injection."""
    with patch.object(
        metadata,
        "distribution",
        return_value=_distribution(tmp_path, "0.1.1", record),
    ):
        result = _runner().invoke(regshape, ["--version"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert result.stderr == (
        "Error: Invalid RegShape build metadata. "
        "Reinstall RegShape in this Python environment.\n"
    )


def test_eager_version_delegates_and_skips_command(tmp_path: Path) -> None:
    """Consult the identity API once, then exit before root setup or subcommands."""
    log = tmp_path / "unused.log"
    with (
        patch(
            "regshape.cli.main.get_version_info",
            return_value=VersionInfo("2.3.4", "dev", "dev"),
        ) as lookup,
        patch.object(
            regshape, "callback", side_effect=AssertionError("root callback executed")
        ),
    ):
        result = _runner().invoke(
            regshape,
            ["--log-file", str(log), "--version", "ping"],
        )
    assert result.exit_code == 0, result.exception
    assert result.stdout == "regshape 2.3.4 (build dev, commit unavailable)\n"
    assert result.stderr == ""
    lookup.assert_called_once_with()
    assert not log.exists()


def test_resilient_parsing_does_not_lookup_identity() -> None:
    """Shell-completion/resilient parsing must not resolve metadata or exit."""
    from regshape.cli.main import _show_version

    with patch(
        "regshape.cli.main.get_version_info",
        side_effect=AssertionError("metadata requested"),
    ):
        context = click.Context(regshape, resilient_parsing=True)
        _show_version(context, None, True)


def test_help_and_ordinary_commands_do_not_require_metadata() -> None:
    """Verify lazy lookup and help contracts, surfacing child stderr on failure."""
    script = """
from importlib import metadata
from inspect import signature
from unittest.mock import patch
from click.testing import CliRunner
runner = CliRunner(mix_stderr=False) if "mix_stderr" in signature(CliRunner).parameters else CliRunner()
with patch.object(metadata, "distribution", side_effect=AssertionError("metadata lookup")):
    import regshape.cli.main as main
    help_result = runner.invoke(main.regshape, ["--help"])
    assert help_result.exit_code == 0, help_result.exception
    help_text = " ".join(help_result.stdout.split())
    assert "--version" in help_text
    assert "installed package version, build number and release commit" in help_text
    assert "dev" in help_text and "commit unavailable" in help_text
    assert "development or unknown builds show commit unavailable" in help_text
    from regshape.libs.ping import PingResult
    with patch("regshape.cli.ping.RegistryClient"), patch(
        "regshape.cli.ping.ping_registry",
        return_value=PingResult(True, 200, "registry/2.0", 1.0),
    ):
        result = runner.invoke(main.regshape, ["--insecure", "ping", "-r", "example.test"])
    assert result.exit_code == 0, result.exception
    assert "is reachable" in result.stdout
"""
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stderr


def test_version_has_no_operational_side_effects(tmp_path: Path) -> None:
    """Report real local metadata while process, network and adapter calls fail."""
    distribution = _distribution(
        tmp_path,
        "0.1.1",
        b'{"schema_version":1,"kind":"dev"}',
    )
    forbidden = AssertionError("version reporting invoked an operational dependency")
    with (
        patch.object(metadata, "distribution", return_value=distribution),
        patch("subprocess.Popen", side_effect=forbidden),
        patch("socket.socket.connect", side_effect=forbidden),
        patch("requests.sessions.Session.request", side_effect=forbidden),
        patch(
            "regshape.libs.auth.credentials.resolve_credentials", side_effect=forbidden
        ),
        patch("regshape.libs.transport.RegistryClient.__init__", side_effect=forbidden),
        patch("docker.DockerClient.__init__", side_effect=forbidden),
        patch("os.getenv", side_effect=forbidden),
        patch.dict(
            os.environ,
            GITHUB_RUN_NUMBER="999",
            GITHUB_SHA="f" * 40,
            REGSHAPE_BUILD_KIND="release",
        ),
    ):
        result = _runner().invoke(regshape, ["--version"])
    assert result.exit_code == 0, result.exception
    assert result.stdout == "regshape 0.1.1 (build dev, commit unavailable)\n"
    assert result.stderr == ""
