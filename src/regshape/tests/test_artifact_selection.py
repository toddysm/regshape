"""Verify pinned single-image selection, metadata accounting and pre-layer fences.

Synthetic byte-exact registries exercise the real receivers and recursive layout
acceptance without public registries, credentials or large layer fixtures.
"""

import base64
import json
import os
from unittest.mock import patch

import pytest

from regshape.libs.artifacts import (
    ArtifactFormat,
    ArtifactLimits,
    ArtifactSelectionError,
    InspectionLimits,
    MetadataLevel,
    PlatformSelector,
    compile_filters,
    discover_platforms,
    preflight_artifact_pull,
    pull_artifact,
    select_platform,
    snapshot_layout,
)
from regshape.libs.artifacts.graph import OCI_INDEX, OCI_MANIFEST
from regshape.libs.auth.credentials import RegistryCredentials
from regshape.libs.blobs import DownloadOptions
from regshape.libs.errors import ArtifactError
from regshape.libs.layout import push_layout
from regshape.libs.transport import RegistryClient
from regshape.tests.artifact_fixtures import Registry, address, document, edge
from regshape.tests.test_artifact_push import ObjectRegistry
from regshape.tests.test_blob_batch import _client

CONFIG = "application/vnd.oci.image.config.v1+json"
PLATFORM = {"os": "linux", "architecture": "arm64", "variant": "v8"}
native = pytest.mark.skipif(os.name == "nt", reason="Native artifact publication requires POSIX")


def _image(platform=None, *, layer=b"selected layer", subject=None, **extra):
    """Create one original image/config/layer closure with optional subject and config extensions."""
    config = json.dumps({**(PLATFORM if platform is None else platform), **extra}).encode()
    leaf = document(config=edge(config, CONFIG), layers=[edge(layer)], subject=subject)
    return leaf, config, layer


def _registry(*images, platforms=None):
    """Index independent byte closures and expose every immutable object for real receipt."""
    platforms = platforms if platforms is not None else [PLATFORM] * len(images)
    root = document(children=[
        edge(image[0], OCI_MANIFEST, **({"platform": platform} if platform is not None else {}))
        for image, platform in zip(images, platforms)
    ])
    return Registry(root, {address(raw): raw for image in images for raw in image})


@pytest.mark.parametrize("value", ["linux", "linux/", "/arm64", "linux/arm64/", "linux/arm64/v8/x", "linux/amd64,linux/arm64"])
def test_selector_rejects_non_single_platform_grammar(value):
    """Selector grammar rejects lists and empty/extra components without echoing input."""
    with pytest.raises(ValueError) as caught:
        PlatformSelector.parse(value)
    assert value not in str(caught.value)


def test_selector_normalizes_only_tokens_and_preserves_exact_version():
    """OS/architecture/variant lowercase; version remains an exact case-sensitive value."""
    selector = PlatformSelector.parse("WINDOWS/ARM64/V8", os_version="Build.A")
    assert selector.to_dict() == {
        "os": "windows", "architecture": "arm64", "variant": "v8", "os_version": "Build.A",
    }


