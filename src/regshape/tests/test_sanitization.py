#!/usr/bin/env python3

"""
:mod: `test_sanitization` - Test suite for header sanitization utilities
=========================================================================

    module:: test_sanitization
    :platform: Unix, Windows
    :synopsis: Tests for ``regshape.libs.decorators.sanitization``.
               Covers header credentials, contextual URL disclosure,
               structured URL headers and secret-bearing edge cases.
    moduleauthor:: ToddySM <toddysm@gmail.com>

Test categories:
  - TestSensitiveHeaders       — membership and immutability of the denylist
  - TestRedactHeaderValue      — per-value redaction logic (all branches)
  - TestRedactHeaders          — whole-dict redaction convenience function
"""

from dataclasses import FrozenInstanceError, replace

import pytest

from regshape.libs.decorators import ReportURLContext
from regshape.libs.decorators.sanitization import (
    SENSITIVE_HEADERS,
    redact_header_value,
    redact_headers,
    sanitize_report_url,
)

@pytest.mark.parametrize("name,value,expected", [
    ("Content-Type", 'application/json; charset="UTF-8"; access_token="media-value-canary"; media-name-canary=valid', "application/json; charset=utf-8"),
    ("Content-Type", "text/plain; charset=secret-canary; boundary=boundary-canary", "text/plain"),
    ("Accept", 'application/json; q=0.125; extension-name-canary="extension-value-canary", */*; q=1.000', "application/json; q=0.125, */*; q=1.000"),
    ("Accept", "text/plain; q=1.001; charset=utf-8", "text/plain"),
    ("Accept", "text/plain; q=0.1234", "text/plain"),
    ("Accept", 'text/plain; secret="unterminated', "<redacted:unclassified>"),
    ("Content-Type", "application/json; charset=utf-8; charset=us-ascii", "<redacted:unclassified>"),
    ("Content-Type", "application/json, text/plain", "<redacted:unclassified>"),
    ("Content-Type", "*/*", "<redacted:unclassified>"),
    ("Content-Length", "42", "42"),
    ("Content-Length", "-1", "<redacted:unclassified>"),
    ("Content-Length", "42 secret-canary", "<redacted:unclassified>"),
    ("Range", "bytes=0-99, 200-", "bytes=0-99, 200-"),
    ("Content-Range", "bytes 0-99/100", "bytes 0-99/100"),
    ("Content-Range", "bytes */100", "bytes */100"),
    ("Range", "bytes=secret-canary", "<redacted:unclassified>"),
    ("Docker-Content-Digest", "sha256:" + "a" * 64, "sha256:" + "a" * 64),
    ("Docker-Content-Digest", "sha256:secret-canary", "<redacted:unclassified>"),
    ("Docker-Distribution-API-Version", "registry/2.0", "registry/2.0"),
    ("Docker-Distribution-API-Version", "registry/secret-canary", "<redacted:unclassified>"),
    ("Date", "Wed, 21 Oct 2015 07:28:00 GMT", "Wed, 21 Oct 2015 07:28:00 GMT"),
    ("Date", "Wed, 21 Oct 2015 07:28:00 GMT secret-canary", "<redacted:unclassified>"),
    ("Retry-After", "30", "30"),
    ("Retry-After", "Wed, 21 Oct 2015 07:28:00 GMT", "Wed, 21 Oct 2015 07:28:00 GMT"),
    ("Retry-After", "tomorrow secret-canary", "<redacted:unclassified>"),
    ("Host", "registry.example:443", "registry.example:443"),
    ("Host", "secret-canary.example", "<redacted:unclassified>"),
    ("X-Request-Id", "secret-canary", "<redacted:unclassified>"),
])
def test_finite_safe_header_metadata(name: str, value: str, expected: str) -> None:
    """Only proven protocol values/parameters survive, including secret parameter names."""
    assert redact_header_value(name, value, base_url="https://registry.example/v2/") == expected


# ===========================================================================
# TestSensitiveHeaders
# ===========================================================================

class TestSensitiveHeaders:
    """Verify the denylist constant is correct and immutable."""

    def test_contains_authorization(self):
        assert "authorization" in SENSITIVE_HEADERS

    def test_contains_proxy_authorization(self):
        assert "proxy-authorization" in SENSITIVE_HEADERS

    def test_contains_cookie(self):
        assert "cookie" in SENSITIVE_HEADERS

    def test_contains_set_cookie(self):
        assert "set-cookie" in SENSITIVE_HEADERS

    def test_is_frozenset(self):
        assert isinstance(SENSITIVE_HEADERS, frozenset)

    def test_is_immutable(self):
        with pytest.raises((AttributeError, TypeError)):
            SENSITIVE_HEADERS.add("x-custom")  # type: ignore[attr-defined]

    def test_non_sensitive_header_not_in_denylist(self):
        for header in ("content-type", "x-request-id", "accept", "cache-control"):
            assert header not in SENSITIVE_HEADERS


