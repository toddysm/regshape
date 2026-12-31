/** Rewrite Markdown links without changing reference definitions or images. */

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
    /** @type {Map<string, import('mdast').Definition>} */
    const definitions = new Map();

    // Markdown uses only the first definition for each reference identifier.
    visit(tree, 'definition', (node) => {
      const identifier = node.identifier.toUpperCase();
      if (!definitions.has(identifier)) {
        definitions.set(identifier, node);
      }
    });

    visit(tree, ['link', 'linkReference'], (node, index, parent) => {
      if (node.type === 'link') {
        node.url = resolveLink({ source, href: node.url, root, pages });
      } else if (node.type === 'linkReference' && parent && index !== undefined) {
        const definition = definitions.get(node.identifier.toUpperCase());
        if (definition) {
          parent.children[index] = {
            type: 'link',
            children: node.children,
            url: resolveLink({ source, href: definition.url, root, pages }),
            title: definition.title,
            position: node.position,
          };
        }
      }
    });
  }

  return transformLinks;
}
