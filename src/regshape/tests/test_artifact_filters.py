"""Verify pure bounded filter compilation, occurrence evaluation and safe errors.

Synthetic metadata is intentionally incomplete where a test targets query
evaluation rather than the scanner's separate OCI structural-validation duty.
"""

import json
import os
import subprocess
import sys
import traceback
from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import patch

import pytest

from regshape.libs.artifacts import (
    FilterMatch,
    FilterQuery,
    FilterValidationError,
    MetadataLevel,
    compile_filters,
)
from regshape.libs.errors import ArtifactError


@pytest.mark.parametrize(
    "expression,sources",
    [
        (
            'descriptor.platform.os == "linux"',
            {"descriptor": {"platform": {"os": "linux"}}},
        ),
        (
            'descriptor["platform"]["os.version"] == "10.0"',
            {"descriptor": {"platform": {"os.version": "10.0"}}},
        ),
        (
            'manifest.config.annotations["com.example.x"] == "yes"',
            {"manifest": {"config": {"annotations": {"com.example.x": "yes"}}}},
        ),
        (
            'config.config.Labels["key.with/slash"] == "value"',
            {"config": {"config": {"Labels": {"key.with/slash": "value"}}}},
        ),
        (
            'config.config.Labels["quoted\\"key"] == "\\u00e9"',
            {"config": {"config": {"Labels": {'quoted"key': "\u00e9"}}}},
        ),
        (
            "config.history[1].empty_layer == true",
            {"config": {"history": [{}, {"empty_layer": True}]}},
        ),
        (
            'contains(config.rootfs.diff_ids, "sha256:example")',
            {"config": {"rootfs": {"diff_ids": ["sha256:example"]}}},
        ),
        (
            'contains(config.config.Entrypoint[0], "python")',
            {"config": {"config": {"Entrypoint": ["/usr/bin/python"]}}},
        ),
        (
            'exists(config.config.ExposedPorts["443/tcp"])',
            {"config": {"config": {"ExposedPorts": {"443/tcp": {}}}}},
        ),
        ("config.extension.count >= 2.5e1", {"config": {"extension": {"count": 25}}}),
        (
            "config.config.ArgsEscaped == false",
            {"config": {"config": {"ArgsEscaped": False}}},
        ),
        ("descriptor.size >= -1", {"descriptor": {"size": 0}}),
        ("descriptor.size <= 1.0", {"descriptor": {"size": 1}}),
        ("descriptor.size < 2", {"descriptor": {"size": 1}}),
        ("descriptor.size > 0", {"descriptor": {"size": 1}}),
        ("descriptor.size != 2", {"descriptor": {"size": 1}}),
    ],
)
def test_supported_paths_operators_and_json_scalars(expression, sources):
    """Source qualification, quoted keys and scalar operators work directly in Python."""
    assert compile_filters([expression]).evaluate(**sources) is FilterMatch.MATCH


def test_occurrence_and_annotation_sources_are_not_merged():
    """AND requires one occurrence; manifest/config/descriptor annotations stay distinct."""
    query = compile_filters(
        [
            'descriptor.annotations["channel"] == "stable"',
            'descriptor.annotations["trust"] == "verified"',
        ]
    )
    assert (
        query.evaluate(descriptor={"annotations": {"channel": "stable"}})
        is FilterMatch.NO_MATCH
    )
    assert (
        query.evaluate(descriptor={"annotations": {"trust": "verified"}})
        is FilterMatch.NO_MATCH
    )
    assert (
        query.evaluate(
            descriptor={"annotations": {"channel": "stable", "trust": "verified"}}
        )
        is FilterMatch.MATCH
    )
    query = compile_filters(['descriptor.annotations["channel"] == "stable"'])
    assert (
        query.evaluate(descriptor={}, manifest={"annotations": {"channel": "stable"}})
        is FilterMatch.NO_MATCH
    )
    assert (
        query.evaluate(descriptor={}, config={"annotations": {"channel": "stable"}})
        is FilterMatch.NO_MATCH
    )


