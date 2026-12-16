"""Exercise thin metadata CLI adapters, scriptable output and pre-effect failures.

Real SDK receivers use synthetic byte-exact registries. Native receipt/publication
is skipped on Windows; usage validation and command-surface checks remain portable.
"""

import json
import os
from unittest.mock import patch

import pytest

from regshape.cli.main import regshape
from regshape.cli.progress import ProgressDisplay
from regshape.libs.artifacts import ArtifactProgress, MetadataLevel
from regshape.libs.artifacts.graph import OCI_MANIFEST
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.transport import RegistryClient
from regshape.tests.artifact_fixtures import Registry, address, document, edge
from regshape.tests.test_artifact_options import runner as runner  # noqa: PLC0414
from regshape.tests.test_artifact_selection import PLATFORM, _image, _registry
from regshape.tests.test_manifest_cli_progress import reset_telemetry as reset_telemetry  # noqa: PLC0414

SOURCE = "registry.example/repo:moving"
native = pytest.mark.skipif(os.name == "nt", reason="Existing native metadata receipt requires POSIX")


def _invoke(runner, registry, args):
    """Replace only credential/HTTP boundaries while executing actual CLI, SDK and receivers."""
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch.object(RegistryClient, "get", side_effect=registry.get),
    ):
        return runner.invoke(regshape, args)


@native
@pytest.mark.parametrize("structured", [False, True])
def test_generic_matches_are_full_deduplicated_leaf_references(runner, tmp_path, monkeypatch, structured):
    """Descriptor enumeration emits no root/header or duplicate identity and downloads no leaf bodies."""
    monkeypatch.setattr("regshape.libs.artifacts.inspection.tempfile.gettempdir", lambda: str(tmp_path))
    first, other = _image(), _image(author="other")
    registry = _registry(first, first, other)
    result = _invoke(runner, registry, ["artifact", "inspect", "-a", SOURCE, *(["--json"] if structured else [])])
    assert result.exit_code == 0, (result.output, result.exception)
    expected = [f"registry.example/repo@{address(image[0])}" for image in (first, other)]
    assert (json.loads(result.stdout) if structured else result.stdout.splitlines()) == expected
    assert registry.calls == ["/v2/repo/manifests/moving"]
    assert list(tmp_path.iterdir()) == []


@native
@pytest.mark.parametrize("structured", [False, True])
def test_complete_no_match_is_successful_empty_output(runner, structured):
    """Complete no-match uses the exact text/JSON empty contract and exit zero."""
    registry = _registry(_image())
    result = _invoke(runner, registry, [
        "artifact", "inspect", "-a", SOURCE, "--filter", "descriptor.size < 0",
        *(["--json"] if structured else []),
    ])
    assert result.exit_code == 0, result.exception
    assert result.stdout == ("[]\n" if structured else "No matching artifacts found.\n")


@native
@pytest.mark.parametrize("structured", [False, True])
def test_incomplete_generic_never_emits_partial_success(runner, structured):
    """An unresolved possible candidate suppresses the entire otherwise nonempty success list."""
    good = _image()
    opaque = document(config=edge(b"{}", "application/example.config"), layers=[])
    root = document(children=[
        edge(good[0], OCI_MANIFEST, platform=PLATFORM),
        edge(opaque, OCI_MANIFEST, platform=PLATFORM),
    ])
    registry = Registry(root, {address(raw): raw for raw in (*good, opaque)})
    result = _invoke(runner, registry, [
        "artifact", "inspect", "-a", SOURCE, "--filter", 'config.os == "linux"',
        *(["--json"] if structured else []),
    ])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "incomplete" in result.stderr


