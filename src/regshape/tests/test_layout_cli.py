#!/usr/bin/env python3

"""Tests for :mod:`regshape.cli.layout`.

Uses the Click test runner and real temporary directories/archive fixtures.
Validation tests borrow the shared terminal emulator and inject output,
cancellation and cleanup faults without replacing validation decisions.
"""

import gzip
import inspect
import io
import json
import sys
from itertools import product
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from click.testing import CliRunner, Result

from regshape.cli.downloads import ProgressOutput
from regshape.cli.main import regshape
from regshape.cli.progress import ProgressDisplay
from regshape.libs.artifacts.storage import ContentStore, SafeDirectory
from regshape.libs.errors import ArtifactError, LayoutError
from regshape.libs.layout.operations import (
    generate_config,
    generate_manifest,
    init_layout,
    read_index,
    read_stage,
    stage_layer,
    validate_layout,
)
from regshape.libs.models.mediatype import OCI_IMAGE_LAYER_TAR_GZIP
from regshape.libs.validation import ValidationScope, ValidationState
from regshape.tests.test_artifact_archive import _files, _tar
from regshape.tests.test_artifact_pull_cli import ArtifactConsole, _console_streams
from regshape.tests.test_manifest_cli_progress import (
    reset_telemetry as reset_telemetry,  # noqa: PLC0414 - isolate command telemetry
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _runner():
    """Capture stderr separately on minimum Click 8.1 and current versions."""
    if "mix_stderr" in inspect.signature(CliRunner).parameters:
        return CliRunner(mix_stderr=False)
    return CliRunner()


def _make_gzip(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as f:
        f.write(data)
    return buf.getvalue()


def _full_pipeline(layout_dir):
    """Stage one layer, generate config and manifest."""
    layer = _make_gzip(b"pipeline test layer")
    stage_layer(layout_dir, layer, OCI_IMAGE_LAYER_TAR_GZIP)
    generate_config(layout_dir)
    return generate_manifest(layout_dir, ref_name="latest")


# ---------------------------------------------------------------------------
# layout init
# ---------------------------------------------------------------------------


class TestLayoutInitCLI:
    def test_init_creates_layout(self, tmp_path):
        output = str(tmp_path / "layout")
        result = _runner().invoke(regshape, ["layout", "init", "--path", output])
        assert result.exit_code == 0, result.output
        assert "Initialised" in result.output

    def test_init_json_output(self, tmp_path):
        output = str(tmp_path / "layout")
        result = _runner().invoke(
            regshape, ["layout", "init", "--path", output, "--json"]
        )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "layout_path" in data

    def test_init_fails_if_already_exists(self, tmp_path):
        output = str(tmp_path / "layout")
        init_layout(tmp_path / "layout")
        result = _runner().invoke(regshape, ["layout", "init", "--path", output])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout add layer
# ---------------------------------------------------------------------------


class TestLayoutAddLayerCLI:
    def test_add_gzip_layer_with_explicit_media_type(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        layer_file = tmp_path / "layer.tar.gz"
        layer_file.write_bytes(_make_gzip(b"content"))

        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(layout_dir),
            "--file", str(layer_file),
            "--media-type", OCI_IMAGE_LAYER_TAR_GZIP,
        ])
        assert result.exit_code == 0, result.output
        assert "Staged layer" in result.output

    def test_add_layer_json_output(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        layer_file = tmp_path / "layer.tar.gz"
        layer_file.write_bytes(_make_gzip(b"content"))

        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(layout_dir),
            "--file", str(layer_file),
            "--media-type", OCI_IMAGE_LAYER_TAR_GZIP,
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "digest" in data
        assert "size" in data
        assert data["media_type"] == OCI_IMAGE_LAYER_TAR_GZIP

    def test_add_layer_with_annotations(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        layer_file = tmp_path / "layer.tar.gz"
        layer_file.write_bytes(_make_gzip(b"content"))

        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(layout_dir),
            "--file", str(layer_file),
            "--media-type", OCI_IMAGE_LAYER_TAR_GZIP,
            "--annotation", "com.example.role=base",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["annotations"]["com.example.role"] == "base"

    def test_uncompressed_file_auto_gzip_compressed(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        # Raw (non-gzip) bytes
        layer_file = tmp_path / "layer.tar"
        layer_file.write_bytes(b"not compressed tar content even though it says tar")

        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(layout_dir),
            "--file", str(layer_file),
            "--media-type", OCI_IMAGE_LAYER_TAR_GZIP,
        ])
        # Should succeed — content auto-compressed
        assert result.exit_code == 0, result.output

    def test_add_layer_fails_on_missing_layout(self, tmp_path):
        layer_file = tmp_path / "layer.tar.gz"
        layer_file.write_bytes(_make_gzip(b"content"))
        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(tmp_path / "nolayout"),
            "--file", str(layer_file),
            "--media-type", OCI_IMAGE_LAYER_TAR_GZIP,
        ])
        assert result.exit_code != 0

    def test_missing_zstd_encoder_reports_layout_error(self, tmp_path, monkeypatch):
        """A missing encoder reports the SDK error on stderr without staging."""
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        layer_file = tmp_path / "layer.tar"
        layer_file.write_bytes(b"uncompressed layer")
        monkeypatch.setitem(sys.modules, "zstandard", None)

        result = _runner().invoke(regshape, [
            "layout", "add", "layer",
            "--path", str(layout_dir),
            "--file", str(layer_file),
            "--compress-format", "zstd",
        ])

        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            f"Error [{layout_dir}]: zstandard package required for zstd compression"
            " : pip install zstandard\n"
        )
        assert read_stage(layout_dir)["layers"] == []