# ===========================================================================
# TestRedactHeaderValue
# ===========================================================================

class TestRedactHeaderValue:
    """Unit tests for redact_header_value — one test per branch/edge-case."""

    # --- Non-sensitive headers -------------------------------------------

    def test_non_sensitive_header_returned_unchanged(self):
        assert redact_header_value("Content-Type", "application/json") == "application/json"

    def test_non_sensitive_header_empty_value_returned_unchanged(self):
        """Unknown metadata is classified even when its value is empty."""
        assert redact_header_value("X-Custom", "") == "<redacted:unclassified>"

    def test_non_sensitive_header_case_insensitive_check(self):
        """Header names are normalised to lowercase before denylist lookup."""
        assert redact_header_value("CONTENT-TYPE", "text/plain") == "text/plain"

    # --- Authorization header --------------------------------------------

    def test_authorization_bearer_redacts_token(self):
        result = redact_header_value("Authorization", "Bearer super-secret-token")
        assert result == "Bearer <redacted>"
        assert "super-secret-token" not in result

    def test_authorization_basic_redacts_credentials(self):
        result = redact_header_value("Authorization", "Basic dXNlcjpwYXNz")
        assert result == "Basic <redacted>"
        assert "dXNlcjpwYXNz" not in result

    def test_authorization_header_name_case_insensitive(self):
        """Mixed-case header names must still be redacted."""
        result = redact_header_value("AUTHORIZATION", "Bearer token123")
        assert result == "Bearer <redacted>"

    def test_authorization_mixed_case_header_name(self):
        result = redact_header_value("Authorization", "Bearer token123")
        assert result == "Bearer <redacted>"

    def test_authorization_scheme_only_no_space(self):
        """A bare credential with no space must NOT leak the token as the scheme."""
        result = redact_header_value("Authorization", "Bearer")
        # No space separator → scheme cannot be safely identified → fully redacted.
        assert result == "<redacted>"

    def test_authorization_unknown_scheme_with_space_fully_redacted(self):
        """An unknown scheme token is never preserved, even when a space is present."""
        result = redact_header_value("Authorization", "UnknownScheme token123")
        assert result == "<redacted>"
        assert "UnknownScheme" not in result
        assert "token123" not in result

    def test_authorization_bare_token_no_space_fully_redacted(self):
        """A raw credential with no space must be fully redacted (regression test)."""
        result = redact_header_value("Authorization", "abc123secrettoken")
        assert result == "<redacted>"
        assert "abc123secrettoken" not in result

    def test_authorization_known_scheme_case_insensitive_in_allowlist(self):
        """aws4-hmac-sha256 is in the allowlist and its scheme token is preserved."""
        result = redact_header_value("Authorization", "AWS4-HMAC-SHA256 Credential=xyz")
        assert result == "AWS4-HMAC-SHA256 <redacted>"
        assert "Credential=xyz" not in result

    def test_authorization_empty_value_fully_redacted(self):
        """An empty Authorization value falls through to the final <redacted>."""
        result = redact_header_value("Authorization", "")
        assert result == "<redacted>"

    def test_authorization_multiple_spaces_keeps_only_first_token(self):
        """Only the first whitespace-delimited token (scheme) is preserved."""
        result = redact_header_value("Authorization", "Bearer tok en with spaces")
        assert result == "Bearer <redacted>"
        assert "tok" not in result

    # --- Proxy-Authorization header ---------------------------------------

    def test_proxy_authorization_redacted(self):
        result = redact_header_value("Proxy-Authorization", "Basic abc123")
        assert result == "Basic <redacted>"
        assert "abc123" not in result

    def test_proxy_authorization_case_insensitive(self):
        result = redact_header_value("PROXY-AUTHORIZATION", "Bearer xyz")
        assert result == "Bearer <redacted>"

    def test_proxy_authorization_empty_value_fully_redacted(self):
        result = redact_header_value("Proxy-Authorization", "")
        assert result == "<redacted>"

    def test_proxy_authorization_bare_token_no_space_fully_redacted(self):
        """Bare credential without a space must not leak via scheme extraction."""
        result = redact_header_value("Proxy-Authorization", "secrettoken")
        assert result == "<redacted>"
        assert "secrettoken" not in result

    def test_proxy_authorization_unknown_scheme_fully_redacted(self):
        result = redact_header_value("Proxy-Authorization", "CustomScheme token")
        assert result == "<redacted>"
        assert "CustomScheme" not in result

    # --- Cookie header ---------------------------------------------------

    def test_cookie_fully_redacted(self):
        result = redact_header_value("Cookie", "session=abc123; csrf=xyz")
        assert result == "<redacted>"
        assert "abc123" not in result
        assert "xyz" not in result

    def test_cookie_case_insensitive(self):
        result = redact_header_value("COOKIE", "session=secret")
        assert result == "<redacted>"

    def test_cookie_empty_value_redacted(self):
        result = redact_header_value("Cookie", "")
        assert result == "<redacted>"

    # --- Set-Cookie header -----------------------------------------------

    def test_set_cookie_fully_redacted(self):
        result = redact_header_value("Set-Cookie", "session=abc123; HttpOnly; Secure")
        assert result == "<redacted>"
        assert "abc123" not in result

    def test_set_cookie_case_insensitive(self):
        result = redact_header_value("SET-COOKIE", "id=42; Path=/")
        assert result == "<redacted>"

    def test_set_cookie_empty_value_redacted(self):
        result = redact_header_value("Set-Cookie", "")
        assert result == "<redacted>"