@pytest.mark.parametrize(
    "literal",
    ["9007199254740993", "9007199254740993.0", "9.007199254740993e15"],
)
def test_equivalent_numeric_spellings_preserve_large_integer_identity(literal):
    """Integer/decimal/exponent spellings select the same exact value above 2**53."""
    exact = 9_007_199_254_740_993
    equal = compile_filters([f"descriptor.size == {literal}"])
    assert equal.evaluate(descriptor={"size": exact}) is FilterMatch.MATCH
    assert equal.evaluate(descriptor={"size": exact - 1}) is FilterMatch.NO_MATCH
    for operator, value in [
        ("<", exact - 1),
        (">", exact + 1),
        ("<=", exact),
        (">=", exact),
    ]:
        assert (
            compile_filters([f"descriptor.size {operator} {literal}"]).evaluate(
                descriptor={"size": value},
            )
            is FilterMatch.MATCH
        )
    contains = compile_filters([f"contains(config.extension, {literal})"])
    assert contains.evaluate(config={"extension": [exact]}) is FilterMatch.MATCH
    assert (
        contains.evaluate(config={"extension": [exact - 1, True]})
        is FilterMatch.NO_MATCH
    )


def test_fractional_extreme_and_float_metadata_numbers_keep_decimal_semantics():
    """Literal parsing/comparison never rounds through float or the decimal context."""
    with localcontext() as context:
        context.prec = 3
        query = compile_filters(["config.extension == 0.10000000000000000000000000001"])
        assert (
            query.evaluate(
                config={"extension": Decimal("0.10000000000000000000000000001")}
            )
            is FilterMatch.MATCH
        )
        assert (
            query.evaluate(config={"extension": Decimal("0.1")}) is FilterMatch.NO_MATCH
        )
        assert (
            compile_filters(["config.extension == 1e-10000"]).evaluate(
                config={"extension": 0},
            )
            is FilterMatch.NO_MATCH
        )
        assert (
            compile_filters(["descriptor.size < 1e309"]).evaluate(
                descriptor={"size": 1},
            )
            is FilterMatch.MATCH
        )
        assert (
            compile_filters(["config.extension == 0.1"]).evaluate(
                config={"extension": 0.1},
            )
            is FilterMatch.MATCH
        )
    large = "9" * 10_000
    assert (
        compile_filters([f"descriptor.size < {large}"]).evaluate(
            descriptor={"size": 0},
        )
        is FilterMatch.MATCH
    )
    for invalid in [Decimal("NaN"), Decimal("Infinity"), Decimal("sNaN")]:
        with pytest.raises(ArtifactError):
            compile_filters(["config.extension == 1"]).evaluate(
                config={"extension": invalid}
            )


def test_independent_expansion_fixed_indexes_and_repeated_digests():
    """Separate [] conditions may match different layer occurrences, not digest maps."""
    layers = [
        {"digest": "same", "annotations": {"role": "base"}},
        {"digest": "same", "annotations": {"trust": "verified"}},
    ]
    independent = compile_filters(
        [
            'manifest.layers[].annotations["role"] == "base"',
            'manifest.layers[].annotations["trust"] == "verified"',
        ]
    )
    assert independent.evaluate(manifest={"layers": layers}) is FilterMatch.MATCH
    assert (
        compile_filters(
            ['manifest.layers[0].annotations["trust"] == "verified"']
        ).evaluate(
            manifest={"layers": layers},
        )
        is FilterMatch.NO_MATCH
    )
    assert (
        compile_filters(
            ['manifest.layers[1].annotations["trust"] == "verified"']
        ).evaluate(
            manifest={"layers": layers},
        )
        is FilterMatch.MATCH
    )
    layers.reverse()
    assert independent.evaluate(manifest={"layers": layers}) is FilterMatch.MATCH
    assert (
        compile_filters(['manifest.layers[].annotations["role"] != "base"']).evaluate(
            manifest={"layers": layers},
        )
        is FilterMatch.NO_MATCH
    )
    layers.append({"annotations": {"role": "other"}})
    assert (
        compile_filters(['manifest.layers[].annotations["role"] != "base"']).evaluate(
            manifest={"layers": layers},
        )
        is FilterMatch.MATCH
    )