@native
@pytest.mark.parametrize("mode", ["legacy", "serial", "pooled"])
@pytest.mark.parametrize("output_format", list(ArtifactFormat))
def test_pinned_selected_closure_preserves_original_bytes_and_counts(tmp_path, mode, output_format):
    """One resolution/cached config serves both formats and transports without sibling payloads."""
    image = _image()
    other = _image({"os": "linux", "architecture": "amd64"}, layer=b"unwanted layer")
    registry = _registry(image, other, platforms=[PLATFORM, {"os": "linux", "architecture": "amd64"}])
    source_root = registry.root
    registry.after_get = lambda path: setattr(registry, "root", other[0])
    events = []
    options = {
        "legacy": DownloadOptions.legacy(), "serial": DownloadOptions(concurrency=1),
        "pooled": DownloadOptions(concurrency=3),
    }[mode]
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            output_format=output_format, platform=PlatformSelector.parse("linux/arm64"),
            download_options=options, progress_callback=events.append,
        )
    assert registry.calls == [
        "/v2/repo/manifests/moving", f"/v2/repo/manifests/{address(image[0])}",
        f"/v2/repo/blobs/{address(image[1])}", f"/v2/repo/blobs/{address(image[2])}",
    ]
    assert result.root.digest == address(image[0])
    assert result.resolved_reference.endswith(address(source_root))
    assert result.selection.source_root.digest == address(source_root)
    assert result.selection.metadata_objects == 1
    assert result.selection.metadata_bytes == len(source_root)
    assert result.bytes_stored == sum(map(len, image))
    assert result.bytes_downloaded == sum(map(len, image))
    assert (result.indexes, result.manifests, result.blobs) == (0, 1, 2)
    assert result.to_dict()["selection"]["requested"]["variant"] is None
    with snapshot_layout(tmp_path / "out") as snapshot:
        assert snapshot.graph.roots[0].digest == address(image[0])
        assert {item.digest for item in snapshot.graph.objects} == {address(raw) for raw in image}
        assert snapshot.store.verify(address(image[0]), len(image[0]), cap=10000) == image[0]
        wrapper = json.loads(snapshot.wrapper_bytes)
        assert wrapper["manifests"][0]["platform"] == PLATFORM
        assert wrapper["manifests"][0]["annotations"]["org.opencontainers.image.ref.name"] == "moving"
    for raw in image:
        identities = {event.transfer_id for event in events if event.digest == address(raw)}
        assert len(identities) == 1


@native
@pytest.mark.parametrize("selector,reason", [
    ("linux/amd64", "no-match"), ("linux/arm64", "ambiguous"),
    ("linux/arm64/v9", "no-match"),
])
def test_no_match_and_ambiguity_stop_before_candidate_receipt(tmp_path, selector, reason):
    """Never pick the first matching digest or interpret an omitted variant as v8."""
    registry = _registry(_image(), _image(layer=b"another image"))
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse(selector))
    assert caught.value.reason == reason
    assert registry.calls == ["/v2/repo/manifests/moving"]
    assert not (tmp_path / "out").exists()


@native
@pytest.mark.parametrize("missing", ["os", "architecture", "variant", "os.version"])
def test_missing_required_platform_evidence_never_fetches_sibling_configs(tmp_path, missing):
    """Required unknown indexed evidence stays incomplete rather than probing unrelated configs."""
    known = {**PLATFORM, "os.version": "Build.A"}
    del known[missing]
    registry = _registry(_image(), platforms=[known])
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64/v8", os_version="Build.A"),
        )
    assert caught.value.reason == "incomplete"
    assert registry.calls == ["/v2/repo/manifests/moving"]


@native
@pytest.mark.parametrize("field,value", [("os", "windows"), ("architecture", "amd64"), ("variant", "v9"), ("os.version", "Other"), ("os.features", ["other"])])
def test_chosen_config_conflicts_fail_before_layers(tmp_path, field, value):
    """Known descriptor and verified config claims must agree, including optional shared fields."""
    known = {**PLATFORM, "os.version": "Build.A", "os.features": ["feature"]}
    image = _image({**known, field: value})
    registry = _registry(image, platforms=[known])
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"))
    assert caught.value.reason == "config-mismatch"
    assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls
    assert not (tmp_path / "out").exists()


@native
def test_optional_descriptor_fallback_and_duplicate_contexts(tmp_path):
    """Absent optional config fields retain descriptor evidence; duplicate digests are not ambiguity."""
    image = _image({"os": "linux", "architecture": "arm64"})
    registry = _registry(image, image)
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64/v8"),
    )
    assert result.selection.platform.to_dict() == PLATFORM
    assert result.selection.field_evidence["variant"] == "index-descriptor"
    assert registry.calls.count(f"/v2/repo/manifests/{address(image[0])}") == 1
    assert registry.calls.count(f"/v2/repo/blobs/{address(image[1])}") == 1


