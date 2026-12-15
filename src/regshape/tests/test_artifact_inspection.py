"""Verify bounded metadata receipt, namespace isolation and platform provenance.

Controlled registries exercise actual verified receivers and expose every path;
no credentials, public registry or layer payload is needed. Native storage cases
use a private test-owned bootstrap directory and run on Linux/macOS.
"""

import base64
import json
import os
import subprocess
import sys
from contextlib import nullcontext
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from regshape.libs.artifacts import (
    ArtifactLimits,
    FilterMatch,
    InspectionLimits,
    MetadataLevel,
    compile_filters,
    discover_platforms,
    inspect_artifact,
)
from regshape.libs.artifacts.graph import (
    DOCKER_INDEX,
    DOCKER_MANIFEST,
    OCI_INDEX,
    OCI_MANIFEST,
    Edge,
    parse_document,
)
from regshape.libs.artifacts.graph import (
    descriptor as validate_descriptor,
)
from regshape.libs.artifacts.inspection import _Content, _Scanner
from regshape.libs.artifacts.operations import _Observers
from regshape.libs.artifacts.storage import SafeDirectory
from regshape.libs.blobs.download import DownloadOptions
from regshape.libs.errors import (
    ArtifactError,
    ManifestError,
)
from regshape.libs.transport import RegistryClient
from regshape.tests.artifact_fixtures import Registry, address, document, edge
from regshape.tests.test_blob_batch import _client

CONFIG = "application/vnd.oci.image.config.v1+json"
DOCKER_CONFIG = "application/vnd.docker.container.image.v1+json"
PLATFORM = {"os": "linux", "architecture": "arm64", "variant": "v8"}
native = pytest.mark.skipif(os.name == "nt", reason="Existing private storage requires POSIX")


def _json(value):
    """Encode deterministic synthetic metadata without using the production parser."""
    return json.dumps(value, separators=(",", ":")).encode()


def _image(*, config=None, media_type=OCI_MANIFEST, config_type=CONFIG, **fields):
    """Build a supported leaf and recognized config, with no retrievable layer/subject bytes."""
    raw_config = _json({"os": "linux", "architecture": "arm64", **(config or {})})
    raw = _json({
        "schemaVersion": 2, "mediaType": media_type, "config": edge(raw_config, config_type),
        "layers": [edge(b"unreceived layer")], **fields,
    })
    return raw, raw_config


def _index(children, media_type=OCI_INDEX, **fields):
    """Serialize a strict index with independently attributable descriptor claims."""
    return _json({"schemaVersion": 2, "mediaType": media_type, "manifests": children, **fields})


def _registry(root, *objects):
    """Install exact source bytes under a mutable tag and immutable digest addresses."""
    return Registry(root, {address(raw): raw for raw in objects})


@pytest.fixture
def private_staging(tmp_path, monkeypatch):
    """Keep actual inspection staging under an observable test-owned trusted directory."""
    monkeypatch.setattr("regshape.libs.artifacts.inspection.tempfile.gettempdir", lambda: str(tmp_path))
    yield tmp_path
    assert list(tmp_path.iterdir()) == []


@native
@pytest.mark.parametrize("index_type,manifest_type,config_type", [
    (OCI_INDEX, OCI_MANIFEST, CONFIG), (DOCKER_INDEX, DOCKER_MANIFEST, DOCKER_CONFIG),
])
def test_nested_source_order_occurrences_and_cheap_receipt(
    private_staging, index_type, manifest_type, config_type,
):
    """Nested DFS retains every path while descriptor enumeration receives only structural indexes."""
    first, config = _image(media_type=manifest_type, config_type=config_type)
    second, other = _image(config={"author": "another"}, media_type=manifest_type, config_type=config_type)
    nested = _index([edge(second, manifest_type), edge(first, manifest_type)], index_type)
    root = _index([edge(first, manifest_type), edge(nested, index_type), edge(second, manifest_type)], index_type)
    registry = _registry(root, nested, first, second, config, other)
    result = inspect_artifact(registry, "repo", "moving")
    assert result.complete and result.issues == ()
    assert result.matching_references == tuple(
        f"registry.example/repo@{address(raw)}" for raw in (first, second)
    )
    assert [item.path for item in result.occurrences] == [(), (0,), (1,), (1, 0), (1, 1), (2,)]
    assert result.occurrences[3].parent_digest == address(nested)
    assert result.occurrences[3].ordinal == 0
    assert registry.calls == ["/v2/repo/manifests/moving", f"/v2/repo/manifests/{address(nested)}"]
    assert result.resolved_reference.endswith("@" + address(root))
    with pytest.raises(FrozenInstanceError):
        result.complete = False


