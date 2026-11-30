"""Exercise release checkout, capture, canonical recovery and approval gates offline.

Temporary Git repositories and synthetic archives drive rejection boundaries.
One real backend round trip checks integration without publication or tap edits.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import tarfile
import urllib.error
import zipfile
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import TypedDict

import pytest
from build import ProjectBuilder

_ROOT = Path(__file__).resolve().parents[3]
_TAG = "v0.1.1"
_ENV = {
    "REGSHAPE_BUILD_KIND": "release",
    "GITHUB_RUN_NUMBER": "142",
    "GITHUB_RUN_ATTEMPT": "2",
    "GITHUB_RUN_ID": "987654321",
}
_NOW = datetime(2026, 11, 30, 23, 59, 59, tzinfo=timezone.utc)


class PublicationInputs(TypedDict):
    """Controlled retained selection, receipt and environment for the publish stage."""

    root: Path
    bundle: Path
    artifact: dict[str, object]
    run: dict[str, object]
    evidence: dict[str, object]
    environment: dict[str, object]
    approvals: dict[str, object]
    owner: str
    tag: str
    run_id: str
    attempt: str
    artifact_id: str
    output: Path
    publication_attempt: str | None


@pytest.fixture(scope="module")
def release() -> ModuleType:
    """Load build tooling by path, without requiring it to be an installed package."""
    spec = importlib.util.spec_from_file_location(
        "release_tool", _ROOT / ".github/scripts/release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(root: Path, *arguments: str) -> str:
    """Run isolated Git commands without global identity or signing configuration."""
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Release Test",
            "-c",
            "user.email=release@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            *arguments,
        ],
        text=True,
        stderr=subprocess.STDOUT,
        timeout=30,
    ).strip()


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    """Create a tagged package commit with all identity/configuration local to tmp."""
    root = tmp_path / "source"
    root.mkdir()
    (root / "pyproject.toml").write_text(
        '[project]\nname = "regshape"\nversion = "0.1.1"\n', encoding="utf-8"
    )
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "Initial package")
    _git(root, "tag", _TAG)
    return root


def _archives(
    directory: Path, build: object, wheel_build: object | None = None
) -> None:
    """Create minimal wheel/frozen-sdist identity fixtures; no fixture code executes."""
    raw = json.dumps(build).encode()
    metadata = b"Metadata-Version: 2.4\nName: regshape\nVersion: 0.1.1\n"
    with zipfile.ZipFile(directory / "regshape-0.1.1-py3-none-any.whl", "w") as archive:
        archive.writestr("regshape-0.1.1.dist-info/METADATA", metadata)
        archive.writestr(
            "regshape-0.1.1.dist-info/regshape-build.json",
            json.dumps(wheel_build if wheel_build is not None else build).encode(),
        )
    with tarfile.open(directory / "regshape-0.1.1.tar.gz", "w:gz") as archive:
        for name, value in {
            "PKG-INFO": metadata,
            "regshape-build.json": raw,
            "regshape-sdist.json": json.dumps(
                {
                    "format": "regshape-sdist-v1",
                    "build_record_sha256": hashlib.sha256(raw).hexdigest(),
                }
            ).encode(),
            "build_backend/regshape_build_backend.py": b'"""Synthetic backend presence fixture."""\n',
        }.items():
            member = tarfile.TarInfo(f"regshape-0.1.1/{name}")
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))


@pytest.fixture
def candidate(release: ModuleType, repository: Path, tmp_path: Path) -> Path:
    """Create a captured canonical bundle with exact original archive digests."""
    directory = tmp_path / "canonical"
    directory.mkdir()
    identity = release.capture(
        repository, _TAG, _git(repository, "rev-parse", "HEAD"), _ENV, _NOW
    )
    _archives(directory, identity["build"])
    release._write(
        directory / "publication.json",
        release.verify_distributions(directory, identity),
    )
    return directory


@pytest.fixture
def publication(
    release: ModuleType, repository: Path, candidate: Path, tmp_path: Path
) -> PublicationInputs:
    """Supply consistent API selection and passing local evidence, without real approval."""
    manifest = release.read_bundle(candidate)
    build = manifest["build"]
    recipe = 'class Regshape < Formula\n  desc "Local candidate test fixture"\nend\n'
    return {
        "root": repository,
        "bundle": candidate,
        "artifact": {
            "id": 555,
            "name": "release-987654321-2",
            "expired": False,
            "workflow_run": {"id": 987654321, "head_sha": build["source_commit"]},
        },
        "run": {
            "id": 987654321,
            "event": "release",
            "path": ".github/workflows/publish.yml",
            "head_sha": build["source_commit"],
            "run_number": 142,
        },
        "evidence": {
            "format": "regshape-homebrew-v1",
            "result": "passed",
            "platform": "macos",
            "backend_succeeded": True,
            "sdist_sha256": manifest["files"]["regshape-0.1.1.tar.gz"],
            "manifest_sha256": release.digest(candidate / "publication.json"),
            "run_id": "987654321",
            "building_attempt": 2,
            "artifact_id": "555",
            "recipe": recipe,
            "recipe_sha256": hashlib.sha256(recipe.encode()).hexdigest(),
            "homebrew_version": "Homebrew 5.0.0",
            "python_version": "Python 3.12.4",
            "version_output": f"regshape 0.1.1 (build release.20261130.142.2, commit {build['source_commit']})",
        },
        "environment": {
            "id": 42,
            "name": "pypi",
            "protection_rules": [
                {
                    "type": "required_reviewers",
                    "reviewers": [{"type": "User", "reviewer": {"login": "owner"}}],
                }
            ],
        },
        "approvals": {
            "reviews": [
                {
                    "state": "approved",
                    "user": {"login": "owner"},
                    "environments": [{"id": 42, "name": "pypi"}],
                }
            ],
        },
        "owner": "owner",
        "tag": _TAG,
        "run_id": "987654321",
        "attempt": "2",
        "artifact_id": "555",
        "publication_attempt": "1",
        "output": tmp_path / "upload",
    }


@pytest.mark.parametrize("annotated", [False, True])
def test_lightweight_and_annotated_old_tags(
    release: ModuleType,
    repository: Path,
    annotated: bool,
) -> None:
    """A tag older than main succeeds only when the immutable event commit is HEAD."""
    commit = _git(repository, "rev-parse", "HEAD")
    if annotated:
        _git(repository, "tag", "-d", _TAG)
        _git(repository, "tag", "-a", _TAG, "-m", "Annotated release")
        assert _git(repository, "rev-parse", f"refs/tags/{_TAG}") != commit
    _git(repository, "commit", "--allow-empty", "-qm", "Advance main")
    with pytest.raises(release.ReleaseError, match="disagree"):
        release.verify_checkout(repository, _TAG, commit)
    _git(repository, "checkout", "--detach", commit)
    assert release.verify_checkout(repository, _TAG, commit) == commit
    with pytest.raises(release.ReleaseError, match="disagree"):
        release.verify_checkout(repository, _TAG, "f" * 40)


@pytest.mark.parametrize(
    "tag,commit", [("main", "a" * 40), (_TAG, "abc1234"), (_TAG, "A" * 40)]
)
def test_invalid_checkout_inputs(
    release: ModuleType, repository: Path, tag: str, commit: str
) -> None:
    """Malformed refs and abbreviated/uppercase commits fail before stamping."""
    with pytest.raises(release.ReleaseError):
        release.verify_checkout(repository, tag, commit)


@pytest.mark.parametrize(
    "key,value",
    [
        ("REGSHAPE_BUILD_KIND", None),
        ("REGSHAPE_BUILD_KIND", "dev"),
        ("GITHUB_RUN_NUMBER", "0"),
        ("GITHUB_RUN_NUMBER", "01"),
        ("GITHUB_RUN_ATTEMPT", "-1"),
        ("GITHUB_RUN_ATTEMPT", None),
        ("GITHUB_RUN_ID", "bad\nvalue"),
    ],
)
def test_capture_requires_complete_opt_in(
    release: ModuleType,
    repository: Path,
    key: str,
    value: str | None,
) -> None:
    """Unrelated CI values, incomplete captures and nonpositive IDs cannot release."""
    inputs = dict(_ENV)
    if value is None:
        del inputs[key]
    else:
        inputs[key] = value
    with pytest.raises(release.ReleaseError):
        release.capture(
            repository, _TAG, _git(repository, "rev-parse", "HEAD"), inputs, _NOW
        )


def test_capture_tag_version_mismatch(release: ModuleType, repository: Path) -> None:
    """Matching Git commits do not waive the original tag/package-version check."""
    _git(repository, "tag", "v9.9.9")
    with pytest.raises(release.ReleaseError, match="Tag version"):
        release.capture(
            repository, "v9.9.9", _git(repository, "rev-parse", "HEAD"), _ENV, _NOW
        )


def test_capture_once_across_midnight_and_new_attempt(
    release: ModuleType,
    repository: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One clock sample supplies all artifacts; a new building attempt has its own date."""
    samples: list[datetime] = []

    class Clock:
        """Return different UTC dates on successive capture requests."""

        @staticmethod
        def now(tz: object) -> datetime:
            """Record a clock sample and move past midnight after the first sample."""
            instant = (
                _NOW if not samples else datetime(2026, 12, 1, tzinfo=timezone.utc)
            )
            samples.append(instant)
            return instant

    monkeypatch.setattr(release, "datetime", Clock)
    commit = _git(repository, "rev-parse", "HEAD")
    original = release.capture(repository, _TAG, commit, _ENV)
    assert original["build"]["date"] == "20261130"
    assert len(samples) == 1
    new = release.capture(repository, _TAG, commit, {**_ENV, "GITHUB_RUN_ATTEMPT": "3"})
    assert new["build"]["date"] == "20261201"
    assert new["build"]["run_attempt"] == 3
    assert original["build"]["run_attempt"] == 2