@native
@pytest.mark.parametrize("direct", [True, False])
def test_config_filters_select_one_leaf_on_the_same_snapshot(tmp_path, direct):
    """Generic config selection verifies one chosen image and reports only source-only metadata."""
    image = _image(author="wanted")
    other = _image(layer=b"other", author="unwanted")
    registry = Registry(image[0], {address(raw): raw for raw in image}) if direct else _registry(image, other)
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out",
        filters=compile_filters(['config.author == "wanted"']),
    )
    assert result.root.digest == address(image[0])
    assert result.selection.requested is None
    assert result.selection.filter_count == 1
    assert registry.calls.count("/v2/repo/manifests/moving") == 1
    assert registry.calls.count(f"/v2/repo/blobs/{address(image[1])}") == 1
    assert f"/v2/repo/blobs/{address(other[2])}" not in registry.calls
    assert result.selection.metadata_objects == (0 if direct else 3)


@native
@pytest.mark.parametrize("embedded", [False, True])
def test_selected_metadata_and_whole_pull_budgets_are_charged_once(tmp_path, embedded):
    """Exact metadata/whole-content boundaries pass; a one-byte deficit fails without output."""
    leaf, config, layer = _image()
    if embedded:
        leaf = document(
            config=edge(config, CONFIG, data=base64.b64encode(config).decode()),
            layers=[edge(layer)],
        )
    image = (leaf, config, layer)
    registry = _registry(image)
    metadata_bytes = len(registry.root) + len(leaf) + len(config)
    total_bytes = metadata_bytes + len(layer)
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "good",
        platform=PlatformSelector.parse("linux/arm64"),
        limits=ArtifactLimits(max_total_bytes=total_bytes),
        inspection_limits=InspectionLimits(max_total_bytes=metadata_bytes),
        metadata=MetadataLevel.DESCRIPTORS,
    )
    assert result.bytes_stored == sum(map(len, image))
    assert result.selection.metadata_bytes == len(registry.root)
    for kind in ("metadata", "global"):
        failed = _registry(image)
        with pytest.raises(ArtifactError):
            pull_artifact(
                failed, "repo", "moving", tmp_path / kind,
                platform=PlatformSelector.parse("linux/arm64"),
                limits=ArtifactLimits(max_total_bytes=total_bytes - (kind == "global")),
                inspection_limits=InspectionLimits(max_total_bytes=metadata_bytes - (kind == "metadata")),
            )
        assert not (tmp_path / kind).exists()
        assert f"/v2/repo/blobs/{address(layer)}" not in failed.calls


@native
@pytest.mark.parametrize("kind", ["same", "index", "different", "unknown", "non-image"])
def test_subject_fence_before_any_layers(tmp_path, kind):
    """Only complete known same-platform subject images may enter the selected closure."""
    subject = _image(
        {} if kind == "unknown" else {"os": "windows", "architecture": "arm64", "variant": "v8"}
        if kind == "different" else None,
        layer=b"subject layer",
    )
    subject_type = OCI_MANIFEST
    if kind == "index":
        subject = (document(children=[]),)
        subject_type = OCI_INDEX
    if kind == "non-image":
        subject = (document(config=edge(b"opaque"), layers=[]), b"opaque")
    image = _image(subject=edge(subject[0], subject_type))
    registry = _registry(image)
    registry.objects.update({address(raw): raw for raw in subject})
    if kind == "same":
        result = pull_artifact(
            registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"),
        )
        with snapshot_layout(tmp_path / "out") as snapshot:
            assert {item.digest for item in snapshot.graph.objects} == {
                address(raw) for raw in (*image, *subject)
            }
        assert result.manifests == 2
    else:
        with pytest.raises(ArtifactSelectionError) as caught:
            pull_artifact(
                registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"),
            )
        assert caught.value.reason == "subject-scope"
        assert not (tmp_path / "out").exists()
        assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls
        assert not any(path.endswith(address(b"subject layer")) for path in registry.calls)


@native
def test_invalid_selection_policy_precedes_effects(tmp_path):
    """Preflight rejects invalid ceilings and budgets without receipt or filesystem publication."""
    cases = [
        {"metadata": MetadataLevel.CONFIGS},
        {"inspection_limits": InspectionLimits()},
        {"platform": "linux/arm64"},
        {"filters": compile_filters(['config.os == "linux"']), "metadata": MetadataLevel.DESCRIPTORS},
        {"platform": PlatformSelector.parse("linux/arm64"), "limits": ArtifactLimits(max_total_bytes=5),
         "inspection_limits": InspectionLimits(max_total_bytes=6)},
    ]
    for kwargs in cases:
        with pytest.raises(ValueError):
            preflight_artifact_pull("registry.example", "repo", "moving", tmp_path / "out", **kwargs)
    assert list(tmp_path.iterdir()) == []


