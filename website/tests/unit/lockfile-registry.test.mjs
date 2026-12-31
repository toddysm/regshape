/** Exercise public-registry enforcement, conservative mirror repair, and theme pins. */

import { describe, expect, it } from 'vitest';
import {
  checkLockfile,
  fixLockfile,
  NPM_REGISTRY,
  THEME_INTEGRITY,
  THEME_URL,
} from '../../scripts/lib/lockfile-registry.mjs';

describe('checkLockfile', () => {
  it('accepts public downloads, workspace links, bundled metadata, and the pinned theme', () => {
    const lock = {
      packages: {
        '': { name: 'regshape-docs' },
        'node_modules/astro': {
          resolved: `${NPM_REGISTRY}astro/-/astro-7.5.3.tgz`,
          integrity: 'sha512-public',
        },
        'node_modules/local': { resolved: '../local', link: true },
        'node_modules/bundled': { inBundle: true },
        'node_modules/@toddysm/site-theme': {
          resolved: THEME_URL,
          integrity: THEME_INTEGRITY,
        },
      },
    };
    const before = structuredClone(lock);
    expect(checkLockfile(lock)).toEqual([]);
    expect(lock).toEqual(before);
  });

  it.each([
    'https://private.example/pkg/-/pkg-1.tgz',
    'https://registry.npmjs.org.evil.example/pkg.tgz',
    'http://registry.npmjs.org/pkg/-/pkg-1.tgz',
    'git+https://github.com/example/pkg.git',
    'file:../pkg',
    '//private.example/pkg.tgz',
    `${THEME_URL}?download=1`,
    THEME_URL,
  ])('rejects a non-public ordinary-package download: %s', (resolved) => {
    const problems = checkLockfile({
      packages: { 'node_modules/pkg': { resolved, integrity: THEME_INTEGRITY } },
    });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('node_modules/pkg');
    expect(problems[0]).toContain(resolved);
  });

  it('rejects an altered theme URL even when its integrity is correct', () => {
    const problems = checkLockfile({
      packages: {
        'node_modules/@toddysm/site-theme': {
          resolved: `${THEME_URL}?download=1`,
          integrity: THEME_INTEGRITY,
        },
      },
    });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('theme must resolve to');
  });

  it.each([undefined, 'sha512-unverified'])('rejects theme integrity %s', (integrity) => {
    const problems = checkLockfile({
      packages: {
        'node_modules/@toddysm/site-theme': { resolved: THEME_URL, integrity },
      },
    });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('theme integrity must be');
  });

  it('does not allow the theme package to fall back to npm', () => {
    const problems = checkLockfile({
      packages: {
        'node_modules/parent/node_modules/@toddysm/site-theme': {
          resolved: `${NPM_REGISTRY}@toddysm/site-theme/-/site-theme-0.1.0.tgz`,
          integrity: THEME_INTEGRITY,
        },
      },
    });
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('theme must resolve to');
  });

  it('rejects missing theme resolution and non-string download metadata', () => {
    const problems = checkLockfile({
      packages: {
        'node_modules/@toddysm/site-theme': { integrity: THEME_INTEGRITY },
        'node_modules/pkg': { resolved: 42 },
      },
    });
    expect(problems).toHaveLength(2);
    expect(problems[0]).toContain('theme must resolve to');
    expect(problems[1]).toContain('resolved must be a string');
  });

  it.each([null, [], {}, { packages: [] }, { packages: { pkg: null } }])(
    'fails explicitly on malformed lock metadata: %j',
    (lock) => {
      expect(() => checkLockfile(lock)).toThrow(TypeError);
      expect(() => fixLockfile(lock)).toThrow(TypeError);
    },
  );
});

describe('fixLockfile', () => {
  it('repairs ordinary and scoped mirror URLs without altering integrity', () => {
    const lock = {
      packages: {
        'node_modules/pkg': {
          resolved: 'https://pkgs.dev.azure.com/org/_packaging/feed/npm/registry/pkg/-/pkg-1.0.0.tgz',
          integrity: 'sha512-original',
        },
        'node_modules/@scope/pkg': {
          resolved: 'https://mirror.example/feed/npm/registry/@scope/pkg/-/pkg-2.0.0.tgz',
          integrity: 'sha512-scoped',
        },
      },
    };
    expect(checkLockfile(lock)).toHaveLength(2);
    expect(fixLockfile(lock)).toBe(2);
    expect(lock.packages['node_modules/pkg']).toEqual({
      resolved: `${NPM_REGISTRY}pkg/-/pkg-1.0.0.tgz`,
      integrity: 'sha512-original',
    });
    expect(lock.packages['node_modules/@scope/pkg']).toEqual({
      resolved: `${NPM_REGISTRY}@scope/pkg/-/pkg-2.0.0.tgz`,
      integrity: 'sha512-scoped',
    });
    expect(checkLockfile(lock)).toEqual([]);
    expect(fixLockfile(lock)).toBe(0);
  });

  it('leaves arbitrary downloads and pinned themes untouched', () => {
    const lock = {
      packages: {
        'node_modules/pkg': { resolved: 'https://private.example/pkg.tgz' },
        'node_modules/query': {
          resolved: 'https://mirror.example/feed/npm/registry/query/-/query-1.tgz?token=example',
        },
        'node_modules/@toddysm/site-theme': {
          resolved: THEME_URL,
          integrity: THEME_INTEGRITY,
        },
      },
    };
    const before = structuredClone(lock);
    expect(fixLockfile(lock)).toBe(0);
    expect(lock).toEqual(before);
    expect(checkLockfile(lock)).toHaveLength(2);
  });

  it('does not repair an incorrectly mirrored theme into a registry package', () => {
    const lock = {
      packages: {
        'node_modules/@toddysm/site-theme': {
          resolved: 'https://mirror.example/feed/npm/registry/@toddysm/site-theme/-/site-theme-0.1.0.tgz',
          integrity: THEME_INTEGRITY,
        },
      },
    };
    const before = structuredClone(lock);
    expect(fixLockfile(lock)).toBe(0);
    expect(lock).toEqual(before);
    expect(checkLockfile(lock)[0]).toContain('theme must resolve to');
  });
});