# ---------------------------------------------------------------------------
# layout annotate layer
# ---------------------------------------------------------------------------


class TestLayoutAnnotateLayerCLI:
    def _setup(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        layer = _make_gzip(b"annotate layer test")
        stage_layer(layout_dir, layer, OCI_IMAGE_LAYER_TAR_GZIP)
        return layout_dir

    def test_adds_annotation(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "layer",
            "--path", str(layout_dir),
            "--index", "0",
            "--annotation", "org.opencontainers.image.created=2026-03-08",
        ])
        assert result.exit_code == 0, result.output
        assert "Updated layer" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "layer",
            "--path", str(layout_dir),
            "--index", "0",
            "--annotation", "k=v",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["index"] == 0
        assert data["annotations"]["k"] == "v"

    def test_out_of_range_index_fails(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "layer",
            "--path", str(layout_dir),
            "--index", "99",
            "--annotation", "k=v",
        ])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout annotate manifest
# ---------------------------------------------------------------------------


class TestLayoutAnnotateManifestCLI:
    def _setup(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        _full_pipeline(layout_dir)
        return layout_dir

    def test_adds_annotation_to_manifest(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "manifest",
            "--path", str(layout_dir),
            "--annotation", "org.opencontainers.image.version=1.0.0",
        ])
        assert result.exit_code == 0, result.output
        assert "Updated manifest" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "manifest",
            "--path", str(layout_dir),
            "--annotation", "k=v",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "digest" in data

    def test_fails_if_no_manifest_staged(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "annotate", "manifest",
            "--path", str(layout_dir),
            "--annotation", "k=v",
        ])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout generate config
# ---------------------------------------------------------------------------


