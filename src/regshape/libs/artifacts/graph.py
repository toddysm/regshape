"""Strict, iterative content-graph verification below layout and CLI orchestration.

Every descriptor occurrence is checked, including embedded data on reused edges.
Original document files, not parsed-model serialization, remain authoritative.
The graph includes explicit subjects but never reverse referrers discovery.
"""

import base64
import binascii
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from regshape.libs.artifacts.models import ArtifactLimits, digest_parts
from regshape.libs.artifacts.storage import INCOMPLETE, ContentStore, SafeDirectory
from regshape.libs.errors import ArtifactError
from regshape.libs.validation import _ValidationProgress

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_INDEX = "application/vnd.docker.distribution.manifest.list.v2+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
INDEX_TYPES = (OCI_INDEX, DOCKER_INDEX)
MANIFEST_TYPES = (OCI_MANIFEST, DOCKER_MANIFEST)
DOCUMENT_TYPES = INDEX_TYPES + MANIFEST_TYPES
ACCEPT = ", ".join(DOCUMENT_TYPES)
REF_NAME = "org.opencontainers.image.ref.name"


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON object keys rather than silently selecting a value."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError("Duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    """Reject non-JSON NaN/infinity tokens accepted by Python's default decoder."""
    raise ArtifactError("Non-finite JSON numbers are not supported")


def strict_json(
    raw: bytes, limits: ArtifactLimits, cap: int, *,
    parse_float: Callable[[str], Any] = float,
) -> dict[str, Any]:
    """Decode bounded strict UTF-8 JSON after a string-aware nesting precheck.

    Caps include whitespace. Malformed input, duplicate keys, excessive nesting,
    non-object roots and the interpreter's own parser limits become ArtifactError.
    Metadata queries may supply Decimal parsing to retain exact numeric values;
    the default preserves existing graph consumers' JSON float representation.
    """
    if len(raw) > cap:
        raise ArtifactError("JSON exceeds metadata byte cap")
    depth = 0
    quoted = False
    escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == 92:
                escaped = True
            elif char == 34:
                quoted = False
        elif char == 34:
            quoted = True
        elif char in (91, 123):
            depth += 1
            if depth > limits.max_json_depth:
                raise ArtifactError("JSON exceeds max_json_depth")
        elif char in (93, 125):
            depth -= 1
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_reject_constant, parse_float=parse_float,
        )
    except (UnicodeDecodeError, ValueError, ArithmeticError, RecursionError) as error:
        raise ArtifactError("Invalid UTF-8 JSON document") from error
    if not isinstance(value, dict):
        raise ArtifactError("Document must be a JSON object")
    return value


@dataclass(frozen=True)
class Edge:
    """One descriptor occurrence, including source-array ordinal and available platform label.

    Ordinals are zero-based within manifests/layers, not the subject-first walk.
    Subjects/configs have no ordinal. Platform is os/architecture[/variant] only
    when those descriptor strings are present; missing fields remain unknown.
    """

    digest: str
    size: int
    media_type: str
    document: bool
    role: str | None = None
    data: str | None = None
    ordinal: int | None = None
    platform: str | None = None


def _artifact_type(value: dict[str, Any]) -> str | None:
    """Validate optional artifact classification without discarding it or requiring a plugin."""
    if "artifactType" not in value:
        return None
    artifact_type = value["artifactType"]
    if (
        not isinstance(artifact_type, str) or not artifact_type
        or any(ord(char) < 33 or ord(char) == 127 for char in artifact_type)
    ):
        raise ArtifactError("artifactType must be a nonempty media type")
    return artifact_type


