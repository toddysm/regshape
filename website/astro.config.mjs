/** Configure version-prefixed static publishing, Markdown processing, and validation. */

import { unified } from '@astrojs/markdown-remark';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'astro/config';
import remarkGfm from 'remark-gfm';
import { checkPages } from './src/lib/links.mjs';
import { repoRoot, sitePath } from './src/lib/paths.mjs';
import rehypeTables from './src/lib/rehype-tables.mjs';
import remarkLinks from './src/lib/remark-links.mjs';
import { BASE, SITE_ORIGIN } from './src/site.config.mjs';

/**
 * Validate every published source before building, regardless of Markdown caching.
 * @returns {void}
 * @throws {Error} With all validation problems; unexpected checking errors propagate.
 */
function checkPublishedPages() {
  const problems = checkPages(repoRoot());
  if (problems.length > 0) {
    throw new Error(`Documentation validation failed:\n${problems.join('\n')}`);
  }
}

const base = sitePath('');
const versionPath = base.slice(BASE.replace(/\/+$/u, '').length + 1);

export default defineConfig({
  site: SITE_ORIGIN,
  base,
  // Astro's base changes URLs; outDir places the complete build under that version.
  outDir: `./dist/${versionPath}`,
  output: 'static',
  trailingSlash: 'always',
  // HTML-aware compression preserves word boundaries around inline elements.
  compressHTML: true,
  build: {
    format: 'directory',
  },
  integrations: [
    {
      name: 'regshape:validate-documentation',
      hooks: {
        'astro:build:start': checkPublishedPages,
      },
    },
  ],
  markdown: {
    processor: unified({
      remarkPlugins: [remarkGfm, remarkLinks],
      rehypePlugins: [rehypeTables],
      smartypants: false,
    }),
    shikiConfig: {
      themes: {
        light: 'github-light-high-contrast',
        dark: 'github-dark-high-contrast',
      },
    },
  },
  vite: {
    plugins: [tailwindcss()],
    server: {
      fs: {
        allow: [repoRoot()],
      },
    },
  },
});