@pytest.mark.parametrize("operator", ['== "value"', '!= "value"', "== null"])
def test_missing_values_do_not_satisfy_comparisons(operator):
    """Absent keys/positions and empty expansions are false, even for inequality/null."""
    for path in [
        'manifest.annotations["absent"]',
        'manifest.layers[5].annotations["absent"]',
        'manifest.layers[].annotations["absent"]',
    ]:
        query = compile_filters([path + " " + operator])
        assert (
            query.evaluate(manifest={"annotations": {}, "layers": []})
            is FilterMatch.NO_MATCH
        )


def test_null_presence_and_missing_are_distinct():
    """Explicit null is present and comparable to null, unlike absent metadata."""
    path = 'config.config.Labels["optional"]'
    source = {"config": {"Labels": {"optional": None}}}
    assert (
        compile_filters([f"exists({path})"]).evaluate(config=source)
        is FilterMatch.MATCH
    )
    assert (
        compile_filters([f"{path} == null"]).evaluate(config=source)
        is FilterMatch.MATCH
    )
    assert (
        compile_filters([f'{path} == "value"']).evaluate(config=source)
        is FilterMatch.NO_MATCH
    )
    assert (
        compile_filters([f"exists({path})"]).evaluate(config={}) is FilterMatch.NO_MATCH
    )
    with pytest.raises(ArtifactError):
        compile_filters([f"exists({path})"]).evaluate(config={"config": None})


@pytest.mark.parametrize(
    "name,present",
    [
        ("Labels", {"key": "value"}),
        ("Entrypoint", ["/bin/example"]),
        ("Env", []),
        ("ExposedPorts", {}),
        ("Volumes", {}),
    ],
)
def test_nullable_config_containers_compare_to_null_without_becoming_missing(
    name, present
):
    """Null containers are present; non-null containers differ; absent keys match neither."""
    path = f"config.config.{name}"
    equal = compile_filters([f"{path} == null"])
    unequal = compile_filters([f"{path} != null"])
    exists = compile_filters([f"exists({path})"])
    null_source = {"config": {name: None}}
    present_source = {"config": {name: present}}
    absent_source = {"config": {}}
    assert equal.evaluate(config=null_source) is FilterMatch.MATCH
    assert unequal.evaluate(config=null_source) is FilterMatch.NO_MATCH
    assert exists.evaluate(config=null_source) is FilterMatch.MATCH
    assert equal.evaluate(config=present_source) is FilterMatch.NO_MATCH
    assert unequal.evaluate(config=present_source) is FilterMatch.MATCH
    assert equal.evaluate(config=absent_source) is FilterMatch.NO_MATCH
    assert unequal.evaluate(config=absent_source) is FilterMatch.NO_MATCH
    with pytest.raises(FilterValidationError):
        compile_filters([f'{path} == "not-a-container"'])
    with pytest.raises(ArtifactError):
        equal.evaluate(config={"config": {name: object()}})


@pytest.mark.parametrize("layers", [None, "bad", [None], [{}, "bad"]])
def test_null_comparisons_do_not_hide_malformed_required_layers(layers):
    """Optional-container null support never turns required malformed layers into no-match."""
    for expression in ("manifest.layers == null", "manifest.layers != null"):
        with pytest.raises(ArtifactError):
            compile_filters([expression]).evaluate(manifest={"layers": layers})


def test_large_indexes_and_leading_zero_indexes_are_known_positions():
    """Large bounded-text indexes are absent; leading zeroes do not change the position."""
    for index in ("9" * 10_000, "9999999999999999999"):
        query = compile_filters([f"exists(manifest.layers[{index}].size)"])
        assert (
            query.evaluate(manifest={"layers": [{"size": 1}]}) is FilterMatch.NO_MATCH
        )
    query = compile_filters(["manifest.layers[" + "0" * 10_000 + "1].size == 2"])
    assert (
        query.evaluate(manifest={"layers": [{"size": 1}, {"size": 2}]})
        is FilterMatch.MATCH
    )


