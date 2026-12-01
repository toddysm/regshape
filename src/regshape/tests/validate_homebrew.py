"""Validate a committed candidate with native Homebrew on an isolated CI runner.

The pinned tap recipe is unchanged except for its temporary class/name and
candidate URL/checksum. Receipts and archives are validation-only: they cannot
authorize publication. Linux fallback results never assert macOS compatibility.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from types import FrameType, ModuleType
from typing import NoReturn

from setuptools.config.pyprojecttoml import read_configuration

from regshape.tests.test_build_backend import _assert_offline_identity, _environment

_ROOT = Path(__file__).resolve().parents[3]
_TAP_REVISION = "61420dee3d0633d39e4e3acb81e7dddba2cbff33"
_RECIPE_URL = (
    "https://raw.githubusercontent.com/toddysm/homebrew-regshape/"
    f"{_TAP_REVISION}/Formula/regshape.rb"
)


def _release_tool() -> ModuleType:
    """Load the existing archive/receipt verifier without duplicating its rules."""
    spec = importlib.util.spec_from_file_location(
        "homebrew_release_verifier", _ROOT / ".github/scripts/release.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candidate_recipe(original: str, sdist: Path, digest: str) -> str:
    """Replace only the original formula class and top-level source URL/checksum.

    Reject unexpected recipe structure instead of silently testing different
    dependencies or an unchanged published package.
    """
    recipe, classes = re.subn(
        r"^class Regshape < Formula$",
        "class RegshapeValidation < Formula",
        original,
        flags=re.MULTILINE,
    )
    recipe, urls = re.subn(
        r'^  url "[^"]+"$', f'  url "{sdist.as_uri()}"', recipe, flags=re.MULTILINE
    )
    recipe, hashes = re.subn(
        r'^  sha256 "[^"]+"$', f'  sha256 "{digest}"', recipe, flags=re.MULTILINE
    )
    if (classes, urls, hashes) != (1, 1, 1):
        raise ValueError("Expected exactly one formula class, source URL and checksum.")
    return recipe


def _command(
    arguments: list[str],
    output: Path,
    name: str,
    environment: dict[str, str],
    *,
    timeout: int = 600,
) -> str:
    """Run a bounded command; kill its owned process group before timeout cleanup.

    A fresh session isolates the command and its pip/build descendants from the
    driver. Both command and overall deadlines terminate that entire group.
    """
    log = output / f"{name}.log"
    with log.open("x", encoding="utf-8") as stream:
        with subprocess.Popen(
            arguments,
            cwd=_ROOT,
            env=environment,
            text=True,
            stdout=stream,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        ) as process:
            try:
                status = process.wait(timeout=timeout)
            except (subprocess.TimeoutExpired, TimeoutError):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    print(f"{name}: command group exited before timeout termination.")
                process.wait(timeout=30)
                raise
            if status:
                raise subprocess.CalledProcessError(status, arguments)
    print(f"{name}: passed", flush=True)
    return log.read_text(encoding="utf-8").strip()


def _timeout(signum: int, frame: FrameType | None) -> NoReturn:
    """Interrupt validation before runner cancellation can prevent evidence cleanup."""
    raise TimeoutError("Native Homebrew validation exceeded its 20-minute budget.")


def validate(output: Path) -> dict[str, object]:
    """Build and natively install one candidate; retain failed evidence on errors.

    The output directory must not exist. Real GitHub run identifiers label the
    test build, but its synthetic artifact identifier is not release authority.
    Temporary formula cleanup is checked; any command/assertion failure fails
    the job and leaves a failed receipt alongside its diagnostic logs.
    A 20-minute overall deadline leaves separate bounded time for cleanup and
    artifact upload; the runner's longer deadline is not the cleanup mechanism.
    """
    if sys.platform not in ("darwin", "linux"):
        raise ValueError("Native Homebrew validation requires macOS or Linux.")
    output.mkdir(parents=True)
    release = _release_tool()
    run_id = release.positive(os.environ.get("GITHUB_RUN_ID"))
    attempt = release.positive(os.environ.get("GITHUB_RUN_ATTEMPT"))
    number = release.positive(os.environ.get("GITHUB_RUN_NUMBER"))
    environment = _environment(
        HOMEBREW_NO_AUTO_UPDATE="1",
        HOMEBREW_NO_INSTALL_CLEANUP="1",
        HOMEBREW_NO_ANALYTICS="1",
        HOMEBREW_DEVELOPER="1",
    )
    tap = f"regshape-validation/run{run_id}attempt{attempt}"
    formula = f"{tap}/regshape-validation"
    receipt: dict[str, object] = {
        "format": "regshape-homebrew-v1",
        "result": "failed",
        "platform": "macos" if sys.platform == "darwin" else "linux",
        "backend_succeeded": False,
        "run_id": run_id,
        "building_attempt": int(attempt),
        "artifact_id": "1",
        "validation_only": True,
        "original_tap_revision": _TAP_REVISION,
        "publication_approval": "Not requested or granted; validation-only candidate.",
    }
    tapped = installed = validated = cleaned = False
    previous_handler = signal.signal(signal.SIGALRM, _timeout)
    signal.alarm(20 * 60)
    try:
        head = _command(["git", "rev-parse", "HEAD"], output, "head", environment)
        _command(["git", "diff", "--exit-code", "HEAD"], output, "clean", environment)
        build = {
            "schema_version": 1,
            "kind": "release",
            "date": datetime.now(timezone.utc).strftime("%Y%m%d"),
            "run_number": int(number),
            "run_attempt": int(attempt),
            "run_id": run_id,
            "source_commit": head,
        }
        inputs = {
            **environment,
            "REGSHAPE_BUILD_KIND": "release",
            **{
                f"REGSHAPE_BUILD_{key.upper()}": str(value)
                for key, value in build.items()
                if key not in ("schema_version", "kind")
            },
        }
        version = str(
            read_configuration(str(_ROOT / "pyproject.toml"), expand=False)["project"][
                "version"
            ]
        )
        bundle = output / "canonical"
        _command(
            [sys.executable, "-m", "build", "--outdir", str(bundle)],
            output,
            "build",
            inputs,
        )
        manifest = release.verify_distributions(
            bundle, {"version": version, "tag": f"v{version}", "build": build}
        )
        release._write(bundle / "publication.json", manifest)
        sdist = bundle / f"regshape-{version}.tar.gz"
        receipt.update(
            delivery_commit=head,
            sdist_sha256=release.digest(sdist),
            manifest_sha256=release.digest(bundle / "publication.json"),
        )
        with urllib.request.urlopen(_RECIPE_URL, timeout=60) as response:
            original = response.read(128 * 1024 + 1)
        if len(original) > 128 * 1024:
            raise ValueError("Tap recipe exceeds 128 KiB.")
        (output / "original-recipe.rb").write_bytes(original)
        recipe = _candidate_recipe(original.decode(), sdist, release.digest(sdist))
        (output / "tested-recipe.rb").write_text(recipe, encoding="utf-8")
        receipt.update(
            recipe=recipe,
            recipe_sha256=hashlib.sha256(recipe.encode()).hexdigest(),
            original_recipe_sha256=hashlib.sha256(original).hexdigest(),
        )
        brew_root = Path(
            _command(["brew", "--repository"], output, "brew-root", environment)
        )
        formula_path = (
            brew_root
            / "Library/Taps"
            / tap.replace("/", "/homebrew-")
            / "Formula/regshape-validation.rb"
        )
        if formula_path.parent.parent.exists():
            raise ValueError("Refusing to take over an existing validation tap.")
        _command(["brew", "tap-new", "--no-git", tap], output, "tap-new", environment)
        tapped = True
        formula_path.write_text(recipe, encoding="utf-8")
        _command(
            [
                "brew",
                "install",
                "--formula",
                "--build-from-source",
                "--skip-link",
                "--verbose",
                formula,
            ],
            output,
            "brew-install",
            environment,
        )
        installed = True
        log = (output / "brew-install.log").read_text(encoding="utf-8")
        assert "Building wheel for regshape (pyproject.toml)" in log
        assert "Successfully built regshape" in log
        receipt["backend_succeeded"] = True
        prefix = Path(
            _command(["brew", "--prefix", formula], output, "prefix", environment)
        )
        python = prefix / "libexec/bin/python"
        receipt.update(
            homebrew_version=_command(
                ["brew", "--version"], output, "brew-version", environment
            ).splitlines()[0],
            python_version=_command(
                [str(python), "--version"], output, "python-version", environment
            ),
        )
        _command(["brew", "test", "--force", formula], output, "brew-test", environment)
        click_version = _command(
            [
                str(python),
                "-c",
                "from importlib.metadata import version; print(version('click'))",
            ],
            output,
            "click-version",
            environment,
        )
        runtime = output / "runtime"
        runtime.mkdir()
        line = _assert_offline_identity(
            python,
            prefix / "bin/regshape",
            runtime,
            build,
            version,
            click_version=click_version,
        )
        assert release.read_bundle(bundle) == manifest
        assert formula_path.read_text(encoding="utf-8") == recipe
        receipt.update(
            version_output=line,
            release_gate_compatible=sys.platform == "darwin",
        )
        if sys.platform == "darwin":
            release.verify_homebrew(
                {**receipt, "result": "passed"},
                manifest,
                receipt["manifest_sha256"],
                "1",
            )
        validated = True
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous_handler)
        try:
            try:
                if installed:
                    _command(
                        ["brew", "uninstall", "--formula", formula],
                        output,
                        "uninstall",
                        environment,
                        timeout=120,
                    )
            finally:
                if tapped:
                    _command(
                        ["brew", "untap", tap],
                        output,
                        "untap",
                        environment,
                        timeout=120,
                    )
            cleaned = True
        finally:
            receipt["result"] = "passed" if validated and cleaned else "failed"
            receipt["cleanup_succeeded"] = cleaned
            release._write(output / "receipt.json", receipt)
    return receipt


def main() -> None:
    """Run the hosted-only validation and print its nonpublication receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    arguments = parser.parse_args()
    print(json.dumps(validate(arguments.output.resolve()), indent=2))


if __name__ == "__main__":
    main()