@native
def test_selection_observer_error_identity_and_unfiltered_defaults(tmp_path):
    """Observer failures retain identity; omitted selection preserves default full-graph schema."""
    image = _image()
    error = ArtifactError("caller observer")

    def observe(event):
        """Cancel chosen-config receipt with the caller's exact exception object."""
        if event.digest == address(image[1]):
            raise error

    with pytest.raises(ArtifactError) as caught:
        pull_artifact(
            _registry(image), "repo", "moving", tmp_path / "failed",
            platform=PlatformSelector.parse("linux/arm64"), progress_callback=observe,
        )
    assert caught.value is error
    assert not (tmp_path / "failed").exists()
    result = pull_artifact(_registry(image), "repo", "moving", tmp_path / "full")
    assert result.selection is None
    assert "selection" not in result.to_dict()
    assert result.indexes == 1


@native
def test_pure_selection_retains_all_occurrences(tmp_path, monkeypatch):
    """The public pure selector normalizes constraints and returns compatible digest duplicates."""
    image = _image()
    monkeypatch.setattr("regshape.libs.artifacts.inspection.tempfile.gettempdir", lambda: str(tmp_path))
    discovery = discover_platforms(_registry(image, image), "repo", "moving")
    candidate = select_platform(discovery, PlatformSelector.parse("LINUX/ARM64"))
    assert candidate.manifest.digest == address(image[0])
    assert [item.path for item in candidate.occurrences] == [(0,), (1,)]


@native
@pytest.mark.parametrize("output_format", list(ArtifactFormat))
def test_selected_layout_pushes_original_image_not_source_index(tmp_path, output_format):
    """Recursive push publishes original selected bytes/digest from either accepted output format."""
    image = _image()
    other = _image({"os": "linux", "architecture": "amd64"}, layer=b"not selected")
    source = _registry(image, other, platforms=[PLATFORM, {"os": "linux", "architecture": "amd64"}])
    registry = ObjectRegistry(source.root, source.objects)
    with (
        patch("regshape.libs.transport.client.resolve_auth_credentials", return_value=RegistryCredentials(None, None)),
        patch("regshape.libs.decorators.call_details.requests.request", side_effect=registry.respond) as send,
        patch("requests.Session.request", side_effect=send),
    ):
        result = pull_artifact(
            _client(), "source", "moving", tmp_path / "out",
            output_format=output_format, platform=PlatformSelector.parse("linux/arm64"),
        )
        push_layout(tmp_path / "out", _client(), "dest")
    assert registry.references["moving"] == result.root.digest == address(image[0])
    assert registry.documents[-1] == ("moving", image[0])
    assert registry.objects == {address(raw): raw for raw in image}


@native
def test_subject_budget_exhaustion_is_a_scope_failure(tmp_path):
    """Required subject inspection cannot exceed metadata caps or begin either image's layers."""
    subject = _image(layer=b"subject layer", author="larger subject config")
    image = _image(subject=edge(subject[0], OCI_MANIFEST))
    registry = _registry(image)
    registry.objects.update({address(raw): raw for raw in subject})
    cap = len(registry.root) + len(image[0]) + len(image[1]) + len(subject[0])
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64"),
            inspection_limits=InspectionLimits(max_total_bytes=cap),
        )
    assert caught.value.reason == "subject-scope"
    assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls
    assert f"/v2/repo/blobs/{address(subject[2])}" not in registry.calls


@native
def test_subject_feature_order_does_not_change_platform_identity(tmp_path):
    """OS feature sets are order-insensitive for both config agreement and subject scope."""
    subject = _image({**PLATFORM, "os.features": ["b", "a"]}, layer=b"subject layer")
    image = _image({**PLATFORM, "os.features": ["a", "b"]}, subject=edge(subject[0], OCI_MANIFEST))
    registry = _registry(image, platforms=[{**PLATFORM, "os.features": ["b", "a"]}])
    registry.objects.update({address(raw): raw for raw in subject})
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"),
    )
    assert result.manifests == 2