def test_manifest_rejects_mixed_attempts(release: ModuleType, candidate: Path) -> None:
    """A wheel from a second attempt cannot be paired with the original sdist."""
    manifest = release.read_bundle(candidate)
    _archives(candidate, manifest["build"], {**manifest["build"], "run_attempt": 3})
    with pytest.raises(release.ReleaseError, match="Wheel identity"):
        release.verify_distributions(candidate, manifest)


@pytest.mark.parametrize(
    "mutation", ["digest", "missing-manifest", "missing-wheel", "extra-file", "symlink"]
)
def test_original_bundle_is_required(
    release: ModuleType, candidate: Path, mutation: str
) -> None:
    """Corrupt, incomplete or extended retained bundles never trigger reconstruction."""
    wheel = candidate / "regshape-0.1.1-py3-none-any.whl"
    if mutation == "digest":
        with zipfile.ZipFile(wheel, "a") as archive:
            archive.writestr("extra", b"different bytes")
    elif mutation == "missing-manifest":
        (candidate / "publication.json").unlink()
    elif mutation == "missing-wheel":
        wheel.unlink()
    elif mutation == "extra-file":
        (candidate / "replacement.whl.txt").write_text("extra", encoding="utf-8")
    else:
        wheel.rename(candidate.parent / "outside.whl")
        wheel.symlink_to(candidate.parent / "outside.whl")
    with pytest.raises((release.ReleaseError, FileNotFoundError)):
        release.read_bundle(candidate)