@native
def test_occurrence_and_namespaces_do_not_inherit_or_cross_match(private_staging):
    """Same-digest annotations remain per occurrence; parent/manifest/config/layer sources stay distinct."""
    leaf, config = _image(
        config={"config": {"Labels": {"label": "yes"}}},
        annotations={"manifest": "yes"},
        layers=[edge(b"never", annotations={"layer": "yes"})],
    )
    root = _index([
        edge(leaf, OCI_MANIFEST, annotations={"left": "yes"}),
        edge(leaf, OCI_MANIFEST, annotations={"right": "yes"}),
        edge(leaf, OCI_MANIFEST, annotations={"left": "yes", "right": "yes"}),
    ], annotations={"parent": "yes"})
    query = compile_filters([
        'descriptor.annotations["left"] == "yes"',
        'descriptor.annotations["right"] == "yes"',
        'manifest.annotations["manifest"] == "yes"',
        'manifest.layers[].annotations["layer"] == "yes"',
        'config.config.Labels["label"] == "yes"',
    ])
    registry = _registry(root, leaf, config)
    result = inspect_artifact(registry, "repo", "moving", query=query)
    assert [item.match for item in result.occurrences[1:]] == [
        FilterMatch.NO_MATCH, FilterMatch.NO_MATCH, FilterMatch.MATCH,
    ]
    assert len(result.matching_references) == 1
    assert registry.calls == [
        "/v2/repo/manifests/moving", f"/v2/repo/manifests/{address(leaf)}",
        f"/v2/repo/blobs/{address(config)}",
    ]
    for expression in (
        'descriptor.annotations["parent"] == "yes"',
        'manifest.annotations["label"] == "yes"',
        'descriptor.annotations["manifest"] == "yes"',
    ):
        result = inspect_artifact(_registry(root, leaf, config), "repo", "moving", query=compile_filters([expression]))
        assert result.complete and not result.matching_references


@native
@pytest.mark.parametrize("false_condition", [
    'descriptor.platform.os == "windows"', 'manifest.annotations["absent"] != "yes"',
])
def test_conclusive_rejection_prevents_deeper_receipt(private_staging, false_condition):
    """A conclusive false AND term excludes irrelevant config data regardless of condition order."""
    leaf, config = _image()
    root = _index([edge(leaf, OCI_MANIFEST, platform=PLATFORM)])
    registry = _registry(root, leaf, config)
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters([
        'config.os == "linux"', false_condition,
    ]), metadata=MetadataLevel.CONFIGS)
    assert result.complete and not result.matching_references
    assert len(registry.calls) == (1 if false_condition.startswith("descriptor") else 2)
    assert not any("/blobs/" in path for path in registry.calls)


@native
def test_direct_root_never_synthesizes_descriptor_platform(private_staging):
    """A direct manifest has identity-only descriptor claims even after config receipt."""
    leaf, config = _image(annotations={"only-manifest": "yes"})
    registry = _registry(leaf, config)
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters([
        'descriptor.platform.os == "linux"', 'config.os == "linux"',
    ]))
    assert result.complete and not result.matching_references
    assert len(registry.calls) == 1
    occurrence = result.occurrences[0]
    assert occurrence.descriptor == edge(leaf, OCI_MANIFEST)
    assert occurrence.manifest["annotations"] == {"only-manifest": "yes"}
    assert occurrence.source_states["config"] == "unfetched"


@native
def test_mutable_tag_pinned_once_and_digest_content_reused(private_staging):
    """Changing the tag mid-invocation cannot mix source snapshots or duplicate shared receipt."""
    leaf, config = _image()
    other, _ = _image(config={"os": "windows"})
    nested = _index([edge(leaf, OCI_MANIFEST)])
    root = _index([edge(nested, OCI_INDEX), edge(nested, OCI_INDEX), edge(leaf, OCI_MANIFEST)])
    registry = _registry(root, nested, leaf, config)
    registry.after_get = lambda path: setattr(registry, "root", other)
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters(['config.os == "linux"']))
    assert result.resolved_reference.endswith(address(root))
    assert len(result.matching_references) == 1 and len(registry.calls) == 4
    assert registry.calls.count("/v2/repo/manifests/moving") == 1
    assert [item.path for item in result.occurrences if item.match == FilterMatch.MATCH] == [(0, 0), (1, 0), (2,)]