class TestLayoutGenerateConfigCLI:
    def test_generates_config_with_explicit_flags(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"content"), OCI_IMAGE_LAYER_TAR_GZIP)

        result = _runner().invoke(regshape, [
            "layout", "generate", "config",
            "--path", str(layout_dir),
            "--architecture", "arm64",
            "--os", "linux",
            "--media-type", "application/vnd.oci.image.config.v1+json",
        ])
        assert result.exit_code == 0, result.output
        assert "Generated config" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"c"), OCI_IMAGE_LAYER_TAR_GZIP)

        result = _runner().invoke(regshape, [
            "layout", "generate", "config",
            "--path", str(layout_dir),
            "--architecture", "amd64",
            "--os", "linux",
            "--media-type", "application/vnd.oci.image.config.v1+json",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "digest" in data

    def test_fails_if_no_layers(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "generate", "config",
            "--path", str(layout_dir),
            "--architecture", "amd64",
            "--os", "linux",
            "--media-type", "application/vnd.oci.image.config.v1+json",
        ])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout generate manifest
# ---------------------------------------------------------------------------


class TestLayoutGenerateManifestCLI:
    def _setup_with_config(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"layer"), OCI_IMAGE_LAYER_TAR_GZIP)
        generate_config(layout_dir)
        return layout_dir

    def test_generates_manifest_with_explicit_flags(self, tmp_path):
        layout_dir = self._setup_with_config(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "generate", "manifest",
            "--path", str(layout_dir),
            "--ref-name", "latest",
            "--media-type", "application/vnd.oci.image.manifest.v1+json",
        ])
        assert result.exit_code == 0, result.output
        assert "Generated manifest" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = self._setup_with_config(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "generate", "manifest",
            "--path", str(layout_dir),
            "--ref-name", "v1.0",
            "--media-type", "application/vnd.oci.image.manifest.v1+json",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "digest" in data
        assert data["ref_name"] == "v1.0"

    def test_fails_if_no_config(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"layer"), OCI_IMAGE_LAYER_TAR_GZIP)
        result = _runner().invoke(regshape, [
            "layout", "generate", "manifest",
            "--path", str(layout_dir),
            "--ref-name", "latest",
            "--media-type", "application/vnd.oci.image.manifest.v1+json",
        ])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout update config
# ---------------------------------------------------------------------------


