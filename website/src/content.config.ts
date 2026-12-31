/** Load only allowlisted repository Markdown, without copying documentation. */

import { defineCollection } from 'astro:content';
import { glob } from 'astro/loaders';
import { repoRoot } from './lib/paths.mjs';
import { findBySource, listPages } from './navigation.mjs';

/**
 * Convert a repository-relative loader entry into its stable logical route.
 * @param options Loader entry relative to the repository root.
 * @returns The allowlisted page path.
 * @throws {Error} If an entry is not in the publication allowlist.
 */
function pageId({ entry }: { entry: string }): string {
  const source = entry.replaceAll('\\', '/');
  const page = findBySource(source);
  if (!page) {
    throw new Error(`Content loader received an unpublished source: ${source}`);
  }
  return page.path;
}

const docs = defineCollection({
  loader: glob({
    base: repoRoot(),
    pattern: listPages().map((page) => page.source),
    generateId: pageId,
  }),
});

export const collections = { docs };