@native
def test_query_inference_and_explicit_ceiling_are_delegated(runner):
    """Mixed source conditions are compiled by the SDK and only required configs are received."""
    from regshape.libs.artifacts import inspect_artifact

    image = _image(author="wanted")
    registry = _registry(image)
    with patch("regshape.cli.inspection.inspect_artifact", wraps=inspect_artifact) as inspect:
        result = _invoke(runner, registry, [
            "artifact", "inspect", "-a", SOURCE, "--filter", 'config.author == "wanted"',
            "--metadata", "configs", "--max-config-bytes", "1024", "--json",
        ])
    assert result.exit_code == 0, result.exception
    assert inspect.call_args.kwargs["query"].required_metadata is MetadataLevel.CONFIGS
    assert inspect.call_args.kwargs["metadata"] is MetadataLevel.CONFIGS
    assert inspect.call_args.kwargs["limits"].max_config_bytes == 1024
    assert json.loads(result.stdout) == [f"registry.example/repo@{address(image[0])}"]
    assert not any(path.endswith(address(image[2])) for path in registry.calls)


@native
@pytest.mark.parametrize("direct", [False, True])
def test_platform_schema_provenance_and_honest_root_pin(runner, direct):
    """Platform JSON delegates the version-one SDK schema and distinguishes root/leaf identities."""
    image = _image()
    registry = Registry(image[0], {address(raw): raw for raw in image}) if direct else _registry(image, image)
    result = _invoke(runner, registry, ["manifest", "platforms", "-a", SOURCE, "--json", "--no-progress"])
    assert result.exit_code == 0, (result.output, result.exception)
    value = json.loads(result.stdout)
    assert set(value) == {"schema_version", "source", "resolved_reference", "root", "complete", "platforms", "excluded", "issues"}
    assert value["schema_version"] == 1 and value["complete"]
    assert value["resolved_reference"] == f"registry.example/repo@{address(registry.root)}"
    candidate = value["platforms"][0]
    assert candidate["manifest"]["digest"] == address(image[0])
    assert candidate["evidence"] == ("config" if direct else "index-descriptor")
    assert len(candidate["occurrences"]) == (1 if direct else 2)
    assert candidate["occurrences"][0]["parent_digest"] == (None if direct else address(registry.root))
    assert len(registry.calls) == (2 if direct else 1)


@native
def test_missing_indexed_platform_has_diagnostic_json_and_nonzero_exit(runner):
    """Missing indexed claims fail closed without an implicit sibling-config query."""
    registry = _registry(_image(), platforms=[None])
    result = _invoke(runner, registry, ["manifest", "platforms", "-a", SOURCE, "--json"])
    assert result.exit_code == 1
    value = json.loads(result.stdout)
    assert not value["complete"]
    assert value["issues"][0]["code"] == "indexed-platform-incomplete"
    assert registry.calls == ["/v2/repo/manifests/moving"]


@native
def test_platform_text_retains_full_identity_and_occurrences(runner):
    """Human output includes all platform/provenance fields and untruncated candidate addresses."""
    image = _image()
    registry = _registry(image, image)
    result = _invoke(runner, registry, ["manifest", "platforms", "-a", SOURCE])
    assert result.exit_code == 0, result.exception
    for text in ("linux/arm64/v8", address(image[0]), "OS VERSION", "OS FEATURES",
                 "index-descriptor", "Occurrence:", "Layers downloaded: 0"):
        assert text in result.stdout
    assert "path=[0]" in result.stdout and "path=[1]" in result.stdout


@pytest.mark.parametrize("group,command", [("artifact", "inspect"), ("manifest", "platforms")])
def test_new_commands_expose_no_legacy_aliases(runner, group, command):
    """New command surfaces accept preferred source names only."""
    help_result = runner.invoke(regshape, [group, command, "--help"])
    assert help_result.exit_code == 0
    assert "--artifact" in help_result.stdout
    assert "--image-ref" not in help_result.stdout
    with patch("regshape.cli.inspection.RegistryClient") as client:
        rejected = runner.invoke(regshape, [group, command, "--image-ref", SOURCE])
    assert rejected.exit_code == 2
    client.assert_not_called()