def descriptor(
    value: Any, *, document: bool, role: str | None = None, ordinal: int | None = None,
) -> Edge:
    """Validate integrity fields and retain source ordinals/platforms without normalizing paths.

    Optional platform display metadata does not impose new graph-validation rules.
    """
    if not isinstance(value, dict):
        raise ArtifactError("Descriptor must be an object")
    digest = value.get("digest")
    if not isinstance(digest, str):
        raise ArtifactError("Descriptor digest must be a string")
    try:
        digest_parts(digest)
    except ValueError as error:
        raise ArtifactError("Invalid descriptor digest") from error
    size = value.get("size")
    media_type = value.get("mediaType")
    if type(size) is not int or size < 0:
        raise ArtifactError("Descriptor size must be a nonnegative integer")
    if not isinstance(media_type, str) or not media_type or any(ord(c) < 33 for c in media_type):
        raise ArtifactError("Descriptor mediaType must be a nonempty media type")
    if document and media_type not in DOCUMENT_TYPES:
        raise ArtifactError("Unsupported required manifest/index media type")
    _artifact_type(value)
    if "data" in value and not isinstance(value["data"], str):
        raise ArtifactError("Embedded descriptor data must be base64 text")
    if "urls" in value and (
        not isinstance(value["urls"], list)
        or not all(isinstance(url, str) for url in value["urls"])
    ):
        raise ArtifactError("Descriptor urls must be strings")
    if "annotations" in value and (
        not isinstance(value["annotations"], dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in value["annotations"].items())
    ):
        raise ArtifactError("Descriptor annotations must be string pairs")
    platform = value.get("platform")
    platform_name = None
    if isinstance(platform, dict) and all(
        isinstance(platform.get(key), str) and platform[key] for key in ("os", "architecture")
    ):
        parts = [platform["os"], platform["architecture"]]
        if isinstance(platform.get("variant"), str) and platform["variant"]:
            parts.append(platform["variant"])
        platform_name = "/".join(parts)
    return Edge(value["digest"], size, media_type, document, role, value.get("data"),
                ordinal, platform_name)