def test_unresolved_and_false_do_not_depend_on_condition_order():
    """A conclusive false AND excludes without converting unresolved-only to no-match."""
    descriptor = 'descriptor.annotations["selected"] == "yes"'
    config = 'config.os == "linux"'
    assert compile_filters([config]).evaluate() is FilterMatch.UNRESOLVED
    for conditions in ([descriptor, config], [config, descriptor]):
        query = compile_filters(conditions)
        assert query.evaluate(descriptor={}) is FilterMatch.NO_MATCH
        assert (
            query.evaluate(descriptor={"annotations": {"selected": "yes"}})
            is FilterMatch.UNRESOLVED
        )
        assert (
            query.evaluate(
                descriptor={"annotations": {"selected": "yes"}}, config={"os": "linux"}
            )
            is FilterMatch.MATCH
        )
    assert compile_filters([]).evaluate() is FilterMatch.MATCH


@pytest.mark.parametrize(
    "layers", [None, "bad", {}, [None], [1], [{"annotations": {"x": "yes"}}, "bad"]]
)
def test_malformed_required_layers_are_not_no_match_or_short_circuited(layers):
    """An early match cannot hide invalid required layer-array/container metadata."""
    query = compile_filters(['manifest.layers[].annotations["x"] == "yes"'])
    with pytest.raises(ArtifactError):
        query.evaluate(manifest={"layers": layers})
    with pytest.raises(ArtifactError):
        query.evaluate(manifest={})


@pytest.mark.parametrize(
    "expression,value",
    [
        ("descriptor.size == 1", True),
        ("descriptor.size < 1", "0"),
        ("descriptor.size == 1", []),
        ("descriptor.size == 1", float("nan")),
        ("descriptor.size >= 1", float("inf")),
        ('contains(descriptor.urls, "safe")', ["safe", {}]),
    ],
)
def test_runtime_incompatible_types_raise_safe_domain_errors(expression, value):
    """No bool/number/string coercion or ignored malformed collection element is allowed."""
    field = "urls" if "urls" in expression else "size"
    with pytest.raises(ArtifactError):
        compile_filters([expression]).evaluate(descriptor={field: value})


@pytest.mark.parametrize(
    "expression,sources",
    [
        ('contains(descriptor.urls, "safe")', {"descriptor": {"urls": "safe"}}),
        ('contains(descriptor.digest, "safe")', {"descriptor": {"digest": ["safe"]}}),
        (
            'contains(config.config.Env, "safe")',
            {"config": {"config": {"Env": ["safe", 1]}}},
        ),
        ('contains(config.os, "linux")', {"config": {"os": ["linux"]}}),
        (
            'contains(config["os.features"], "feature")',
            {"config": {"os.features": ["feature", None]}},
        ),
        ("exists(config.config.Labels)", {"config": {"config": {"Labels": []}}}),
        ("exists(descriptor.size)", {"descriptor": {"size": "wrong"}}),
    ],
)
def test_known_path_shapes_reject_malformed_values_for_all_operators(
    expression, sources
):
    """Containment/presence cannot mistake a malformed field for a compatible type."""
    with pytest.raises(ArtifactError):
        compile_filters([expression]).evaluate(**sources)


@pytest.mark.parametrize(
    "path,sources",
    [
        ("config.config.Env[0]", {"config": {"config": {"Env": [None]}}}),
        (
            "config.config.Entrypoint[1]",
            {"config": {"config": {"Entrypoint": ["valid", None]}}},
        ),
        ("descriptor.urls[0]", {"descriptor": {"urls": [None]}}),
        ("config.history[0]", {"config": {"history": [None]}}),
    ],
)
def test_fixed_indexes_cannot_hide_null_elements_in_known_arrays(path, sources):
    """Known array elements stay non-nullable even for presence or explicit-null queries."""
    for expression in (f"exists({path})", f"{path} == null", f"{path} != null"):
        with pytest.raises(ArtifactError):
            compile_filters([expression]).evaluate(**sources)


