"""Verify release candidates and plan immutable PyPI publication/recovery.

Only this build-time tool contacts PyPI. It never uploads packages, runs a
Homebrew recipe or grants approval. Publication consumes retained bytes and a
separately owner-approved local installation receipt, never a rebuilt candidate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from collections.abc import Mapping
from datetime import datetime, timezone
from email.parser import BytesParser
from pathlib import Path
from typing import TypedDict

from setuptools.config.pyprojecttoml import read_configuration

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "src"))

from regshape._build_metadata import BuildRecord, validate_record

_MANIFEST = "publication.json"
_FORMAT = "regshape-publication-v1"
_LIMIT = 128 * 1024
_VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")


class ReleaseError(ValueError):
    """Release inputs, retained bytes or publication state are unsafe/inconsistent."""


class ReleaseIdentity(TypedDict):
    """Version/tag and one captured originating build record shared by both archives."""

    version: str
    tag: str
    build: BuildRecord


class PublicationManifest(ReleaseIdentity):
    """Canonical archive filenames/digests; artifact ID is assigned after retention."""

    format: str
    files: dict[str, str]


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """Reject duplicate JSON fields rather than choosing an ambiguous identity."""
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ReleaseError("Duplicate JSON fields are forbidden.")
        result[key] = value
    return result


def _reject_constant(value: str) -> object:
    """Reject non-JSON NaN/infinity values, including in otherwise unused fields."""
    raise ReleaseError("Non-JSON numeric constants are forbidden.")


def _json(raw: bytes) -> dict[str, object]:
    """Read bounded JSON objects; reject malformed/duplicate/unbounded receipts."""
    if len(raw) > _LIMIT:
        raise ReleaseError("Release JSON exceeds the 128 KiB limit.")
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ReleaseError("Release JSON must be an object.")
    return value


def _read(path: Path) -> bytes:
    """Read bounded regular JSON/metadata, rejecting missing files and symlinks."""
    if path.is_symlink() or not path.is_file():
        raise ReleaseError(
            f"Missing original bundle/input or nonregular file: {path.name}."
        )
    with path.open("rb") as stream:
        raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT:
        raise ReleaseError(f"Release metadata exceeds its size limit: {path.name}.")
    return raw


def _write(path: Path, value: object) -> None:
    """Create new JSON output exclusively; never overwrite a previous capture."""
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, sort_keys=True, indent=2)
        stream.write("\n")


def positive(value: object) -> str:
    """Return a canonical positive decimal identifier or fail before API/path use."""
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*", value):
        raise ReleaseError(
            "Run, attempt and artifact identifiers must be positive decimals."
        )
    return value


def _git(root: Path, *arguments: str) -> str:
    """Resolve Git facts with no shell interpolation; Git errors stop the release."""
    return subprocess.check_output(
        ["git", "-C", str(root), *arguments], text=True, timeout=30
    ).strip()


def verify_checkout(root: Path, tag: str, event_commit: str) -> str:
    """Require HEAD/event/tag commit equality, including annotated and old tags."""
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ReleaseError("Release tags must use vX.Y.Z.")
    if not _COMMIT.fullmatch(event_commit):
        raise ReleaseError("The release event must identify a full lowercase commit.")
    head = _git(root, "rev-parse", "HEAD")
    tagged = _git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
    if head != event_commit or tagged != event_commit:
        raise ReleaseError(
            "HEAD, immutable release-event commit and release tag disagree."
        )
    return head


def capture(
    root: Path,
    tag: str,
    event_commit: str,
    environment: Mapping[str, str],
    now: datetime | None = None,
) -> ReleaseIdentity:
    """Capture one verified release identity; generic CI variables never opt in.

    The caller persists this result once and supplies its fields to every build
    hook. An aware clock is sampled once, normalized to UTC, and not used again.
    """
    if environment.get("REGSHAPE_BUILD_KIND") != "release":
        raise ReleaseError("Release capture requires REGSHAPE_BUILD_KIND=release.")
    commit = verify_checkout(root, tag, event_commit)
    version = str(
        read_configuration(str(root / "pyproject.toml"), expand=False)["project"][
            "version"
        ]
    )
    if tag != f"v{version}" or not _VERSION.fullmatch(version):
        raise ReleaseError("Tag version does not match package version.")
    instant = now if now is not None else datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise ReleaseError("The capture clock must include a timezone.")
    build = validate_record(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "release",
                "date": instant.astimezone(timezone.utc).strftime("%Y%m%d"),
                "run_number": int(positive(environment.get("GITHUB_RUN_NUMBER"))),
                "run_attempt": int(positive(environment.get("GITHUB_RUN_ATTEMPT"))),
                "run_id": positive(environment.get("GITHUB_RUN_ID")),
                "source_commit": commit,
            }
        ).encode()
    )
    return {"version": version, "tag": tag, "build": build}


def _identity(value: Mapping[str, object]) -> tuple[str, str, BuildRecord]:
    """Validate a captured/shared identity, including tag/version and run binding."""
    version, tag = value.get("version"), value.get("tag")
    if (
        not isinstance(version, str)
        or not _VERSION.fullmatch(version)
        or tag != f"v{version}"
    ):
        raise ReleaseError("Invalid release version/tag identity.")
    build = validate_record(json.dumps(value.get("build")).encode())
    if build["kind"] != "release":
        raise ReleaseError("A canonical publication bundle must have release identity.")
    positive(build["run_id"])
    return version, f"v{version}", build


def _package(raw: bytes, version: str) -> None:
    """Require one unambiguous RegShape package/version in archive metadata."""
    message = BytesParser().parsebytes(raw)
    if (
        message.get_all("Name") != ["regshape"]
        or message.get_all("Version") != [version]
        or len(message.get_all("Metadata-Version", [])) != 1
        or message.defects
    ):
        raise ReleaseError("Distribution package/version metadata is inconsistent.")


def digest(path: Path) -> str:
    """Hash a regular artifact without loading an entire distribution into memory."""
    if path.is_symlink() or not path.is_file():
        raise ReleaseError(f"Missing/nonregular retained artifact: {path.name}.")
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def verify_distributions(
    directory: Path, identity: Mapping[str, object]
) -> PublicationManifest:
    """Verify one wheel/sdist pair against capture and generate its exact manifest.

    Checks metadata, shared full identity, frozen-sdist marker and backend
    presence. It does not extract/execute archive members or assert reproducibility.
    """
    version, tag, build = _identity(identity)
    wheels = list(directory.glob("*.whl"))
    sdists = list(directory.glob("*.tar.gz"))
    if len(wheels) != 1 or len(sdists) != 1:
        raise ReleaseError("The canonical bundle requires exactly one wheel and sdist.")
    wheel, sdist = wheels[0], sdists[0]
    if not re.fullmatch(
        rf"regshape-{re.escape(version)}-[A-Za-z0-9_.-]+\.whl", wheel.name
    ):
        raise ReleaseError("Unexpected wheel filename/version.")
    if sdist.name != f"regshape-{version}.tar.gz":
        raise ReleaseError("Unexpected sdist filename/version.")
    files = {path.name: digest(path) for path in (wheel, sdist)}
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        prefix = f"regshape-{version}.dist-info/"
        if len(set(names)) != len(names):
            raise ReleaseError("Duplicate wheel members are forbidden.")
        for name in (prefix + "METADATA", prefix + "regshape-build.json"):
            if name not in names or archive.getinfo(name).file_size > _LIMIT:
                raise ReleaseError("Missing or oversized wheel identity metadata.")
        _package(archive.read(prefix + "METADATA"), version)
        if validate_record(archive.read(prefix + "regshape-build.json")) != build:
            raise ReleaseError("Wheel identity differs from the originating capture.")
    with tarfile.open(sdist, "r:gz") as archive:
        members = archive.getmembers()
        if len({member.name for member in members}) != len(members):
            raise ReleaseError("Duplicate sdist members are forbidden.")
        root = f"regshape-{version}/"
        metadata: dict[str, bytes] = {}
        for name in (
            "PKG-INFO",
            "regshape-build.json",
            "regshape-sdist.json",
            "build_backend/regshape_build_backend.py",
        ):
            try:
                member = archive.getmember(root + name)
            except KeyError as error:
                raise ReleaseError("Missing frozen sdist identity/backend.") from error
            if not member.isfile() or member.size > _LIMIT:
                raise ReleaseError("Invalid or oversized frozen sdist metadata.")
            stream = archive.extractfile(member)
            if stream is None:
                raise ReleaseError("Unreadable frozen sdist metadata.")
            metadata[name] = stream.read(_LIMIT + 1)
        _package(metadata["PKG-INFO"], version)
        raw = metadata["regshape-build.json"]
        if validate_record(raw) != build:
            raise ReleaseError("Sdist identity differs from the originating capture.")
        if _json(metadata["regshape-sdist.json"]) != {
            "format": "regshape-sdist-v1",
            "build_record_sha256": hashlib.sha256(raw).hexdigest(),
        }:
            raise ReleaseError("Frozen sdist marker/digest is inconsistent.")
    return {
        "format": _FORMAT,
        "version": version,
        "tag": tag,
        "build": build,
        "files": files,
    }


def read_bundle(directory: Path) -> PublicationManifest:
    """Revalidate retained filenames, hashes and archive identities; no reconstruction."""
    manifest = _json(_read(directory / _MANIFEST))
    expected = verify_distributions(directory, manifest)
    if manifest != expected or {path.name for path in directory.iterdir()} != {
        _MANIFEST,
        *expected["files"],
    }:
        raise ReleaseError(
            "Original bundle manifest, filenames or SHA-256 digests conflict."
        )
    return expected


def published_files(version: str) -> dict[str, str]:
    """Fetch PyPI's exact version files; only HTTP 404 means unpublished.

    Network, authorization, malformed responses and duplicate names fail closed.
    No credentials, uploads or runtime-reporting code are involved.
    """
    if not _VERSION.fullmatch(version):
        raise ReleaseError("Invalid package version for the PyPI lookup.")
    try:
        with urllib.request.urlopen(
            f"https://pypi.org/pypi/regshape/{version}/json", timeout=30
        ) as response:
            data = _json(response.read(_LIMIT + 1))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise
    entries = data.get("urls")
    if not isinstance(entries, list):
        raise ReleaseError("PyPI returned no valid version file listing.")
    result: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ReleaseError("Malformed PyPI file entry.")
        name, digests = entry.get("filename"), entry.get("digests")
        sha = digests.get("sha256") if isinstance(digests, dict) else None
        if (
            not isinstance(name, str)
            or not name
            or Path(name).name != name
            or name in result
            or not isinstance(sha, str)
            or not _SHA256.fullmatch(sha)
        ):
            raise ReleaseError("Malformed/duplicate PyPI filename or SHA-256 digest.")
        result[name] = sha
    return result


def require_unpublished(files: Mapping[str, str]) -> None:
    """Forbid rebuilding a partially or fully published version, even if matching."""
    if files:
        raise ReleaseError(
            "Version already has PyPI files; recover the original retained bundle, never rebuild."
        )


def missing_files(
    expected: Mapping[str, str], published: Mapping[str, str]
) -> list[str]:
    """Plan zero/some/all recovery; unexpected files or changed digests are conflicts."""
    if any(
        name not in expected or expected[name] != sha for name, sha in published.items()
    ):
        raise ReleaseError(
            "Immutable-file conflict: published filenames/digests differ from the original bundle."
        )
    return sorted(expected.keys() - published.keys())


def verify_publication(bundle: Path) -> None:
    """Require the complete remote filename/digest mapping after upload or no-op.

    Revalidate the retained manifest, then take a fresh PyPI snapshot. Disjoint
    external additions, changed digests and missing files fail before downstream
    success. This is a point-in-time check, not a lock against later publishers;
    an incomplete/propagating index requires a new publication dispatch.
    """
    manifest = read_bundle(bundle)
    if missing_files(manifest["files"], published_files(manifest["version"])):
        raise ReleaseError(
            "Publication is incomplete: PyPI is missing original bundle files; "
            "retry with a fresh dispatch selecting the same original bundle."
        )


def verify_artifact(
    artifact: Mapping[str, object],
    run: Mapping[str, object],
    run_id: str,
    attempt: str,
    artifact_id: str,
) -> None:
    """Bind immutable artifact selection to an originating release workflow run.

    Accept GitHub's bare or ref-qualified workflow path. The run/artifact commit
    and retained record are checked independently of that optional ref suffix.
    """
    for value in (run_id, attempt, artifact_id):
        positive(value)
    workflow_path = run.get("path")
    if not isinstance(workflow_path, str):
        raise ReleaseError("The originating release workflow path is missing.")
    workflow, separator, ref = workflow_path.partition("@")
    workflow_run = artifact.get("workflow_run")
    if (
        artifact.get("id") != int(artifact_id)
        or artifact.get("name") != f"release-{run_id}-{attempt}"
        or artifact.get("expired") is not False
        or not isinstance(workflow_run, dict)
        or workflow_run.get("id") != int(run_id)
        or run.get("id") != int(run_id)
        or run.get("event") != "release"
        or workflow != ".github/workflows/publish.yml"
        or (separator and not ref)
        or workflow_run.get("head_sha") != run.get("head_sha")
    ):
        raise ReleaseError(
            "Original retained release bundle is missing, expired or incorrectly selected."
        )


def verify_homebrew(
    evidence: Mapping[str, object],
    manifest: Mapping[str, object],
    manifest_sha256: str,
    artifact_id: str,
) -> None:
    """Require a passing Mac receipt bound to exact bundle, recipe and tool versions.

    The receipt embeds the exact tested local recipe, not an assertion that the
    shared tap was changed. Owner approval is enforced separately by environment.
    This verifies a receipt's consistency, not a cryptographic execution attestation.
    """
    version, _, build = _identity(manifest)
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ReleaseError("Missing canonical bundle file digests.")
    recipe = evidence.get("recipe")
    brew, python = evidence.get("homebrew_version"), evidence.get("python_version")
    build_number = (
        f"release.{build['date']}.{build['run_number']}.{build['run_attempt']}"
    )
    if (
        evidence.get("format") != "regshape-homebrew-v1"
        or evidence.get("result") != "passed"
        or evidence.get("platform") != "macos"
        or evidence.get("backend_succeeded") is not True
        or evidence.get("sdist_sha256") != files.get(f"regshape-{version}.tar.gz")
        or evidence.get("manifest_sha256") != manifest_sha256
        or evidence.get("run_id") != build["run_id"]
        or type(evidence.get("building_attempt")) is not int
        or evidence.get("building_attempt") != build["run_attempt"]
        or evidence.get("artifact_id") != positive(artifact_id)
        or not isinstance(recipe, str)
        or not recipe.strip()
        or evidence.get("recipe_sha256") != hashlib.sha256(recipe.encode()).hexdigest()
        or not isinstance(brew, str)
        or not re.fullmatch(r"Homebrew [0-9]+[^\r\n]*", brew)
        or not isinstance(python, str)
        or not re.fullmatch(r"Python 3\.[0-9]+\.[0-9]+", python)
        or evidence.get("version_output")
        != f"regshape {version} (build {build_number}, commit {build['source_commit']})"
    ):
        raise ReleaseError(
            "Missing, failed or mismatched local Homebrew bundle/recipe/tool-version evidence."
        )


def verify_approval_environment(
    environment: Mapping[str, object],
    owner: str,
    approvals: Mapping[str, object],
) -> None:
    """Require the publication environment's sole required reviewer to be the owner.

    The job using this check must itself declare environment: pypi. An unprotected
    environment, extra reviewers who could bypass the owner, or unavailable policy
    cannot substitute a receipt's self-declared approval for GitHub's approval gate.
    Approval history is run-scoped, not attempt-scoped. The caller must enforce
    first-attempt publication before using it, so an earlier attempt's approval
    cannot authorize an administrator-bypassed rerun.
    """
    rules = environment.get("protection_rules")
    if environment.get("name") != "pypi" or not isinstance(rules, list):
        raise ReleaseError("Cannot verify the pypi owner approval environment.")
    reviewers = [
        rule.get("reviewers")
        for rule in rules
        if isinstance(rule, dict) and rule.get("type") == "required_reviewers"
    ]
    if (
        len(reviewers) != 1
        or not isinstance(reviewers[0], list)
        or len(reviewers[0]) != 1
    ):
        raise ReleaseError(
            "Configure pypi with the repository owner as its sole required reviewer."
        )
    reviewer = reviewers[0][0]
    if (
        not isinstance(reviewer, dict)
        or reviewer.get("type") != "User"
        or not isinstance(reviewer.get("reviewer"), dict)
        or reviewer["reviewer"].get("login") != owner
    ):
        raise ReleaseError(
            "The pypi environment must require repository-owner approval."
        )
    reviews = approvals.get("reviews")
    environment_id = environment.get("id")
    if type(environment_id) is not int or not isinstance(reviews, list):
        raise ReleaseError("Cannot verify current-run publication approval history.")
    for review in reviews:
        if not isinstance(review, dict):
            continue
        user, environments = review.get("user"), review.get("environments")
        if (
            review.get("state") == "approved"
            and isinstance(user, dict)
            and user.get("login") == owner
            and isinstance(environments, list)
            and any(
                isinstance(item, dict)
                and item.get("id") == environment_id
                and item.get("name") == "pypi"
                for item in environments
            )
        ):
            return
    raise ReleaseError("No repository-owner approval for this run's pypi evidence.")


def prepare_publication(
    root: Path,
    bundle: Path,
    artifact: Mapping[str, object],
    run: Mapping[str, object],
    evidence: Mapping[str, object],
    environment: Mapping[str, object],
    approvals: Mapping[str, object],
    owner: str,
    tag: str,
    run_id: str,
    attempt: str,
    artifact_id: str,
    output: Path,
    publication_attempt: str | None,
) -> tuple[str, int]:
    """Recheck approval/retained identity, then PyPI immediately before staging upload.

    Only missing original files are copied to a new directory. A complete matching
    publication returns zero; all failures stop without rebuilding or uploading.
    Only attempt 1 of a fresh publication dispatch is allowed: approval history
    cannot distinguish reruns. This is separate from the retained bundle's
    building attempt. Verify the complete remote mapping again after upload.
    """
    if publication_attempt != "1":
        raise ReleaseError(
            "Publication requires GITHUB_RUN_ATTEMPT=1; "
            "retry with a fresh dispatch and fresh owner approval, never re-run jobs."
        )
    verify_artifact(artifact, run, run_id, attempt, artifact_id)
    manifest = read_bundle(bundle)
    version, manifest_tag, build = _identity(manifest)
    if (
        manifest_tag != tag
        or build["run_id"] != run_id
        or str(build["run_attempt"]) != attempt
        or build["run_number"] != run.get("run_number")
        or build["source_commit"] != run.get("head_sha")
        or _git(root, "rev-parse", "--verify", f"refs/tags/{manifest_tag}^{{commit}}")
        != build["source_commit"]
    ):
        raise ReleaseError(
            "Selected tag/run/attempt does not match the retained bundle identity."
        )
    verify_approval_environment(environment, owner, approvals)
    verify_homebrew(evidence, manifest, digest(bundle / _MANIFEST), artifact_id)
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ReleaseError("Missing bundle file mapping.")
    missing = missing_files(files, published_files(version))
    output.mkdir()
    for name in missing:
        shutil.copyfile(bundle / name, output / name)
        if digest(output / name) != files[name]:
            raise ReleaseError("Retained bytes changed while staging publication.")
    return version, len(missing)


def main() -> None:
    """Run explicit stages, printing validated command-file fields to stdout.

    The workflow owns redirection to GitHub command files. This tool never opens
    environment-supplied output paths. Diagnostics use stderr; errors exit nonzero.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    capture_parser = sub.add_parser("capture")
    capture_parser.add_argument("--tag", required=True)
    capture_parser.add_argument("--event-commit", required=True)
    capture_parser.add_argument("--output", type=Path, required=True)
    preflight = sub.add_parser("preflight")
    preflight.add_argument("--capture", type=Path, required=True)
    manifest_parser = sub.add_parser("manifest")
    manifest_parser.add_argument("--capture", type=Path, required=True)
    manifest_parser.add_argument("--bundle", type=Path, required=True)
    verify = sub.add_parser("verify-published")
    verify.add_argument("--bundle", type=Path, required=True)
    selection = sub.add_parser("selection")
    prepare = sub.add_parser("prepare")
    for command in (selection, prepare):
        command.add_argument("--run-id", required=True)
        command.add_argument("--attempt", required=True)
        command.add_argument("--artifact-id", required=True)
    prepare.add_argument("--tag", required=True)
    prepare.add_argument("--bundle", type=Path, required=True)
    prepare.add_argument("--artifact", type=Path, required=True)
    prepare.add_argument("--run", type=Path, required=True)
    prepare.add_argument("--evidence", type=Path, required=True)
    prepare.add_argument("--environment", type=Path, required=True)
    prepare.add_argument("--approvals", type=Path, required=True)
    prepare.add_argument("--owner", required=True)
    prepare.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.command == "capture":
            identity = capture(_ROOT, args.tag, args.event_commit, os.environ)
            _write(args.output, identity)
            _, _, build = _identity(identity)
            print(
                "REGSHAPE_BUILD_KIND=release\n"
                + "".join(
                    f"REGSHAPE_BUILD_{key.upper()}={value}\n"
                    for key, value in build.items()
                    if key
                    in ("date", "run_number", "run_attempt", "run_id", "source_commit")
                ),
                end="",
            )
        elif args.command == "preflight":
            version, _, _ = _identity(_json(_read(args.capture)))
            require_unpublished(published_files(version))
        elif args.command == "manifest":
            manifest = verify_distributions(args.bundle, _json(_read(args.capture)))
            _write(args.bundle / _MANIFEST, manifest)
            read_bundle(args.bundle)
        elif args.command == "selection":
            for value in (args.run_id, args.attempt, args.artifact_id):
                positive(value)
        elif args.command == "verify-published":
            verify_publication(args.bundle)
            print(
                "Verified complete PyPI filename/digest mapping matches the original bundle."
            )
        else:
            version, count = prepare_publication(
                _ROOT,
                args.bundle,
                _json(_read(args.artifact)),
                _json(_read(args.run)),
                _json(_read(args.evidence)),
                _json(_read(args.environment)),
                _json(_read(args.approvals)),
                args.owner,
                args.tag,
                args.run_id,
                args.attempt,
                args.artifact_id,
                args.output,
                os.environ.get("GITHUB_RUN_ATTEMPT"),
            )
            print(f"version={version}\nmissing_count={count}")
            print(
                f"Verified publication plan: {count} original files missing (zero is a verified no-op).",
                file=sys.stderr,
            )
    except (
        ValueError,
        OSError,
        KeyError,
        RecursionError,
        subprocess.SubprocessError,
        zipfile.BadZipFile,
        tarfile.TarError,
    ) as error:
        parser.exit(1, f"Release verification failed: {error}\n")


if __name__ == "__main__":
    main()