@native
@pytest.mark.parametrize("embedded_config", [False, True])
def test_verified_embedded_metadata_never_follows_urls_or_subjects(private_staging, embedded_config):
    """Embedded manifests/configs are verified locally; URLs/subjects/layers never cause requests."""
    config = _json({"os": "linux", "architecture": "arm64"})
    leaf = document(
        config=edge(config, CONFIG, **(
            {"data": base64.b64encode(config).decode()} if embedded_config else {}
        )),
        layers=[edge(b"layer", urls=["https://untrusted.invalid/layer"])],
        subject=edge(b"subject", OCI_MANIFEST),
    )
    root = _index([edge(
        leaf, OCI_MANIFEST, data=base64.b64encode(leaf).decode(),
        urls=["https://untrusted.invalid/manifest"],
    )])
    registry = _registry(root, config)
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters(['config.os == "linux"']))
    assert result.complete and len(result.matching_references) == 1
    assert registry.calls == ["/v2/repo/manifests/moving"] + (
        [] if embedded_config else [f"/v2/repo/blobs/{address(config)}"]
    )
    assert all(response.close_calls == 1 for response in registry.responses)


@native
def test_corrupt_embedded_duplicate_cannot_hide_behind_cheap_rejection(private_staging):
    """Every received descriptor is structurally/integrity checked, including repeated unused inline data."""
    leaf, _ = _image()
    bad = edge(leaf, OCI_MANIFEST, data=base64.b64encode(b"x" * len(leaf)).decode())
    registry = _registry(_index([edge(leaf, OCI_MANIFEST), bad]))
    with pytest.raises(ArtifactError, match="digest mismatch"):
        inspect_artifact(registry, "repo", "moving", query=compile_filters(['descriptor.size < 0']))
    assert len(registry.calls) == 1


@native
@pytest.mark.parametrize("repetitions", [1, 32])
def test_reused_embedded_indexes_have_constant_decode_work(private_staging, repetitions):
    """Expanded paths retain every occurrence without multiplying verified inline payload decoding."""
    child = _index([])
    parent = _index([edge(child, OCI_INDEX, data=base64.b64encode(child).decode())])
    root = _index([edge(parent, OCI_INDEX) for _ in range(repetitions)])
    registry = _registry(root, parent)
    with patch("regshape.libs.artifacts.graph.base64.b64decode", wraps=base64.b64decode) as decode:
        result = inspect_artifact(registry, "repo", "moving")
    assert result.complete and len(result.occurrences) == 1 + 2 * repetitions
    assert len(registry.calls) == 2
    # One descriptor claim verification and one first-use decode, independent of paths.
    assert sum(len(call.args[0]) for call in decode.call_args_list) == 2 * len(base64.b64encode(child))


@native
@pytest.mark.parametrize("repetitions", [1, 512])
def test_cached_index_expansion_reuses_validated_descriptor_claims(private_staging, repetitions):
    """Heavy descriptor maps are validated once, not once per expanded path; subjects stay untraversed."""
    leaf, _ = _image()
    annotations = {f"key-{ordinal}": "value" for ordinal in range(16_384)}
    claim = edge(leaf, OCI_MANIFEST, annotations=annotations)
    parent = _index([claim], subject=edge(b"unreceived subject", OCI_MANIFEST))
    root = _index([edge(parent, OCI_INDEX) for _ in range(repetitions)])
    registry = _registry(root, parent)
    with (
        patch("regshape.libs.artifacts.graph.descriptor", wraps=validate_descriptor) as parsed,
        patch("regshape.libs.artifacts.inspection.descriptor", wraps=validate_descriptor) as expanded,
    ):
        result = inspect_artifact(registry, "repo", "moving")
    checked_pairs = sum(
        len(call.args[0].get("annotations", {}))
        for call in (*parsed.call_args_list, *expanded.call_args_list)
    )
    assert checked_pairs == len(annotations)
    assert result.complete and result.matching_references == (f"registry.example/repo@{address(leaf)}",)
    assert [item.path for item in result.occurrences if item.match == FilterMatch.MATCH] == [
        (ordinal, 0) for ordinal in range(repetitions)
    ]
    assert all(
        item.descriptor == claim and item.parent_digest == address(parent) and item.ordinal == 0
        for item in result.occurrences if item.match == FilterMatch.MATCH
    )
    assert registry.calls == ["/v2/repo/manifests/moving", f"/v2/repo/manifests/{address(parent)}"]


@native
def test_unknown_entries_and_opaque_config_have_explicit_completeness(private_staging):
    """Opaque structural entries are diagnostics; required unsupported config namespaces are unresolved."""
    leaf, config = _image(config_type="application/example.opaque")
    root = _index([edge(b"unknown", "application/example.index-entry"), edge(leaf, OCI_MANIFEST)])
    registry = _registry(root, leaf, config)
    result = inspect_artifact(registry, "repo", "moving")
    assert result.complete and len(result.matching_references) == 1
    assert [issue.code for issue in result.issues] == ["unsupported-media-type"]
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters(['config.os == "linux"']))
    assert not result.complete and not result.matching_references
    assert [issue.code for issue in result.issues] == ["unsupported-media-type", "metadata-unresolved"]
    assert result.occurrences[-1].source_states["config"] == "unsupported"
    assert not any("/blobs/" in path for path in registry.calls)
    with pytest.raises(ArtifactError, match="Unsupported required"):
        parse_document(root, ArtifactLimits())