@pytest.mark.parametrize("options", [
    ["--filter", 'config.os == "linux"', "--metadata", "manifests"],
    ["--filter", 'config.config.Labels["private"] == sensitive-literal'],
    ["--filter", "descriptor.size == 1"] * 65,
])
def test_query_usage_errors_precede_credentials_telemetry_and_logs(runner, tmp_path, options):
    """Safe one-based library diagnostics never reveal sensitive filter text or create logs."""
    with (
        patch("regshape.cli.inspection.RegistryClient") as client,
        patch("regshape.cli.telemetry.telemetry_session") as telemetry,
    ):
        result = runner.invoke(regshape, [
            "--log-file", str(tmp_path / "log"), "artifact", "inspect", "-a", SOURCE, *options, "--json",
        ])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "condition" in result.stderr.lower()
    assert "sensitive-literal" not in result.stderr
    assert "private" not in result.stderr
    client.assert_not_called()
    telemetry.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_filter_diagnostic_retains_one_based_option_and_utf8_offset(runner):
    """CLI forwarding preserves SDK byte positions rather than Unicode-character offsets."""
    prefix = 'config.config.Labels["\u00e9"] == "ok" '
    with patch("regshape.cli.inspection.RegistryClient") as client:
        result = runner.invoke(regshape, [
            "artifact", "inspect", "-a", SOURCE,
            "--filter", "descriptor.size >= 0", "--filter", prefix + "?",
        ])
    assert result.exit_code == 2
    assert f"condition 2 at byte {len(prefix.encode('utf-8')) + 1}" in result.stderr
    assert prefix not in result.stderr
    client.assert_not_called()


@pytest.mark.parametrize("options", [
    ["--platform", "linux/arm64", "--platform", "linux/arm64"],
    ["--platform", "linux/arm64", "--os-version", "A", "--os-version", "A"],
    ["--platform", "linux/amd64,linux/arm64"],
    ["--os-version", "A"], ["--metadata", "descriptors"], ["--max-metadata-bytes", "1024"],
    ["--platform", "linux/arm64", "--max-total-bytes", "1024", "--max-metadata-bytes", "1025"],
    ["--filter", 'config.os == "linux"', "--metadata", "manifests"],
])
def test_invalid_pull_selection_precedes_effects(runner, tmp_path, options):
    """Selection usage errors occur before native probes, credentials and telemetry creation."""
    with (
        patch("regshape.cli.artifact.RegistryClient") as client,
        patch("regshape.cli.telemetry.telemetry_session") as telemetry,
    ):
        result = runner.invoke(regshape, [
            "--log-file", str(tmp_path / "log"), "artifact", "pull", "-a", SOURCE,
            "-o", str(tmp_path / "out"), *options, "--json",
        ])
    assert result.exit_code == 2, (result.output, result.exception)
    assert result.stdout == ""
    client.assert_not_called()
    telemetry.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@native
@pytest.mark.parametrize("structured", [False, True])
def test_selected_pull_exposes_scope_without_changing_default_output(runner, tmp_path, structured):
    """CLI delegates selected scope and emits its attribution only after successful publication."""
    image = _image()
    registry = _registry(image)
    result = _invoke(runner, registry, [
        "artifact", "pull", "-a", SOURCE, "-o", str(tmp_path / "selected"),
        "--platform", "linux/arm64", *(["--json"] if structured else []),
    ])
    assert result.exit_code == 0, (result.output, result.exception)
    if structured:
        value = json.loads(result.stdout)
        assert value["selection"]["scope"] == "selected-image-closure"
        assert value["root"]["digest"] == address(image[0])
        assert value["resolved_reference"].endswith(address(registry.root))
    else:
        assert result.stdout.startswith("Downloaded selected platform image.")
        assert "Scope: selected image closure; original index not retained" in result.stdout
        assert f"Selected: registry.example/repo@{address(image[0])}" in result.stdout
    default = _invoke(runner, _registry(image), [
        "artifact", "pull", "-a", SOURCE, "-o", str(tmp_path / "default"),
        "--max-config-bytes", "1", "--json",
    ])
    assert default.exit_code == 0, default.exception
    assert "selection" not in json.loads(default.stdout)