def test_generic_json_array_nulls_remain_distinct_from_nullable_properties():
    """Generic JSON array nulls are present; typed nullable properties also remain valid."""
    source = {"extension": [None]}
    assert (
        compile_filters(["exists(config.extension[0])"]).evaluate(config=source)
        is FilterMatch.MATCH
    )
    assert (
        compile_filters(["config.extension[0] == null"]).evaluate(config=source)
        is FilterMatch.MATCH
    )
    assert (
        compile_filters(["config.extension[0] != null"]).evaluate(config=source)
        is FilterMatch.NO_MATCH
    )
    assert (
        compile_filters(["config.config.Entrypoint == null"]).evaluate(
            config={"config": {"Entrypoint": None}},
        )
        is FilterMatch.MATCH
    )


@pytest.mark.parametrize(
    "expression",
    [
        'config.config.Healthcheck == "x"',
        "config.config.Healthcheck > 1",
        'contains(config.config.Healthcheck, "x")',
    ],
)
def test_healthcheck_container_rejects_scalar_operators_before_effects(expression):
    """Known object operators fail during compilation without credential/telemetry/I/O."""
    with (
        patch("regshape.libs.auth.credentials.resolve_credentials") as credentials,
        patch("regshape.libs.decorators.telemetry_session") as telemetry,
        patch("requests.sessions.Session.request") as request,
    ):
        with pytest.raises(FilterValidationError) as caught:
            compile_filters([expression])
        assert caught.value.reason == "operator"
        assert caught.value.condition_index == 1
        credentials.assert_not_called()
        telemetry.assert_not_called()
        request.assert_not_called()


def test_healthcheck_object_retains_generic_children_and_nullable_presence():
    """Object-only Healthcheck keeps unknown child JSON paths and optional null semantics."""
    query = compile_filters(
        [
            "exists(config.config.Healthcheck)",
            'contains(config.config.Healthcheck.Test, "CMD")',
            'config.config.Healthcheck.Test[1] == "probe"',
            "config.config.Healthcheck.Interval >= 10",
        ]
    )
    assert query.required_metadata is MetadataLevel.CONFIGS
    assert (
        query.evaluate(
            config={
                "config": {"Healthcheck": {"Test": ["CMD", "probe"], "Interval": 10}}
            }
        )
        is FilterMatch.MATCH
    )
    null_query = compile_filters(["config.config.Healthcheck == null"])
    assert (
        null_query.evaluate(config={"config": {"Healthcheck": None}})
        is FilterMatch.MATCH
    )
    assert (
        null_query.evaluate(config={"config": {"Healthcheck": {}}})
        is FilterMatch.NO_MATCH
    )
    assert null_query.evaluate(config={"config": {}}) is FilterMatch.NO_MATCH
    with pytest.raises(ArtifactError):
        query.evaluate(config={"config": {"Healthcheck": "invalid"}})
    with pytest.raises(FilterValidationError):
        compile_filters(["exists(config.config.Healthcheck[0])"])


def test_generic_json_array_containment_remains_typed_not_homogeneous():
    """Extension arrays may mix JSON scalar types; number and boolean remain distinct."""
    query = compile_filters(["contains(config.extension, 1)"])
    assert (
        query.evaluate(config={"extension": [True, "1", None]}) is FilterMatch.NO_MATCH
    )
    assert (
        query.evaluate(config={"extension": [True, "1", None, 1]}) is FilterMatch.MATCH
    )


def test_false_or_true_conditions_do_not_hide_supplied_metadata_errors():
    """All supplied conditions are checked even if another condition decides the AND."""
    for conditions in [
        ['descriptor.digest == "other"', "manifest.layers[].size > 0"],
        ["manifest.layers[].size > 0", 'descriptor.digest == "same"'],
    ]:
        with pytest.raises(ArtifactError):
            compile_filters(conditions).evaluate(
                descriptor={"digest": "same"},
                manifest={"layers": "malformed"},
            )