@native
@pytest.mark.parametrize("bad", [
    b'{"schemaVersion":2,"schemaVersion":2,"mediaType":"' + OCI_INDEX.encode() + b'","manifests":[]}',
    b'{"schemaVersion":2,"mediaType":"' + OCI_INDEX.encode() + b'","manifests":[],"a":NaN}',
    b'{"schemaVersion":2,"mediaType":"' + OCI_INDEX.encode() + b'","manifests":[{"digest":"bad"}]}',
    b"[]", b"\xff",
])
def test_strict_json_and_descriptor_failures_are_fatal(private_staging, bad):
    """Malformed structural roots never become incomplete/no-match success-shaped results."""
    with pytest.raises(ArtifactError):
        inspect_artifact(_registry(bad), "repo", "moving")


@native
@pytest.mark.parametrize("fault", ["size", "digest", "content-type", "malformed-leaf"])
def test_nested_receipt_integrity_and_media_conflicts_are_fatal(private_staging, fault):
    """Nested addressed documents retain receiver identity/size and strict media-type contracts."""
    leaf, config = _image()
    if fault == "malformed-leaf":
        leaf = _json({"schemaVersion": 2, "mediaType": OCI_MANIFEST, "config": edge(config, CONFIG)})
    claim = edge(leaf, OCI_MANIFEST)
    if fault == "size":
        claim["size"] += 1
    registry = _registry(_index([claim]), leaf, config)
    if fault == "digest":
        registry.objects[address(leaf)] = leaf + b" "
    if fault == "content-type":
        registry.headers_by_reference[address(leaf)] = {"Content-Type": DOCKER_MANIFEST}
    with pytest.raises((ArtifactError, ManifestError)):
        inspect_artifact(registry, "repo", "moving", query=compile_filters(['exists(manifest.config)']))


@native
def test_exact_total_and_single_charging_reused_metadata(private_staging):
    """The aggregate accepts exact bytes, rejects one less, and charges shared content only once."""
    leaf, config = _image()
    root = _index([edge(leaf, OCI_MANIFEST), edge(leaf, OCI_MANIFEST)])
    total = sum(map(len, (root, leaf, config)))
    query = compile_filters(['config.os == "linux"'])
    result = inspect_artifact(
        _registry(root, leaf, config), "repo", "moving", query=query,
        limits=InspectionLimits(max_total_bytes=total),
    )
    assert result.complete and len(result.matching_references) == 1
    with pytest.raises(ArtifactError, match="max_total_bytes"):
        inspect_artifact(
            _registry(root, leaf, config), "repo", "moving", query=query,
            limits=InspectionLimits(max_total_bytes=total - 1),
        )


@native
@pytest.mark.parametrize("kind", ["manifest", "config"])
def test_individual_exact_limits_and_explicit_overrides(private_staging, kind):
    """Each body accepts its exact cap and rejects one byte less before deep receipt."""
    leaf, config = _image(config={"padding": "x" * 2048})
    root = _index([edge(leaf, OCI_MANIFEST)])
    # Make the leaf larger than the structural index for an independent manifest cap.
    leaf, config = _image(config=json.loads(config), annotations={"padding": "x" * 1024})
    root = _index([edge(leaf, OCI_MANIFEST)])
    field = "max_manifest_bytes" if kind == "manifest" else "max_config_bytes"
    size = len(leaf if kind == "manifest" else config)
    query = compile_filters(['config.os == "linux"'])
    assert inspect_artifact(
        _registry(root, leaf, config), "repo", "moving", query=query,
        limits=InspectionLimits(**{field: size}),
    ).complete
    with pytest.raises(ArtifactError, match="individual byte cap"):
        inspect_artifact(
            _registry(root, leaf, config), "repo", "moving", query=query,
            limits=InspectionLimits(**{field: size - 1}),
        )


