# Guide: Install RegShape with Homebrew

<!-- doc-type: how-to -->

RegShape is distributed through a [Homebrew](https://brew.sh) tap so you can
install and update the CLI with a single command on macOS and Linux.

## Install

```bash
brew install toddysm/regshape/regshape
```

This automatically taps `toddysm/regshape` and installs the `regshape` formula.
You can also tap explicitly first:

```bash
brew tap toddysm/regshape
brew install regshape
```

Verify the installation:

```bash
regshape --help
```

For a formula containing the unreleased version-reporting capability, also run:

```bash
regshape --version
```

It reports the installed package version, originating build number and full
release commit offline. Development/unknown builds show `commit unavailable`.
An older published executable may reject `--version`; `--help` remains the
basic executable check, not proof of a particular version/build. See the
[exact output and errors](../library/version.md#root-command-output).

The [verified candidate example](version-reporting.md#verified-candidate-example)
was tested through an isolated hosted macOS formula, not installed from the
shared tap. It does not establish that the current public formula contains
reporting. The independently tracked verification obligations in
[#62](https://github.com/toddysm/regshape/issues/62) are complete; its
[command and native Homebrew evidence](https://github.com/toddysm/regshape/issues/62#issuecomment-7320649783)
does not establish current shared-tap contents or authorize publication.

## Upgrade

```bash
brew update
brew upgrade regshape
```

After a separately performed upgrade, run `regshape --version` if supported
and compare all identity fields with your separately obtained expected target.
The tap's formula update must already be merged. This is offline post-upgrade
inspection, not update discovery or a RegShape upgrade command. See the
[known-target comparison procedure](version-reporting.md#3-compare-after-a-separately-performed-known-target-upgrade).

## Uninstall

```bash
brew uninstall regshape
brew untap toddysm/regshape
```

## How it works

- The formula lives in the [toddysm/homebrew-regshape](https://github.com/toddysm/homebrew-regshape)
  tap repository.
- RegShape is installed into an isolated Python virtualenv with pinned
  dependency resources, so it does not interfere with your system Python.
- The release workflow first retains a candidate; it does not publish
  automatically. A matching native macOS Homebrew receipt and separate owner
  approval gate publication to the Python Package Index (PyPI). Successful
  publication/recovery then opens or updates the tap formula pull request.
  Once that PR is merged, `brew upgrade` can pick up the new version. See the
  [developer release procedure](../../CONTRIBUTING.md#releasing).
- A stamped release sdist preserves its originating build and full commit
  through the formula's source rebuild; the result is not a new Homebrew build
  number. Wheel, sdist and bottle bytes need not be identical.

## Troubleshooting

- **`Error: No available formula`** — run `brew update`, and ensure the tap is
  installed with `brew tap toddysm/regshape`.
- **Stale version after a release** — the formula bump PR in the tap may not be
  merged yet; check the [tap pull requests](https://github.com/toddysm/homebrew-regshape/pulls).