# ===========================================================================
# TestRedactHeaders
# ===========================================================================

class TestRedactHeaders:
    """Unit tests for the whole-dict redact_headers convenience function."""

    def test_empty_dict_returns_empty_dict(self):
        assert redact_headers({}) == {}

    def test_non_sensitive_headers_passed_through(self):
        """Known metadata remains visible, but arbitrary request identifiers do not."""
        headers = {"Content-Type": "application/json", "X-Request-Id": "abc"}
        assert redact_headers(headers) == {
            "Content-Type": "application/json", "X-Request-Id": "<redacted:unclassified>",
        }

    def test_sensitive_headers_redacted(self):
        headers = {
            "Authorization": "Bearer token123",
            "Cookie": "session=secret",
        }
        result = redact_headers(headers)
        assert result["Authorization"] == "Bearer <redacted>"
        assert result["Cookie"] == "<redacted>"

    def test_original_dict_not_mutated(self):
        headers = {"Authorization": "Bearer token123", "Content-Type": "application/json"}
        original = dict(headers)
        redact_headers(headers)
        assert headers == original

    def test_mixed_sensitive_and_non_sensitive(self):
        headers = {
            "Content-Type": "application/json",
            "Authorization": "Bearer secret",
            "Accept": "application/vnd.oci.image.manifest.v1+json",
            "Set-Cookie": "id=42; Path=/",
        }
        result = redact_headers(headers)
        assert result["Content-Type"] == "application/json"
        assert result["Accept"] == "application/vnd.oci.image.manifest.v1+json"
        assert result["Authorization"] == "Bearer <redacted>"
        assert result["Set-Cookie"] == "<redacted>"

    def test_all_sensitive_headers_at_once(self):
        headers = {
            "Authorization": "Bearer tok",
            "Proxy-Authorization": "Basic creds",
            "Cookie": "a=b",
            "Set-Cookie": "c=d",
        }
        result = redact_headers(headers)
        for key in headers:
            assert "tok" not in result[key]
            assert "creds" not in result[key]
            assert "a=b" not in result[key]
            assert "c=d" not in result[key]
            assert "<redacted>" in result[key]

    def test_preserves_key_order(self):
        """Dict insertion order is preserved after redaction."""
        headers = {
            "Authorization": "Bearer t",
            "Content-Type": "application/json",
            "Cookie": "s=1",
        }
        assert list(redact_headers(headers).keys()) == list(headers.keys())

    def test_case_insensitive_redaction_in_dict(self):
        """Upper-case header names are still redacted correctly."""
        headers = {"AUTHORIZATION": "Bearer token", "COOKIE": "s=1"}
        result = redact_headers(headers)
        assert result["AUTHORIZATION"] == "Bearer <redacted>"
        assert result["COOKIE"] == "<redacted>"


_HEX = "0123456789abcdef" * 4
_DIGEST = "sha256:" + _HEX
_REGISTRY = "https://registry.example"
_STORAGE_PATH = f"/docker/registry/v2/blobs/sha256/01/{_HEX}/data"


