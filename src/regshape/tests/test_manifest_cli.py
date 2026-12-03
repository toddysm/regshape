#!/usr/bin/env python3

"""
Tests for manifest commands and shared registry-construction error boundaries.
"""

import json
from contextlib import AbstractContextManager
from unittest.mock import MagicMock, patch

import pytest
import requests
from click.testing import CliRunner

from regshape.cli.main import regshape
from regshape.cli.progress import ProgressDisplay
from regshape.libs.decorators import TelemetryConfig, configure_telemetry, get_telemetry_config
from regshape.libs.errors import AuthError, ManifestError
from regshape.libs.manifests import (
    ManifestKind,
    ManifestPhase,
    ManifestProgress,
    ManifestProgressCallback,
)
from regshape.libs.models.mediatype import (
    OCI_IMAGE_CONFIG,
    OCI_IMAGE_INDEX,
    OCI_IMAGE_LAYER_TAR_GZIP,
    OCI_IMAGE_MANIFEST,
)
from regshape.libs.refs import parse_image_ref as _parse_image_ref
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414 - minimum Click fixture

# ---------------------------------------------------------------------------
# Constants shared across tests
# ---------------------------------------------------------------------------

REGISTRY = "acr.example.io"
REPO = "myrepo/myimage"
TAG = "latest"
DIGEST = "sha256:" + "a" * 64
LAYER_DIGEST = "sha256:" + "b" * 64
CONFIG_DIGEST = "sha256:" + "c" * 64