@native
@pytest.mark.parametrize("changes,pattern", [
    ({"max_objects": 1}, "max_objects"), ({"max_edges": 1}, "max_edges"),
    ({"max_depth": 1}, "max_depth"), ({"max_json_depth": 1}, "max_json_depth"),
])
def test_independent_graph_and_json_bounds(private_staging, changes, pattern):
    """Budgets cover structural work, examined addresses and repeated edge occurrences."""
    leaf, _ = _image()
    nested = _index([edge(leaf, OCI_MANIFEST)])
    root = _index([edge(nested, OCI_INDEX), edge(nested, OCI_INDEX)])
    with pytest.raises(ArtifactError, match=pattern):
        inspect_artifact(_registry(root, nested, leaf), "repo", "moving", limits=InspectionLimits(**changes))


@native
def test_conflicting_unfetched_descriptor_identity_is_fatal(private_staging):
    """Cheap descriptor matching cannot conceal contradictory size/media declarations for a digest."""
    leaf, _ = _image()
    root = _index([edge(leaf, OCI_MANIFEST), edge(leaf, OCI_MANIFEST, size=len(leaf) + 1)])
    with pytest.raises(ArtifactError, match="Conflicting descriptor"):
        inspect_artifact(_registry(root), "repo", "moving")


@native
@pytest.mark.parametrize("config", [
    b'{"os":"linux","os":"windows"}', b'{"os":NaN}', b"not-json",
])
def test_required_configs_use_strict_parser(private_staging, config):
    """Verified blob bytes are not sufficient: recognized config JSON must also be strict."""
    leaf = document(config=edge(config, CONFIG))
    with pytest.raises(ArtifactError):
        inspect_artifact(_registry(leaf, config), "repo", "moving", query=compile_filters(['config.os == "linux"']))


@native
def test_received_config_numbers_preserve_decimal_precision(private_staging):
    """Verified JSON numeric conditions compare original decimal values, not rounded binary floats."""
    config = b'{"value":0.10000000000000000000000000001}'
    leaf = document(config=edge(config, CONFIG))
    result = inspect_artifact(_registry(leaf, config), "repo", "moving", query=compile_filters([
        "config.value == 0.10000000000000000000000000001",
    ]))
    assert result.complete and result.matching_references == (f"registry.example/repo@{address(leaf)}",)


@native
def test_unrepresentable_received_config_number_is_a_metadata_error(private_staging):
    """Decimal conversion failure stays ArtifactError rather than leaking an arithmetic exception."""
    config = b'{"value":1e999999999999999999999999999999}'
    leaf = document(config=edge(config, CONFIG))
    with pytest.raises(ArtifactError, match="Invalid UTF-8 JSON"):
        inspect_artifact(_registry(leaf, config), "repo", "moving", query=compile_filters([
            "exists(config.value)",
        ]))


@native
@pytest.mark.parametrize("indexed", [False, True])
def test_platform_provenance_no_sibling_config_fallback(private_staging, indexed):
    """Index platform evidence costs one receipt; direct images use verified config and null source claims."""
    leaf, config = _image(config={"variant": "v8"})
    root = _index([edge(leaf, OCI_MANIFEST, platform=PLATFORM)]) if indexed else leaf
    registry = _registry(root, leaf, config)
    result = discover_platforms(registry, "repo", "moving")
    assert result.complete and not result.issues and not result.excluded
    candidate, = result.platforms
    assert candidate.platform.to_dict() == {"os": "linux", "architecture": "arm64", "variant": "v8"}
    assert candidate.evidence == ("index-descriptor" if indexed else "config")
    assert len(registry.calls) == (1 if indexed else 2)
    wire = result.to_dict()
    assert wire["schema_version"] == 1
    occurrence, = wire["platforms"][0]["occurrences"]
    assert occurrence == {
        "parent_digest": address(root) if indexed else None,
        "ordinal": 0 if indexed else None, "path": [0] if indexed else [],
        "platform": PLATFORM if indexed else None,
    }
    assert wire["resolved_reference"] == f"registry.example/repo@{address(root)}"


@native
def test_platform_provenance_extensions_are_json_serializable(private_staging):
    """Opaque platform extensions retain ordinary JSON values without changing exact config evaluation."""
    leaf, _ = _image()
    platform = {**PLATFORM, "extension": 0.5}
    root = _index([edge(leaf, OCI_MANIFEST, platform=platform)])
    result = discover_platforms(_registry(root), "repo", "moving")
    wire = json.loads(json.dumps(result.to_dict(), allow_nan=False))
    assert wire["platforms"][0]["occurrences"][0]["platform"] == platform


@native
def test_structural_number_overflow_cannot_escape_into_platform_json(private_staging):
    """Unrepresentable structural extensions fail explicitly instead of returning Infinity in a JSON view."""
    leaf, _ = _image()
    root = _index([edge(leaf, OCI_MANIFEST, platform={**PLATFORM, "extension": 0.5})])
    root = root.replace(b'"extension":0.5', b'"extension":1e9999')
    with pytest.raises(ArtifactError, match="number exceeds supported range"):
        discover_platforms(_registry(root), "repo", "moving")