@pytest.mark.parametrize("context,url,expected", [
    (
        ReportURLContext("authentication", "https://auth.example",
                         repository="team/app", service="registry.example"),
        "https://demo:example-password@auth.example/token?"
        "service=registry.example&scope=repository%3Ateam%2Fapp%3Apull&account=demo&access_token=example-token",
        "https://auth.example/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull"
        "&account=<redacted:identity>&access_token=<redacted:credential>",
    ),
    (
        ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest"),
        _REGISTRY + "/v2/team/app/manifests/latest",
        _REGISTRY + "/v2/team/app/manifests/latest",
    ),
    (
        ReportURLContext("registry", _REGISTRY, repository="team/app", reference=_DIGEST),
        _REGISTRY + "/v2/team/app/manifests/" + _DIGEST,
        _REGISTRY + "/v2/team/app/manifests/" + _DIGEST,
    ),
    (
        ReportURLContext("registry", _REGISTRY, repository="team/app", public_last="v1.9.0"),
        _REGISTRY + "/v2/team/app/tags/list?n=100&last=v1.9.0",
        _REGISTRY + "/v2/team/app/tags/list?n=100&last=v1.9.0",
    ),
    (
        ReportURLContext("registry", _REGISTRY, repository="team/app", digest=_DIGEST),
        _REGISTRY + "/v2/team/app/blobs/" + _DIGEST,
        _REGISTRY + "/v2/team/app/blobs/" + _DIGEST,
    ),
    (
        ReportURLContext("storage", "https://storage.example", digest=_DIGEST),
        "https://storage.example" + _STORAGE_PATH + "?X-Amz-Expires=300"
        "&X-Amz-Credential=example-key-scope&X-Amz-Signature=example-signature&X-Amz-Security-Token=example-session",
        "https://storage.example" + _STORAGE_PATH + "?X-Amz-Expires=300"
        "&X-Amz-Credential=<redacted:credential>&X-Amz-Signature=<redacted:signature>"
        "&X-Amz-Security-Token=<redacted:credential>",
    ),
    (
        ReportURLContext("registry", _REGISTRY, repository="team/app", digest=_DIGEST),
        _REGISTRY + "/v2/team/app/blobs/uploads/example-private-session?"
        "_state=example-state&digest=sha256%3A" + _HEX,
        _REGISTRY + "/v2/team/app/blobs/uploads/<redacted:upload-session>?"
        "_state=<redacted:session>&digest=sha256%3A" + _HEX,
    ),
    (
        ReportURLContext("storage", "https://cdn.example", digest=_DIGEST),
        f"https://cdn.example/download/example-capability/{_HEX}",
        f"https://cdn.example/download/<redacted:path-credential>/{_HEX}",
    ),
    (
        None,
        "https://cdn.example/custom/example-opaque-value/file?continuation=example-cursor",
        "https://cdn.example/" + "/".join(["<redacted:unclassified-segment>"] * 3)
        + "?<redacted:parameter-name>=<redacted:unclassified>",
    ),
])
def test_contextual_url_examples_are_exact_and_idempotent(context, url, expected):
    """The approved examples retain useful public metadata without recovering discarded secrets."""
    assert sanitize_report_url(url, url_context=context) == expected
    assert sanitize_report_url(expected, url_context=context) == expected


@pytest.mark.parametrize("fields", [
    {"kind": "unknown"}, {"origin": "https://user:context-canary@registry.example"},
    {"origin": "https://registry.example/"}, {"origin": "https://registry.example?"},
    {"origin": "https://registry.example/#fragment"}, {"origin": "file://registry.example"},
    {"origin": "https://registry.example:bad"}, {"origin": "https://registry.example\n"},
    {"origin": "https://[::1]authority-canary"},
    {"origin": "https://registry.example%25eth0"},
    {"origin": "https://[fe80::1%25eth0]authority-canary"},
    {"repository": "../context-canary"}, {"repository": 123}, {"reference": "latest"},
    {"digest": "sha256:context-canary"}, {"service": "registry.example"},
    {"mount_from": "team/other"}, {"artifact_type": "application/json"},
    {"public_last": "context-canary/../private"},
    {"kind": "storage"}, {"kind": "storage", "digest": _DIGEST, "repository": "team/app"},
    {"kind": "authentication", "reference": "latest", "repository": "team/app"},
    {"kind": "authentication", "digest": _DIGEST},
])
def test_context_rejects_invalid_origins_fields_and_combinations_without_echo(fields):
    """No malformed context becomes disclosure authority or appears in its fixed error."""
    values = {"kind": "registry", "origin": _REGISTRY, **fields}
    with pytest.raises(ValueError, match="^Invalid request-report URL context$"):
        ReportURLContext(**values)