@pytest.mark.parametrize("arguments,context,has_progress", [
    (["manifest", "get", "-a", "docker.io/repo:tag"], "docker.io/repo:tag", True),
    (["manifest", "info", "-a", "docker.io/repo:tag"], "docker.io/repo:tag", False),
    (["manifest", "descriptor", "-a", "docker.io/repo:tag"], "docker.io/repo:tag", False),
    (["manifest", "put", "-a", "docker.io/repo:tag", "-f", "INPUT"], "docker.io/repo:tag", False),
    (["manifest", "delete", "-a", f"docker.io/repo@{DIGEST}"], f"docker.io/repo@{DIGEST}", False),
    (["blob", "head", "-r", "docker.io/repo", "-d", DIGEST], f"docker.io/repo@{DIGEST}", False),
    (["blob", "get", "-r", "docker.io/repo", "-d", DIGEST], f"docker.io/repo@{DIGEST}", False),
    (["blob", "delete", "-r", "docker.io/repo", "-d", DIGEST], f"docker.io/repo@{DIGEST}", False),
    (["blob", "upload", "-r", "docker.io/repo", "-d", DIGEST, "-f", "INPUT"], f"docker.io/repo@{DIGEST}", False),
    (["blob", "mount", "-r", "docker.io/repo", "-d", DIGEST, "--from-repo", "source"], f"docker.io/repo@{DIGEST}", False),
    (["tag", "list", "-a", "docker.io/repo"], "docker.io/repo", False),
    (["tag", "list", "-a", "docker.io/repo", "--all"], "docker.io/repo", False),
    (["tag", "delete", "-a", "docker.io/repo:tag"], "docker.io/repo:tag", False),
    (["catalog", "list", "-r", "docker.io"], "docker.io", False),
    (["catalog", "list", "-r", "docker.io", "--all"], "docker.io", False),
    (["referrer", "list", "-a", "docker.io/repo:tag"], "docker.io/repo:tag", False),
    (["referrer", "list", "-a", "docker.io/repo:tag", "--all"], "docker.io/repo:tag", False),
    (["artifact", "pull", "-a", "docker.io/repo:tag", "-o", "OUTPUT"], "docker.io/repo:tag", True),
    (["config", "get", "-a", "docker.io/repo:tag", "-o", "OUTPUT"], "docker.io/repo:tag", True),
    (["layer", "get", "-a", "docker.io/repo:tag", "-o", "OUTPUT", "--index", "0"], "docker.io/repo:tag", True),
    (["layout", "push", "--path", "INPUT", "--dest", "docker.io/repo:tag"], "docker.io/repo:tag", False),
    (["docker", "push", "--image", "local:tag", "--dest", "docker.io/repo:tag"], "docker push", True),
])
def test_registry_constructor_auth_faults_use_command_boundaries(
    runner, tmp_path, monkeypatch, arguments, context, has_progress,
):
    """Direct and delegated constructors fail before HTTP/output and unwind logs/displays."""
    source = tmp_path / "input.json"
    source.write_text("{}")
    output = tmp_path / "output"
    args = [str(source) if arg == "INPUT" else str(output) if arg == "OUTPUT" else arg for arg in arguments]
    error = AuthError("Credential lookup failed", "sanitized helper fault")
    previous_config = get_telemetry_config()
    logs = []
    exits = []
    original_exit = ProgressDisplay.__exit__

    def fail_resolution(*args, **kwargs):
        """Capture any command-owned log, then fail before registry I/O.

        Docker push delegates without telemetry_options, so it has no owned log.
        """
        config = get_telemetry_config()
        if arguments[0] != "docker":
            assert config.log_file is not None and not config.log_file.closed
            logs.append(config.log_file)
        raise error

    def exit_display(self, *args):
        """Record completed cleanup through the production display implementation."""
        result = original_exit(self, *args)
        exits.append(self)
        return result

    monkeypatch.setattr(ProgressDisplay, "__exit__", exit_display)
    configure_telemetry(TelemetryConfig())
    try:
        with (
            patch("regshape.libs.transport.client.resolve_credentials", side_effect=fail_resolution) as resolve,
            patch("requests.request") as request,
            patch("requests.Session.request") as session_request,
            patch("regshape.cli.layout.LayoutPushPlan"),
            patch("regshape.libs.docker.operations.LayoutPushPlan") as docker_plan,
            patch("regshape.libs.docker.operations.export_image"),
            patch("regshape.libs.docker.operations.execute_layout_push") as execute,
        ):
            result = runner.invoke(regshape, ["--log-file", str(tmp_path / "telemetry.log"), *args])
        assert result.exit_code == 1, (result.output, result.exception)
        assert result.stdout == ""
        assert f"Error [{context}]: {error}\n" in result.stderr
        assert "Traceback" not in result.stderr and "done" not in result.stderr
        resolve.assert_called_once()
        request.assert_not_called()
        session_request.assert_not_called()
        execute.assert_not_called()
        assert bool(logs) is (arguments[0] != "docker")
        assert all(log.closed for log in logs)
        assert bool(exits) is has_progress
        assert not output.exists()
        if arguments[0] == "docker":
            docker_plan.return_value.__exit__.assert_called_once()
    finally:
        configure_telemetry(previous_config)

# A minimal OCI Image Manifest JSON string
_MANIFEST_JSON = json.dumps({
    "schemaVersion": 2,
    "mediaType": OCI_IMAGE_MANIFEST,
    "config": {
        "mediaType": OCI_IMAGE_CONFIG,
        "digest": CONFIG_DIGEST,
        "size": 2,
    },
    "layers": [
        {
            "mediaType": OCI_IMAGE_LAYER_TAR_GZIP,
            "digest": LAYER_DIGEST,
            "size": 5678,
        }
    ],
    "annotations": {"org.opencontainers.image.created": "2026-02-25"},
})

# A minimal OCI Image Index JSON string
_INDEX_JSON = json.dumps({
    "schemaVersion": 2,
    "mediaType": OCI_IMAGE_INDEX,
    "manifests": [
        {
            "mediaType": OCI_IMAGE_MANIFEST,
            "digest": DIGEST,
            "size": 1000,
            "platform": {"architecture": "amd64", "os": "linux"},
        }
    ],
})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _runner():
    return CliRunner()