@native
@pytest.mark.parametrize("optional", [
    {"variant": None}, {"os.version": None}, {"os.features": None},
    {"variant": None, "os.version": None, "os.features": None},
])
def test_direct_config_optional_null_platform_fields_are_unknown(private_staging, optional):
    """Config null optionals mean absent evidence without mutating the original config namespace."""
    leaf, config = _image(config=optional)
    result = discover_platforms(_registry(leaf, config), "repo", "moving")
    candidate, = result.platforms
    assert result.complete
    assert candidate.platform.to_dict() == {"os": "linux", "architecture": "arm64"}
    assert all(candidate.occurrences[0].config[key] is None for key in optional)


@native
def test_missing_indexed_platform_is_incomplete_but_explicit_config_query_recovers(private_staging):
    """Missing required indexed fields never trigger sibling configs; explicit config queries may recover leaves."""
    leaf, config = _image()
    root = _index([edge(leaf, OCI_MANIFEST, platform={"os": "linux"})])
    registry = _registry(root, leaf, config)
    result = discover_platforms(registry, "repo", "moving")
    assert not result.complete and not result.platforms
    assert [issue.code for issue in result.issues] == ["indexed-platform-incomplete"]
    assert len(registry.calls) == 1
    recovered = inspect_artifact(registry, "repo", "moving", query=compile_filters([
        'config.os == "linux"', 'config.architecture == "arm64"',
    ]))
    assert recovered.complete and recovered.matching_references == (f"registry.example/repo@{address(leaf)}",)
    assert len(registry.calls) == 4


@native
def test_platform_duplicates_normalization_optional_unknowns_and_conflicts(private_staging):
    """Compatible claims coalesce in source order; optional absence is unknown and known conflicts fail."""
    leaf, _ = _image()
    root = _index([
        edge(leaf, OCI_MANIFEST, platform={"os": "LINUX", "architecture": "ARM64"}),
        edge(leaf, OCI_MANIFEST, platform=PLATFORM),
    ])
    result = discover_platforms(_registry(root), "repo", "moving")
    candidate, = result.platforms
    assert [item.path for item in candidate.occurrences] == [(0,), (1,)]
    assert candidate.platform.variant == "v8" and candidate.platform.os_version is None
    assert "os.version" not in candidate.to_dict()["platform"]
    for conflict in (
        {"os": "windows", "architecture": "arm64"},
        {**PLATFORM, "variant": "v7"},
        {"os": "windows"},  # A partial claim still cannot contradict known evidence.
    ):
        entries = [edge(leaf, OCI_MANIFEST, platform=PLATFORM), edge(leaf, OCI_MANIFEST, platform=conflict)]
        with pytest.raises(ArtifactError, match="Conflicting platform"):
            discover_platforms(_registry(_index(entries)), "repo", "moving")


@native
@pytest.mark.parametrize("reverse", [False, True])
def test_partial_platform_occurrences_preserve_all_compatible_evidence(private_staging, reverse):
    """Partial claims contribute provenance/optional fields in either order without erasing incompleteness."""
    leaf, _ = _image()
    platforms = [{"os": "linux", "architecture": "arm64"}, {"variant": "v8"}]
    if reverse:
        platforms.reverse()
    registry = _registry(_index([edge(leaf, OCI_MANIFEST, platform=value) for value in platforms]))
    result = discover_platforms(registry, "repo", "moving")
    candidate, = result.platforms
    assert not result.complete and result.issues[0].code == "indexed-platform-incomplete"
    assert candidate.platform.to_dict() == {"os": "linux", "architecture": "arm64", "variant": "v8"}
    assert [item.path for item in candidate.occurrences] == [(0,), (1,)]
    assert [item.descriptor["platform"] for item in candidate.occurrences] == platforms
    assert len(registry.calls) == 1


@native
def test_platform_exclusions_and_unknown_optional_fields(private_staging):
    """Known attestations, non-images and unknown media types remain explicit non-candidates."""
    leaf, config = _image()
    entries = [
        edge(leaf, OCI_MANIFEST, platform={"os": "Linux", "architecture": "ARM64"}),
        edge(leaf, OCI_MANIFEST, annotations={"vnd.docker.reference.type": "attestation-manifest"}),
        edge(leaf, OCI_MANIFEST, artifactType="application/example.artifact"),
        edge(b"opaque", "application/example.opaque"),
    ]
    result = discover_platforms(_registry(_index(entries)), "repo", "moving")
    assert result.complete and len(result.platforms) == 1
    assert [item.reason for item in result.excluded] == ["attestation", "non-image", "unsupported-media-type"]
    assert result.platforms[0].platform.variant is None
    nonimage, _ = _image(config_type="application/example.opaque")
    registry = _registry(nonimage, config)
    result = discover_platforms(registry, "repo", "moving")
    assert result.complete and not result.platforms and result.excluded[0].reason == "non-image"
    assert len(registry.calls) == 1


