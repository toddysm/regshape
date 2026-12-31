/** The publication allowlist and ordering shared by routes, navigation, and checks. */

/**
 * A repository-backed page with a logical, unversioned site path.
 * @typedef {object} Page
 * @property {string} source Repository-relative Markdown filename.
 * @property {string} path Route without deployment base or version.
 * @property {string} label Short navigation label.
 */

/**
 * An ordered sidebar group.
 * @typedef {object} Group
 * @property {string} label Group heading.
 * @property {Page[]} pages Ordered pages in the group.
 */

/**
 * A documentation section with a generated index or repository-backed overview.
 * @typedef {object} Section
 * @property {string} id Stable section identifier.
 * @property {string} label Section navigation label.
 * @property {string} path Section's logical index route.
 * @property {boolean} indexed Whether to generate a section index.
 * @property {Page} [overview] Repository-backed overview, ordered before groups.
 * @property {Group[]} groups Ordered sidebar groups.
 */

/**
 * A published page with flattened navigation context.
 * @typedef {Page & {section: string, group: string | null}} ListedPage
 */

/** @type {Section[]} */
export const sections = [
  {
    id: 'guides',
    label: 'Guides',
    path: 'guides',
    indexed: true,
    groups: [
      {
        label: 'Install and set up',
        pages: [
          {
            source: 'docs/guides/homebrew-install.md',
            path: 'guides/homebrew-install',
            label: 'Homebrew',
          },
          {
            source: 'docs/guides/version-reporting.md',
            path: 'guides/version-reporting',
            label: 'Check the version',
          },
          {
            source: 'docs/guides/credential-setup.md',
            path: 'guides/credential-setup',
            label: 'Registry credentials',
          },
        ],
      },
      {
        label: 'Download artifacts',
        pages: [
          {
            source: 'docs/guides/artifact-pull.md',
            path: 'guides/artifact-pull',
            label: 'Pull artifacts',
          },
          {
            source: 'docs/guides/select-artifact-platform.md',
            path: 'guides/select-artifact-platform',
            label: 'Select a platform',
          },
          {
            source: 'docs/guides/artifact-components.md',
            path: 'guides/artifact-components',
            label: 'Artifact components',
          },
          {
            source: 'docs/guides/parallel-downloads.md',
            path: 'guides/parallel-downloads',
            label: 'Parallel downloads',
          },
        ],
      },
      {
        label: 'OCI layouts',
        pages: [
          {
            source: 'docs/guides/create-oci-layout.md',
            path: 'guides/create-oci-layout',
            label: 'Create an OCI layout',
          },
          {
            source: 'docs/guides/inspect-oci-layout.md',
            path: 'guides/inspect-oci-layout',
            label: 'Inspect an OCI layout',
          },
          {
            source: 'docs/guides/docker-desktop-integration.md',
            path: 'guides/docker-desktop-integration',
            label: 'Docker Desktop',
          },
        ],
      },
      {
        label: 'Monitor and diagnose',
        pages: [
          {
            source: 'docs/guides/live-transfer-progress.md',
            path: 'guides/live-transfer-progress',
            label: 'Live transfer progress',
          },
          {
            source: 'docs/guides/request-reports.md',
            path: 'guides/request-reports',
            label: 'Request reports',
          },
        ],
      },
      {
        label: 'Migrate to 0.2',
        pages: [
          {
            source: 'docs/guides/canonical-references.md',
            path: 'guides/canonical-references',
            label: 'Canonical references',
          },
          {
            source: 'docs/guides/artifact-options.md',
            path: 'guides/artifact-options',
            label: 'Artifact options',
          },
        ],
      },
    ],
  },
  {
    id: 'cli',
    label: 'CLI',
    path: 'cli',
    indexed: true,
    groups: [
      {
        label: 'Artifacts',
        pages: [
          {
            source: 'specs/cli/artifact.md',
            path: 'cli/artifact',
            label: 'artifact',
          },
          {
            source: 'specs/cli/manifest.md',
            path: 'cli/manifest',
            label: 'manifest',
          },
          {
            source: 'specs/cli/components.md',
            path: 'cli/components',
            label: 'config and layer',
          },
          {
            source: 'specs/cli/blob.md',
            path: 'cli/blob',
            label: 'blob',
          },
          {
            source: 'specs/cli/tag.md',
            path: 'cli/tag',
            label: 'tag',
          },
          {
            source: 'specs/cli/referrer.md',
            path: 'cli/referrer',
            label: 'referrer',
          },
        ],
      },
      {
        label: 'Registry',
        pages: [
          {
            source: 'specs/cli/auth.md',
            path: 'cli/auth',
            label: 'auth',
          },
          {
            source: 'specs/cli/catalog.md',
            path: 'cli/catalog',
            label: 'catalog',
          },
          {
            source: 'specs/cli/ping.md',
            path: 'cli/ping',
            label: 'ping',
          },
        ],
      },
      {
        label: 'Local layouts',
        pages: [
          {
            source: 'specs/cli/layout.md',
            path: 'cli/layout',
            label: 'layout',
          },
          {
            source: 'specs/cli/layout-push.md',
            path: 'cli/layout-push',
            label: 'layout push',
          },
        ],
      },
      {
        label: 'Shared options',
        pages: [
          {
            source: 'docs/cli/request-reports.md',
            path: 'cli/request-reports',
            label: 'Request reports',
          },
        ],
      },
    ],
  },
  {
    id: 'library',
    label: 'Python library',
    path: 'library',
    indexed: false,
    overview: {
      source: 'docs/library/README.md',
      path: 'library',
      label: 'Overview',
    },
    groups: [
      {
        label: 'Registry access',
        pages: [
          {
            source: 'docs/library/auth.md',
            path: 'library/auth',
            label: 'Authentication',
          },
          {
            source: 'docs/library/ping.md',
            path: 'library/ping',
            label: 'Ping',
          },
          {
            source: 'docs/library/manifests.md',
            path: 'library/manifests',
            label: 'Manifests',
          },
        ],
      },
      {
        label: 'Artifacts and layouts',
        pages: [
          {
            source: 'docs/library/artifact-inspection.md',
            path: 'library/artifact-inspection',
            label: 'Artifact inspection',
          },
          {
            source: 'docs/library/components.md',
            path: 'library/components',
            label: 'Components',
          },
          {
            source: 'docs/library/downloads.md',
            path: 'library/downloads',
            label: 'Downloads',
          },
          {
            source: 'docs/library/layout-inspection.md',
            path: 'library/layout-inspection',
            label: 'Layout inspection',
          },
        ],
      },
      {
        label: 'Progress and diagnostics',
        pages: [
          {
            source: 'docs/library/transfer-progress.md',
            path: 'library/transfer-progress',
            label: 'Transfer progress',
          },
          {
            source: 'docs/library/validation-progress.md',
            path: 'library/validation-progress',
            label: 'Validation progress',
          },
          {
            source: 'docs/library/telemetry.md',
            path: 'library/telemetry',
            label: 'Telemetry',
          },
          {
            source: 'docs/library/request-reports.md',
            path: 'library/request-reports',
            label: 'Request reports',
          },
        ],
      },
      {
        label: 'Package',
        pages: [
          {
            source: 'docs/library/version.md',
            path: 'library/version',
            label: 'Version',
          },
        ],
      },
    ],
  },
];

