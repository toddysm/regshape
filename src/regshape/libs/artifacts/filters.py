"""Compile and evaluate bounded, source-qualified artifact metadata conditions.

This module performs no receipt, credential lookup, telemetry or logging.
Callers supply one structurally verified descriptor occurrence and its fetched
manifest/config mappings, preserving wire keys and source boundaries. Absent
sources are unresolved, not empty objects. Parsed keys/literals are hidden from
representations and diagnostics; callers must not log the original conditions.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from enum import Enum
from sys import maxsize
from typing import NoReturn

from regshape.libs.errors import ArtifactError, FilterValidationError

__all__ = ["FilterMatch", "FilterQuery", "MetadataLevel", "compile_filters"]

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_WHITESPACE = " \t\r\n"
_MAX_CONDITIONS = 64
_MAX_BYTES = 65_536
_Scalar = str | Decimal | bool | None
_Step = str | int | None

# These are path shapes, not a second OCI structural validator.
_FIELDS = {
    "descriptor": {
        "mediaType": "string",
        "digest": "string",
        "size": "number",
        "artifactType": "string",
        "annotations": "string-map",
        "data": "string",
        "urls": "string-array",
        "platform": "platform",
    },
    "platform": {
        "os": "string",
        "architecture": "string",
        "variant": "string",
        "os.version": "string",
        "os.features": "string-array",
    },
    "manifest": {
        "schemaVersion": "number",
        "mediaType": "string",
        "artifactType": "string",
        "annotations": "string-map",
        "config": "descriptor",
        "layers": "descriptor-array",
        "subject": "descriptor",
    },
    "config": {
        "created": "string",
        "author": "string",
        "architecture": "string",
        "os": "string",
        "os.version": "string",
        "os.features": "string-array",
        "variant": "string",
        "config": "runtime-config",
        "rootfs": "rootfs",
        "history": "history-array",
    },
    "runtime-config": {
        "User": "string",
        "ExposedPorts": "object-map",
        "Env": "string-array",
        "Entrypoint": "string-array",
        "Cmd": "string-array",
        "Volumes": "object-map",
        "WorkingDir": "string",
        "Labels": "string-map",
        "StopSignal": "string",
        "ArgsEscaped": "boolean",
        "Memory": "number",
        "MemorySwap": "number",
        "CpuShares": "number",
        "Healthcheck": "json-object",
    },
    "rootfs": {"type": "string", "diff_ids": "string-array"},
    "history-entry": {
        "created": "string",
        "created_by": "string",
        "author": "string",
        "comment": "string",
        "empty_layer": "boolean",
    },
}
_ARRAY_ITEMS = {
    "string-array": "string",
    "descriptor-array": "descriptor",
    "history-array": "history-entry",
}
_MAP_ITEMS = {"string-map": "string", "object-map": "object", "json-object": "json"}
_SCALARS = {"string", "number", "boolean"}


class MetadataLevel(str, Enum):
    """Cumulative source permission: descriptors, then manifests, then configs."""

    DESCRIPTORS = "descriptors"
    MANIFESTS = "manifests"
    CONFIGS = "configs"


_LEVELS = tuple(MetadataLevel)
_SOURCES = dict(zip(("descriptor", "manifest", "config"), _LEVELS))


class FilterMatch(str, Enum):
    """One occurrence's AND result; compare members explicitly, not truthiness.

    NO_MATCH is conclusive even if another condition needs unfetched metadata.
    UNRESOLVED must not be presented as complete no-match by a scanner.
    """

    MATCH = "match"
    NO_MATCH = "no-match"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class _Condition:
    """Immutable parsed expression; sensitive path/literal are excluded from repr."""

    source: str
    steps: tuple[_Step, ...] = field(repr=False)
    operator: str
    value: _Scalar = field(repr=False)
    index: int
    source_offset: int
    shape: str


def _next_shape(shape: str, step: _Step) -> str | None:
    """Resolve one declared field/item shape for both compilation and evaluation."""
    if isinstance(step, str):
        if shape in _FIELDS:
            following = _FIELDS[shape].get(step)
            if following is None and shape in ("config", "runtime-config"):
                following = "json"
        elif shape in _MAP_ITEMS:
            following = _MAP_ITEMS[shape]
        else:
            following = "json" if shape == "json" else None
    else:
        following = _ARRAY_ITEMS.get(shape, "json" if shape == "json" else None)
    return following


def _shape(source: str, steps: tuple[_Step, ...], index: int, offset: int) -> str:
    """Check statically known path shapes, permitting opaque image-config extensions."""
    shape = source
    for position, step in enumerate(steps):
        if step is None and (source != "manifest" or steps[:position] != ("layers",)):
            raise FilterValidationError("path", index, offset)
        following = _next_shape(shape, step)
        if following is None:
            raise FilterValidationError("path", index, offset)
        shape = following
    return shape


def _scalar_kind(value: object) -> str | None:
    """Classify finite JSON scalars without treating booleans as numbers."""
    if value is None:
        return "null"
    if isinstance(value, str):
        return "string"
    if type(value) is bool:
        return "boolean"
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return "number"
    if isinstance(value, Decimal) and value.is_finite():
        return "number"
    return None


def _operator_shape(
    shape: str,
    operator: str,
    value: _Scalar,
    index: int,
    offset: int,
) -> None:
    """Reject impossible operator/path/literal combinations before any effects."""
    kind = _scalar_kind(value)
    if operator == "exists":
        valid = True
    elif operator == "contains":
        valid = (
            shape == "json" or shape in ("string", "string-array") and kind == "string"
        )
    elif operator in ("<", "<=", ">", ">="):
        valid = shape in ("number", "json") and kind == "number"
    elif value is None:
        valid = True
    else:
        valid = shape == "json" or shape in _SCALARS and kind in (shape, "null")
    if not valid:
        raise FilterValidationError("operator", index, offset)


class _Parser:
    """Single-pass restricted parser; no evaluation or raw parser errors escape."""

    def __init__(self, text: str, index: int) -> None:
        """Borrow one already byte-bounded option and retain its one-based index."""
        self.text = text
        self.index = index
        self.position = 0

    def fail(self, reason: str = "syntax", position: int | None = None) -> NoReturn:
        """Raise a fixed diagnostic at a one-based UTF-8 byte position."""
        point = self.position if position is None else position
        offset = len(self.text[:point].encode("utf-8")) + 1
        raise FilterValidationError(reason, self.index, offset)

    def space(self) -> None:
        """Consume only JSON/shell-example ASCII whitespace outside quoted strings."""
        while (
            self.position < len(self.text) and self.text[self.position] in _WHITESPACE
        ):
            self.position += 1

    def take(self, token: str) -> bool:
        """Consume a fixed token after optional whitespace, leaving mismatches untouched."""
        self.space()
        if not self.text.startswith(token, self.position):
            return False
        self.position += len(token)
        return True

    def require(self, token: str) -> None:
        """Require one punctuation token or raise a redacted syntax error."""
        if not self.take(token):
            self.fail()

    def identifier(self) -> str:
        """Read an ASCII identifier, leaving Unicode/literal keys to JSON brackets."""
        self.space()
        match = _IDENTIFIER.match(self.text, self.position)
        if match is None:
            self.fail()
        self.position = match.end()
        return match.group()

    def scalar(self) -> _Scalar:
        """Read only one finite JSON scalar; discard decoder input/error context."""
        self.space()
        start = self.position
        if start >= len(self.text):
            self.fail()
        if self.text[start] == '"':
            failure = None
            try:
                value, finish = json.JSONDecoder().raw_decode(self.text, start)
                value.encode("utf-8")
            except json.JSONDecodeError as error:
                failure = error.pos
            except UnicodeEncodeError:
                failure = start
            if failure is not None:
                self.fail(position=failure)
            self.position = finish
            return value
        match = _NUMBER.match(self.text, start)
        if match is not None:
            token = match.group()
            invalid = False
            try:
                number = Decimal(token)
            except InvalidOperation:
                invalid = True
            if invalid:
                self.fail(position=start)
            if _scalar_kind(number) is None:
                self.fail(position=start)
            self.position = match.end()
            return number
        for token, literal in (("true", True), ("false", False), ("null", None)):
            if self.text.startswith(token, start):
                self.position += len(token)
                return literal
        self.fail()

    def path(self) -> tuple[str, tuple[_Step, ...], int]:
        """Parse namespaced fields/indexes and the sole manifest.layers[] expansion."""
        self.space()
        offset = len(self.text[: self.position].encode("utf-8")) + 1
        source = self.identifier()
        if source not in _SOURCES:
            self.fail("path")
        steps: list[_Step] = []
        while True:
            if self.take("."):
                steps.append(self.identifier())
            elif self.take("["):
                self.space()
                if self.take("]"):
                    steps.append(None)
                    continue
                if self.position < len(self.text) and self.text[self.position] == '"':
                    key = self.scalar()
                    if not isinstance(key, str):
                        self.fail("path")
                    steps.append(key)
                else:
                    start = self.position
                    while (
                        self.position < len(self.text)
                        and self.text[self.position] in "0123456789"
                    ):
                        self.position += 1
                    digits = self.text[start : self.position]
                    if not digits:
                        self.fail("path")
                    significant = digits.lstrip("0") or "0"
                    # No Python list has an element at sys.maxsize or beyond.
                    steps.append(
                        min(int(significant), maxsize)
                        if len(significant) <= len(str(maxsize))
                        else maxsize
                    )
                self.require("]")
            else:
                break
        if not steps:
            self.fail("path")
        return source, tuple(steps), offset

    def parse(self) -> _Condition:
        """Return one complete condition, rejecting grouping/functions/extra input."""
        self.space()
        start = self.position
        first = self.identifier()
        if first in ("exists", "contains"):
            operator = first
            self.require("(")
            source, steps, offset = self.path()
            value = None
            if operator == "contains":
                self.require(",")
                value = self.scalar()
            self.require(")")
        else:
            self.position = start
            source, steps, offset = self.path()
            operator = ""
            for candidate in ("==", "!=", "<=", ">=", "<", ">"):
                if self.take(candidate):
                    operator = candidate
                    break
            if not operator:
                self.fail("operator")
            value = self.scalar()
        self.space()
        if self.position != len(self.text):
            self.fail()
        shape = _shape(source, steps, self.index, offset)
        _operator_shape(shape, operator, value, self.index, offset)
        return _Condition(source, steps, operator, value, self.index, offset, shape)


def _compile(conditions: Sequence[str]) -> tuple[tuple[_Condition, ...], int]:
    """Bound all option text before parsing; never retain raw option strings."""
    if isinstance(conditions, (str, bytes)) or not isinstance(conditions, Sequence):
        raise FilterValidationError("syntax")
    if len(conditions) > _MAX_CONDITIONS:
        raise FilterValidationError("count-limit", _MAX_CONDITIONS + 1, 1)
    conditions = tuple(conditions)
    byte_count = 0
    for index, condition in enumerate(conditions, 1):
        if not isinstance(condition, str):
            raise FilterValidationError("syntax", index)
        available = _MAX_BYTES - byte_count
        invalid = False
        try:
            size = len(condition[: available + 1].encode("utf-8"))
        except UnicodeEncodeError:
            invalid = True
        if invalid:
            raise FilterValidationError("syntax", index)
        if size > available:
            raise FilterValidationError("byte-limit", index, available + 1)
        byte_count += size
    return (
        tuple(_Parser(text, index).parse() for index, text in enumerate(conditions, 1)),
        byte_count,
    )


def _metadata_error(index: int) -> ArtifactError:
    """Create a safe evaluation failure, never reflecting a metadata value/key."""
    return ArtifactError(f"Invalid metadata for filter condition {index}")


def _number(value: object, index: int) -> int | Decimal:
    """Preserve integers/decimals and interpret floats by their JSON-roundtrip spelling.

    This never converts strings or booleans. Callers needing source decimal
    precision must decode that source with parse_float=Decimal before evaluation.
    """
    if type(value) is int:
        return value
    if isinstance(value, Decimal) and value.is_finite():
        return value
    if type(value) is float and math.isfinite(value):
        return Decimal(str(value))
    raise _metadata_error(index)


def _equal(value: object, expected: _Scalar, index: int) -> bool:
    """Compare compatible scalar types, preserving exact numeric literal precision."""
    kind, expected_kind = _scalar_kind(value), _scalar_kind(expected)
    if kind != expected_kind:
        return False
    if kind == "number":
        return _number(value, index) == _number(expected, index)
    return value == expected


def _validate_value(
    value: object,
    shape: str,
    index: int,
    *,
    nullable: bool = True,
) -> None:
    """Enforce known path types before all operators, including presence/containment.

    Optional properties may be null; array elements must have their declared
    type. This checks queried value shapes, not required OCI fields/integrity.
    """
    if value is None:
        if nullable:
            return
        raise _metadata_error(index)
    if shape in _SCALARS:
        valid = _scalar_kind(value) == shape
    elif shape in _ARRAY_ITEMS:
        if not isinstance(value, list):
            raise _metadata_error(index)
        for item in value:
            _validate_value(item, _ARRAY_ITEMS[shape], index, nullable=False)
        return
    elif shape == "json":
        valid = _scalar_kind(value) is not None or isinstance(value, (Mapping, list))
    else:
        valid = isinstance(value, Mapping)
    if not valid:
        raise _metadata_error(index)


def _values(
    document: Mapping[str, object],
    condition: _Condition,
) -> list[object]:
    """Resolve present values iteratively; missing branches contribute no values.

    Wrong container shapes and malformed required layers remain errors even if
    a different expanded value matches. Callers own whole-document verification.
    """
    values: list[object] = [document]
    shape = condition.source
    for position, step in enumerate(condition.steps):
        following_shape = _next_shape(shape, step)
        if following_shape is None:
            raise _metadata_error(condition.index)
        required_layers = (
            condition.source == "manifest" and position == 0 and step == "layers"
        )
        following: list[object] = []
        for value in values:
            if isinstance(step, str):
                if not isinstance(value, Mapping):
                    raise _metadata_error(condition.index)
                if step not in value:
                    if required_layers:
                        raise _metadata_error(condition.index)
                    continue
                child = value[step]
                _validate_value(
                    child,
                    following_shape,
                    condition.index,
                    nullable=not required_layers,
                )
                following.append(child)
            else:
                if not isinstance(value, list):
                    raise _metadata_error(condition.index)
                selected = value if step is None else value[step : step + 1]
                for child in selected:
                    _validate_value(
                        child,
                        following_shape,
                        condition.index,
                        nullable=shape not in _ARRAY_ITEMS,
                    )
                    following.append(child)
        values = following
        shape = following_shape
    return values


def _compare(value: object, condition: _Condition) -> bool:
    """Compare present values without coercion; containers only compare to null."""
    _validate_value(value, condition.shape, condition.index)
    operator, expected = condition.operator, condition.value
    if operator == "exists":
        return True
    kind, expected_kind = _scalar_kind(value), _scalar_kind(expected)
    if operator in ("==", "!=") and expected is None:
        if kind is None and not isinstance(value, (Mapping, list)):
            raise _metadata_error(condition.index)
        return (value is None) if operator == "==" else (value is not None)
    if operator == "contains":
        if isinstance(value, str) and isinstance(expected, str):
            return expected in value
        if isinstance(value, list):
            kinds = [_scalar_kind(item) for item in value]
            if any(item is None for item in kinds):
                raise _metadata_error(condition.index)
            return any(
                item_kind == expected_kind and _equal(item, expected, condition.index)
                for item, item_kind in zip(value, kinds)
            )
        raise _metadata_error(condition.index)
    if kind is None or (kind != expected_kind and "null" not in (kind, expected_kind)):
        raise _metadata_error(condition.index)
    if operator in ("==", "!="):
        equal = _equal(value, expected, condition.index)
        return equal if operator == "==" else not equal
    if kind != "number" or expected_kind != "number":
        raise _metadata_error(condition.index)
    left, right = _number(value, condition.index), _number(expected, condition.index)
    if operator == "<":
        return left < right
    if operator == "<=":
        return left <= right
    if operator == ">":
        return left > right
    return left >= right


@dataclass(frozen=True, init=False)
class FilterQuery:
    """Validated immutable AND conditions with no retained raw option text.

    Construct with the same sequence accepted by :func:`compile_filters`.
    ``required_metadata`` is the maximum source depth, not an instruction to
    eagerly fetch it. Empty queries require descriptors and match a candidate.
    Representations omit all parsed keys and literal values.
    """

    _conditions: tuple[_Condition, ...] = field(repr=False)
    required_metadata: MetadataLevel
    condition_count: int
    byte_count: int

    def __init__(self, conditions: Sequence[str]) -> None:
        """Compile bounded input or raise a safe FilterValidationError before effects."""
        parsed, byte_count = _compile(conditions)
        depth = max(
            (_LEVELS.index(_SOURCES[item.source]) for item in parsed), default=0
        )
        object.__setattr__(self, "_conditions", parsed)
        object.__setattr__(self, "required_metadata", _LEVELS[depth])
        object.__setattr__(self, "condition_count", len(parsed))
        object.__setattr__(self, "byte_count", byte_count)

    def validate_metadata(self, metadata: MetadataLevel | None = None) -> MetadataLevel:
        """Return inferred depth or validate an explicit cumulative ceiling.

        :raises FilterValidationError: If permission is invalid or a condition
            exceeds it, identifying the first offending option and source byte.
        """
        if metadata is None:
            return self.required_metadata
        if not isinstance(metadata, MetadataLevel):
            raise FilterValidationError("source-ceiling")
        for condition in self._conditions:
            if _LEVELS.index(_SOURCES[condition.source]) > _LEVELS.index(metadata):
                raise FilterValidationError(
                    "source-ceiling",
                    condition.index,
                    condition.source_offset,
                )
        return metadata

    def evaluate(
        self,
        *,
        descriptor: Mapping[str, object] | None = None,
        manifest: Mapping[str, object] | None = None,
        config: Mapping[str, object] | None = None,
    ) -> FilterMatch:
        """Evaluate one occurrence's borrowed, verified source mappings without I/O.

        ``None`` denotes unfetched/unsupported metadata; an available empty
        mapping has known-absent keys. Explicit null is present (exists is true)
        but cannot be traversed as an object/array. AND never combines separate
        calls/occurrences. Independent layers[] conditions may match different
        layers. Sources are neither merged, mutated nor retained.

        :returns: MATCH, conclusive NO_MATCH or UNRESOLVED.
        :raises ArtifactError: For invalid source/container/value types. Check
            structural validity before this call; it is not an OCI validator.
        """
        sources = {"descriptor": descriptor, "manifest": manifest, "config": config}
        if any(
            value is not None and not isinstance(value, Mapping)
            for value in sources.values()
        ):
            raise ArtifactError("Filter metadata sources must be mappings or None")
        results = []
        for condition in self._conditions:
            source = sources[condition.source]
            if source is None:
                results.append(FilterMatch.UNRESOLVED)
                continue
            matches = [
                _compare(value, condition) for value in _values(source, condition)
            ]
            results.append(FilterMatch.MATCH if any(matches) else FilterMatch.NO_MATCH)
        if FilterMatch.NO_MATCH in results:
            return FilterMatch.NO_MATCH
        if FilterMatch.UNRESOLVED in results:
            return FilterMatch.UNRESOLVED
        return FilterMatch.MATCH


def compile_filters(conditions: Sequence[str]) -> FilterQuery:
    """Compile up to 64 conditions/65,536 combined UTF-8 bytes without effects.

    Each string is one comparison, exists(path) or contains(path, scalar).
    Repeated conditions combine by AND on one occurrence. Offsets in safe
    FilterValidationError diagnostics are one-based UTF-8 bytes within the
    offending option; byte limits include all whitespace and no separators.
    """
    return FilterQuery(conditions)