@pytest.mark.parametrize("count", [0, 1, 2])
def test_publication_none_some_all(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    count: int,
) -> None:
    """Recovery copies only missing original bytes; matching complete state is a no-op."""
    manifest = release.read_bundle(publication["bundle"])
    expected = manifest["files"]
    published = dict(list(expected.items())[:count])
    monkeypatch.setattr(release, "published_files", lambda version: published)
    assert release.prepare_publication(**publication) == ("0.1.1", 2 - count)
    copied = {
        path.name: release.digest(path) for path in publication["output"].iterdir()
    }
    assert copied == {
        name: sha for name, sha in expected.items() if name not in published
    }
    assert release.read_bundle(publication["bundle"]) == manifest


@pytest.mark.parametrize("conflict", ["filename", "digest"])
def test_external_publisher_conflicts(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    conflict: str,
) -> None:
    """An external file or changed digest stops rather than overwriting/skipping."""
    files = release.read_bundle(publication["bundle"])["files"]
    published = {
        "foreign.whl" if conflict == "filename" else next(iter(files)): "0" * 64
    }
    monkeypatch.setattr(release, "published_files", lambda version: published)
    with pytest.raises(release.ReleaseError, match="Immutable-file conflict"):
        release.prepare_publication(**publication)
    assert not publication["output"].exists()


