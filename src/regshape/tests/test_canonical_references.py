"""Command-level contracts for canonical references; every request is intercepted.

Requests stop at the HTTP adapter, so no test contacts a registry. RegShape's own
use of the deprecated tuple parser, or of Click functions scheduled for removal, is an
error throughout this module.
"""

import hashlib
import inspect
import json
import re
import shutil
import sys
from collections.abc import Callable, Iterator
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
import requests
from click.testing import CliRunner, Result
from urllib3 import HTTPResponse

from regshape.cli.formatting import emit_warning
from regshape.cli.main import regshape
from regshape.libs.layout import add_blob, add_manifest, init_layout
from regshape.libs.models.mediatype import OCI_IMAGE_INDEX, OCI_IMAGE_MANIFEST

pytestmark = [
    pytest.mark.filterwarnings("error:parse_image_ref is deprecated:DeprecationWarning"),
    pytest.mark.filterwarnings("error:.*removed in Click:DeprecationWarning"),
]
REPOSITORY = "registry.example.invalid:5000/team/app"
DIGEST = "sha256:" + "a" * 64
PINNED = f"{REPOSITORY}:v1@{DIGEST}"
READS = [
    ("artifact", "pull"), ("artifact", "inspect"), ("manifest", "get"), ("manifest", "info"),
    ("manifest", "descriptor"), ("manifest", "platforms"), ("config", "get"), ("layer", "get"),
    ("referrer", "list"),
]


def respond(
    request: requests.PreparedRequest, status: int, body: bytes = b"", headers: dict[str, str] | None = None,
) -> requests.Response:
    """Build one streaming response for an intercepted request."""
    response = requests.Response()
    response.status_code, response.request, response.url = status, request, str(request.url)
    response.headers.update(headers or {})
    response.raw = HTTPResponse(
        body=BytesIO(b"" if request.method == "HEAD" else body), headers=headers, status=status,
        preload_content=False, request_method=request.method,
    )
    return response


@pytest.fixture
def requested(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[tuple[str, str]]]:
    """Record each method and path, answering 404 without any network access."""
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    seen: list[tuple[str, str]] = []

    def send(_adapter: object, request: requests.PreparedRequest, **_kwargs: object) -> requests.Response:
        """Record the outgoing target; a definitive status avoids transport retries."""
        seen.append((str(request.method), urlsplit(str(request.url)).path))
        return respond(request, 404)

    with patch("requests.adapters.HTTPAdapter.send", send):
        yield seen


def _runner() -> CliRunner:
    """Capture stderr separately on both minimum Click 8.1 and newer releases."""
    factory: Callable[..., CliRunner] = CliRunner
    if "mix_stderr" in inspect.signature(CliRunner).parameters:
        return factory(mix_stderr=False)
    return factory()


def invoke(tmp_path: Path, command: tuple[str, str], reference: str) -> Result:
    """Run one artifact-targeted command with only its otherwise required options."""
    extra: dict[tuple[str, str], list[str]] = {
        ("artifact", "pull"): ["--output", str(tmp_path / "layout")],
        ("config", "get"): ["--output", str(tmp_path / "config")],
        ("layer", "get"): ["--output", str(tmp_path / "layer"), "--index", "0"],
    }
    if command == ("manifest", "put"):
        body = tmp_path / "manifest.json"
        body.write_text("{}", encoding="utf-8")
        extra[command] = ["--file", str(body)]
    return _runner().invoke(regshape, [*command, "--artifact", reference, *extra.get(command, [])])