def _manifest_response(
    body: str, media_type: str, digest: str,
) -> AbstractContextManager[MagicMock]:
    """Stub a successful fetch with its required receive lifecycle for command-only tests."""
    def fetch(
        *, progress_callback: ManifestProgressCallback, **options: object,
    ) -> tuple[str, str, str]:
        """Publish synthetic receipt events without pretending to test streamed I/O here."""
        size = len(body.encode("utf-8"))
        kind = ManifestKind.INDEX if media_type == OCI_IMAGE_INDEX else ManifestKind.MANIFEST
        progress_callback(ManifestProgress("cli-fixture", ManifestKind.UNKNOWN, ManifestPhase.PREPARING, 0, None))
        progress_callback(ManifestProgress("cli-fixture", kind, ManifestPhase.TRANSFERRING, size, size))
        progress_callback(ManifestProgress("cli-fixture", kind, ManifestPhase.RECEIVED, size, size))
        return body, media_type, digest

    return patch("regshape.cli.manifest.get_manifest", side_effect=fetch)


# ---------------------------------------------------------------------------
# TestParseImageRef — unit tests for the reference parser
# ---------------------------------------------------------------------------

class TestParseImageRef:

    def test_registry_embedded_with_tag(self):
        reg, repo, ref = _parse_image_ref("acr.io/myrepo/myimage:v1")
        assert reg == "acr.io"
        assert repo == "myrepo/myimage"
        assert ref == "v1"

    def test_no_registry_raises_for_relative_ref(self):
        with pytest.raises(ValueError, match="registry"):
            _parse_image_ref("myrepo/myimage:v1")

    def test_digest_reference(self):
        reg, repo, ref = _parse_image_ref(f"acr.io/myimage@{DIGEST}")
        assert reg == "acr.io"
        assert repo == "myimage"
        assert ref == DIGEST

    def test_no_registry_raises_for_digest_without_registry(self):
        with pytest.raises(ValueError, match="registry"):
            _parse_image_ref(f"myimage@{DIGEST}")

    def test_no_tag_defaults_to_latest(self):
        reg, repo, ref = _parse_image_ref("acr.io/myimage")
        assert ref == "latest"

    def test_no_registry_raises(self):
        with pytest.raises(ValueError, match="registry"):
            _parse_image_ref("myimage:latest")

    def test_localhost_is_registry(self):
        reg, repo, ref = _parse_image_ref("localhost:5000/myimage:dev")
        assert reg == "localhost:5000"
        assert repo == "myimage"
        assert ref == "dev"

    def test_multi_level_repo_embedded_registry(self):
        reg, repo, ref = _parse_image_ref("acr.io/a/b/c:tag")
        assert reg == "acr.io"
        assert repo == "a/b/c"
        assert ref == "tag"


# ---------------------------------------------------------------------------
# TestManifestGet — CLI tests for ``manifest get``
# ---------------------------------------------------------------------------