/**
 * Flatten the publication allowlist in section, overview, and group order.
 * @returns {ListedPage[]} Fresh page records; overview group labels are null.
 */
export function listPages() {
  return sections.flatMap((section) => [
    ...(section.overview
      ? [{ ...section.overview, section: section.id, group: null }]
      : []),
    ...section.groups.flatMap((group) =>
      group.pages.map((page) => ({
        ...page,
        section: section.id,
        group: group.label,
      })),
    ),
  ]);
}

/**
 * Look up an exact repository-relative Markdown filename.
 * @param {string} source Repository-relative source.
 * @returns {ListedPage | undefined} Published page, or undefined if excluded.
 */
export function findBySource(source) {
  return listPages().find((page) => page.source === source);
}

/**
 * Find adjacent published pages without crossing section boundaries.
 * @param {string} path Logical route, optionally surrounded by slashes.
 * @returns {{previous: ListedPage | undefined, next: ListedPage | undefined}}
 * Adjacent pages; unknown routes and section boundaries have undefined entries.
 */
export function neighbours(path) {
  const normalized = path.replace(/^\/+|\/+$/g, '');
  const pages = listPages();
  const current = pages.find((page) => page.path === normalized);

  if (!current) return { previous: undefined, next: undefined };

  const withinSection = pages.filter((page) => page.section === current.section);
  const index = withinSection.findIndex((page) => page.path === normalized);
  return {
    previous: withinSection[index - 1],
    next: withinSection[index + 1],
  };
}
