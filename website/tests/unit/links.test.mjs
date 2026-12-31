/** Verify repository link resolution and cache-independent link/image/file validation. */

import {
  mkdirSync,
  mkdtempSync,
  rmSync,
  symlinkSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { checkPages, LinkError, resolveLink } from '../../src/lib/links.mjs';
import { repositoryFiles } from '../../src/lib/repository-files.mjs';
import { listPages } from '../../src/navigation.mjs';

/** @type {string} */
let root;
/** @type {string[]} */
const fixtureRoots = [];

/** @type {import('../../src/navigation.mjs').Page[]} */
const published = [
  { source: 'docs/guides/start.md', path: 'guides/start', label: 'Start' },
  { source: 'docs/guides/next.md', path: 'guides/next', label: 'Next' },
  { source: 'docs/library/README.md', path: 'library', label: 'Overview' },
];

/**
 * Write a fixture file inside this test's repository.
 * @param {string} source Repository-relative fixture filename.
 * @param {string} content UTF-8 fixture content.
 * @returns {void} Filesystem errors propagate.
 */
function writeFixture(source, content) {
  const target = join(root, source);
  mkdirSync(dirname(target), { recursive: true });
  writeFileSync(target, content);
}

/**
 * Resolve a fixture link using a deliberately small publication allowlist.
 * @param {string} href Authored link.
 * @param {string} [source] Linking fixture page.
 * @returns {string} Resolved URL.
 * @throws {LinkError} For invalid fixture links.
 */
function resolveFixture(href, source = 'docs/guides/start.md') {
  return resolveLink({ source, href, root, pages: published });
}

beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), 'regshape-links-'));
  fixtureRoots.push(root);
  for (const source of Object.values(repositoryFiles)) {
    writeFixture(source, '# Repository file\n');
  }
  for (const page of listPages()) {
    writeFixture(page.source, '# Page\n\n## Details\n');
  }
  writeFixture(
    'docs/guides/start.md',
    '# Start\n\n## Overview\n\n## Overview\n\n## Café\n',
  );
  writeFixture('docs/guides/next.md', '# Next\n\n## Install\n\n## Install\n');
  writeFixture('docs/library/README.md', '# Library\n\n## Usage\n');
  writeFixture('docs/index.md', '# RegShape\n\n## Introduction\n');
  writeFixture(
    'specs/guide.md',
    '# Specification\n\n<a id="explicit-anchor"></a>\n\n## Requirements\n',
  );
  writeFixture('src/main.py', 'print("example")\n');
  writeFixture('assets/diagram one.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>');
});

afterEach(() => {
  for (const directory of fixtureRoots.splice(0)) {
    rmSync(directory, { recursive: true, force: true });
  }
});

describe('resolveLink', () => {
  it.each([
    ['next.md#install', '/regshape/guides/next/#install'],
    ['next.md#install-1', '/regshape/guides/next/#install-1'],
    ['next.md?view=plain#install', '/regshape/guides/next/?view=plain#install'],
    ['../library/README.md#usage', '/regshape/library/#usage'],
    ['../index.md', '/regshape/'],
    ['../index.md#regshape-overview', '/regshape/#regshape-overview'],
    ['../index.md#guides-and-references', '/regshape/#guides-and-references'],
    ['../index.md#break-mode', '/regshape/#break-mode'],
    ['#overview', '/regshape/guides/start/#overview'],
    ['#overview-1', '/regshape/guides/start/#overview-1'],
    ['#caf%C3%A9', '/regshape/guides/start/#caf%C3%A9'],
    ['?view=plain#overview', '/regshape/guides/start/?view=plain#overview'],
    ['', '/regshape/guides/start/'],
    ['next.md#', '/regshape/guides/next/#'],
  ])('maps published Markdown: %s', (href, expected) => {
    expect(resolveFixture(href)).toBe(expected);
  });

  it.each([
    [
      '../../specs/guide.md#explicit-anchor',
      'https://github.com/toddysm/regshape/blob/main/specs/guide.md#explicit-anchor',
    ],
    [
      '../../specs/guide.md#requirements',
      'https://github.com/toddysm/regshape/blob/main/specs/guide.md#requirements',
    ],
    [
      '../../src/main.py#L10-L12',
      'https://github.com/toddysm/regshape/blob/main/src/main.py#L10-L12',
    ],
    [
      '../../src/',
      'https://github.com/toddysm/regshape/tree/main/src',
    ],
    [
      '../../assets/diagram%20one.svg#view',
      'https://github.com/toddysm/regshape/blob/main/assets/diagram%20one.svg#view',
    ],
    ['../../', 'https://github.com/toddysm/regshape/tree/main'],
  ])('maps other repository targets to GitHub: %s', (href, expected) => {
    expect(resolveFixture(href)).toBe(expected);
  });

  it.each([
    'https://example.com/missing.md#missing',
    'http://example.com/path',
    '//example.com/path',
    'mailto:maintainer@example.com',
    'tel:+12025550123',
  ])('leaves external URLs unchanged: %s', (href) => {
    expect(resolveFixture(href)).toBe(href);
  });

  it.each([
    ['missing.md', 'target does not exist'],
    ['next.md/child.md', 'target does not exist'],
    ['../../../outside.md', 'outside the repository'],
    ['%2e%2e/%2e%2e/%2e%2e/outside.md', 'outside the repository'],
    ['/outside.md', 'outside the repository'],
    ['next.md#absent', 'no heading or explicit id'],
    ['next.md#install-2', 'no heading or explicit id'],
    ['#absent', 'no heading or explicit id'],
    ['../index.md#absent', 'home page has no heading or explicit id'],
    ['../../specs/guide.md#absent', 'no heading or explicit id'],
    ['bad%ZZ.md', 'invalid percent-encoded path'],
    ['next.md#bad%ZZ', 'invalid percent-encoded fragment'],
    ['../../assets/diagram%5Cone.svg', 'backslash or control character'],
    ['next.md%00', 'backslash or control character'],
  ])('rejects %s with source, link, and reason', (href, reason) => {
    expect(() => resolveFixture(href)).toThrow(LinkError);
    expect(() => resolveFixture(href)).toThrow('docs/guides/start.md');
    expect(() => resolveFixture(href)).toThrow(JSON.stringify(href));
    expect(() => resolveFixture(href)).toThrow(reason);
  });

  it('rejects a source outside the repository', () => {
    expect(() => resolveFixture('next.md', '../outside.md')).toThrow(
      'source is outside the repository',
    );
  });

  it('rejects an existing symlink that escapes the repository', () => {
    const outside = mkdtempSync(join(tmpdir(), 'regshape-links-external-'));
    fixtureRoots.push(outside);
    writeFileSync(join(outside, 'private.md'), '# Private\n');
    symlinkSync(
      join(outside, 'private.md'),
      join(root, 'docs/guides/linked.md'),
    );

    expect(() => resolveFixture('linked.md')).toThrow(
      'target symlink points outside the repository',
    );
  });
});

