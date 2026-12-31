/** Verify reference-link rewriting without changing image-only or unused definitions. */

import { join } from 'node:path';
import remarkParse from 'remark-parse';
import { unified } from 'unified';
import { visit } from 'unist-util-visit';
import { describe, expect, it } from 'vitest';
import { repoRoot, sitePath } from '../../src/lib/paths.mjs';
import remarkLinks from '../../src/lib/remark-links.mjs';
import { REPO_URL } from '../../src/site.config.mjs';

const source = 'docs/guides/homebrew-install.md';

/**
 * Transform Markdown from a known repository source and collect its definitions.
 * @param {string} markdown Authored Markdown.
 * @returns {import('mdast').Definition[]} Transformed definitions in source order.
 * @throws {Error} Parsing and contextual link-validation failures propagate.
 */
function transformedDefinitions(markdown) {
  const processor = unified().use(remarkParse).use(remarkLinks);
  const tree = processor.runSync(processor.parse(markdown), {
    path: join(repoRoot(), source),
  });
  /** @type {import('mdast').Definition[]} */
  const definitions = [];
  visit(tree, 'definition', (node) => {
    definitions.push(node);
  });
  return definitions;
}

describe('remarkLinks reference definitions', () => {
  it.each([
    '[Next][TARGET]',
    '[TARGET][]',
    '[TARGET]',
  ])('rewrites the published target for %s', (reference) => {
    const definitions = transformedDefinitions(
      `${reference}\n\n[target]: artifact-pull.md\n`,
    );

    expect(definitions.map((node) => node.url)).toEqual([
      sitePath('guides/artifact-pull'),
    ]);
  });

  it('rewrites unpublished repository Markdown targets to GitHub', () => {
    const definitions = transformedDefinitions(
      '[Contributor instructions][readme]\n\n[readme]: ../../website/README.md\n',
    );

    expect(definitions.map((node) => node.url)).toEqual([
      `${REPO_URL}/blob/main/website/README.md`,
    ]);
  });

  it('leaves image-only and unused definitions untouched', () => {
    const definitions = transformedDefinitions(
      '![Diagram][image]\n\n[image]: missing.png\n\n[unused]: missing.md\n',
    );

    expect(definitions.map((node) => node.url)).toEqual([
      'missing.png',
      'missing.md',
    ]);
  });

  it('rewrites a definition shared by a link and an image', () => {
    const definitions = transformedDefinitions(
      '[Next][shared]\n\n![Preview][shared]\n\n[shared]: artifact-pull.md\n',
    );

    expect(definitions.map((node) => node.url)).toEqual([
      sitePath('guides/artifact-pull'),
    ]);
  });

  it('rewrites only the first definition for a reference identifier', () => {
    const definitions = transformedDefinitions(
      '[Next][target]\n\n[target]: artifact-pull.md\n\n[TARGET]: ../../../outside.md\n',
    );

    expect(definitions.map((node) => node.url)).toEqual([
      sitePath('guides/artifact-pull'),
      '../../../outside.md',
    ]);
  });

  it('reports invalid reference targets with the original source page', () => {
    expect(() => transformedDefinitions(
      '[Outside][target]\n\n[target]: ../../../outside.md\n',
    )).toThrow(
      `${source}: link "../../../outside.md": target is outside the repository`,
    );
  });
});