@pytest.mark.parametrize("publication_attempt", [None, "", "0", "01", "2", "9"])
def test_publication_reruns_cannot_reuse_owner_approval(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    publication_attempt: str | None,
) -> None:
    """A valid run-wide owner approval cannot authorize a bypassed later attempt."""
    publication["publication_attempt"] = publication_attempt
    monkeypatch.setattr(
        release,
        "published_files",
        lambda version: pytest.fail("PyPI read before rerun rejection"),
    )
    with pytest.raises(
        release.ReleaseError, match="fresh dispatch and fresh owner approval"
    ):
        release.prepare_publication(**publication)
    assert not publication["output"].exists()


@pytest.mark.parametrize(
    "mutation", ["complete", "disjoint-upload", "digest", "missing"]
)
def test_post_upload_remote_manifest(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    """A disjoint upload after preparation cannot pass downstream publication success."""
    expected = release.read_bundle(publication["bundle"])["files"]
    remote: dict[str, str] = {}
    monkeypatch.setattr(release, "published_files", lambda version: dict(remote))
    assert release.prepare_publication(**publication) == ("0.1.1", 2)
    remote.update(expected)
    if mutation == "disjoint-upload":
        remote["foreign.whl"] = "0" * 64
    elif mutation == "digest":
        remote[next(iter(expected))] = "0" * 64
    elif mutation == "missing":
        remote.pop(next(iter(expected)))
    if mutation == "complete":
        release.verify_publication(publication["bundle"])
    else:
        with pytest.raises(
            release.ReleaseError, match="Immutable-file conflict|incomplete"
        ):
            release.verify_publication(publication["bundle"])


def test_verify_published_cli_checks_noop_recovery(
    release: ModuleType,
    candidate: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The workflow's post-upload command also checks complete no-op recovery state."""
    files = release.read_bundle(candidate)["files"]
    monkeypatch.setattr(release, "published_files", lambda version: files)
    monkeypatch.setattr(
        sys, "argv", ["release.py", "verify-published", "--bundle", str(candidate)]
    )
    release.main()
    assert "Verified complete PyPI" in capsys.readouterr().out
    monkeypatch.setattr(release, "published_files", lambda version: {})
    with pytest.raises(SystemExit) as error:
        release.main()
    assert error.value.code == 1


@pytest.mark.parametrize("count", [1, 2])
def test_forbid_partial_or_complete_publication_rebuild(
    release: ModuleType, candidate: Path, count: int
) -> None:
    """Any published file blocks a new build, even when it exactly matches a bundle."""
    published = dict(list(release.read_bundle(candidate)["files"].items())[:count])
    with pytest.raises(release.ReleaseError, match="never rebuild"):
        release.require_unpublished(published)
    release.require_unpublished({})


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", 556),
        ("name", "release-987654321-3"),
        ("expired", True),
        ("workflow_run", {"id": 1, "head_sha": "f" * 40}),
    ],
)
def test_wrong_or_expired_artifact(
    release: ModuleType, publication: PublicationInputs, field: str, value: object
) -> None:
    """Recovery cannot select a mutable/latest artifact or a different building attempt."""
    publication["artifact"][field] = value
    with pytest.raises(release.ReleaseError, match="Original retained"):
        release.prepare_publication(**publication)


@pytest.mark.parametrize(
    "field,value",
    [
        ("event", "workflow_dispatch"),
        ("path", ".github/workflows/other.yml"),
        ("run_number", 999),
        ("head_sha", "f" * 40),
    ],
)
def test_wrong_originating_run(
    release: ModuleType, publication: PublicationInputs, field: str, value: object
) -> None:
    """A matching filename cannot supply provenance from another workflow/commit."""
    publication["run"][field] = value
    with pytest.raises(release.ReleaseError):
        release.prepare_publication(**publication)


