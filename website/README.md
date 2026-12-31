<!-- Local development and validation instructions for the documentation site. -->
# RegShape documentation site

Requires Node.js 26 and npm. From the repository root, run:

```sh
cd website
npm run check:lockfile
npm ci
npm run dev
```

Open [http://localhost:4321/regshape/](http://localhost:4321/regshape/) to view the development site (include the `docsVersion.path` segment when configured, for example [http://localhost:4321/regshape/0.2/](http://localhost:4321/regshape/0.2/)).

Documentation content lives in [docs/](../docs/) and is rendered in place. The publication allowlist and sidebar ordering live in [src/navigation.mjs](src/navigation.mjs); unlisted repository files are not published. Deployment and the single documentation version are configured in [src/site.config.mjs](src/site.config.mjs).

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

Playwright starts its own production preview at `http://localhost:4331/regshape/` by default. When `docsVersion.path` is configured, the preview includes that version segment, for example `http://localhost:4331/regshape/0.2/` or `http://localhost:4331/regshape/dev/`. Keep port 4331 available; it never reuses an existing server. On Linux, install browser system dependencies first with `npx playwright install --with-deps chromium`.

The theme tarball is the only permitted non-registry package download. Mirror repair does not modify its URL or integrity. Commit dependency changes with an npm-generated lockfile.

The [Docs site workflow](../.github/workflows/docs-site.yml) validates changes and retains successfully built output for seven days; the [Deploy docs site workflow](../.github/workflows/docs-site-deploy.yml) publishes checked output to GitHub Pages at `/regshape/` on matching pushes to `main` or manual runs on `main`. Deployment requires the Pages source to be **GitHub Actions**; manual runs on other branches build and check without deploying.
