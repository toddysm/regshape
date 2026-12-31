/** Verify version-prefixed page URLs and static output paths. */

import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it, vi } from 'vitest';

describe('versioned build configuration', () => {
  afterEach(() => {
    vi.doUnmock('../../src/site.config.mjs');
    vi.resetModules();
  });

  it.each([
    ['', '/regshape/', ''],
    ['0.2', '/regshape/0.2/', '0.2/'],
    ['dev', '/regshape/dev/', 'dev/'],
  ])('aligns page URLs and output files for version %s', async (version, base, prefix) => {
    vi.resetModules();
    vi.doMock('../../src/site.config.mjs', async (importOriginal) => {
      const configuration = /** @type {typeof import('../../src/site.config.mjs')} */ (
        await importOriginal()
      );
      return {
        ...configuration,
        docsVersion: Object.freeze({
          ...configuration.docsVersion,
          path: version,
        }),
      };
    });

    const [{ default: configuration }, { expectedHtmlPages }] = await Promise.all([
      import('../../astro.config.mjs'),
      import('../../scripts/lib/dist-checks.mjs'),
    ]);

    expect(configuration.base).toBe(base);
    if (typeof configuration.outDir !== 'string') {
      throw new Error('Versioned publishing must configure a string output directory');
    }
    expect(
      resolve(fileURLToPath(new URL('../../', import.meta.url)), configuration.outDir),
    ).toBe(
      resolve(fileURLToPath(new URL('../../dist/', import.meta.url)), version),
    );

    const pages = expectedHtmlPages();
    expect(pages).toEqual(expect.arrayContaining([
      `${prefix}index.html`,
      `${prefix}get-started/index.html`,
      `${prefix}project/index.html`,
      `${prefix}guides/artifact-pull/index.html`,
      `${prefix}404.html`,
    ]));
    if (version) {
      expect(pages.every((page) => page.startsWith(prefix))).toBe(true);
    }
  });
});