@native
def test_selected_progress_separates_examined_metadata_and_accepted_content(runner, tmp_path):
    """Source-only indexes are never reported as accepted selected content; cache reuse keeps IDs."""
    events = []
    original = ProgressDisplay.observe

    def observe(display, event):
        """Capture real SDK events while retaining the actual renderer's lifecycle checks."""
        events.append(event)
        return original(display, event)

    image = _image()
    registry = _registry(image)
    with patch.object(ProgressDisplay, "observe", autospec=True, side_effect=observe):
        result = _invoke(runner, registry, [
            "artifact", "pull", "-a", SOURCE, "-o", str(tmp_path / "out"),
            "--platform", "linux/arm64", "--json",
        ])
    assert result.exit_code == 0, result.exception
    assert {event.scope for event in events if event.digest == address(registry.root)} == {"metadata"}
    for raw in image[:2]:
        related = [event for event in events if event.digest == address(raw)]
        assert {event.scope for event in related} == {"metadata", "content"}
        assert len({event.transfer_id for event in related}) == 1


@native
@pytest.mark.parametrize("group,command", [("artifact", "inspect"), ("manifest", "platforms")])
def test_metadata_scenario_timing_is_named_and_stderr_only(runner, group, command):
    """Both metadata workflows time real SDK receipt without contaminating structured results."""
    registry = _registry(_image())
    result = _invoke(runner, registry, [
        group, command, "-a", SOURCE, "--json", "--time-scenarios", "--no-progress",
    ])
    assert result.exit_code == 0, result.exception
    json.loads(result.stdout)
    assert f"{group} {command}" in result.stderr
    assert "telemetry" in result.stderr


def test_non_observer_stderr_failure_preserves_original_exception(runner):
    """A failed diagnostic sink must not be wrapped and retried through the same stderr."""
    primary = OSError("synthetic diagnostic failure")

    def fail(_client, _repo, _reference, **kwargs):
        """Model a telemetry-proxy failure reported by the real progress owner."""
        kwargs["progress_callback"].__self__.display.sink_failed = True
        raise primary

    with patch("regshape.cli.inspection.inspect_artifact", side_effect=fail):
        result = _invoke(runner, _registry(_image()), ["artifact", "inspect", "-a", SOURCE])
    assert result.exception is primary


@native
def test_supported_query_surfaces_opaque_entry_diagnostics_without_changing_list(runner):
    """Nonfatal SDK issues are safe stderr diagnostics, not silent omissions or stdout headers."""
    image = _image()
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM),
        edge(b"opaque", "application/example.unknown"),
    ])
    result = _invoke(runner, Registry(root), ["artifact", "inspect", "-a", SOURCE, "--json"])
    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout) == [f"registry.example/repo@{address(image[0])}"]
    assert "unsupported-media-type" in result.stderr
    assert address(b"opaque") in result.stderr


@pytest.mark.parametrize("validation", [False, True])
def test_embedded_metadata_terminal_attribution_is_not_downloaded(validation):
    """Receipt-only completion preserves embedded provenance in ordinary and validation displays."""
    from regshape.tests.test_progress_display import Terminal

    terminal = Terminal()
    with ProgressDisplay(
        stream=terminal, columns=lambda: 160, validation=validation, single_row=validation,
    ) as display:
        display.observe(ArtifactProgress(
            "metadata", "blob", "stored", "sha256:" + "a" * 64, "config", 12, 12,
            source="embedded", scope="metadata",
        ))
    text = "\n".join(terminal.rows)
    assert "Stored (embedded)" in text
    assert "Downloaded" not in text


@native
@pytest.mark.parametrize("mismatch", [False, True])
def test_selection_recovery_hint_matches_the_failure_reason(runner, tmp_path, mismatch):
    """Refinement is suggested for ambiguity, not for contradictory verified image content."""
    if mismatch:
        registry = _registry(_image({"os": "windows", "architecture": "arm64", "variant": "v8"}))
    else:
        registry = _registry(_image(), _image(author="other"))
    result = _invoke(runner, registry, [
        "artifact", "pull", "-a", SOURCE, "-o", str(tmp_path / "out"), "--platform", "linux/arm64",
    ])
    assert result.exit_code == 1
    assert ("Refine filters/platform" in result.stderr) is (not mismatch)
    assert "No output was published." in result.stderr