@native
def test_attestation_subject_descriptor_is_not_followed(tmp_path):
    """Known non-image subject descriptor context cannot be overridden by image-looking content."""
    subject = _image(layer=b"subject layer")
    image = _image(subject=edge(
        subject[0], OCI_MANIFEST, annotations={"vnd.docker.reference.type": "attestation-manifest"},
    ))
    registry = _registry(image)
    registry.objects.update({address(raw): raw for raw in subject})
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"),
        )
    assert caught.value.reason == "subject-scope"
    assert f"/v2/repo/manifests/{address(subject[0])}" not in registry.calls


@native
def test_source_and_selected_edges_share_one_invocation_budget(tmp_path):
    """Discovery-only index edges and later chosen-image edges cannot each spend the full cap."""
    image = _image()
    registry = _registry(image)
    with pytest.raises(ArtifactError, match="max_edges") as caught:
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out", platform=PlatformSelector.parse("linux/arm64"),
            limits=ArtifactLimits(max_edges=3),
        )
    assert type(caught.value) is ArtifactError
    assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls


@native
@pytest.mark.parametrize("with_platform", [False, True])
def test_filters_do_not_hide_conflicting_occurrences(tmp_path, with_platform):
    """A rejected occurrence cannot conceal contradictory platform claims for a chosen digest."""
    image = _image()
    registry = _registry(image, image, platforms=[PLATFORM, {**PLATFORM, "os": "windows"}])
    with pytest.raises(ArtifactError, match="Conflicting platform"):
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64") if with_platform else None,
            filters=compile_filters(['descriptor.platform.os == "linux"']),
        )
    assert registry.calls == ["/v2/repo/manifests/moving"]


@native
@pytest.mark.parametrize("mode", ["legacy", "pooled"])
def test_metadata_reused_as_selected_layer_is_not_charged_or_received_twice(tmp_path, mode):
    """A cached sibling config that is required selected content is not discovery-only overhead."""
    other = _image(author="other")
    selected_config = json.dumps({**PLATFORM, "author": "wanted"}).encode()
    selected_leaf = document(config=edge(selected_config, CONFIG), layers=[edge(other[1], CONFIG)])
    image = (selected_leaf, selected_config, other[1])
    registry = _registry(image, other)
    options = DownloadOptions.legacy() if mode == "legacy" else DownloadOptions(concurrency=3)
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            filters=compile_filters(['config.author == "wanted"']), download_options=options,
        )
    assert registry.calls.count(f"/v2/repo/blobs/{address(other[1])}") == 1
    assert result.selection.metadata_objects == 2
    assert result.selection.metadata_bytes == len(registry.root) + len(other[0])
    assert result.bytes_stored == sum(map(len, image))


@native
def test_existing_destination_rejects_before_selection_receipt(tmp_path):
    """A selected pull neither reads the registry nor modifies existing output."""
    output = tmp_path / "out"
    output.mkdir()
    (output / "sentinel").write_bytes(b"caller owned")
    registry = _registry(_image())
    with pytest.raises(ArtifactError, match="already exists"):
        pull_artifact(
            registry, "repo", "moving", output, platform=PlatformSelector.parse("linux/arm64"),
        )
    assert registry.calls == []
    assert (output / "sentinel").read_bytes() == b"caller owned"


@native
@pytest.mark.parametrize("output_format", list(ArtifactFormat))
@pytest.mark.parametrize("mode", ["legacy", "serial", "pooled"])
def test_embedded_selected_manifest_needs_no_registry_copy(tmp_path, output_format, mode):
    """Selected root retains inline data even when a preceding duplicate has no embedded body."""
    image = _image()
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM),
        edge(
            image[0], OCI_MANIFEST, platform=PLATFORM,
            data=base64.b64encode(image[0]).decode(),
        ),
    ])
    registry = Registry(root, {address(raw): raw for raw in image[1:]})
    options = {
        "legacy": DownloadOptions.legacy(), "serial": DownloadOptions(concurrency=1),
        "pooled": DownloadOptions(concurrency=3),
    }[mode]
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64"), download_options=options,
            output_format=output_format,
        )
    assert registry.calls == [
        "/v2/repo/manifests/moving",
        f"/v2/repo/blobs/{address(image[1])}", f"/v2/repo/blobs/{address(image[2])}",
    ]
    assert result.root.digest == address(image[0])
    assert result.embedded_objects == 1
    assert result.bytes_downloaded == len(image[1]) + len(image[2])
    with snapshot_layout(tmp_path / "out") as snapshot:
        assert snapshot.store.verify(address(image[0]), len(image[0]), cap=10000) == image[0]