@pytest.mark.parametrize("command", READS)
def test_reads_request_only_the_pinned_digest(
    command: tuple[str, str], tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A tag beside a digest is a label: it is neither requested nor left in the repository path."""
    invoke(tmp_path.resolve(), command, PINNED)
    pinned = list(requested)
    requested.clear()
    invoke(tmp_path.resolve(), command, f"{REPOSITORY}@{DIGEST}")
    endpoint = "referrers" if command[0] == "referrer" else "manifests"
    assert pinned and {path for _, path in pinned} == {f"/v2/team/app/{endpoint}/{DIGEST}"}
    assert pinned == requested


@pytest.mark.parametrize("command", [
    *READS, ("manifest", "put"), ("manifest", "delete"), ("tag", "delete"), ("tag", "list"),
])
@pytest.mark.parametrize("suffix", [":v1@sha256:abc", f":-bad@{DIGEST}", ":v1@sha256", f":v1:bad@{DIGEST}", "@sha256"])
def test_malformed_pin_is_a_usage_error_before_any_request(
    command: tuple[str, str], suffix: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A typo in either half fails; it never falls back to the other half."""
    result = invoke(tmp_path.resolve(), command, REPOSITORY + suffix)
    assert (result.exit_code, result.stdout, requested) == (2, "", [])


@pytest.mark.parametrize("command", [
    ("manifest", "get"), ("manifest", "info"), ("manifest", "put"), ("manifest", "delete"),
    ("tag", "list"), ("tag", "delete"), ("referrer", "list"),
])
@pytest.mark.parametrize("path", [
    ":v1@synthetic-user:synthetic-secret@sha256", ":v1@synthetic-user:synthetic-secret@",
    f":v1@synthetic-user:synthetic-secret@{DIGEST}", ":v1@synthetic-user:synthetic-secret",
    "/synthetic-user:synthetic-secret@", "/synthetic-user:synthetic-secret@sha256",
    "/synthetic-user:synthetic-secret@sha256:abc", "/synthetic-user:synthetic-secret@SHA384",
])
def test_rejected_references_are_never_printed(
    command: tuple[str, str], path: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """Input the parser refuses may hold credentials, so diagnostics name the option instead."""
    result = invoke(tmp_path, command, REPOSITORY + path)
    assert result.exit_code != 0 and requested == [] and result.stderr
    assert "synthetic" not in result.stdout + result.stderr


@pytest.mark.parametrize("command", [("manifest", "put"), ("manifest", "delete"), ("tag", "delete")])
def test_writes_and_deletes_reject_a_tag_with_a_digest(
    command: tuple[str, str], tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A combined target is ambiguous for a mutation and is refused before any request."""
    result = invoke(tmp_path, command, PINNED)
    assert (result.exit_code, result.stdout, requested) == (2, "", [])
    assert f"{' '.join(command)} does not accept a tag and a digest together" in result.stderr


@pytest.mark.parametrize("command,suffix,token", [
    (("manifest", "delete"), f"@{DIGEST}", DIGEST), (("tag", "delete"), ":v1", "v1"),
])
def test_deletes_accept_their_single_qualifier(
    command: tuple[str, str], suffix: str, token: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """Rejecting the combined form leaves each supported delete unchanged."""
    invoke(tmp_path, command, REPOSITORY + suffix)
    assert set(requested) == {("DELETE", f"/v2/team/app/manifests/{token}")}


def test_manifest_delete_directs_tags_to_tag_delete(tmp_path: Path, requested: list[tuple[str, str]]) -> None:
    """OCI defines deletion by tag, so the diagnostic names the command that does it."""
    result = invoke(tmp_path, ("manifest", "delete"), f"{REPOSITORY}:v1")
    assert (result.exit_code, requested) == (2, [])
    assert "use 'tag delete' to delete a tag" in result.stderr


def test_tag_list_ignores_the_whole_suffix(tmp_path: Path, requested: list[tuple[str, str]]) -> None:
    """A pinned reference still names its repository for a tag listing."""
    invoke(tmp_path, ("tag", "list"), PINNED)
    assert {path for _, path in requested} == {"/v2/team/app/tags/list"}


@pytest.fixture
def manifest_body(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[bytes]:
    """Serve one complete artifact with an empty config and no referrers."""
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    config = b"{}"
    body = json.dumps({
        "schemaVersion": 2, "mediaType": OCI_IMAGE_MANIFEST, "layers": [], "config": {
            "mediaType": "application/vnd.oci.empty.v1+json", "size": len(config),
            "digest": "sha256:" + hashlib.sha256(config).hexdigest(),
        },
    }).encode()
    referrers = json.dumps({"schemaVersion": 2, "mediaType": OCI_IMAGE_INDEX, "manifests": []}).encode()

    def send(_adapter: object, request: requests.PreparedRequest, **_kwargs: object) -> requests.Response:
        """Return the same content for an endpoint whichever digest was requested."""
        content, media_type = {
            "blobs": (config, "application/octet-stream"), "referrers": (referrers, OCI_IMAGE_INDEX),
        }.get(urlsplit(str(request.url)).path.split("/")[-2], (body, OCI_IMAGE_MANIFEST))
        return respond(request, 200, content, {
            "Content-Type": media_type, "Content-Length": str(len(content)),
            "Docker-Content-Digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        })

    with patch("requests.adapters.HTTPAdapter.send", send):
        yield body


@pytest.mark.parametrize("tag", ["", ":v1"])
@pytest.mark.parametrize("arguments", [
    ["get"], ["get", "--raw"], ["get", "--part", "config"], ["info"], ["descriptor"],
])
def test_manifest_reads_enforce_the_pinned_digest(
    arguments: list[str], tag: str, manifest_body: bytes, tmp_path: Path,
) -> None:
    """Other content for a pin fails without output; the true digest succeeds."""
    output = tmp_path / "manifest"
    destination = ["--output", str(output)] if arguments[0] == "get" else []
    command = ["manifest", *arguments, "--artifact"]
    for extra in ([], destination):
        result = _runner().invoke(regshape, [*command, f"{REPOSITORY}{tag}@{DIGEST}", *extra])
        assert (result.exit_code, result.stdout) == (1, "")
        assert ("Manifest digest verification failed : the registry returned other content; do not use it"
                if destination else "Registry reported a different manifest digest : "
                "use 'manifest get' to verify the content") in result.stderr
        assert not output.exists()
    actual = "sha256:" + hashlib.sha256(manifest_body).hexdigest()
    result = _runner().invoke(regshape, [*command, f"{REPOSITORY}{tag}@{actual}"])
    assert result.exit_code == 0 and result.stdout


@pytest.mark.parametrize("command", ["get", "info", "descriptor"])
@pytest.mark.parametrize("digest", ["sha256:abc", "sha384:" + "a" * 96, "sha256", ""])
def test_manifest_reads_reject_a_malformed_digest_before_any_request(
    command: str, digest: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A digest that cannot be verified is a usage error."""
    result = invoke(tmp_path, ("manifest", command), f"{REPOSITORY}@{digest}")
    assert (result.exit_code, result.stdout, requested) == (2, "", [])


DEFAULTED = "Warning: no tag given; using 'latest'.\n"
DEFAULTS_TAG = [*READS, ("manifest", "put"), ("tag", "delete")]


@pytest.mark.parametrize("command", DEFAULTS_TAG)
def test_missing_tag_warns_once_and_changes_nothing_else(
    command: tuple[str, str], tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A defaulted tag differs from an explicit latest only by one plain stderr line."""
    root = tmp_path.resolve()
    defaulted = invoke(root, command, REPOSITORY)
    requests_seen = list(requested)
    requested.clear()
    explicit = invoke(root, command, f"{REPOSITORY}:latest")
    assert defaulted.stderr.count(DEFAULTED) == 1 and "\x1b" not in defaulted.stderr
    assert "no tag given" not in explicit.stderr
    assert (defaulted.exit_code, defaulted.stdout) == (explicit.exit_code, explicit.stdout)
    assert requests_seen and requests_seen == requested


@pytest.mark.parametrize("command", DEFAULTS_TAG)
@pytest.mark.parametrize("suffix", [":v1", f"@{DIGEST}", f":v1@{DIGEST}"])
def test_named_target_never_warns(
    command: tuple[str, str], suffix: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A tag, a digest or both leaves nothing to default."""
    assert "no tag given" not in invoke(tmp_path.resolve(), command, REPOSITORY + suffix).stderr


@pytest.mark.parametrize("command", [("tag", "list"), ("manifest", "delete")])
def test_commands_that_never_default_a_tag_do_not_warn(
    command: tuple[str, str], tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A repository listing needs no tag, and a manifest delete requires a digest."""
    assert "no tag given" not in invoke(tmp_path, command, REPOSITORY).stderr


@pytest.mark.parametrize("arguments", [["info"], ["descriptor"], ["get"], ["get", "--raw"]])
def test_missing_tag_leaves_successful_output_byte_identical(arguments: list[str], manifest_body: bytes) -> None:
    """Pipelines reading stdout cannot observe the warning."""
    command = ["manifest", *arguments, "--artifact"]
    defaulted = _runner().invoke(regshape, [*command, REPOSITORY])
    explicit = _runner().invoke(regshape, [*command, f"{REPOSITORY}:latest"])
    assert defaulted.exit_code == explicit.exit_code == 0
    assert defaulted.stdout_bytes == explicit.stdout_bytes and defaulted.stdout
    assert defaulted.stderr.count(DEFAULTED) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="native verified downloads require Linux or macOS")
@pytest.mark.parametrize("arguments,output", [
    (["artifact", "inspect"], None), (["artifact", "pull"], "layout"),
    (["config", "get"], "config"), (["referrer", "list"], None),
])
def test_missing_tag_leaves_successful_json_byte_identical(
    arguments: list[str], output: str | None, manifest_body: bytes, tmp_path: Path,
) -> None:
    """A completed --json result is unchanged, with the warning kept on stderr."""
    results = []
    for reference in (REPOSITORY, f"{REPOSITORY}:latest"):
        target = tmp_path.resolve() / (output or "unused")
        extra = ["--output", str(target)] if output else []
        results.append(_runner().invoke(regshape, [*arguments, "--artifact", reference, "--json", *extra]))
        if target.is_dir():
            shutil.rmtree(target)
        target.unlink(missing_ok=True)
    defaulted, explicit = results
    assert defaulted.exit_code == explicit.exit_code == 0, defaulted.output + explicit.output
    assert defaulted.stdout_bytes == explicit.stdout_bytes
    json.loads(defaulted.stdout)
    assert defaulted.stderr.count(DEFAULTED) == 1 and "no tag given" not in explicit.stderr


def test_shell_completion_does_not_warn(capsys: pytest.CaptureFixture[str]) -> None:
    """Resilient parsing collects options without running a command, so it stays silent."""
    command = regshape.commands["manifest"].commands["get"]
    command.make_context("get", ["--artifact", REPOSITORY], resilient_parsing=True)
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == ("", "")


@pytest.mark.parametrize("reference", ["app", "https://user:secret@registry.example.invalid/app"])
def test_unusable_reference_keeps_only_the_command_error(
    reference: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """The warning check neither hides nor repeats a parse failure."""
    result = invoke(tmp_path, ("manifest", "get"), reference)
    assert result.exit_code == 1 and result.stderr.count("Error") == 1
    assert "Warning" not in result.stderr and "secret" not in result.stderr


class Terminal(StringIO):
    """Capture stderr while reporting whether it is an interactive terminal."""

    def __init__(self, interactive: bool) -> None:
        """Start empty with a fixed terminal state."""
        super().__init__()
        self.interactive = interactive

    def isatty(self) -> bool:
        """Report the configured terminal state."""
        return self.interactive


@pytest.mark.parametrize("interactive,no_color,colored", [
    (True, None, True), (True, "", True), (True, "1", False), (False, None, False),
])
def test_warning_is_yellow_only_on_a_color_terminal(
    interactive: bool, no_color: str | None, colored: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redirected or NO_COLOR stderr receives the same text without control sequences."""
    monkeypatch.delenv("NO_COLOR", raising=False)
    if no_color is not None:
        monkeypatch.setenv("NO_COLOR", no_color)
    stream = Terminal(interactive)
    monkeypatch.setattr("sys.stderr", stream)
    emit_warning("fixed text.")
    expected = "Warning: fixed text."
    assert stream.getvalue() == (f"\x1b[33m{expected}\x1b[0m\n" if colored else f"{expected}\n")


BLOB_COMMANDS = ["head", "get", "delete", "upload", "mount"]
SPLIT_WARNING = (
    "Warning: --repo and --digest are deprecated in 0.2 and will be removed in 0.4; "
    "use --artifact registry/repository@digest.\n"
)
BLOB = b"blob content"
BLOB_DIGEST = "sha256:" + hashlib.sha256(BLOB).hexdigest()


@pytest.fixture
def blob_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[tuple[str, str]]]:
    """Answer every blob operation successfully, recording each method and URL suffix."""
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    seen: list[tuple[str, str]] = []

    def send(_adapter: object, request: requests.PreparedRequest, **_kwargs: object) -> requests.Response:
        """Model the smallest conforming response for each blob method."""
        url = urlsplit(str(request.url))
        if hasattr(request.body, "read"):
            while request.body.read(65536):
                pass
        seen.append((str(request.method), f"{url.netloc}{url.path}?{url.query}"))
        location = f"/v2/team/app/blobs/{BLOB_DIGEST}"
        if request.method == "POST":
            mounted = "mount=" in url.query
            return respond(request, 201 if mounted else 202, headers={
                "Location": location if mounted else "/v2/team/app/blobs/uploads/session",
                "Docker-Content-Digest": BLOB_DIGEST,
            })
        status = {"PUT": 201, "DELETE": 202}.get(str(request.method), 200)
        body = BLOB if request.method in ("GET", "HEAD") else b""
        return respond(request, status, body, {
            "Location": location, "Docker-Content-Digest": BLOB_DIGEST, "Content-Length": str(len(body)),
            "Content-Type": "application/octet-stream",
        })

    with patch("requests.adapters.HTTPAdapter.send", send):
        yield seen


def invoke_blob(tmp_path: Path, command: str, target: list[str]) -> Result:
    """Run one blob command with the supplied target options."""
    source = tmp_path / "source"
    source.write_bytes(BLOB)
    extra = {"upload": ["--file", str(source)], "mount": ["--from-repo", "team/base"]}.get(command, [])
    return _runner().invoke(regshape, ["blob", command, *target, *extra])


@pytest.mark.parametrize("command", BLOB_COMMANDS)
@pytest.mark.parametrize("option", ["--artifact", "-a"])
@pytest.mark.parametrize("split", [("--repo", "--digest"), ("-r", "-d")])
def test_blob_reference_matches_the_deprecated_options(
    command: str, option: str, split: tuple[str, str], tmp_path: Path, blob_registry: list[tuple[str, str]],
) -> None:
    """Both spellings make the same requests and results; only the old one warns, once, on stderr."""
    new = invoke_blob(tmp_path, command, [option, f"{REPOSITORY}@{BLOB_DIGEST}"])
    requests_seen = list(blob_registry)
    blob_registry.clear()
    old = invoke_blob(tmp_path, command, [split[0], REPOSITORY, split[1], BLOB_DIGEST])
    assert new.exit_code == old.exit_code == 0, new.output + old.output
    assert new.stdout_bytes == old.stdout_bytes and json.loads(new.stdout)
    assert requests_seen and requests_seen == blob_registry
    assert old.stderr.count(SPLIT_WARNING) == 1 and "Warning" not in new.stderr


@pytest.mark.parametrize("command", BLOB_COMMANDS)
@pytest.mark.parametrize("target,message", [
    ([], "Missing option '--artifact' / '-a'."),
    (["--repo", REPOSITORY], "--repo and --digest must be used together."),
    (["--digest", DIGEST], "--repo and --digest must be used together."),
    (["-a", f"{REPOSITORY}@{DIGEST}", "--repo", REPOSITORY], "cannot be combined"),
    (["-a", f"{REPOSITORY}@{DIGEST}", "--digest", DIGEST], "cannot be combined"),
    (["-a", f"{REPOSITORY}@{DIGEST}", "--repo", REPOSITORY, "--digest", DIGEST], "cannot be combined"),
    (["-a", f"{REPOSITORY}@{DIGEST}", "-a", f"{REPOSITORY}@{BLOB_DIGEST}"], "Conflicting reference options."),
    (["-a", REPOSITORY], "without a tag"), (["-a", f"{REPOSITORY}:v1"], "without a tag"),
    (["-a", PINNED], "without a tag"), (["-a", f"{REPOSITORY}/@{DIGEST}"], "trailing slash"), (["-a", f"{REPOSITORY}@sha256:abc"], "64-hex"),
    (["-a", f"team/app@{DIGEST}"], "Cannot determine registry"),
])
def test_unusable_blob_target_is_a_usage_error_before_any_effect(
    command: str, target: list[str], message: str, tmp_path: Path, blob_registry: list[tuple[str, str]],
) -> None:
    """Every ambiguous or incomplete target exits 2 with no request, result or deprecation notice."""
    with patch("regshape.cli.blob.RegistryClient") as client:
        result = invoke_blob(tmp_path, command, target)
    client.assert_not_called()  # Constructing the client is what resolves credentials.
    assert (result.exit_code, result.stdout, blob_registry) == (2, "", [])
    assert message in result.stderr and "Warning" not in result.stderr


def test_unsafe_blob_reference_is_never_echoed(tmp_path: Path, blob_registry: list[tuple[str, str]]) -> None:
    """URL credentials do not reach diagnostics through the new option."""
    result = invoke_blob(tmp_path, "get", ["-a", f"https://user:secret@registry.example.invalid/app@{DIGEST}"])
    assert (result.exit_code, blob_registry) == (2, []) and result.stderr
    assert "secret" not in result.stdout + result.stderr


DEST_WARNING = "Warning: --dest is deprecated in 0.2 and will be removed in 0.3; use --artifact.\n"


@pytest.fixture
def pushed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[list[str]]:
    """Export an empty-config image from a stand-in daemon and record each published manifest path."""
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path))
    seen: list[str] = []

    def export(_image: str, path: Path, **_kwargs: object) -> None:
        """Write a one-manifest layout named v9 instead of contacting Docker."""
        make_layout(path)

    def send(_adapter: object, request: requests.PreparedRequest, **_kwargs: object) -> requests.Response:
        """Report every blob as present and accept each manifest."""
        path = urlsplit(str(request.url)).path
        if request.method == "PUT":
            seen.append(path)
            body = request.body if isinstance(request.body, bytes) else str(request.body).encode()
            digest = "sha256:" + hashlib.sha256(body).hexdigest()
            return respond(request, 201, headers={"Docker-Content-Digest": digest, "Location": path})
        return respond(request, 200, headers={"Docker-Content-Digest": path.rsplit("/", 1)[-1], "Content-Length": "2"})

    with patch("requests.adapters.HTTPAdapter.send", send), \
            patch("regshape.libs.docker.operations.export_image", export):
        yield seen


def make_layout(path: Path) -> None:
    """Create a complete OCI layout whose only manifest is tagged v9."""
    init_layout(path)
    digest, size = add_blob(path, b"{}")
    body = json.dumps({
        "schemaVersion": 2, "mediaType": OCI_IMAGE_MANIFEST, "layers": [],
        "config": {"mediaType": "application/vnd.oci.empty.v1+json", "digest": digest, "size": size},
    }).encode()
    add_manifest(path, body, OCI_IMAGE_MANIFEST, ref_name="v9")


def push(tmp_path: Path, group: str, target: list[str], *extra: str) -> Result:
    """Run one push command against the stand-in sources."""
    if group == "docker":
        return _runner().invoke(regshape, ["docker", "push", "--image", "local:dev", *target, *extra])
    layout = tmp_path.resolve() / "source-layout"
    if not layout.exists():
        make_layout(layout)
    return _runner().invoke(regshape, ["layout", "push", "--path", str(layout), *target, *extra])


@pytest.mark.skipif(sys.platform == "win32", reason="native layout snapshots require Linux or macOS")
@pytest.mark.parametrize("group", ["layout", "docker"])
@pytest.mark.parametrize("json_output", [False, True])
def test_push_artifact_matches_the_deprecated_destination(
    group: str, json_output: bool, tmp_path: Path, pushed: list[str],
) -> None:
    """Both spellings publish and report the same result; only --dest warns, once, on stderr."""
    extra = ["--json"] if json_output else []
    new = push(tmp_path, group, ["--artifact", f"{REPOSITORY}:v1"], *extra)
    published = list(pushed)
    pushed.clear()
    old = push(tmp_path, group, ["--dest", f"{REPOSITORY}:v1"], *extra)
    assert new.exit_code == old.exit_code == 0, new.output + old.output
    assert new.stdout_bytes == old.stdout_bytes
    assert new.stderr == old.stderr.replace(DEST_WARNING, "") and new.stdout + new.stderr
    assert published == pushed == ["/v2/team/app/manifests/v1"]
    assert old.stderr.count(DEST_WARNING) == 1 and "Warning" not in new.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="native layout snapshots require Linux or macOS")
@pytest.mark.parametrize("group,tag,warned", [("docker", "latest", True), ("layout", "v9", False)])
def test_untagged_push_uses_and_reports_the_right_default(
    group: str, tag: str, warned: bool, tmp_path: Path, pushed: list[str],
) -> None:
    """Docker push defaults to latest and says so; layout push keeps the layout's own tag."""
    result = push(tmp_path, group, ["-a", REPOSITORY])
    assert result.exit_code == 0, result.output
    assert pushed == [f"/v2/team/app/manifests/{tag}"]
    assert result.stderr.count(DEFAULTED) == int(warned)


@pytest.mark.skipif(sys.platform == "win32", reason="native layout snapshots require Linux or macOS")
@pytest.mark.parametrize("pinned", [False, True])
def test_pinned_pull_records_no_tag_for_a_later_push(
    pinned: bool, manifest_body: bytes, tmp_path: Path, request: pytest.FixtureRequest,
) -> None:
    """The tag beside a digest is never verified, so an untagged push of that layout uses the digest."""
    digest = "sha256:" + hashlib.sha256(manifest_body).hexdigest()
    layout = tmp_path.resolve() / "pulled"
    source = f"{REPOSITORY}:v1" + (f"@{digest}" if pinned else "")
    result = _runner().invoke(regshape, ["artifact", "pull", "-a", source, "-o", str(layout)])
    assert result.exit_code == 0, result.output
    (entry,) = json.loads((layout / "index.json").read_bytes())["manifests"]
    recorded = entry.get("annotations", {}).get("org.opencontainers.image.ref.name")
    assert (entry["digest"], recorded) == (digest, None if pinned else "v1")

    published = request.getfixturevalue("pushed")  # Replaces the read-only registry after the pull.
    result = _runner().invoke(regshape, ["layout", "push", "--path", str(layout), "-a", REPOSITORY])
    assert result.exit_code == 0, result.output
    assert published == [f"/v2/team/app/manifests/{digest if pinned else 'v1'}"]


@pytest.mark.parametrize("group", ["layout", "docker"])
@pytest.mark.parametrize("target,message", [
    ([], "Missing option '--artifact' / '-a'."),
    (["-a", f"{REPOSITORY}:v1", "-d", f"{REPOSITORY}:v2"], "Conflicting reference options."),
    (["-a", f"{REPOSITORY}:v1", "-a", f"{REPOSITORY}:v2"], "Conflicting reference options."),
])
def test_missing_or_conflicting_push_destination_is_a_usage_error(
    group: str, target: list[str], message: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """No spelling silently wins over another."""
    source = ["--image", "local:dev"] if group == "docker" else ["--path", str(tmp_path)]
    result = _runner().invoke(regshape, [group, "push", *source, *target])
    assert (result.exit_code, result.stdout, requested) == (2, "", [])
    assert message in result.stderr and "Warning" not in result.stderr


@pytest.mark.skipif(sys.platform == "win32", reason="native layout snapshots require Linux or macOS")
@pytest.mark.parametrize("group", ["layout", "docker"])
def test_matching_push_destinations_publish_once(group: str, tmp_path: Path, pushed: list[str]) -> None:
    """Identical values through both spellings are one target, as with the older reference aliases."""
    target = f"{REPOSITORY}:v1"
    result = push(tmp_path, group, ["-a", target, "-d", target])
    assert result.exit_code == 0, result.output
    assert pushed == ["/v2/team/app/manifests/v1"] and result.stderr.count(DEST_WARNING) == 1


@pytest.mark.parametrize("group", ["layout", "docker"])
@pytest.mark.parametrize("suffix", [f"@{DIGEST}", f":v1@{DIGEST}"])
def test_push_rejects_every_digest_destination(
    group: str, suffix: str, tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """A push names a tag, so a digest, alone or beside a tag, is refused before any request."""
    source = ["--image", "local:dev"] if group == "docker" else ["--path", str(tmp_path)]
    result = _runner().invoke(regshape, [group, "push", *source, "-a", REPOSITORY + suffix])
    assert result.exit_code != 0 and (result.stdout, requested) == ("", [])
    assert "not a digest" in result.stderr


def test_layout_destination_error_names_both_spellings(
    tmp_path: Path, requested: list[tuple[str, str]],
) -> None:
    """The error is recognizable whichever option supplied the destination."""
    target = f"{REPOSITORY}@{DIGEST}"
    result = _runner().invoke(regshape, ["layout", "push", "--path", str(tmp_path), "--dest", target])
    assert (result.exit_code, requested) == (2, [])
    assert "Invalid value for '--artifact' / '--dest'" in result.stderr


ROOT = Path(__file__).resolve().parents[3]
GUIDE = ROOT / "docs" / "guides" / "canonical-references.md"
documented = pytest.mark.skipif(
    not (ROOT / "docs").is_dir(), reason="documentation is not part of an installed package",
)


@documented
def test_migration_guide_matches_the_implementation() -> None:
    """The guide's Python runs, and it quotes each warning exactly as commands print it."""
    text = GUIDE.read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    assert blocks
    for block in blocks:
        exec(compile(block, str(GUIDE), "exec"), {})  # noqa: S102 - repository-owned documentation
    for warning in (DEFAULTED, SPLIT_WARNING, DEST_WARNING):
        assert warning in text


def deprecated_invocations(text: str) -> list[str]:
    """Find shell or argv-style Python examples using options scheduled for removal.

    Text between an exact ``# Before`` line and the next exact ``# After`` line is
    skipped, so a migration example may show what it replaces and nothing else.
    """
    found = []
    for language, block in re.findall(r"```(bash|sh|console|python)\n(.*?)```", text, re.DOTALL):
        block = re.sub(r"^# Before$.*?(?=^# After$)", "", block, flags=re.DOTALL | re.MULTILINE)
        if language == "python":
            commands = [
                " ".join(re.findall(r"""["']([^"']*)["']""", arguments))
                for arguments in re.findall(r"\[([^\[\]]*)\]", block)
            ]
        else:
            commands = block.replace("\\\n", " ").splitlines()
        found += [command.strip() for command in commands if re.search(
            r"\b(?:layout|docker) push\b.* (?:--dest|-d)\b|\bblob \w+ .*(?:--repo|--digest|-r|-d)\b", command,
        )]
    return found


@pytest.mark.parametrize("text,expected", [
    ("```bash\nregshape layout push -p a \\\n  --dest r/a\n```", 1),
    ("```bash\nregshape docker push -i a -d r/a\n```", 1),
    ("```bash\nregshape blob get -r r/a -d x\n```", 1),
    ('```python\nrun([\n    "layout", "push", "--path", path,\n    "--dest", "r/a",\n])\n```', 1),
    ("```bash\n# Before\nregshape blob get --repo r/a --digest x\n\n# After\nregshape blob get -a r/a@x\n```", 0),
    ("```bash\n# Before\nregshape blob get --repo r/a --digest x\n\n# After\nregshape blob get --repo r/a\n```", 1),
    ("```bash\nregshape layout push -p a -a r/a\n```", 0),
    ("```bash\n# Before\nregshape layout push -p a --dest r/a\n```", 1),
    ("```bash\n# Before running, validate the layout\nregshape layout push -p a --dest r/a\n\n# After\n```", 1),
])
def test_deprecated_example_detection(text: str, expected: int) -> None:
    """The documentation check sees every example style and exempts only Before sections."""
    assert len(deprecated_invocations(text)) == expected


@documented
def test_user_documentation_does_not_teach_deprecated_options() -> None:
    """Only a migration example's Before section may use an option scheduled for removal."""
    pages = [ROOT / "README.md", *(ROOT / "docs").rglob("*.md")]
    stale = {
        str(page.relative_to(ROOT)): found for page in pages
        if (found := deprecated_invocations(page.read_text(encoding="utf-8")))
    }
    assert stale == {}
