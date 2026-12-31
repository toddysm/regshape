/** Rewrite Markdown link nodes while leaving images for Astro's image pipeline. */

import { isAbsolute, relative, sep } from 'node:path';
import { visit } from 'unist-util-visit';
import { listPages } from '../navigation.mjs';
import { LinkError, resolveLink } from './links.mjs';
import { repoRoot } from './paths.mjs';

/**
 * Create the repository-aware remark link transformer.
 * @returns {import('unified').Transformer<import('mdast').Root>} Transformer.
 * @throws {LinkError} During transformation for invalid sources or relative links.
 */
export default function remarkLinks() {
  /**
   * Rewrite links using the original absolute Markdown source path.
   * @param {import('mdast').Root} tree Markdown syntax tree.
   * @param {import('vfile').VFile} file Markdown file supplied by Astro.
   * @returns {void}
   * @throws {LinkError} If the source path or any relative link is invalid.
   */
  function transformLinks(tree, file) {
    if (!file.path || !isAbsolute(file.path)) {
      throw new LinkError(
        file.path || '<unknown source>',
        '<source>',
        'remark link resolution requires an absolute Markdown source path',
      );
    }

    const root = repoRoot();
    const source = relative(root, file.path).split(sep).join('/');
    const pages = listPages();

    visit(tree, 'link', (node) => {
      node.url = resolveLink({ source, href: node.url, root, pages });
    });
  }

  return transformLinks;
}