@pytest.mark.parametrize(
    "expression,reason",
    [
        ("", "syntax"),
        ("any(manifest.layers, layer: layer.size == 1)", "path"),
        ('__import__("os")', "path"),
        ("descriptor", "path"),
        ('parent.annotations["x"] == "y"', "path"),
        ('descriptor..digest == "x"', "syntax"),
        ('descriptor.unknown == "x"', "path"),
        ('descriptor.digest[0] == "x"', "path"),
        ("manifest.layers.size == 1", "path"),
        ("manifest.layers[-1].size == 1", "path"),
        ("manifest.layers[1.0].size == 1", "syntax"),
        ("manifest.layers[*].size == 1", "path"),
        ('config.history[].author == "x"', "path"),
        ("manifest.layers[][].size == 1", "path"),
        ('descriptor.platform[] == "linux"', "path"),
        ('descriptor.size == "1"', "operator"),
        ('descriptor.digest > "a"', "operator"),
        ('descriptor.annotations == "x"', "operator"),
        ('contains(manifest.layers, "x")', "operator"),
        ("contains(config.config.Env, 1)", "operator"),
        ("descriptor.size = 1", "operator"),
        ("descriptor.size == [1]", "syntax"),
        ('descriptor.size == {"x": 1}', "syntax"),
        ("descriptor.size == NaN", "syntax"),
        ("descriptor.size == Infinity", "syntax"),
        ("descriptor.size == 1e999999999999999999999999", "syntax"),
        ("descriptor.size == 01", "syntax"),
        ("descriptor.digest == 'x'", "syntax"),
        ('descriptor.digest == "x" and descriptor.size == 1', "syntax"),
        ("(descriptor.size == 1)", "syntax"),
        ('exists(descriptor.digest, "x")', "syntax"),
        ("contains(descriptor.digest)", "syntax"),
        ("exists(exists(descriptor.digest))", "path"),
        ('descriptor.digest == "x"; print("secret")', "syntax"),
        ('descriptor.digest == "unterminated', "syntax"),
        ('descriptor.digest == "\\ud800"', "syntax"),
    ],
)
def test_restricted_language_rejects_bad_paths_types_and_executable_syntax(
    expression, reason
):
    """The compiler accepts only the captured grammar and produces safe reason codes."""
    with pytest.raises(FilterValidationError) as caught:
        compile_filters([expression])
    assert caught.value.reason == reason
    assert caught.value.condition_index == 1


def test_exact_count_and_combined_utf8_byte_boundaries():
    """Actual 64/65 and 65,536/65,537 UTF-8 boundaries include whitespace, not separators."""
    expression = "descriptor.size == 1"
    assert compile_filters([expression] * 64).condition_count == 64
    with pytest.raises(FilterValidationError) as caught:
        compile_filters([expression] * 65)
    assert (
        caught.value.reason,
        caught.value.condition_index,
        caught.value.byte_offset,
    ) == ("count-limit", 65, 1)
    base = 'config.config.Labels["\u00e9"] == "x"'
    remaining = 65_536 - len(expression.encode()) - len(base.encode())
    options = [expression, base + " " * remaining]
    assert compile_filters(options).byte_count == 65_536
    with pytest.raises(FilterValidationError) as caught:
        compile_filters([options[0], options[1] + " "])
    assert (
        caught.value.reason,
        caught.value.condition_index,
        caught.value.byte_offset,
    ) == (
        "byte-limit",
        2,
        65_536 - len(expression.encode()) + 1,
    )
    with pytest.raises(FilterValidationError) as caught:
        compile_filters([" " * 1_000_000])
    assert caught.value.reason == "byte-limit"


def test_positions_and_exception_representations_never_echo_keys_or_literals():
    """Malformed quoted input is located by UTF-8 byte without retained decoder context."""
    secret = "PRIVATE-SYNTHETIC-VALUE"
    key = "\u00e9.private-key"
    text = f'config.config.Labels[{json.dumps(key, ensure_ascii=False)}] == "{secret}" trailing'
    with pytest.raises(FilterValidationError) as caught:
        compile_filters(["descriptor.size == 1", text])
    error = caught.value
    assert error.condition_index == 2
    assert error.byte_offset == len(text[: text.index("trailing")].encode()) + 1
    for expression in [
        text,
        f'descriptor.digest == "{secret}',
        'descriptor.digest == "\\uZZZZ"',
    ]:
        with pytest.raises(FilterValidationError) as caught:
            compile_filters([expression])
        diagnostic = "".join(traceback.format_exception_only(caught.value))
        assert secret not in diagnostic + repr(caught.value) + str(caught.value)
        assert key not in diagnostic + repr(caught.value)
        assert caught.value.__context__ is None
    query = compile_filters([f'config.config.Labels[{json.dumps(key)}] == "{secret}"'])
    assert secret not in repr(query) + repr(query._conditions)
    assert key not in repr(query) + repr(query._conditions)