@native
@pytest.mark.parametrize("platform", [
    None, [], {"os": 1}, {"os": "li\u043dux"}, {**PLATFORM, "os.features": "bad"},
    {**PLATFORM, "os.version": False},
])
def test_malformed_platform_claims_fail_without_sibling_receipt(private_staging, platform):
    """Invalid platform shapes are corruption, not missing/unresolved evidence or implicit recovery."""
    leaf, _ = _image()
    registry = _registry(_index([edge(leaf, OCI_MANIFEST, platform=platform)]))
    with pytest.raises(ArtifactError, match="Platform"):
        discover_platforms(registry, "repo", "moving")
    assert len(registry.calls) == 1


@pytest.mark.parametrize("options", [
    {"query": []}, {"limits": ArtifactLimits()}, {"limits": {}}, {"progress_callback": 1},
    {"download_status_callback": 1}, {"metadata": "configs"},
    {"download_options": {}},
    {"query": compile_filters(['config.os == "linux"']), "metadata": MetadataLevel.MANIFESTS},
])
def test_invalid_options_precede_storage_transport_and_credentials(options):
    """SDK validates callbacks, source ceilings and typed policy without any effects."""
    registry = _registry(_index([]))
    with patch.object(SafeDirectory, "open") as opened, pytest.raises((ValueError, TypeError)):
        inspect_artifact(registry, "repo", "moving", **options)
    opened.assert_not_called()
    assert registry.calls == []


@pytest.mark.parametrize("field", ["max_config_bytes", "max_total_bytes", "max_depth"])
@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_limits_reject_invalid_values(field, value):
    """Inspection extensions retain the inherited positive non-boolean integer validation."""
    with pytest.raises(ValueError, match="positive integer"):
        InspectionLimits(**{field: value})


@native
@pytest.mark.parametrize("event_phase", ["transferring", "received", "stored"])
@pytest.mark.parametrize("primary", [RuntimeError("observer failure"), KeyboardInterrupt()])
def test_callback_failures_propagate_exactly_and_clean_all_staging(private_staging, event_phase, primary):
    """Caller cancellation never becomes partial success; response and temporary state are closed."""
    leaf, config = _image()
    registry = _registry(leaf, config)
    events = []

    def observe(event):
        """Cancel at a deterministic point and reject callback reentry after failure."""
        events.append(event)
        if event.phase == event_phase:
            raise primary

    with pytest.raises(type(primary)) as caught:
        inspect_artifact(registry, "repo", "moving", progress_callback=observe)
    assert caught.value is primary
    assert events[-1].phase == event_phase
    assert all(response.close_calls == 1 for response in registry.responses)


@native
@pytest.mark.parametrize("pooled", [False, True])
def test_real_client_transport_progress_and_status_reuse(private_staging, pooled):
    """Both transports borrow the caller's client and attribute config progress without layer requests."""
    leaf, config = _image()
    registry = _registry(leaf, config)
    progress, statuses = [], []
    client = _client()
    original_session = client._session

    def get(worker, path, **kwargs):
        """Use the real borrowed/forked client with controlled verified registry responses."""
        return registry.get(path, **kwargs)

    backend = nullcontext() if pooled else patch(
        "regshape.libs.transport.download._DownloadAdapter",
        side_effect=AssertionError("Explicit legacy inspection must not create pooled transport"),
    )
    with patch.object(RegistryClient, "get", get), backend:
        result = inspect_artifact(
            client, "repo", "moving", query=compile_filters(['config.os == "linux"']),
            download_options=DownloadOptions() if pooled else DownloadOptions.legacy(),
            progress_callback=progress.append,
            download_status_callback=statuses.append if pooled else None,
        )
    assert client._session is original_session
    assert result.complete and len(registry.calls) == 2
    assert any(item.role == "config" and item.phase == "stored" for item in progress)
    assert bool(statuses) is pooled