class TestLayoutUpdateConfigCLI:
    def _setup(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"layer"), OCI_IMAGE_LAYER_TAR_GZIP)
        generate_config(layout_dir, architecture="amd64", os_name="linux")
        return layout_dir

    def test_updates_architecture(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "update", "config",
            "--path", str(layout_dir),
            "--architecture", "arm64",
        ])
        assert result.exit_code == 0, result.output
        assert "Updated config" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        result = _runner().invoke(regshape, [
            "layout", "update", "config",
            "--path", str(layout_dir),
            "--architecture", "arm64",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "digest" in data

    def test_warning_when_manifest_exists(self, tmp_path):
        layout_dir = self._setup(tmp_path)
        generate_manifest(layout_dir, ref_name="latest")

        result = _runner().invoke(regshape, [
            "layout", "update", "config",
            "--path", str(layout_dir),
            "--architecture", "arm64",
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "warning" in data

    def test_fails_if_no_config(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"l"), OCI_IMAGE_LAYER_TAR_GZIP)
        result = _runner().invoke(regshape, [
            "layout", "update", "config",
            "--path", str(layout_dir),
            "--architecture", "arm64",
        ])
        assert result.exit_code != 0


# ---------------------------------------------------------------------------
# layout status
# ---------------------------------------------------------------------------


class TestLayoutStatusCLI:
    def test_shows_empty_state(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "status",
            "--path", str(layout_dir),
        ])
        assert result.exit_code == 0, result.output
        assert "Layers staged: 0" in result.output

    def test_json_output(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "status",
            "--path", str(layout_dir),
            "--json",
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["layers"] == []
        assert data["config"] is None

    def test_shows_staged_layer_count(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        stage_layer(layout_dir, _make_gzip(b"layer"), OCI_IMAGE_LAYER_TAR_GZIP)
        result = _runner().invoke(regshape, [
            "layout", "status",
            "--path", str(layout_dir),
        ])
        assert result.exit_code == 0, result.output
        assert "Layers staged: 1" in result.output


# ---------------------------------------------------------------------------
# layout show
# ---------------------------------------------------------------------------


class TestLayoutShowCLI:
    """Preserve legacy entry-point JSON and exits while warning only on invocation."""

    def test_shows_index_json(self, tmp_path: Path) -> None:
        """An empty layout emits its original JSON, with one plain stderr warning."""
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "show",
            "--path", str(layout_dir),
        ])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["schemaVersion"] == 2
        assert data["manifests"] == []
        assert result.stdout == json.dumps(
            json.loads((layout_dir / "index.json").read_text()), indent=2
        ) + "\n"
        assert result.stderr == (
            "Warning: 'layout show' is deprecated in 0.2 and will be removed in 0.3;"
            " use 'layout inspect'.\n"
        )

    @pytest.mark.parametrize("path_option", ["--path", "-p"])
    @pytest.mark.parametrize("color", [False, True])
    def test_populated_json_and_sdk_are_unchanged(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
        path_option: str, color: bool,
    ) -> None:
        """Both path spellings preserve full legacy JSON, even with forced color."""
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        _full_pipeline(layout_dir)
        expected = json.loads((layout_dir / "index.json").read_text())
        index = read_index(layout_dir)
        assert json.loads(index.to_json()) == expected
        assert capsys.readouterr() == ("", "")

        result = _runner().invoke(regshape, [
            "layout", "show", path_option, str(layout_dir),
            "--telemetry-verbosity", "0",
        ], color=color, env={"NO_COLOR": None if color else "1"})

        assert result.exit_code == 0, result.stderr
        assert result.stdout == json.dumps(expected, indent=2) + "\n"
        assert result.stderr == (
            "Warning: 'layout show' is deprecated in 0.2 and will be removed in 0.3;"
            " use 'layout inspect'.\n"
        )
        assert "\x1b" not in result.stdout + result.stderr

    @pytest.mark.parametrize("case", ["missing-path", "missing-option", "unknown-option", "help"])
    def test_usage_errors_and_help_do_not_warn(self, tmp_path: Path, case: str) -> None:
        """Help hides maintainer notes; help and usage errors do not run the callback."""
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        arguments = {
            "missing-path": ["--path", str(tmp_path / "absent")],
            "missing-option": [],
            "unknown-option": ["--path", str(layout_dir), "--json"],
            "help": ["--help"],
        }
        result = _runner().invoke(regshape, ["layout", "show", *arguments[case]])

        assert result.exit_code == (0 if case == "help" else 2)
        assert "Warning:" not in result.stdout + result.stderr
        if case == "help":
            assert "--path" in result.stdout
            assert "deprecated in 0.2" in result.stdout
            assert "Invocation emits" not in result.stdout
            assert ":param layout_path:" not in result.stdout
            assert result.stderr == ""
        else:
            assert result.stdout == ""
            assert "Error:" in result.stderr

    def test_group_help_marks_show_deprecated(self) -> None:
        """Group help advertises deprecation without invoking show or warning on stderr."""
        result = _runner().invoke(regshape, ["layout", "--help"])

        assert result.exit_code == 0
        assert "show (Deprecated)" in " ".join(result.stdout.split())
        assert result.stderr == ""

    @pytest.mark.parametrize("damage", ["missing-marker", "malformed-index"])
    def test_layout_errors_keep_exit_and_empty_stdout(
        self, tmp_path: Path, damage: str,
    ) -> None:
        """Invoked commands warn before the unchanged SDK error and exit 1 without JSON."""
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        if damage == "missing-marker":
            (layout_dir / "oci-layout").unlink()
        else:
            (layout_dir / "index.json").write_text("{")
        with pytest.raises(LayoutError) as error:
            read_index(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "show", "--path", str(layout_dir),
        ])

        assert result.exit_code == 1
        assert result.stdout == ""
        assert result.stderr == (
            "Warning: 'layout show' is deprecated in 0.2 and will be removed in 0.3;"
            " use 'layout inspect'.\n"
            f"Error [{layout_dir}]: {error.value}\n"
        )


# ---------------------------------------------------------------------------
# layout validate
# ---------------------------------------------------------------------------


class TestLayoutValidateCLI:
    def test_validates_empty_layout(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "validate",
            "--path", str(layout_dir),
        ])
        assert result.exit_code == 0, result.output
        assert "valid" in result.output

    def test_validates_full_layout(self, tmp_path):
        layout_dir = tmp_path / "layout"
        init_layout(layout_dir)
        _full_pipeline(layout_dir)
        result = _runner().invoke(regshape, [
            "layout", "validate",
            "--path", str(layout_dir),
        ])
        assert result.exit_code == 0, result.output
        assert "valid" in result.output