class TestManifestGet:
    """Keep fetch options, result formatting and error codes compatible with progress enabled."""

    def test_get_success_plain(self):
        """Normal fetch still emits the existing manifest JSON."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output
        parsed = json.loads(result.output)
        assert parsed["schemaVersion"] == 2
        assert parsed["mediaType"] == OCI_IMAGE_MANIFEST

    def test_get_raw_flag_skips_parsing(self):
        """Raw mode preserves decoded text without requiring model parsing."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--raw"],
            )
        assert result.exit_code == 0, result.output
        assert '"schemaVersion"' in result.output

    def test_get_part_config(self):
        """Config extraction retains the descriptor output shape."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "config"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["mediaType"] == OCI_IMAGE_CONFIG
        assert data["digest"] == CONFIG_DIGEST

    def test_get_part_layers(self):
        """Layer extraction retains its JSON array output."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "layers"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert isinstance(data, list)
        assert len(data) == 1
        assert data[0]["digest"] == LAYER_DIGEST

    def test_get_part_annotations(self):
        """Annotation extraction preserves the existing field values."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "annotations"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "org.opencontainers.image.created" in data

    def test_get_part_subject_absent_exits_2(self):
        """A missing subject remains the existing selection error, not cancellation."""
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "subject"],
            )
        assert result.exit_code == 2

    def test_get_part_config_on_index_exits_2(self):
        """An index without config retains exit status two."""
        with _manifest_response(_INDEX_JSON, OCI_IMAGE_INDEX, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "config"],
            )
        assert result.exit_code == 2

    def test_get_part_and_raw_mutually_exclusive(self):
        result = _runner().invoke(
            regshape,
            ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}", "--part", "layers", "--raw"],
        )
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower()

    def test_get_404_exits_1(self):
        with patch("regshape.cli.manifest.get_manifest",
                   side_effect=ManifestError("manifest unknown", "MANIFEST_UNKNOWN")):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 1

    def test_get_auth_handled_by_transport(self):
        """CLI exits 0 when the transport layer resolves auth transparently.

        Bearer challenge/retry logic lives in RegistryClient and is covered by
        test_transport_client.py; the CLI only needs to propagate the result.
        """
        with _manifest_response(_MANIFEST_JSON, OCI_IMAGE_MANIFEST, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output

    def test_get_connection_error_exits_1(self):
        with patch("regshape.cli.manifest.get_manifest",
                   side_effect=requests.exceptions.ConnectionError("refused")):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 1

    def test_get_image_index_plain(self):
        """An index remains normal JSON output rather than a blob or progress record."""
        with _manifest_response(_INDEX_JSON, OCI_IMAGE_INDEX, DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "get", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["mediaType"] == OCI_IMAGE_INDEX


# ---------------------------------------------------------------------------
# TestManifestInfo  — CLI tests for ``manifest info``
# ---------------------------------------------------------------------------

class TestManifestInfo:

    def test_info_success_plain(self):
        with patch("regshape.cli.manifest.head_manifest",
                   return_value=(DIGEST, OCI_IMAGE_MANIFEST, 1234)):
            result = _runner().invoke(
                regshape,
                ["manifest", "info", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output
        assert "Digest" in result.output
        assert DIGEST in result.output
        assert "Media Type" in result.output

    def test_info_404_exits_1(self):
        with patch("regshape.cli.manifest.head_manifest",
                   side_effect=ManifestError("manifest not found", "MANIFEST_UNKNOWN")):
            result = _runner().invoke(
                regshape,
                ["manifest", "info", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# TestManifestDescriptor  — CLI tests for ``manifest descriptor``
# ---------------------------------------------------------------------------

class TestManifestDescriptor:

    def test_descriptor_returns_json(self):
        with patch("regshape.cli.manifest.head_manifest",
                   return_value=(DIGEST, OCI_IMAGE_MANIFEST, 1234)):
            result = _runner().invoke(
                regshape,
                ["manifest", "descriptor", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert data["mediaType"] == OCI_IMAGE_MANIFEST
        assert data["digest"] == DIGEST
        assert data["size"] == 1234

    def test_descriptor_fields_are_oci_wire_names(self):
        """Output uses camelCase OCI wire-format field names."""
        with patch("regshape.cli.manifest.head_manifest",
                   return_value=(DIGEST, OCI_IMAGE_MANIFEST, 999)):
            result = _runner().invoke(
                regshape,
                ["manifest", "descriptor", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 0, result.output
        data = json.loads(result.output)
        assert "mediaType" in data
        assert "digest" in data
        assert "size" in data
        assert "media_type" not in data

    def test_descriptor_404_exits_1(self):
        with patch("regshape.cli.manifest.head_manifest",
                   side_effect=ManifestError("manifest not found", "MANIFEST_UNKNOWN")):
            result = _runner().invoke(
                regshape,
                ["manifest", "descriptor", "-i", f"{REGISTRY}/{REPO}:{TAG}"],
            )
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# TestManifestPut  — CLI tests for ``manifest put``
# ---------------------------------------------------------------------------

class TestManifestPut:

    def test_put_success_from_file(self, tmp_path):
        manifest_file = tmp_path / "manifest.json"
        manifest_file.write_text(_MANIFEST_JSON)

        with patch("regshape.cli.manifest.push_manifest", return_value=DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "put", "-i", f"{REGISTRY}/{REPO}:v2",
                 "--file", str(manifest_file)],
            )
        assert result.exit_code == 0, result.output
        assert "Pushed:" in result.output

    def test_put_stdin(self):
        with patch("regshape.cli.manifest.push_manifest", return_value=DIGEST):
            result = _runner().invoke(
                regshape,
                ["manifest", "put", "-i", f"{REGISTRY}/{REPO}:v2", "--stdin"],
                input=_MANIFEST_JSON,
            )
        assert result.exit_code == 0, result.output

    def test_put_requires_file_or_stdin(self):
        result = _runner().invoke(
            regshape,
            ["manifest", "put", "-i", f"{REGISTRY}/{REPO}:v2"],
        )
        assert result.exit_code != 0

    def test_put_file_and_stdin_mutually_exclusive(self, tmp_path):
        manifest_file = tmp_path / "manifest.json"
        manifest_file.write_text(_MANIFEST_JSON)
        result = _runner().invoke(
            regshape,
            ["manifest", "put", "-i", f"{REGISTRY}/{REPO}:v2",
             "--file", str(manifest_file), "--stdin"],
        )
        assert result.exit_code != 0

    def test_put_error_exits_1(self, tmp_path):
        manifest_file = tmp_path / "manifest.json"
        manifest_file.write_text(_MANIFEST_JSON)

        with patch("regshape.cli.manifest.push_manifest",
                   side_effect=ManifestError("manifest invalid", "MANIFEST_INVALID")):
            result = _runner().invoke(
                regshape,
                ["manifest", "put", "-i", f"{REGISTRY}/{REPO}:v2",
                 "--file", str(manifest_file)],
            )
        assert result.exit_code == 1


# ---------------------------------------------------------------------------
# TestManifestDelete  — CLI tests for ``manifest delete``
# ---------------------------------------------------------------------------

class TestManifestDelete:

    @pytest.mark.parametrize("digest", ["sha384:abc", "sha256:abc"])
    def test_invalid_digest_is_a_usage_error_without_delete(self, digest):
        """Library validation maps unsupported/truncated digests to exit 2."""
        with patch("regshape.libs.transport.RegistryClient.delete") as delete_request:
            result = _runner().invoke(
                regshape,
                ["manifest", "delete", "-i", f"{REGISTRY}/{REPO}@{digest}"],
            )
        assert result.exit_code == 2, result.output
        assert "manifest delete requires a digest reference" in result.output
        delete_request.assert_not_called()

    def test_delete_success_plain(self):
        with patch("regshape.cli.manifest.delete_manifest", return_value=None):
            result = _runner().invoke(
                regshape,
                ["manifest", "delete", "-i", f"{REGISTRY}/{REPO}@{DIGEST}"],
            )
        assert result.exit_code == 0, result.output
        assert "Deleted:" in result.output
        assert DIGEST in result.output

    def test_delete_tag_reference_rejected(self):
        """Deleting by tag exits with code 2 — OCI requires digest."""
        result = _runner().invoke(
            regshape,
            ["manifest", "delete", "-i", f"{REGISTRY}/{REPO}:latest"],
        )
        assert result.exit_code == 2

    def test_delete_404_exits_1(self):
        with patch("regshape.cli.manifest.delete_manifest",
                   side_effect=ManifestError("manifest not found", "MANIFEST_UNKNOWN")):
            result = _runner().invoke(
                regshape,
                ["manifest", "delete", "-i", f"{REGISTRY}/{REPO}@{DIGEST}"],
            )
        assert result.exit_code == 1