describe('checkPages', () => {
  it('aggregates broken links, missing anchors, and invalid relative images', () => {
    writeFixture(
      'docs/guides/homebrew-install.md',
      [
        '# Homebrew',
        '',
        '[Valid](artifact-pull.md#details)',
        '',
        '[Missing](missing.md)',
        '',
        '[Missing heading](artifact-pull.md#absent)',
        '',
        '![Missing image](missing.png)',
        '',
        '![Directory image](../../assets/)',
        '',
        '![External image](https://example.com/missing.png)',
      ].join('\n'),
    );

    const problems = checkPages(root);
    expect(problems).toHaveLength(4);
    expect(problems.every((problem) =>
      problem.includes('docs/guides/homebrew-install.md'),
    )).toBe(true);
    expect(problems.join('\n')).toContain('link "missing.md": target does not exist');
    expect(problems.join('\n')).toContain('link "artifact-pull.md#absent"');
    expect(problems.join('\n')).toContain('link "missing.png": target does not exist');
    expect(problems.join('\n')).toContain(
      'link "../../assets/": image target is not a file',
    );
  });

  it('validates home fragments against rendered ids and names the linking source', () => {
    writeFixture(
      'docs/guides/homebrew-install.md',
      [
        '# Homebrew',
        '',
        '[Home](../index.md#regshape-overview)',
        '',
        '[Unpublished heading](../index.md#introduction)',
      ].join('\n'),
    );

    expect(checkPages(root)).toEqual([
      'docs/guides/homebrew-install.md: link "../index.md#introduction": home page has no heading or explicit id "introduction"',
    ]);
  });

  it('accepts existing images and ignores fenced examples and external images', () => {
    writeFixture(
      'docs/guides/homebrew-install.md',
      [
        '# Homebrew',
        '',
        '[Valid](artifact-pull.md#details)',
        '',
        '![Local](../../assets/diagram%20one.svg#icon)',
        '',
        '![Remote](https://example.com/missing.png)',
        '',
        '![Data](data:image/svg+xml;base64,PHN2Zy8+)',
        '',
        '```markdown',
        '[Missing](missing.md)',
        '![Missing](missing.png)',
        '```',
      ].join('\n'),
    );

    expect(checkPages(root)).toEqual([]);
  });

  it('detects changed target headings on every invocation', () => {
    writeFixture(
      'docs/guides/homebrew-install.md',
      '# Homebrew\n\n[Target](artifact-pull.md#details)\n',
    );
    expect(checkPages(root)).toEqual([]);

    writeFixture('docs/guides/artifact-pull.md', '# Pull\n\n## Renamed\n');
    expect(checkPages(root)).toEqual([
      expect.stringContaining('link "artifact-pull.md#details"'),
    ]);
  });

  it.each(Object.values(repositoryFiles))(
    'reports a missing page-linked repository file: %s',
    (source) => {
      unlinkSync(join(root, source));
      expect(checkPages(root)).toContain(
        `Repository file ${JSON.stringify(source)}: target does not exist`,
      );
    },
  );

  it('rejects a directory in place of a page-linked repository file', () => {
    unlinkSync(join(root, repositoryFiles.license));
    mkdirSync(join(root, repositoryFiles.license));

    expect(checkPages(root)).toEqual([
      'Repository file "LICENSE": target is not a file',
    ]);
  });

  it('reports a missing published source rather than silently skipping it', () => {
    unlinkSync(join(root, 'docs/library/version.md'));
    expect(checkPages(root)).toEqual([
      expect.stringContaining('docs/library/version.md'),
    ]);
  });

  it('rejects relative images outside the repository', () => {
    writeFixture(
      'docs/guides/homebrew-install.md',
      '# Homebrew\n\n![Outside](../../../outside.png)\n',
    );
    expect(checkPages(root)).toEqual([
      expect.stringContaining(
        'link "../../../outside.png": target is outside the repository',
      ),
    ]);
  });
});