def _validation_source(tmp_path: Path, archive: bool) -> Path:
    """Write an independent canonical closure as a directory or gzip-tar input."""
    files = _files()
    if archive:
        source = tmp_path / "layout.tar.gz"
        source.write_bytes(gzip.compress(_tar(files), mtime=0))
    else:
        source = tmp_path / "layout"
        source.mkdir()
        for name, content in files.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
    return source


def _invoke_validation(
    source: Path, console: ArtifactConsole, options: list[str] | None = None,
    *, global_options: list[str] | None = None,
) -> Result:
    """Run real validation with separately captured terminal and result channels, never HTTP."""
    runner = _runner()
    with (
        _console_streams(runner, console),
        patch("regshape.cli.layout.ProgressDisplay", side_effect=console.artifact_display),
        patch("requests.Session.request", side_effect=AssertionError("Offline validation made a request")),
        patch("requests.request", side_effect=AssertionError("Offline validation made a request")),
    ):
        return runner.invoke(regshape, [
            *(global_options or []), "layout", "validate", "--path", str(source), *(options or []),
        ])


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("archive", [False, True])
@pytest.mark.parametrize("disabled,structured,interactive", list(product([False, True], repeat=3)))
def test_recursive_validation_progress_and_suppression(
    tmp_path: Path, archive: bool, disabled: bool, structured: bool, interactive: bool,
) -> None:
    """Directory/archive callbacks preserve stdout and logs under every display suppression combination."""
    source = _validation_source(tmp_path, archive)
    console = ArtifactConsole(shared=False, interactive=interactive, width=220)
    console.out.interactive = False
    options = [
        "--recursive", "--time-methods", "--time-scenarios",
        *(["--no-progress"] if disabled else []),
        *(["--telemetry-format", "json"] if structured else []),
    ]
    log = tmp_path / "validation.log"
    with patch.object(
        ProgressDisplay, "observe_validation", autospec=True,
        side_effect=ProgressDisplay.observe_validation,
    ) as observe:
        result = _invoke_validation(source, console, options, global_options=["--log-file", str(log)])
    assert result.exit_code == 0, result.exception
    assert console.out.text == f"Layout at {source} is valid.\n"
    assert "\x1b" not in console.out.text + log.read_text()
    events = [call.args[1] for call in observe.call_args_list]
    assert events and events[-1].scope is ValidationScope.VALIDATION
    assert events[-1].state is ValidationState.PASSED
    assert len(console.displays) == 1 and console.displays[0].validation
    if disabled or structured or not interactive:
        assert "\x1b" not in console.err.text
        assert not any(word in console.err.text for word in ("Validating", "Copying", "Completed"))
    else:
        frames = console.terminal.frames
        assert any("Validating" in row for frame in frames for row in frame)
        assert any("Completed" in row for frame in frames for row in frame)
        assert any("checking archive" in row for frame in frames for row in frame) == archive
        assert "/s" not in console.err.text and "Downloaded" not in console.err.text
    assert "Validating" not in log.read_text()
    assert "request_report" not in console.err.text


@pytest.mark.parametrize("disabled", [False, True])
def test_shallow_validation_never_constructs_progress_or_forwards_callback(tmp_path: Path, disabled: bool) -> None:
    """The display-only flag accepts shallow layouts without opting into strict validation."""
    source = tmp_path / "empty"
    init_layout(source)
    with (
        patch("regshape.cli.layout.ProgressDisplay") as display,
        patch("regshape.cli.layout.validate_layout", wraps=validate_layout) as operation,
    ):
        result = _runner().invoke(regshape, [
            "layout", "validate", "--path", str(source), *(["--no-progress"] if disabled else []),
        ])
    assert result.exit_code == 0, result.exception
    display.assert_not_called()
    operation.assert_called_once_with(str(source))
    result = _runner().invoke(regshape, ["layout", "validate", "--path", str(source), "--json"])
    assert result.exit_code == 2
    assert "No such option" in result.stderr and "--json" in result.stderr


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("error_type", [OSError, LayoutError, ArtifactError, KeyboardInterrupt])
def test_recursive_validation_sink_failure_is_not_reformatted_or_redrawn(
    tmp_path: Path, error_type: type[BaseException],
) -> None:
    """A failed/interrupted validation sink is never retried, including display context exit."""
    source = _validation_source(tmp_path, False)
    console = ArtifactConsole(shared=False)
    primary = error_type("synthetic validation sink")
    console.err.failure = primary
    console.err.failure_when = lambda text: "Validating" in text
    failed_writes: list[int] = []
    console.err.before_failure = lambda: failed_writes.append(len(console.err.writes))
    result = _invoke_validation(source, console, ["--recursive"])
    assert result.exit_code == 1
    if error_type is KeyboardInterrupt:
        assert isinstance(result.exception, SystemExit)
    else:
        assert result.exception is primary
    assert console.displays[0].sink_failed
    assert failed_writes == [len(console.err.writes)]
    assert "Error [" not in console.err.text and console.out.text == ""
    assert source.exists()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("error_type", [ArtifactError, LayoutError, OSError])