@pytest.mark.parametrize(
    "workflow_path",
    [
        ".github/workflows/publish.yml",
        ".github/workflows/publish.yml@main",
        ".github/workflows/publish.yml@refs/tags/v0.1.1",
    ],
)
def test_ref_qualified_originating_workflow(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    workflow_path: str,
) -> None:
    """GitHub's bare and ref-qualified run paths select the same verified release workflow."""
    publication["run"]["path"] = workflow_path
    monkeypatch.setattr(release, "published_files", lambda version: {})
    assert release.prepare_publication(**publication) == ("0.1.1", 2)


@pytest.mark.parametrize(
    "field,value",
    [
        ("result", "failed"),
        ("platform", "linux"),
        ("backend_succeeded", False),
        ("sdist_sha256", "0" * 64),
        ("manifest_sha256", "0" * 64),
        ("run_id", "123"),
        ("building_attempt", 3),
        ("building_attempt", True),
        ("artifact_id", "556"),
        ("recipe", "changed recipe"),
        ("recipe_sha256", "0" * 64),
        ("homebrew_version", None),
        ("python_version", None),
        ("version_output", "shortened commit"),
    ],
)
def test_local_homebrew_evidence_fails_closed_before_network(
    release: ModuleType,
    publication: PublicationInputs,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    """Missing/failed/mismatched receipts block the final PyPI read as well as upload."""
    publication["evidence"][field] = value
    monkeypatch.setattr(
        release,
        "published_files",
        lambda version: pytest.fail("Network before local gate"),
    )
    with pytest.raises(release.ReleaseError, match="Homebrew"):
        release.prepare_publication(**publication)


@pytest.mark.parametrize(
    "rules",
    [
        [],
        [{"type": "required_reviewers", "reviewers": []}],
        [
            {
                "type": "required_reviewers",
                "reviewers": [{"type": "User", "reviewer": {"login": "other"}}],
            }
        ],
        [
            {
                "type": "required_reviewers",
                "reviewers": [
                    {"type": "User", "reviewer": {"login": "owner"}},
                    {"type": "User", "reviewer": {"login": "other"}},
                ],
            }
        ],
    ],
)
def test_environment_must_require_owner(
    release: ModuleType, publication: PublicationInputs, rules: object
) -> None:
    """An unprotected environment or another approver cannot self-approve a receipt."""
    publication["environment"]["protection_rules"] = rules
    with pytest.raises(release.ReleaseError, match="owner"):
        release.prepare_publication(**publication)


@pytest.mark.parametrize(
    "reviews",
    [
        [],
        [
            {
                "state": "approved",
                "user": {"login": "other-admin"},
                "environments": [{"id": 42, "name": "pypi"}],
            }
        ],
        [
            {
                "state": "rejected",
                "user": {"login": "owner"},
                "environments": [{"id": 42, "name": "pypi"}],
            }
        ],
        [
            {
                "state": "approved",
                "user": {"login": "owner"},
                "environments": [{"id": 99, "name": "pypi"}],
            }
        ],
    ],
)
def test_actual_owner_approval_is_required(
    release: ModuleType,
    publication: PublicationInputs,
    reviews: object,
) -> None:
    """Configured protection alone is insufficient if an administrator bypassed it."""
    publication["approvals"]["reviews"] = reviews
    with pytest.raises(release.ReleaseError, match="owner approval"):
        release.prepare_publication(**publication)


@pytest.mark.parametrize("code", [404, 403, 500])
def test_pypi_only_404_is_unpublished(
    release: ModuleType, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """Authorization/server failures cannot masquerade as an unpublished version."""

    def request(url: str, timeout: int) -> None:
        """Simulate a bounded HTTP failure without making a real network call."""
        raise urllib.error.HTTPError(url, code, "Controlled failure", Message(), None)

    monkeypatch.setattr(release.urllib.request, "urlopen", request)
    if code == 404:
        assert release.published_files("0.1.1") == {}
    else:
        with pytest.raises(urllib.error.HTTPError):
            release.published_files("0.1.1")


@pytest.mark.parametrize(
    "raw",
    [
        b"{}",
        b'{"urls":null}',
        b'{"urls":[{}]}',
        b'{"urls":[],"urls":[]}',
        json.dumps(
            {"urls": [{"filename": "file.whl", "digests": {"sha256": "bad"}}]}
        ).encode(),
        json.dumps(
            {"urls": [{"filename": "file.whl", "digests": {"sha256": "0" * 64}}] * 2}
        ).encode(),
    ],
)
def test_malformed_pypi_state(
    release: ModuleType, monkeypatch: pytest.MonkeyPatch, raw: bytes
) -> None:
    """Malformed and duplicate publication entries are errors rather than no-op states."""
    monkeypatch.setattr(
        release.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(raw)
    )
    with pytest.raises(release.ReleaseError):
        release.published_files("0.1.1")


def test_valid_pypi_file_state(
    release: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use exact remote filenames/digests rather than treating version existence as complete."""
    raw = json.dumps(
        {"urls": [{"filename": "original.whl", "digests": {"sha256": "0" * 64}}]}
    ).encode()
    monkeypatch.setattr(
        release.urllib.request, "urlopen", lambda *args, **kwargs: io.BytesIO(raw)
    )
    assert release.published_files("0.1.1") == {"original.whl": "0" * 64}


@pytest.mark.parametrize(
    "raw",
    [
        b"[]",
        b'{"value":NaN}',
        b'{"value":Infinity}',
        b'{"outer":{"same":1,"same":2}}',
        b"x" * (128 * 1024 + 1),
    ],
)
def test_invalid_release_json(release: ModuleType, raw: bytes) -> None:
    """Receipts/manifests reject nonobjects, duplicate fields and oversized inputs."""
    with pytest.raises(release.ReleaseError):
        release._json(raw)


@pytest.mark.parametrize(
    "mutation", ["wheel-version", "wheel-duplicate", "sdist-marker", "sdist-backend"]
)
def test_distribution_metadata_rejection(
    release: ModuleType, candidate: Path, mutation: str
) -> None:
    """Archive identity/schema checks run in addition to whole-file digest checks."""
    manifest = release.read_bundle(candidate)
    if mutation.startswith("wheel"):
        path = candidate / "regshape-0.1.1-py3-none-any.whl"
        with zipfile.ZipFile(path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}
        key = "regshape-0.1.1.dist-info/METADATA"
        with zipfile.ZipFile(path, "w") as archive:
            for name, raw in members.items():
                archive.writestr(
                    name,
                    raw.replace(b"0.1.1", b"9.9.9")
                    if name == key and mutation == "wheel-version"
                    else raw,
                )
            if mutation == "wheel-duplicate":
                with pytest.warns(UserWarning, match="Duplicate name"):
                    archive.writestr(key, members[key])
    else:
        path = candidate / "regshape-0.1.1.tar.gz"
        members = {}
        with tarfile.open(path) as archive:
            for member in archive.getmembers():
                stream = archive.extractfile(member)
                assert stream is not None
                members[member.name] = stream.read()
        if mutation == "sdist-marker":
            members["regshape-0.1.1/regshape-sdist.json"] = b"{}"
        else:
            del members["regshape-0.1.1/build_backend/regshape_build_backend.py"]
        with tarfile.open(path, "w:gz") as archive:
            for name, raw in members.items():
                member = tarfile.TarInfo(name)
                member.size = len(raw)
                archive.addfile(member, io.BytesIO(raw))
    with pytest.raises(release.ReleaseError):
        release.verify_distributions(candidate, manifest)


@pytest.mark.parametrize("publication_attempt", ["1", "2", None])
def test_cli_recovery_reuses_original_identity(
    release: ModuleType,
    publication: PublicationInputs,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    publication_attempt: str | None,
) -> None:
    """Fresh dispatches retain bundle identity; CLI rejects reruns or missing attempts."""
    for key, value in {
        "GITHUB_RUN_NUMBER": "999",
        "REGSHAPE_BUILD_DATE": "20301231",
    }.items():
        monkeypatch.setenv(key, value)
    if publication_attempt is None:
        monkeypatch.delenv("GITHUB_RUN_ATTEMPT", raising=False)
    else:
        monkeypatch.setenv("GITHUB_RUN_ATTEMPT", publication_attempt)
    monkeypatch.setattr(release, "_ROOT", publication["root"])
    args = [
        "release.py",
        "prepare",
        "--tag",
        _TAG,
        "--run-id",
        publication["run_id"],
        "--attempt",
        publication["attempt"],
        "--artifact-id",
        publication["artifact_id"],
        "--bundle",
        str(publication["bundle"]),
        "--owner",
        publication["owner"],
        "--output",
        str(publication["output"]),
    ]
    for name in ("artifact", "run", "evidence", "environment", "approvals"):
        path = tmp_path / f"{name}.json"
        release._write(path, publication[name])
        args.extend([f"--{name}", str(path)])
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(sys, "argv", args)
    files = release.read_bundle(publication["bundle"])["files"]
    monkeypatch.setattr(
        release, "published_files", lambda version: dict(list(files.items())[:1])
    )
    if publication_attempt != "1":
        with pytest.raises(SystemExit) as error:
            release.main()
        assert error.value.code == 1
        assert "fresh dispatch and fresh owner approval" in capsys.readouterr().err
        assert not publication["output"].exists()
        return
    release.main()
    captured = capsys.readouterr()
    assert captured.out == "version=0.1.1\nmissing_count=1\n"
    assert "Verified publication plan" in captured.err
    assert not output.exists()
    assert release.read_bundle(publication["bundle"])["build"]["run_attempt"] == 2


def test_cli_capture_and_manifest_share_persisted_inputs(
    release: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Workflow commands persist one capture and propagate only its explicit build fields."""
    capture = tmp_path / "capture.json"
    env_file = tmp_path / "github-env"
    monkeypatch.setattr(release, "_ROOT", repository)
    for key, value in {**_ENV, "GITHUB_ENV": str(env_file)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release.py",
            "capture",
            "--tag",
            _TAG,
            "--event-commit",
            _git(repository, "rev-parse", "HEAD"),
            "--output",
            str(capture),
        ],
    )
    release.main()
    identity = json.loads(capture.read_text())
    env = dict(line.split("=", 1) for line in capsys.readouterr().out.splitlines())
    assert not env_file.exists()
    assert env["REGSHAPE_BUILD_SOURCE_COMMIT"] == identity["build"]["source_commit"]
    assert env["REGSHAPE_BUILD_DATE"] == identity["build"]["date"]
    directory = tmp_path / "bundle"
    directory.mkdir()
    _archives(directory, identity["build"])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "release.py",
            "manifest",
            "--capture",
            str(capture),
            "--bundle",
            str(directory),
        ],
    )
    release.main()
    assert release.read_bundle(directory)["build"] == identity["build"]
    with pytest.raises(SystemExit) as error:
        release.main()
    assert error.value.code == 1


def test_real_backend_matches_release_capture(
    release: ModuleType,
    repository: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Real sdist and wheel outputs satisfy the manifest verifier without network/upload."""
    identity = release.capture(
        repository, _TAG, _git(repository, "rev-parse", "HEAD"), _ENV, _NOW
    )
    build = identity["build"]
    monkeypatch.setenv("REGSHAPE_BUILD_KIND", "release")
    for key in ("date", "run_number", "run_attempt", "run_id", "source_commit"):
        monkeypatch.setenv(f"REGSHAPE_BUILD_{key.upper()}", str(build[key]))
    directory = tmp_path / "real-bundle"
    builder = ProjectBuilder(str(_ROOT))
    builder.build("sdist", str(directory))
    builder.build("wheel", str(directory))
    manifest = release.verify_distributions(directory, identity)
    release._write(directory / "publication.json", manifest)
    assert release.read_bundle(directory)["build"] == build