@native
@pytest.mark.parametrize("with_platform", [False, True])
def test_known_non_image_unresolved_config_cannot_block_image_selection(tmp_path, with_platform):
    """Image selection excludes known opaque artifact configs instead of treating them as candidates."""
    image = _image()
    opaque_config = b"{}"
    non_image = document(config=edge(opaque_config, "application/example.config"), layers=[])
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM),
        edge(non_image, OCI_MANIFEST, artifactType="application/example.artifact"),
    ])
    registry = Registry(root, {address(raw): raw for raw in (*image, non_image, opaque_config)})
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out",
        platform=PlatformSelector.parse("linux/arm64") if with_platform else None,
        filters=compile_filters(['config.os == "linux"']),
    )
    assert result.root.digest == address(image[0])
    assert f"/v2/repo/blobs/{address(opaque_config)}" not in registry.calls


@native
@pytest.mark.parametrize("mode", ["legacy", "pooled"])
def test_cached_manifest_reused_as_selected_layer_is_not_received_again(tmp_path, mode):
    """Content can be metadata in one context and an opaque selected layer in another."""
    other = _image(author="other")
    config = json.dumps({**PLATFORM, "author": "wanted"}).encode()
    leaf = document(config=edge(config, CONFIG), layers=[edge(other[0], OCI_MANIFEST)])
    image = (leaf, config)
    registry = _registry(image, other)
    options = DownloadOptions.legacy() if mode == "legacy" else DownloadOptions(concurrency=3)
    with patch.object(RegistryClient, "get", side_effect=registry.get):
        result = pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            filters=compile_filters(['config.author == "wanted"']), download_options=options,
        )
    assert registry.calls.count(f"/v2/repo/manifests/{address(other[0])}") == 1
    assert f"/v2/repo/blobs/{address(other[0])}" not in registry.calls
    assert f"/v2/repo/blobs/{address(other[2])}" not in registry.calls
    assert result.bytes_stored == len(leaf) + len(config) + len(other[0])
    assert (result.manifests, result.blobs) == (1, 2)


@native
@pytest.mark.parametrize("mode", ["legacy", "serial", "pooled"])
def test_cached_layer_cannot_skip_transitive_subject_fence(tmp_path, mode):
    """Content reuse never substitutes for checking each required manifest's subject chain."""
    escaped = _image({"os": "windows", "architecture": "arm64", "variant": "v8"}, layer=b"forbidden escape")
    subject = _image(
        subject=edge(escaped[0], OCI_MANIFEST), layer=b"forbidden subject layer", author="other",
    )
    config = json.dumps({**PLATFORM, "author": "wanted"}).encode()
    leaf = document(
        config=edge(config, CONFIG), layers=[edge(subject[0], OCI_MANIFEST)],
        subject=edge(subject[0], OCI_MANIFEST),
    )
    registry = _registry((leaf, config), subject)
    registry.objects.update({address(raw): raw for raw in escaped})
    options = {
        "legacy": DownloadOptions.legacy(), "serial": DownloadOptions(concurrency=1),
        "pooled": DownloadOptions(concurrency=3),
    }[mode]
    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(ArtifactSelectionError) as caught,
    ):
        pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            filters=compile_filters(['config.author == "wanted"']), download_options=options,
        )
    assert caught.value.reason == "subject-scope"
    assert f"/v2/repo/blobs/{address(subject[2])}" not in registry.calls
    assert f"/v2/repo/blobs/{address(escaped[2])}" not in registry.calls
    assert not (tmp_path / "out").exists()