@pytest.mark.parametrize("fault", ["notification", "teardown"])
def test_recursive_validation_error_survives_failed_notification(
    tmp_path: Path, error_type: type[Exception], fault: str,
) -> None:
    """Notification and teardown sink failures cannot replace the original operation error."""
    source = _validation_source(tmp_path, False)
    console = ArtifactConsole(shared=False)
    primary = error_type("synthetic validation operation failure")
    secondary = OSError("synthetic secondary validation sink")
    if fault == "notification":
        console.err.failure = secondary
        console.err.failure_when = lambda text: "FAILED" in text
    failed_writes: list[int] = []
    console.err.before_failure = lambda: failed_writes.append(len(console.err.writes))
    close = ProgressDisplay.__exit__

    def close_display(display: ProgressDisplay, *args: Any) -> Any:
        """Arm teardown only after the SDK's failure notification returned successfully."""
        if fault == "teardown":
            assert not display.sink_failed
            assert display._validation_event.state is ValidationState.FAILED
            console.err.failure = secondary
        return close(display, *args)

    with (
        patch.object(ContentStore, "verify", side_effect=primary),
        patch.object(ProgressDisplay, "__exit__", close_display),
    ):
        result = _invoke_validation(source, console, ["--recursive"])
    assert result.exit_code == 1 and result.exception is primary
    assert console.displays[0].sink_failed
    assert failed_writes == [len(console.err.writes)]
    assert "Error [" not in console.err.text and console.out.text == ""
    assert source.exists()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("error_type", [OSError, KeyboardInterrupt])
@pytest.mark.parametrize("boundary", ["write", "flush"])
def test_recursive_validation_shared_result_failure_is_not_retried(
    tmp_path: Path, error_type: type[BaseException], boundary: str,
) -> None:
    """A failed shared result sink receives neither cleanup telemetry nor Click's abort message."""
    source = _validation_source(tmp_path, False)
    console = ArtifactConsole(shared=True)
    console.out = console.err
    primary = error_type("synthetic shared result sink")
    write, flush = console.out.write, console.out.flush
    failed = False
    scope_finished = False
    retries: list[str] = []
    restore = ProgressOutput._restore_output

    def restore_output(output: ProgressOutput) -> None:
        """Bound invocation-owned I/O before CliRunner flushes the restored original streams."""
        nonlocal scope_finished
        restore(output)
        scope_finished = True

    def write_result(text: str) -> int:
        """Fail once at the final success message and record any later real writes."""
        nonlocal failed
        if failed and text and not scope_finished:
            retries.append("write")
        if boundary == "write" and "Layout at " in text and not failed:
            failed = True
            raise primary
        return write(text)

    def flush_result() -> None:
        """Fail once while flushing the success message, not an earlier progress frame."""
        nonlocal failed
        if failed and not scope_finished:
            retries.append("flush")
        if boundary == "flush" and "is valid.\n" in console.out.text and not failed:
            failed = True
            raise primary
        flush()

    with (
        patch.object(console.out, "write", side_effect=write_result),
        patch.object(console.out, "flush", side_effect=flush_result),
        patch.object(ProgressOutput, "_restore_output", restore_output),
    ):
        result = _invoke_validation(source, console, ["--recursive", "--time-scenarios"])
    assert failed and result.exit_code == 1
    if error_type is OSError:
        assert result.exception is primary
    else:
        assert isinstance(result.exception, SystemExit)
    assert not retries and "Aborted!" not in console.err.text
    assert "telemetry" not in console.err.text and source.exists()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("fault", ["cancel", "cancel-notify", "cleanup", "corrupt"])