def test_public_cursor_requires_endpoint_grammar_and_current_operation_evidence():
    """A tag-shaped Link secret stays hidden without separate public-item evidence or on another route."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app")
    url = _REGISTRY + "/v2/team/app/tags/list?n=100&last=release-canary"
    hidden = _REGISTRY + "/v2/team/app/tags/list?n=100&last=<redacted:unclassified>"
    assert sanitize_report_url(url, url_context=context) == hidden
    proven = replace(context, public_last="release-canary")
    assert sanitize_report_url(url, url_context=proven) == url
    assert sanitize_report_url(url, url_context=context) == hidden
    assert "release-canary" not in sanitize_report_url(
        url.replace("team/app", "other/repo"), url_context=proven,
    )
    with pytest.raises(FrozenInstanceError):
        proven.public_last = "different"
    catalog = ReportURLContext("registry", _REGISTRY, public_last="team/app")
    assert sanitize_report_url(
        _REGISTRY + "/v2/_catalog?n=5&last=team%2Fapp", url_context=catalog,
    ) == _REGISTRY + "/v2/_catalog?n=5&last=team%2Fapp"


@pytest.mark.parametrize("query,expected", [
    ("", ""),
    ("&&", "&&"),
    ("n=3&&last=latest&", "n=3&&last=latest&"),
    ("n=3&n=5&last=latest", "n=3&n=5&last=latest"),
    ("n=0&last=secret-canary", "n=<redacted:unclassified>&last=<redacted:unclassified>"),
    ("n=1%2500", "n=<redacted:unclassified>"),
    ("AcCeSs_%54oken=secret-canary&%73ig=secret-canary",
     "AcCeSs_%54oken=<redacted:credential>&%73ig=<redacted:signature>"),
    ("username=secret-canary&_state=secret-canary",
     "username=<redacted:identity>&_state=<redacted:session>"),
    ("%2573ig=secret-canary&secret-canary=value&=secret-canary&&",
     "&".join(["<redacted:parameter-name>=<redacted:unclassified>"] * 3) + "&&"),
    ("n=%0a123&last=latest%26token%3Dsecret-canary",
     "n=<redacted:unclassified>&last=<redacted:unclassified>"),
    ("n=%zz&last=%FF", "n=<redacted:unclassified>&last=<redacted:unclassified>"),
])
def test_query_aliases_duplicates_empty_pairs_and_ambiguous_values(query, expected):
    """Classification decodes once without normalizing approved pair spelling or leaking unknown names."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", public_last="latest")
    base = _REGISTRY + "/v2/team/app/tags/list?"
    result = sanitize_report_url(base + query + "#fragment-canary", url_context=context)
    assert result == base + expected
    assert sanitize_report_url(result, url_context=context) == result


@pytest.mark.parametrize("name,value,retained", [
    ("X-Amz-Algorithm", "AWS4-HMAC-SHA256", True),
    ("X-Goog-Algorithm", "GOOG4-RSA-SHA256", True),
    ("X-Amz-Date", "20261207T120000Z", True),
    ("X-Goog-Date", "20261307T120000Z", False),
    ("X-Amz-Expires", "604800", True), ("X-Goog-Expires", "604801", False),
    ("X-Amz-SignedHeaders", "host%3Bcontent-type", True),
    ("X-Goog-SignedHeaders", "host%3Bheader-canary", False),
    ("sv", "2026-12-07", True), ("sv", "2026-02-31", False),
    ("st", "2026-12-07T12%3A00%3A00Z", True),
    ("se", "2026-12-07T12%3A00%3A00%2B01%3A00", True),
    ("se", "2026-12-07T25%3A00%3A00Z", False),
    ("sp", "r", True), ("sp", "read-canary", False),
    ("sr", "b", True), ("sr", "resource-canary", False),
    ("spr", "https%2Chttp", True), ("spr", "ftp", False),
])
def test_signing_metadata_requires_valid_values_and_a_matching_storage_template(name, value, retained):
    """A familiar signing field is not public on an unsupported object path or foreign origin."""
    context = ReportURLContext("storage", "https://storage.example", digest=_DIGEST)
    url = "https://storage.example/registry-v2" + _STORAGE_PATH + f"?{name}={value}"
    assert sanitize_report_url(url, url_context=context).endswith(
        f"?{name}=" + (value if retained else "<redacted:unclassified>"),
    )
    for changed in (
        url.replace("/blobs/sha256/01/", "/blobs/sha256/ff/"),
        url.replace("storage.example", "foreign.example"),
        url.replace("/data?", "/unclassified?"),
    ):
        assert sanitize_report_url(changed, url_context=context).endswith(f"?{name}=<redacted:unclassified>")


def test_upload_mount_referrers_and_authentication_query_metadata_is_context_bound():
    """Selected digest/source/media type and auth permissions remain; unrelated names/values do not."""
    context = ReportURLContext(
        "registry", _REGISTRY, repository="team/app", digest=_DIGEST,
        mount_from="team/source", artifact_type="application/example",
    )
    query = "mount=sha256%3A" + _HEX + "&from=team%2Fsource"
    url = _REGISTRY + "/v2/team/app/blobs/uploads/?" + query
    assert sanitize_report_url(url, url_context=context) == url
    referrers = _REGISTRY + "/v2/team/app/referrers/" + _DIGEST + "?artifactType=application%2Fexample"
    assert sanitize_report_url(referrers, url_context=context) == referrers
    assert sanitize_report_url(
        referrers, url_context=replace(context, digest=None, mount_from=None, reference=_DIGEST),
    ) == referrers
    auth = ReportURLContext("authentication", "https://auth.example",
                            repository="team/app", service="registry.example")
    url = "https://auth.example/oauth2/token?service=registry.example&scope=repository%3Ateam%2Fapp%3Apull%2Cpush"
    assert sanitize_report_url(url, url_context=auth) == url
    assert "scope=<redacted:unclassified>" in sanitize_report_url(
        url.replace("team%2Fapp", "other%2Frepo"), url_context=auth,
    )
    assert "service=<redacted:unclassified>" in sanitize_report_url(
        url.replace("service=registry.example", "service=secret-canary"), url_context=auth,
    )
    assert "mount=<redacted:unclassified>" in sanitize_report_url(
        url + "&mount=secret-canary", url_context=auth,
    )