@native
@pytest.mark.parametrize("level,count", [("descriptor", 1), ("manifest", 513), ("config", 1025)])
def test_512_leaf_profile_exact_distinct_receipts(private_staging, level, count):
    """The approved flat profile meets exact 1/513/1025 request bounds without layer payloads."""
    leaves, configs = [], []
    for ordinal in range(512):
        leaf, config = _image(
            config={"config": {"Labels": {"ordinal": str(ordinal)}}},
            annotations={"ok": "yes"},
            layers=[edge(b"never") for _ in range(32)],
        )
        leaves.append(leaf)
        configs.append(config)
    root = _index([edge(leaf, OCI_MANIFEST, platform=PLATFORM) for leaf in leaves])
    expression = {
        "descriptor": 'descriptor.platform.os == "linux"',
        "manifest": 'manifest.annotations["ok"] == "yes"',
        "config": 'config.os == "linux"',
    }[level]
    registry = _registry(root, *leaves, *configs)
    result = inspect_artifact(registry, "repo", "moving", query=compile_filters([expression]))
    assert result.complete and len(result.matching_references) == 512
    assert len(registry.calls) == count
    assert sum(map(len, (root, *leaves, *configs))) <= 17 * 1024 * 1024
    assert all("/manifests/" in path or path.rsplit("/", 1)[-1] in {address(c) for c in configs}
               for path in registry.calls)


def test_terminal_free_public_import_and_result_types():
    """Fresh Python consumers import inspection contracts without loading terminal framework modules."""
    code = (
        "import sys; from regshape.libs.artifacts import "
        "InspectionLimits, MetadataOccurrence, InspectionIssue, ArtifactInspectionResult, "
        "PlatformDiscoveryResult, PlatformCandidate, inspect_artifact, discover_platforms; "
        "assert 'click' not in sys.modules; "
        "assert not any(k.startswith('regshape.cli') for k in sys.modules)"
    )
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[2])}
    subprocess.run([sys.executable, "-c", code], env=environment, check=True, capture_output=True)


def test_iterative_cycle_detection_on_controlled_verified_graph():
    """A synthetic receipt graph can model cycles that cannot be constructed with real self-hashing bytes."""
    digest = "sha256:" + "a" * 64
    claim = {"digest": digest, "mediaType": OCI_INDEX, "size": 1}
    raw = _index([claim])
    parsed = parse_document(raw, InspectionLimits())
    content = _Content(Edge(digest, 1, OCI_INDEX, True), json.loads(raw), parsed)
    scanner = _Scanner(
        _registry(raw), "repo", InspectionLimits(), compile_filters([]), False,
        Mock(), Path("/unused"), _Observers(None), Mock(),
    )
    with patch.object(scanner, "receive", return_value=content), pytest.raises(ArtifactError, match="cycle"):
        scanner.walk(content)


@native
def test_repeated_structural_edges_and_exact_depth(private_staging):
    """Cached indexes still consume each occurrence's edge/depth budget rather than bypassing bounds."""
    leaf, _ = _image()
    nested = _index([edge(leaf, OCI_MANIFEST)])
    root = _index([edge(nested, OCI_INDEX), edge(nested, OCI_INDEX)])
    registry = _registry(root, nested)
    assert inspect_artifact(
        registry, "repo", "moving", limits=InspectionLimits(max_edges=4, max_depth=2),
    ).complete
    with pytest.raises(ArtifactError, match="max_edges"):
        inspect_artifact(registry, "repo", "moving", limits=InspectionLimits(max_edges=3))


@native
def test_default_64_mib_metadata_budget_is_enforced_exactly(private_staging):
    """Real verified JSON bodies fill the 64-MiB default exactly, then exceed it by one byte."""
    configs = [
        _json({"os": "linux", "architecture": "arm64", "ordinal": ordinal})
        for ordinal in range(4)
    ]
    configs = [value + b" " * (16 * 1024 * 1024 - len(value)) for value in configs]
    leaves = [document(config=edge(config, CONFIG)) for config in configs]
    root = _index([edge(leaf, OCI_MANIFEST) for leaf in leaves])
    # JSON integer sizes have stable width, so this adjustment changes no body lengths.
    overhead = len(root) + sum(map(len, leaves))
    configs[-1] = configs[-1][:-overhead]
    leaves = [document(config=edge(config, CONFIG)) for config in configs]
    root = _index([edge(leaf, OCI_MANIFEST) for leaf in leaves])
    assert sum(map(len, (root, *leaves, *configs))) == 64 * 1024 * 1024
    query = compile_filters(['config.os == "linux"'])
    assert inspect_artifact(_registry(root, *leaves, *configs), "repo", "moving", query=query).complete
    configs[-1] += b" "
    leaves = [document(config=edge(config, CONFIG)) for config in configs]
    root = _index([edge(leaf, OCI_MANIFEST) for leaf in leaves])
    with pytest.raises(ArtifactError, match="max_total_bytes"):
        inspect_artifact(_registry(root, *leaves, *configs), "repo", "moving", query=query)