@pytest.mark.parametrize("archive", [False, True])
def test_recursive_validation_failure_waits_for_cleanup_without_success(
    tmp_path: Path, fault: str, archive: bool,
) -> None:
    """Cancellation, corrupt content and late cleanup errors cannot produce command/scope success."""
    source = _validation_source(tmp_path, archive)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    console = ArtifactConsole(shared=False)
    primary = OSError("synthetic snapshot cleanup")
    if fault == "cancel-notify":
        console.err.failure = OSError("synthetic cancellation notification sink")
        console.err.failure_when = lambda text: "Cancelled" in text
    failed_writes: list[int] = []
    console.err.before_failure = lambda: failed_writes.append(len(console.err.writes))
    cleanup = SafeDirectory.cleanup

    def clean(directory: SafeDirectory) -> None:
        """Release actual entries before injecting a late namespace cleanup failure."""
        assert console.out.text == ""
        cleanup(directory)
        if directory.namespace is directory and fault == "cleanup":
            raise primary

    verify = ContentStore.verify

    def verify_content(*args: Any, **kwargs: Any) -> bytes | None:
        """Inject an operation-side interrupt/corruption outside any in-flight observer."""
        if fault in ("cancel", "cancel-notify"):
            raise KeyboardInterrupt
        if fault == "corrupt":
            raise ArtifactError("Stored object digest or size mismatch")
        return verify(*args, **kwargs)

    with (
        patch("tempfile.gettempdir", return_value=str(scratch)),
        patch.object(SafeDirectory, "cleanup", clean),
        patch.object(ContentStore, "verify", verify_content),
        patch.object(
            ProgressDisplay, "observe_validation", autospec=True,
            side_effect=ProgressDisplay.observe_validation,
        ) as observe,
    ):
        result = _invoke_validation(source, console, ["--recursive"])
    assert result.exit_code == 1 and console.out.text == ""
    events = [call.args[1] for call in observe.call_args_list]
    cancelled = fault in ("cancel", "cancel-notify")
    assert events[-1].state is (ValidationState.CANCELLED if cancelled else ValidationState.FAILED)
    assert not any(event.scope is ValidationScope.VALIDATION and event.state is ValidationState.PASSED
                   for event in events)
    if fault == "cancel-notify":
        assert isinstance(result.exception, SystemExit)
        assert failed_writes == [len(console.err.writes)]
    elif cancelled:
        assert "Aborted!" in console.err.text and "Cancelled" in console.err.text
    else:
        assert f"Error [{source}]:" in console.err.text
    assert list(scratch.iterdir()) == [] and source.exists()


@pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="Native safe snapshots required")
@pytest.mark.parametrize("fault", ["stdout", "telemetry", "display-close"])
def test_recursive_validation_final_sink_failures_keep_identity(tmp_path: Path, fault: str) -> None:
    """Post-validation output failures keep source ownership and are not formatted as validation errors."""
    source = _validation_source(tmp_path, False)
    console = ArtifactConsole(shared=False)
    primary = OSError("synthetic final output")
    if fault == "stdout":
        console.out.failure = primary
    elif fault == "telemetry":
        console.err.failure = primary
        console.err.failure_when = lambda text: "telemetry" in text
    finish = ProgressDisplay._end_row

    def end_row(display: ProgressDisplay) -> None:
        """Fail only after SDK scope success, leaving earlier object rows real."""
        if fault == "display-close" and display._closed_validations:
            raise primary
        finish(display)

    with patch.object(ProgressDisplay, "_end_row", end_row):
        result = _invoke_validation(source, console, ["--recursive", "--time-scenarios"])
    assert result.exit_code == 1 and result.exception is primary
    assert (console.out.text == f"Layout at {source} is valid.\n") == (fault == "telemetry")
    assert "Error [" not in console.err.text and source.exists()
