/** Verify the approved publication set, real sources, and section-local ordering. */

import { statSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  findBySource,
  listPages,
  neighbours,
  sections,
} from '../../src/navigation.mjs';
import { repoRoot } from '../../src/lib/paths.mjs';

const guideNames = [
  'homebrew-install',
  'version-reporting',
  'credential-setup',
  'artifact-pull',
  'select-artifact-platform',
  'artifact-components',
  'parallel-downloads',
  'create-oci-layout',
  'inspect-oci-layout',
  'docker-desktop-integration',
  'live-transfer-progress',
  'request-reports',
  'canonical-references',
  'artifact-options',
];

const libraryNames = [
  'auth',
  'ping',
  'manifests',
  'artifact-inspection',
  'components',
  'downloads',
  'layout-inspection',
  'transfer-progress',
  'validation-progress',
  'telemetry',
  'request-reports',
  'version',
];

describe('publication allowlist', () => {
  it('publishes exactly the approved sources in navigation order', () => {
    const expected = [
      ...guideNames.map((name) => `docs/guides/${name}.md`),
      'docs/library/README.md',
      ...libraryNames.map((name) => `docs/library/${name}.md`),
    ];
    expect(listPages().map((page) => page.source)).toEqual(expected);
  });

  it('uses existing files and unique source and route identifiers', () => {
    const pages = listPages();
    for (const page of pages) {
      expect(statSync(join(repoRoot(), page.source)).isFile(), page.source).toBe(true);
    }
    expect(new Set(pages.map((page) => page.source)).size).toBe(pages.length);
    expect(new Set(pages.map((page) => page.path)).size).toBe(pages.length);
    expect(pages.map((page) => page.path)).toEqual([
      ...guideNames.map((name) => `guides/${name}`),
      'library',
      ...libraryNames.map((name) => `library/${name}`),
    ]);
  });

  it.each([
    'docs/index.md',
    'docs/project-state.md',
    'docs/library/download-validation.md',
    'docs/library/validation-profiling.md',
    'docs/library/request-report-validation.md',
    'README.md',
  ])('does not publish excluded content: %s', (source) => {
    expect(findBySource(source)).toBeUndefined();
  });

  it('does not publish specification pages or a command-line section yet', () => {
    expect(listPages().some((page) => page.source.startsWith('specs/'))).toBe(false);
    expect(sections.some((section) => section.id === 'cli')).toBe(false);
  });

  it('distinguishes generated indexes from repository-backed overviews', () => {
    expect(sections.find((section) => section.id === 'guides')?.indexed).toBe(true);
    expect(sections.find((section) => section.id === 'library')?.indexed).toBe(false);
    expect(findBySource('docs/library/README.md')).toMatchObject({
      path: 'library',
      label: 'Overview',
      section: 'library',
      group: null,
    });
    expect(findBySource('docs/guides/homebrew-install.md')).toMatchObject({
      section: 'guides',
      group: 'Install and set up',
    });
  });
});

describe('neighbours', () => {
  it('crosses groups while staying within the section', () => {
    const result = neighbours('/guides/artifact-pull/');
    expect(result.previous?.path).toBe('guides/credential-setup');
    expect(result.next?.path).toBe('guides/select-artifact-platform');
  });

  it('does not cross from guides into the library', () => {
    expect(neighbours('guides/homebrew-install').previous).toBeUndefined();
    expect(neighbours('guides/artifact-options').next).toBeUndefined();
    expect(neighbours('library').previous).toBeUndefined();
    expect(neighbours('library').next?.path).toBe('library/auth');
    expect(neighbours('library/version').next).toBeUndefined();
  });

  it('has no neighbours for an unknown route', () => {
    expect(neighbours('not-published')).toEqual({
      previous: undefined,
      next: undefined,
    });
  });

  it('supports a future section with sources from multiple directories', () => {
    /** @type {import('../../src/navigation.mjs').Section} */
    const cli = {
      id: 'cli',
      label: 'Command line',
      path: 'cli',
      indexed: true,
      groups: [
        {
          label: 'Reference',
          pages: [
            { source: 'specs/cli/ping.md', path: 'cli/ping', label: 'Ping' },
            { source: 'docs/cli/auth.md', path: 'cli/auth', label: 'Authentication' },
          ],
        },
      ],
    };

    sections.push(cli);
    try {
      expect(findBySource('specs/cli/ping.md')?.section).toBe('cli');
      expect(findBySource('docs/cli/auth.md')?.group).toBe('Reference');
      expect(neighbours('cli/ping').previous).toBeUndefined();
      expect(neighbours('cli/ping').next?.source).toBe('docs/cli/auth.md');
      expect(neighbours('cli/auth').next).toBeUndefined();
    } finally {
      sections.splice(sections.indexOf(cli), 1);
    }
  });
});