def test_legacy_hint_does_not_authorize_paths_and_conflicts_fail_safely():
    """Only explicit matching context can disclose a resource; default ports compare by effective origin."""
    url = _REGISTRY + "/v2/team/app/manifests/latest"
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest")
    assert "team" not in sanitize_report_url(url, registry_path=True)
    assert sanitize_report_url(url, registry_path=True, url_context=context) == url
    assert sanitize_report_url(url.replace(".example", ".example:443"), url_context=context).endswith(
        "/v2/team/app/manifests/latest",
    )
    foreign = url.replace("registry.example", "foreign.example")
    assert "team" not in sanitize_report_url(foreign, url_context=context)
    with pytest.raises(ValueError, match="^Conflicting request-report URL context$"):
        sanitize_report_url(foreign, registry_path=True, url_context=context)
    with pytest.raises(ValueError, match="^Conflicting request-report URL context$"):
        sanitize_report_url("https://auth.example/token", registry_path=True, url_context=ReportURLContext(
            "authentication", "https://auth.example",
        ))


@pytest.mark.parametrize("url", [
    "https://host:invalid/endpoint-canary", "https://[broken/endpoint-canary",
    "ftp://host/endpoint-canary", "https:///endpoint-canary",
    " https://host/endpoint-canary", "https://host\n/endpoint-canary",
    "https://host\\bad/endpoint-canary", "https://host:/endpoint-canary",
    "https://[::1]authority-canary/endpoint-canary",
])
def test_malformed_endpoint_errors_are_fixed_and_never_echo_raw_input(url):
    """Parsing failures cannot leak an unclassified URL through exception messages."""
    with pytest.raises(ValueError, match="^Invalid request-report endpoint$") as caught:
        sanitize_report_url(url)
    assert caught.value.__cause__ is caught.value.__context__ is None


@pytest.mark.parametrize("prefix", ["\x00", "\x01", "\x00\x01", "\x1f", " "])
def test_leading_controls_cannot_be_silently_stripped_from_endpoints_or_origins(prefix):
    """URL parsing must reject leading C0 controls before urllib can discard them."""
    url = prefix + _REGISTRY + "/v2/"
    with pytest.raises(ValueError, match="^Invalid request-report endpoint$") as caught:
        sanitize_report_url(url)
    assert caught.value.__cause__ is caught.value.__context__ is None
    with pytest.raises(ValueError, match="^Invalid request-report URL context$"):
        ReportURLContext("registry", prefix + _REGISTRY)


@pytest.mark.parametrize("origin", [
    "http://[fe80::1%25eth0]", "http://[fe80::1%25eth0]:5000",
    "https://[fe80::1%25en0]:443",
])
def test_scoped_ipv6_origins_remain_valid_context_and_url_authority(origin):
    """Transport-accepted scoped IPv6 authorities retain their zone without granting foreign context."""
    context = ReportURLContext("registry", origin, repository="team/app", reference="latest")
    url = origin + "/v2/team/app/manifests/latest"
    assert sanitize_report_url(url, url_context=context) == url
    assert sanitize_report_url(sanitize_report_url(url)) == sanitize_report_url(url)
    assert "team/app" not in sanitize_report_url(url.replace("%25eth0", "%25eth1").replace(
        "%25en0", "%25en1",
    ), url_context=context)


def test_scoped_ipv6_zone_case_is_preserved_and_distinguishes_disclosure_origins():
    """Case-sensitive zone names cannot inherit another interface's public operation evidence."""
    origin = "https://[FE80::1%25ETH0]"
    context = ReportURLContext("registry", origin, repository="team/app", reference="latest")
    url = origin + "/v2/team/app/manifests/latest"
    shown = "https://[fe80::1%25ETH0]/v2/team/app/manifests/latest"
    assert sanitize_report_url(url, url_context=context) == shown
    assert sanitize_report_url(shown, url_context=context) == shown
    assert "team/app" not in sanitize_report_url(url.replace("%25ETH0", "%25eth0"), url_context=context)


