<!-- Contributor guide for the RegShape documentation site. -->
# RegShape documentation site

## Site and publication

The [documentation site](https://toddysm.github.io/regshape/) publishes RegShape guides, command references, and library documentation using Astro.

Markdown sources are rendered in place from [docs/](../docs/) and selected [command specifications](../specs/cli/). The publication allowlist and sidebar ordering live in [src/navigation.mjs](src/navigation.mjs). Deployment and the single documentation version are configured in [src/site.config.mjs](src/site.config.mjs).

## Prerequisites and first run

Requires Node.js 26 and npm. From the repository root, enter the website directory (`website/`) and start the development site:

```sh
cd website/
npm run check:lockfile
npm ci
npm run dev
```

Open [http://localhost:4321/regshape/](http://localhost:4321/regshape/) to view the development site. Include the `docsVersion.path` segment when configured, for example [http://localhost:4321/regshape/0.2/](http://localhost:4321/regshape/0.2/).

## Preview and full validation

From the website directory, build and preview the production site:

```sh
npm run build
npm run preview
```

Open the URL printed by the preview server, including `/regshape/` and any configured version segment.

On Linux, after installing npm dependencies, install browser system dependencies before running browser tests:

```sh
npx playwright install --with-deps chromium
```

Run full validation before submitting changes:

```sh
npm run validate
```

This checks lockfile policy, reinstalls locked dependencies, checks Astro and TypeScript, runs unit tests, builds the site, checks built output, and runs browser tests.

| Command | Purpose |
| --- | --- |
| `npm run check` | Check Astro and TypeScript. |
| `npm run check:lockfile` | Check public-registry downloads and the integrity-pinned theme release. |
| `npm run fix:lockfile` | Rewrite recognized npm-mirror URLs without changing integrity hashes. |
| `npm run test:unit` | Run unit tests. |
| `npm run build` | Build the production site. |
| `npm run check:dist` | Check built pages, internal URLs, assets, and fragments. |
| `npm run preview` | Preview an existing production build. |
| `npm run test:e2e` | Install Chromium and run browser tests against an existing build. |
| `npm test` | Run unit tests, build, check output, and run browser tests. |
| `npm run validate` | Check lockfile policy, reinstall locked dependencies, and run the complete validation sequence. |

Playwright starts its own production preview at `http://localhost:4331/regshape/` by default. When `docsVersion.path` is configured, the preview includes that version segment, for example `http://localhost:4331/regshape/0.2/` or `http://localhost:4331/regshape/dev/`. Keep port 4331 available; it never reuses an existing server.

## Change a page

Find the page's source in [src/navigation.mjs](src/navigation.mjs), then edit that Markdown file. Do not edit generated production output.

Preview the change and run `npm run validate`. Links to missing repository files or headings fail `npm run build`, which names the source page. `npm run check:dist` checks the built output for broken internal URLs, missing assets, and invalid fragments.

## Add a page

1. Create the Markdown source in the appropriate documentation or command-specification directory.
2. Add its source, route, label, and section/group placement to [src/navigation.mjs](src/navigation.mjs), in the intended navigation order.
3. Update the approved page list and source/route expectations in [tests/unit/navigation.test.mjs](tests/unit/navigation.test.mjs). Update affected ordering and neighbour expectations too.
4. For a command-line interface (CLI) command page, also update `PAGE_COMMANDS` in [src/regshape/tests/test_cli_reference_pages.py](../src/regshape/tests/test_cli_reference_pages.py). Run the Python tests described in [CONTRIBUTING.md](../CONTRIBUTING.md#testing).
5. Add links from relevant published pages, preview the new page, and run `npm run validate`.

Creating a Markdown file alone does not publish it: unlisted repository files remain excluded. Fix broken internal links or fragments before merging; adding a navigation entry does not repair incorrect links automatically.

## Release a version

Update `docsVersion` in [src/site.config.mjs](src/site.config.mjs):

- `label`: the version described by the documentation.
- `released`: `true` only when that documented version has been released.
- `latestRelease`: the actual latest published package version.
- `path`: keep `''` for the main site, including on release or when changing the documented version, so URLs and the absolute links in [README.md](../README.md) stay unchanged. Publishing older versions under a path is planned in [#396](https://github.com/toddysm/regshape/issues/396).

Currently, the site documents unreleased `0.2`, with `released: false` and `latestRelease: '0.1.1'`. A new package release does not automatically mean the documentation's version has shipped. If the site moves on to another development version, update its label and keep `released: false`.

Update the site's **Get started** installation and example commands for the version they name. Verify those commands against that version, and clearly separate released examples from development-only commands and flags. Run full validation after changing version metadata or examples.

## Upgrade the theme

Compare the target theme release notes with those of the release currently pinned in [package.json](package.json) for compatibility changes and required consumer updates.

From the website directory, download the target release's tarball, then verify its provenance. Replace `<version>` with the target version before running:

```sh
gh release download site-theme-v<version> --repo toddysm/toddysm.github.io --pattern 'toddysm-site-theme-<version>.tgz'
gh attestation verify toddysm-site-theme-<version>.tgz --repo toddysm/toddysm.github.io --signer-workflow toddysm/toddysm.github.io/.github/workflows/release-theme.yml
```

Delete the tarball with `rm toddysm-site-theme-<version>.tgz` whether or not verification passes. If verification fails, stop and do not change [package.json](package.json).

Set `@toddysm/site-theme` in [package.json](package.json) to the target release's published tarball URL. In [scripts/lib/lockfile-registry.mjs](scripts/lib/lockfile-registry.mjs), set `THEME_URL` to that URL and `THEME_INTEGRITY` to the authoritative `sha512-...` value printed in the release notes' **Verify** section, not a value copied from npm's generated lockfile. Apply any required theme integration changes.

From the website directory, regenerate the lockfile and validate:

```sh
npm install
npm run fix:lockfile
npm run validate
```

`npm run check:lockfile`, included in validation, checks that the theme entry in [package-lock.json](package-lock.json) has the same URL and integrity as the policy pins. Investigate mismatches rather than changing the release-notes integrity pin to match npm's value.

The theme tarball is the only permitted non-registry package download; mirror repair does not modify its URL or integrity. Review and commit the dependency URL, npm-generated lockfile, and policy pins together. Do not hand-edit lockfile integrity values.

## Maintain the svgo overrides

The `svgo`-scoped overrides in [package.json](package.json) avoid vulnerable dependencies. `svgo` 4.1.0 requests `css-select` `^6` and `css-what` `^7`; `css-select` 6 requests affected `domutils` 3. Fixed versions are `css-what` `8.1.0` and `domutils` `4.1.0`. The overrides enforce `css-select` `^7.0.0`, `css-what` `^8.1.0`, and `domutils` `^4.1.0`.

Remove each override only when its upstream requests a compatible range excluding older versions: for `css-select`, `svgo` must require at least `7.0.0`; for `css-what`, `svgo` must require at least `8.1.0`; for `domutils`, the selected `css-select` must require at least `4.1.0`. A theme upgrade alone is not sufficient. After each removal, run `npm install`, `npm run fix:lockfile`, and `npm run validate` from the website directory, and review the regenerated lockfile. Restore the removed overrides if vulnerable versions return or validation fails.

## Deploy

The [Docs site workflow](../.github/workflows/docs-site.yml) validates matching changes without deploying and retains successfully built output for seven days.

The [Deploy docs site workflow](../.github/workflows/docs-site-deploy.yml) builds, checks, and publishes the site to GitHub Pages. A push to `main` deploys automatically **only when it changes a path matched by that workflow's `paths` filter**. Other pushes to `main` do not trigger deployment.

The repository's Pages source must be **GitHub Actions**. To deploy manually, use an authenticated GitHub command-line interface (`gh`) account with permission to dispatch workflows. From the repository root:

```sh
gh workflow run docs-site-deploy.yml --ref main
gh run list --workflow docs-site-deploy.yml --branch main --event workflow_dispatch --limit 5
```

If the newly dispatched run with event `workflow_dispatch` is not listed, wait a few seconds and rerun the list command above.

Take `<run-id>` from the list for the newly started `Deploy docs site` run on `main` and use that same ID throughout. To wait for completion:

```sh
gh run watch <run-id> --exit-status
```

For an already-finished run, inspect it instead:

```sh
gh run view <run-id>
```

For a failed run, inspect its logs:

```sh
gh run view <run-id> --log-failed
```

Confirm that both `build` and `deploy` succeeded, then open the [published site](https://toddysm.github.io/regshape/).

Manual runs on other branches build and check the site but **do not deploy**.

## Roll back

Open a pull request reverting the change that caused the problem. For a dependency rollback, revert the dependency URL, lockfile, and matching policy pins together.

Validate the revert and merge it into `main`. If no `Deploy docs site` run starts after the merge, follow the [manual deployment steps](#deploy). Confirm that both `build` and `deploy` succeeded and that the [published site](https://toddysm.github.io/regshape/) shows the reverted content.
