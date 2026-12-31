/** Verify deployment/version routes and cwd-independent repository discovery. */

import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { repoRoot, sitePath } from '../../src/lib/paths.mjs';

describe('sitePath', () => {
  it.each([
    ['', '', '/regshape/'],
    ['guides/artifact-pull', '', '/regshape/guides/artifact-pull/'],
    ['/guides/artifact-pull/', '', '/regshape/guides/artifact-pull/'],
    ['guides/artifact-pull', '0.2', '/regshape/0.2/guides/artifact-pull/'],
    ['library', 'dev', '/regshape/dev/library/'],
    ['', 'dev', '/regshape/dev/'],
  ])('builds %s with version %s', (page, version, expected) => {
    expect(sitePath(page, { path: version })).toBe(expected);
  });

  it('uses the current unversioned documentation route by default', () => {
    expect(sitePath('library/auth')).toBe('/regshape/library/auth/');
  });

  it('encodes individual route segments', () => {
    expect(sitePath('guides/a name')).toBe('/regshape/guides/a%20name/');
  });

  it.each([
    '../escape',
    'guides/../escape',
    './guides',
    'guides\\escape',
    'guides?query=1',
    'guides#heading',
    'guides/\u0000',
  ])('rejects an unsafe page route: %s', (page) => {
    expect(() => sitePath(page)).toThrow(TypeError);
  });

  it('rejects traversal in the version prefix', () => {
    expect(() => sitePath('library', { path: '../dev' })).toThrow(TypeError);
  });
});

describe('repoRoot', () => {
  it('locates the repository from the module rather than the runner directory', () => {
    const expected = resolve(fileURLToPath(new URL('../../../', import.meta.url)));
    expect(repoRoot()).toBe(expected);
  });
});