def test_huge_secrets_markers_userinfo_and_encoded_paths_do_not_bypass_redaction():
    """Discarded components have no raw-input cap and marker-like input grants no public span."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest")
    url = "https://username-canary@registry.example/%73ecret-canary/<redacted:signature>secret-canary"
    result = sanitize_report_url(url + "?token=" + "credential-canary" * 10000, url_context=context)
    assert result == _REGISTRY + "/<redacted:unclassified-segment>/<redacted:unclassified-segment>?token=<redacted:credential>"
    assert "canary" not in result
    assert sanitize_report_url(result, url_context=context) == result


@pytest.mark.parametrize("name", ["Location", "Content-Location"])
def test_relative_url_headers_require_actual_prepared_url_for_resolution(name):
    """Relative paths resolve before classification, not against a guessed context origin."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest")
    assert redact_header_value(name, "../manifests/latest?sig=header-canary", url_context=context,
                               base_url=_REGISTRY + "/v2/team/app/blobs/old") == (
        _REGISTRY + "/v2/team/app/manifests/latest?sig=<redacted:signature>"
    )
    assert redact_header_value(name, "../private/header-canary", url_context=context) == "<redacted:unclassified>"
    assert redact_header_value(name, "", url_context=context, base_url=_REGISTRY) == "<redacted:unclassified>"


@pytest.mark.parametrize("name", ["Location", "Content-Location", "Link"])
def test_relative_url_headers_preserve_significant_empty_path_segments(name):
    """Relative resolution must not authorize a different resource by collapsing doubled slashes."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest")
    target = "../app//manifests/latest?"
    base = _REGISTRY + "/v2/team/other/item"
    expected = sanitize_report_url(
        _REGISTRY + "/v2/team/app//manifests/latest?", url_context=context,
    )
    assert "/team/app/manifests/latest" not in expected
    value = f'<{target}>; rel="next"' if name == "Link" else target
    shown = f'<{expected}>; rel="next"' if name == "Link" else expected
    assert redact_header_value(name, value, url_context=context, base_url=base) == shown
    assert redact_header_value(name, shown, url_context=context, base_url=base) == shown


@pytest.mark.parametrize("name", ["Location", "Content-Location"])
def test_relative_url_resolution_does_not_strip_leading_controls(name):
    """Resolving before validation must not turn a rejected header target into a trusted path."""
    assert redact_header_value(name, "\x00../manifests/latest", base_url=_REGISTRY + "/v2/blobs/old") == (
        "<redacted:unclassified>"
    )


@pytest.mark.parametrize("name", ["Location", "Content-Location", "Link"])
@pytest.mark.parametrize("target", ["#section", "#section?ignored"])
@pytest.mark.parametrize("query,shown_query", [
    ("", ""), ("?", "?"), ("?token=header-canary", "?token=<redacted:credential>"),
])
def test_fragment_only_url_headers_preserve_inherited_query_presence(name, target, query, shown_query):
    """Fragment-only references inherit absent, empty or sanitized base queries without conflating them."""
    base = _REGISTRY + "/v2/" + query
    expected = _REGISTRY + "/v2/" + shown_query
    value = f'<{target}>; rel="next"' if name == "Link" else target
    shown = f'<{expected}>; rel="next"' if name == "Link" else expected
    assert redact_header_value(name, value, base_url=base) == shown
    assert redact_header_value(name, shown, base_url=base) == shown


@pytest.mark.parametrize("name", ["Location", "Content-Location"])
@pytest.mark.parametrize("control", ["\r", "\n", "\t"])
@pytest.mark.parametrize("relative", [False, True])
def test_url_headers_reject_embedded_controls_before_resolution(name, control, relative):
    """Reference parsing cannot strip a control into a context-authorized resource selector."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", reference="latest")
    target = "/v2/team/app/manifests/la" + control + "test"
    if not relative:
        target = _REGISTRY + target
    assert redact_header_value(name, target, url_context=context, base_url=_REGISTRY + "/v2/") == (
        "<redacted:unclassified>"
    )


@pytest.mark.parametrize("name", ["Location", "Content-Location"])
def test_rejected_url_headers_remain_terminal_when_a_base_url_is_available(name):
    """A whole-header failure marker cannot become an invented relative target on another pass."""
    shown = redact_header_value(name, "https://host:invalid/private", base_url=_REGISTRY)
    assert shown == "<redacted:unclassified>"
    assert redact_header_value(name, shown, base_url=_REGISTRY) == shown