def test_cumulative_metadata_ceiling_and_inferred_source_depth():
    """Ceilings permit, but do not require, deeper reads and identify the first bad option."""
    conditions = [
        'descriptor.digest == "x"',
        'manifest.config.annotations["x"] == "y"',
        'config.config.Labels["x"] == "y"',
    ]
    for count, required in enumerate(MetadataLevel, 1):
        query = compile_filters(conditions[:count])
        assert query.required_metadata is required
        assert query.validate_metadata() is required
        assert query.validate_metadata(MetadataLevel.CONFIGS) is MetadataLevel.CONFIGS
    query = compile_filters(conditions)
    with pytest.raises(FilterValidationError) as caught:
        query.validate_metadata(MetadataLevel.MANIFESTS)
    assert (
        caught.value.reason,
        caught.value.condition_index,
        caught.value.byte_offset,
    ) == ("source-ceiling", 3, 1)
    with pytest.raises(FilterValidationError):
        query.validate_metadata("configs")


@pytest.mark.parametrize(
    "conditions", [None, 42, "descriptor.size == 1", b"raw", [None], [1], ["\ud800"]]
)
def test_invalid_python_inputs_are_safe_usage_failures(conditions):
    """Python callers get the same typed failure instead of raw repr/type/Unicode errors."""
    with pytest.raises(FilterValidationError):
        compile_filters(conditions)


def test_query_is_immutable_and_does_not_retain_mutable_input_or_metadata():
    """Compiled state is independent of later option-list and supplied metadata changes."""
    conditions = ["descriptor.size == 1"]
    query = FilterQuery(conditions)
    conditions[0] = "descriptor.size == 2"
    assert query.evaluate(descriptor={"size": 1}) is FilterMatch.MATCH
    with pytest.raises(FrozenInstanceError):
        query.byte_count = 0
    metadata = {"size": 1}
    assert query.evaluate(descriptor=metadata) is FilterMatch.MATCH
    assert metadata == {"size": 1}
    metadata["size"] = 2
    assert query.evaluate(descriptor=metadata) is FilterMatch.NO_MATCH


def test_invalid_queries_and_ceilings_never_touch_credentials_telemetry_or_network():
    """Effect spies protect the pure library boundary for every preflight failure category."""
    with (
        patch("regshape.libs.auth.credentials.resolve_credentials") as credentials,
        patch("regshape.libs.decorators.telemetry_session") as telemetry,
        patch("requests.sessions.Session.request") as request,
    ):
        for conditions in [
            ["bad"],
            ["manifest.layers.size == 1"],
            ["descriptor.size == true"],
            ["descriptor.size == 1"] * 65,
            [" " * 65_537],
        ]:
            with pytest.raises(FilterValidationError):
                compile_filters(conditions)
        with pytest.raises(FilterValidationError):
            compile_filters(['config.os == "linux"']).validate_metadata(
                MetadataLevel.DESCRIPTORS
            )
        credentials.assert_not_called()
        telemetry.assert_not_called()
        request.assert_not_called()


def test_public_filter_import_and_direct_use_do_not_load_cli_framework():
    """Fresh SDK imports preserve public pull exports without loading Click or regshape.cli."""
    code = (
        "import sys; from regshape.libs.artifacts import "
        "compile_filters, FilterQuery, MetadataLevel, FilterMatch, FilterValidationError, pull_artifact; "
        "assert compile_filters(['descriptor.size == 1']).evaluate(descriptor={'size':1}) is FilterMatch.MATCH; "
        "assert not any(k == 'click' or k.startswith('click.') or k == 'regshape.cli' or "
        "k.startswith('regshape.cli.') for k in sys.modules)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=20,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])},
        check=False,
    )
    assert result.returncode == 0, result.stderr