@native
@pytest.mark.parametrize("variant,selector,reason", [
    ("v9", "linux/arm64", "config-mismatch"),
    ("v8", "linux/arm64/v8", None),
])
def test_filtered_occurrences_retain_digest_wide_platform_evidence(tmp_path, variant, selector, reason):
    """Filters stay occurrence-specific without erasing compatible claims on the chosen digest."""
    image = _image({**PLATFORM, "variant": variant})
    root = document(children=[
        edge(
            image[0], OCI_MANIFEST, platform={"os": "linux", "architecture": "arm64"},
            annotations={"chosen": "yes"},
        ),
        edge(image[0], OCI_MANIFEST, platform=PLATFORM, annotations={"chosen": "no"}),
    ])
    registry = Registry(root, {address(raw): raw for raw in image})
    kwargs = {
        "platform": PlatformSelector.parse(selector),
        "filters": compile_filters(['descriptor.annotations["chosen"] == "yes"']),
    }
    if reason is None:
        result = pull_artifact(registry, "repo", "moving", tmp_path / "out", **kwargs)
        assert result.selection.platform.variant == "v8"
    else:
        with pytest.raises(ArtifactSelectionError) as caught:
            pull_artifact(registry, "repo", "moving", tmp_path / "out", **kwargs)
        assert caught.value.reason == reason
        assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls


@native
@pytest.mark.parametrize("mode", ["legacy", "serial", "pooled"])
def test_selected_document_blob_role_conflict_precedes_layers(tmp_path, mode):
    """Even same-platform subject content cannot also be an opaque selected layer."""
    subject = _image(layer=b"forbidden subject layer")
    config = json.dumps(PLATFORM).encode()
    leaf = document(
        config=edge(config, CONFIG), layers=[edge(subject[0], OCI_MANIFEST)],
        subject=edge(subject[0], OCI_MANIFEST),
    )
    registry = _registry((leaf, config))
    registry.objects.update({address(raw): raw for raw in subject})
    options = {
        "legacy": DownloadOptions.legacy(), "serial": DownloadOptions(concurrency=1),
        "pooled": DownloadOptions(concurrency=3),
    }[mode]
    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(ArtifactSelectionError) as caught,
    ):
        pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64"), download_options=options,
        )
    assert caught.value.reason == "subject-scope"
    assert f"/v2/repo/blobs/{address(subject[2])}" not in registry.calls


@native
@pytest.mark.parametrize("mode", ["legacy", "serial", "pooled"])
def test_selected_full_closure_budget_is_reserved_before_first_layer(tmp_path, mode):
    """A later layer cannot reveal a known total-byte deficit after an earlier layer is received."""
    config = json.dumps(PLATFORM).encode()
    layers = (b"first layer", b"second layer")
    leaf = document(config=edge(config, CONFIG), layers=[edge(raw) for raw in layers])
    registry = _registry((leaf, config, *layers))
    total = len(registry.root) + len(leaf) + len(config) + sum(map(len, layers))
    options = {
        "legacy": DownloadOptions.legacy(), "serial": DownloadOptions(concurrency=1),
        "pooled": DownloadOptions(concurrency=3),
    }[mode]
    with (
        patch.object(RegistryClient, "get", side_effect=registry.get),
        pytest.raises(ArtifactError, match="max_total_bytes") as caught,
    ):
        pull_artifact(
            _client(), "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64"), download_options=options,
            limits=ArtifactLimits(max_total_bytes=total - 1),
        )
    assert type(caught.value) is ArtifactError
    assert all(f"/v2/repo/blobs/{address(raw)}" not in registry.calls for raw in layers)


@native
@pytest.mark.parametrize("with_platform", [False, True])
def test_filtered_out_occurrence_can_supply_verified_inline_content(tmp_path, with_platform):
    """Content reuse crosses occurrence boundaries without combining their filter annotations."""
    image = _image()
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM, annotations={"chosen": "yes"}),
        edge(
            image[0], OCI_MANIFEST, platform=PLATFORM, annotations={"chosen": "no"},
            data=base64.b64encode(image[0]).decode(),
        ),
    ])
    registry = Registry(root, {address(raw): raw for raw in image[1:]})
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out",
        platform=PlatformSelector.parse("linux/arm64") if with_platform else None,
        filters=compile_filters(['descriptor.annotations["chosen"] == "yes"']),
    )
    assert result.root.digest == address(image[0])
    assert f"/v2/repo/manifests/{address(image[0])}" not in registry.calls