def embedded_bytes(edge: Edge, limits: ArtifactLimits) -> bytes | None:
    """Strictly decode and verify inline data before storage, including on repeated edges."""
    if edge.data is None:
        return None
    if len(edge.data) > limits.max_manifest_bytes:
        raise ArtifactError("Embedded metadata exceeds max_manifest_bytes")
    if len(edge.data) != 4 * ((edge.size + 2) // 3):
        raise ArtifactError("Embedded size does not match descriptor")
    if edge.size > limits.max_total_bytes or (
        edge.document and edge.size > limits.max_manifest_bytes
    ):
        raise ArtifactError("Embedded content exceeds byte cap")
    try:
        decoded = base64.b64decode(edge.data, validate=True)
    except (ValueError, binascii.Error) as error:
        raise ArtifactError("Invalid embedded base64") from error
    if len(decoded) != edge.size or base64.b64encode(decoded).decode("ascii") != edge.data:
        raise ArtifactError("Noncanonical or incorrectly sized embedded base64")
    algorithm, _ = digest_parts(edge.digest)
    if f"{algorithm}:{hashlib.new(algorithm, decoded).hexdigest()}" != edge.digest:
        raise ArtifactError("Embedded digest mismatch")
    return decoded


@dataclass(frozen=True)
class ParsedDocument:
    """Validated document interpretation and ordered edges, retaining artifact classification."""

    media_type: str
    children: tuple[Edge, ...]
    artifact_type: str | None


def parse_document(
    raw: bytes, limits: ArtifactLimits, *, media_type: str | None = None,
    header: str = "", allow_unsupported_entries: bool = False,
) -> ParsedDocument:
    """Resolve declarations/shape and artifact classification, returning subject-first edges.

    Inspection may retain unsupported index entries as opaque, non-document
    edges. Their descriptor fields are still validated; subjects and all other
    graph consumers retain strict required-document media-type validation.
    """
    document = strict_json(raw, limits, limits.max_manifest_bytes)
    declarations = [media_type] if media_type is not None else []
    if "mediaType" in document:
        declarations.append(document["mediaType"])
    header_type = header.partition(";")[0].strip().lower()
    if header_type not in ("", "application/json", "application/octet-stream"):
        declarations.append(header_type)
    if not declarations or any(value not in DOCUMENT_TYPES for value in declarations):
        raise ArtifactError("Unsupported or missing document media type")
    if len(set(declarations)) != 1:
        raise ArtifactError("Conflicting document media types")
    effective = declarations[0]
    if type(document.get("schemaVersion")) is not int or document["schemaVersion"] != 2:
        raise ArtifactError("schemaVersion must be integer 2")
    artifact_type = _artifact_type(document)
    children: list[Edge] = []
    if "subject" in document:
        children.append(descriptor(document["subject"], document=True))
    if effective in INDEX_TYPES:
        if "config" in document or "layers" in document or not isinstance(document.get("manifests"), list):
            raise ArtifactError("Index requires manifests, without config/layers")
        if len(document["manifests"]) + len(children) > limits.max_edges:
            raise ArtifactError("Graph exceeds max_edges")
        children.extend(
            descriptor(
                value, document=not allow_unsupported_entries or (
                    isinstance(value, dict) and value.get("mediaType") in DOCUMENT_TYPES
                ), ordinal=ordinal,
            )
            for ordinal, value in enumerate(document["manifests"])
        )
    else:
        if "manifests" in document or not isinstance(document.get("layers"), list):
            raise ArtifactError("Manifest requires config/layers, without manifests")
        if len(document["layers"]) + len(children) + 1 > limits.max_edges:
            raise ArtifactError("Graph exceeds max_edges")
        children.append(descriptor(document.get("config"), document=False, role="config"))
        children.extend(
            descriptor(value, document=False, role="layer", ordinal=ordinal)
            for ordinal, value in enumerate(document["layers"])
        )
    return ParsedDocument(effective, tuple(children), artifact_type)


@dataclass(frozen=True)
class GraphObject:
    """One reserved address and its ordered dependencies, without retaining payload bytes."""

    digest: str
    size: int
    media_type: str
    kind: str
    role: str | None
    source: str
    children: tuple[str, ...]


@dataclass(frozen=True)
class VerifiedGraph:
    """Verified unique objects in dependency-first order plus every root occurrence."""

    roots: tuple[Edge, ...]
    objects: tuple[GraphObject, ...]
    reused_references: int
    bytes_stored: int


@dataclass(frozen=True)
class GraphPlan:
    """Unverified closure with all unique byte/graph reservations made on the caller.

    Network blobs are not yet stored. Documents and first-occurrence embedded
    content have verified bytes; sources, first roles and dependency order must
    survive the final local verification before publication.
    """

    roots: tuple[Edge, ...]
    objects: tuple[GraphObject, ...]
    reused_references: int
    bytes_reserved: int


# Acquisition stores one new object's exact bytes, returning source and optional
# response Content-Type. It never runs for reused references or embedded content.
Acquire = Callable[[Edge, int], tuple[str, str]]
Observe = Callable[[Edge, str, str], None]
Describe = Callable[[Edge, ParsedDocument], None]


def verify_graph(
    roots: tuple[Edge, ...], store: ContentStore, limits: ArtifactLimits, *,
    acquire: Acquire | None = None, observe: Observe | None = None,
    embedded_missing: bool = False,
    describe: Describe | None = None,
    verified: Callable[[Edge], None] | None = None,
    _validation: _ValidationProgress | None = None,
    _pass_id: str | None = None,
    _verified_blobs: bool = False,
    _cached_objects: frozenset[str] = frozenset(),
) -> VerifiedGraph:
    """Iteratively verify the full closure, with unique reservations and per-edge checks.

    Root descriptors count toward max_edges and have depth zero. Completed
    subtrees carry heights so reuse on a deeper path cannot bypass max_depth.
    Acquire receives the remaining byte budget before any new object is stored.
    In local validation inline data does not excuse a missing digest file.
    ``describe`` receives each unique parsed document once, before its children;
    it can retain all descriptor occurrences without observing local reverification.
    ``verified`` receives hash proof before later storage, progress or parsing
    can fail; inline data is verified independently of stored-file verification.

    :param _validation: Private recorder borrowing the owner's active hash pass.
        Object acceptance follows own size/digest/identity and parse checks;
        later edges can still fail the graph. The owner ends pass/scope lifetimes.
    :param _pass_id: Owner's opaque pass identity, also bound to count hooks.
    :param _verified_blobs: Private incremental-pull finalization only. Blob
        bytes already hashed in the owned store must retain identical file
        identity/mutation metadata. All edges and documents are still checked.
        Do not use for mutable external layouts or with a fresh acceptance pass.
    :param _cached_objects: Previously received private objects; inline claims
        still verify but must not overwrite those stored bytes.
    """
    if _verified_blobs and _validation is not None:
        raise ValueError("Retained blob proofs cannot start another acceptance pass")
    graph = _walk_graph(
        roots, store, limits, acquire=acquire, observe=observe,
        embedded_missing=embedded_missing, defer_blobs=False, describe=describe,
        verified=verified,
        _validation=_validation, _pass_id=_pass_id,
        _verified_blobs=_verified_blobs,
        _cached_blobs=_cached_objects,
    )
    return VerifiedGraph(graph.roots, graph.objects, graph.reused_references, graph.bytes_reserved)


def plan_graph(
    roots: tuple[Edge, ...], store: ContentStore, limits: ArtifactLimits, *,
    acquire: Acquire, observe: Observe | None = None, describe: Describe | None = None,
    verified: Callable[[Edge], None] | None = None,
    _validation: _ValidationProgress | None = None,
    _pass_id: str | None = None,
    _cached_blobs: frozenset[str] = frozenset(),
) -> GraphPlan:
    """Discover documents and reserve the complete closure before network blob receipt.

    :param acquire: Caller-thread document receiver, given remaining unique bytes.
    :param observe: Observer for verified documents/embedded objects only.
    :param describe: Caller-thread unique document/descriptor metadata observer.
    :param verified: Caller-thread hash-proof observer, before later parsing or progress.
    :param _validation: Private recorder for the owner's discovery hash pass.
        An incremental pull may designate own-object acceptance here: document
        parsing and embedded checks precede object success, not graph success.
        Deferred network blobs emit no local work.
    :param _pass_id: Opaque discovery identity bound to byte hooks.
    :param _cached_blobs: Invocation-private metadata already present in the store;
        accept it now rather than scheduling another receipt or overwriting inline content.
    :returns: An unverified plan; never suitable for publication without verify_graph.
    :raises ArtifactError: For the same structural, per-edge and budget violations
        as local verification. Acquisition and observer errors propagate unchanged.
    """
    return _walk_graph(
        roots, store, limits, acquire=acquire, observe=observe,
        embedded_missing=True, defer_blobs=True, describe=describe, verified=verified,
        _validation=_validation, _pass_id=_pass_id,
        _verified_blobs=False,
        _cached_blobs=_cached_blobs,
    )


def _walk_graph(
    roots: tuple[Edge, ...], store: ContentStore, limits: ArtifactLimits, *,
    acquire: Acquire | None, observe: Observe | None,
    embedded_missing: bool, defer_blobs: bool, describe: Describe | None,
    verified: Callable[[Edge], None] | None,
    _validation: _ValidationProgress | None, _pass_id: str | None,
    _verified_blobs: bool,
    _cached_blobs: frozenset[str] = frozenset(),
) -> GraphPlan:
    """Share iterative parsing, reservations, cycles, reuse heights and inline checks.

    :param defer_blobs: Reserve network-only blob edges without acquisition,
        verification or success observations; all documents still verify.
    :param verified: Retain successful inline/file hash proof before later graph work,
        including inline proof on reused descriptors before metadata consistency checks.
    :param _validation: Borrow the active pass; no records/hooks when disabled.
    :param _pass_id: Bind hooks to this pass across interleaved copying.
    :param _verified_blobs: Final private-store blob metadata checks instead of
        rereading incrementally hashed bytes; document/edge checks never skip.
    :returns: Traversal records, not a claim that deferred content exists.
    :param _cached_blobs: Private previously received blobs accepted during planning.
    """
    objects: dict[str, GraphObject] = {}
    heights: dict[str, int] = {}
    visiting: set[str] = set()
    ordered: list[GraphObject] = []
    stack: list[tuple[Edge, int, bool]] = [(edge, 0, False) for edge in reversed(roots)]
    total = 0
    edges = len(roots)
    if edges > limits.max_edges:
        raise ArtifactError("Graph exceeds max_edges")
    reused = 0
    while stack:
        edge, depth, exiting = stack.pop()
        if exiting:
            item = objects[edge.digest]
            heights[edge.digest] = max((heights[digest] + 1 for digest in item.children), default=0)
            visiting.remove(edge.digest)
            ordered.append(item)
            continue
        if depth > limits.max_depth:
            raise ArtifactError("Graph exceeds max_depth")
        if edge.digest in visiting:
            raise ArtifactError("Cycle in artifact graph")
        if edge.digest in objects:
            if embedded_bytes(edge, limits) is not None and verified is not None:
                verified(edge)
            existing = objects[edge.digest]
            if (
                edge.size != existing.size or edge.media_type != existing.media_type
                or edge.document != (existing.kind != "blob")
            ):
                raise ArtifactError("Repeated descriptor has incompatible size/type")
            if depth + heights[edge.digest] > limits.max_depth:
                raise ArtifactError("Reused subtree exceeds max_depth")
            reused += 1
            continue
        if len(objects) >= limits.max_objects:
            raise ArtifactError("Graph exceeds max_objects")
        if edge.size > limits.max_total_bytes - total:
            raise ArtifactError("Graph exceeds max_total_bytes")
        if edge.document and edge.size > limits.max_manifest_bytes:
            raise ArtifactError("Document exceeds max_manifest_bytes")
        inline = embedded_bytes(edge, limits)
        if inline is not None and verified is not None:
            verified(edge)
        source, header = "local", ""
        deferred = (
            defer_blobs and not edge.document and inline is None
            and edge.digest not in _cached_blobs
        )
        if deferred:
            source = "network"
        elif inline is not None and embedded_missing and edge.digest not in _cached_blobs:
            store.put(edge.digest, inline)
            source = "embedded"
        elif acquire is not None:
            source, header = acquire(edge, limits.max_total_bytes - total)
        if observe is not None and not deferred:
            observe(edge, source, "verifying")
        kind: Literal["index", "manifest", "blob"] = "index" if edge.document and edge.media_type in INDEX_TYPES else (
            "manifest" if edge.document else "blob"
        )
        count_callback = None
        if not deferred and _validation is not None and _validation.callback is not None:
            _validation.start_object(
                edge.digest, kind=kind,
                role="config" if edge.role == "config" else (
                    "layer" if edge.role == "layer" else None
                ),
                total_bytes=edge.size, pass_id=_pass_id,
            )

            def count_callback(count: int, *, digest: str = edge.digest) -> None:
                """Record only bytes hashed for this object in the owner's pass."""
                _validation.advance(count, digest=digest, pass_id=_pass_id)

        if deferred:
            raw = None
        elif _verified_blobs and not edge.document:
            store.check_verified(edge.digest, edge.size)
            raw = None
        else:
            raw = store.verify(
                edge.digest, edge.size, cap=limits.max_manifest_bytes if edge.document else None,
                _count_callback=count_callback, _remember=defer_blobs and not edge.document,
            )
        if not deferred and inline is None and verified is not None:
            verified(edge)
        children: tuple[Edge, ...] = ()
        media_type = edge.media_type
        if raw is not None:
            parsed = parse_document(raw, limits, media_type=media_type, header=header)
            media_type, children = parsed.media_type, parsed.children
            if describe is not None:
                describe(edge, parsed)
        edges += len(children)
        if edges > limits.max_edges:
            raise ArtifactError("Graph exceeds max_edges")
        objects[edge.digest] = GraphObject(
            edge.digest, edge.size, media_type, kind, edge.role, source,
            tuple(child.digest for child in children),
        )
        total += edge.size
        if not deferred and _validation is not None:
            _validation.finish_object(edge.digest, pass_id=_pass_id)
        if observe is not None and not deferred:
            observe(edge, source, "stored")
        visiting.add(edge.digest)
        stack.append((edge, depth, True))
        stack.extend((child, depth + 1, False) for child in reversed(children))
    return GraphPlan(roots, tuple(ordered), reused, total)


def layout_roots(directory: SafeDirectory, limits: ArtifactLimits) -> tuple[bytes, tuple[Edge, ...]]:
    """Read wrapper metadata once under separate small caps; reject incomplete outputs."""
    if directory.exists(INCOMPLETE):
        raise ArtifactError("Incomplete artifact layout")
    marker = strict_json(
        directory.read_bytes("oci-layout", limits.max_layout_marker_bytes),
        limits, limits.max_layout_marker_bytes,
    )
    if marker.get("imageLayoutVersion") != "1.0.0":
        raise ArtifactError("Unsupported imageLayoutVersion")
    raw = directory.read_bytes("index.json", limits.max_manifest_bytes)
    parsed = parse_document(raw, limits, media_type=OCI_INDEX)
    # Wrapper subjects would not be published as artifact roots and have no
    # defined authoring semantics. Reject rather than silently changing meaning.
    wrapper = strict_json(raw, limits, limits.max_manifest_bytes)
    if "subject" in wrapper:
        raise ArtifactError("Local wrapper subjects are unsupported")
    return raw, parsed.children


def validate_directory(path: str, limits: ArtifactLimits) -> VerifiedGraph:
    """Read-only recursive validation with safe opens and bounded marker/object reads."""
    with SafeDirectory.open(path) as directory:
        _, roots = layout_roots(directory, limits)
        result = verify_graph(roots, ContentStore(directory), limits)
        directory.verify()
        if directory.exists(INCOMPLETE):
            raise ArtifactError("Layout became incomplete during validation")
        return result