def test_link_preserves_only_finite_relations_and_omits_secret_extension_names():
    """Well-formed extension attributes are not evidence of public data, even in attribute names."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", public_last="latest")
    target = _REGISTRY + "/v2/team/app/tags/list?n=3&last=latest"
    value = f'<{target}>; rel="next last"; header-canary="secret,with;delimiters"; title="private"'
    assert redact_header_value("Link", value, url_context=context) == f'<{target}>; rel="next last"'
    assert redact_header_value("Link", value + "; flag-canary", url_context=context) == f'<{target}>; rel="next last"'
    assert redact_header_value("Link", f'<{target}>; rel="next secret-canary"', url_context=context) == f"<{target}>"


@pytest.mark.parametrize("public_last", [None, "latest"])
def test_link_redaction_preserves_targets_and_relations_across_repeated_sanitization(public_last):
    """Finite URL markers remain structural URL content, not nested Link brackets."""
    context = ReportURLContext("registry", _REGISTRY, repository="team/app", public_last=public_last)
    value = (
        f'<{_REGISTRY}/v2/team/app/tags/list?n=3&last=latest&sig=header-canary&header-canary=private>; rel="next", '
        f'<{_REGISTRY}/private/header-canary>; rel="last"'
    )
    cursor = public_last or "<redacted:unclassified>"
    expected = (
        f'<{_REGISTRY}/v2/team/app/tags/list?n=3&last={cursor}&sig=<redacted:signature>&'
        '<redacted:parameter-name>=<redacted:unclassified>>; rel="next", '
        f'<{_REGISTRY}/<redacted:unclassified-segment>/<redacted:unclassified-segment>>; rel="last"'
    )
    shown = redact_header_value("Link", value, url_context=context)
    assert shown == expected
    assert redact_header_value("Link", shown, url_context=context) == expected


@pytest.mark.parametrize("nested", [
    "<private-canary>", "<redacted:private-canary>", "<redacted:<redacted:signature>>",
])
def test_link_redaction_does_not_accept_arbitrary_nested_brackets(nested):
    """Recognizing our finite markers never authorizes malformed nested URI brackets."""
    value = f'<https://host/{nested}>; rel="next"'
    assert redact_header_value("Link", value) == "<redacted:unclassified>"


@pytest.mark.parametrize("name,value", [
    ("Link", '<https://host/private>; rel="next'),
    ("Link", '<https://host/private>; extension="'),
    ("Link", '<https://host/private>,'),
    ("WWW-Authenticate", 'Bearer realm="https://host/private'),
    ("Location", "https://host:invalid/private"),
])
def test_malformed_structured_headers_are_redacted_wholly(name, value):
    """Broken syntax never falls back to echoing a remote header."""
    assert redact_header_value(name, value + "header-canary") == "<redacted:unclassified>"


@pytest.mark.parametrize("realm,expected", [
    ("customer alice private-password", "<redacted:unclassified>"),
    ("/private-realm", "<redacted:unclassified>"),
    ("https://user:password@auth.example/private?sig=example#fragment",
     "https://user:password@auth.example/private?sig=example#fragment"),
])
def test_unsafe_authentication_realms_disclose_urls_not_opaque_labels(realm, expected):
    """Unsafe opt-in preserves explicit HTTP URL realms, never opaque labels resolved against a base."""
    value = f'Basic realm="{realm}"'
    assert redact_header_value(
        "WWW-Authenticate", value, base_url="https://registry.example/v2/",
        url_redaction="unsafe",
    ) == f'Basic realm="{expected}"'


def test_authentication_header_realm_service_and_scope_share_the_url_policy():
    """Only the recognized scheme and sanitized URL/public context attributes survive."""
    context = ReportURLContext("authentication", "https://auth.example",
                               repository="team/app", service="registry.example")
    value = (
        'Bearer realm="https://user:header-canary@auth.example/token?access_token=header-canary", '
        'service="registry.example", scope="repository:team/app:pull,push", header-canary="private"'
    )
    assert redact_header_value("WWW-Authenticate", value, url_context=context) == (
        'Bearer realm="https://auth.example/token?access_token=<redacted:credential>", '
        'service="registry.example", scope="repository:team/app:pull,push"'
    )


@pytest.mark.parametrize("value,expected", [
    ("Negotiate", "Negotiate"),
    ("Negotiate   ", "Negotiate"),
    ('Bearer error="invalid_token"', "Bearer"),
])
def test_authentication_header_preserves_scheme_only_challenges_idempotently(value, expected):
    """Recognized schemes survive without public attributes; omitted error details cannot break a second pass."""
    shown = redact_header_value("WWW-Authenticate", value)
    assert shown == expected
    assert redact_header_value("WWW-Authenticate", shown) == expected


@pytest.mark.parametrize("name", [
    "X-API-Key", "x-AuTh-ToKeN", "X-Registry-Auth", "X-Amz-Security-Token", "X-Goog-API-Key",
])
def test_additional_credential_headers_are_fully_redacted(name):
    """Credential-specific headers have no safe scheme prefix or partial value."""
    assert redact_header_value(name, "Basic header-canary") == "<redacted>"