@native
@pytest.mark.parametrize("policy", ["platform", "filter", "both"])
def test_subject_verification_retains_source_index_platform_claims(tmp_path, policy):
    """Required subjects cannot ignore contradictory digest-wide evidence on index occurrences."""
    subject = _image(layer=b"forbidden subject layer", author="other")
    image = _image(subject=edge(subject[0], OCI_MANIFEST), author="wanted")
    registry = _registry(image, subject, platforms=[
        PLATFORM, {**PLATFORM, "os": "windows"},
    ])
    with pytest.raises(ArtifactSelectionError) as caught:
        pull_artifact(
            registry, "repo", "moving", tmp_path / "out",
            platform=PlatformSelector.parse("linux/arm64") if policy != "filter" else None,
            filters=compile_filters(['config.author == "wanted"']) if policy != "platform" else None,
        )
    assert caught.value.reason == "subject-scope"
    assert f"/v2/repo/blobs/{address(image[2])}" not in registry.calls
    assert f"/v2/repo/blobs/{address(subject[2])}" not in registry.calls
    assert not (tmp_path / "out").exists()


@native
def test_combined_platform_filter_skips_known_other_platform_metadata(tmp_path):
    """Conclusive descriptor rejection prevents unrelated missing manifests/configs from blocking a pull."""
    image = _image(author="wanted")
    other = _image({"os": "linux", "architecture": "amd64"}, author="wanted")
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM),
        edge(other[0], OCI_MANIFEST, platform={"os": "linux", "architecture": "amd64"}),
    ])
    registry = Registry(root, {address(raw): raw for raw in image})
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out",
        platform=PlatformSelector.parse("linux/arm64"),
        filters=compile_filters(['config.author == "wanted"']),
    )
    assert result.root.digest == address(image[0])
    assert f"/v2/repo/manifests/{address(other[0])}" not in registry.calls
    assert f"/v2/repo/blobs/{address(other[1])}" not in registry.calls


@native
def test_explicit_inspection_policy_includes_its_default_total(tmp_path):
    """A full explicit policy never silently widens or overrides the caller's whole-pull ceiling."""
    limits = ArtifactLimits(max_total_bytes=32 * 1024 * 1024)
    with pytest.raises(ValueError, match="Metadata byte budget"):
        preflight_artifact_pull(
            "registry.example", "repo", "moving", tmp_path / "out", limits=limits,
            platform=PlatformSelector.parse("linux/arm64"),
            inspection_limits=InspectionLimits(max_config_bytes=1024 * 1024),
        )
    preflight_artifact_pull(
        "registry.example", "repo", "moving", tmp_path / "out", limits=limits,
        platform=PlatformSelector.parse("linux/arm64"),
        inspection_limits=InspectionLimits(
            max_total_bytes=limits.max_total_bytes, max_config_bytes=1024 * 1024,
        ),
    )
    assert list(tmp_path.iterdir()) == []


@native
@pytest.mark.parametrize("with_platform", [False, True])
def test_required_subject_reuses_inline_data_from_filtered_occurrence(tmp_path, with_platform):
    """A filtered descriptor cannot hide verified bytes needed by the chosen image's subject."""
    subject = _image(layer=b"subject layer")
    image = _image(subject=edge(subject[0], OCI_MANIFEST))
    root = document(children=[
        edge(image[0], OCI_MANIFEST, platform=PLATFORM, annotations={"chosen": "yes"}),
        edge(
            subject[0], OCI_MANIFEST, platform=PLATFORM,
            data=base64.b64encode(subject[0]).decode(),
        ),
    ])
    registry = Registry(root, {address(raw): raw for raw in (*image, *subject[1:])})
    result = pull_artifact(
        registry, "repo", "moving", tmp_path / "out",
        platform=PlatformSelector.parse("linux/arm64") if with_platform else None,
        filters=compile_filters(['descriptor.annotations["chosen"] == "yes"']),
    )
    assert result.manifests == 2
    assert f"/v2/repo/manifests/{address(subject[0])}" not in registry.calls
