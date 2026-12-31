/** Verify reference-link rewriting without changing definitions used by images. */

import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import remarkParse from 'remark-parse';
import { unified } from 'unified';
import { visit } from 'unist-util-visit';
import { describe, expect, it } from 'vitest';
import { repoRoot, sitePath } from '../../src/lib/paths.mjs';
import remarkLinks from '../../src/lib/remark-links.mjs';
import { REPO_URL } from '../../src/site.config.mjs';

const source = 'docs/guides/homebrew-install.md';

/**
 * Transform Markdown from a known repository source and collect definitions and links.
 * @param {string} markdown Authored Markdown.
 * @returns {{ definitions: import('mdast').Definition[], links: import('mdast').Link[] }} Collected nodes.
 * @throws {Error} Parsing and contextual link-validation failures propagate.
 */
function transformedNodes(markdown) {
  const processor = unified().use(remarkParse).use(remarkLinks);
  const tree = processor.runSync(processor.parse(markdown), {
    path: join(repoRoot(), source),
  });
  /** @type {import('mdast').Definition[]} */
  const definitions = [];
  /** @type {import('mdast').Link[]} */
  const links = [];
  visit(tree, ['definition', 'link'], (node) => {
    if (node.type === 'definition') {
      definitions.push(node);
    } else if (node.type === 'link') {
      links.push(node);
    }
  });
  return { definitions, links };
}

describe('remarkLinks reference links', () => {
  it.each([
    '[Next][TARGET]',
    '[TARGET][]',
    '[TARGET]',
  ])('rewrites the published target for %s', (reference) => {
    const { definitions, links } = transformedNodes(
      `${reference}\n\n[target]: artifact-pull.md\n`,
    );

    expect(links.map((node) => node.url)).toEqual([
      sitePath('guides/artifact-pull'),
    ]);
    expect(definitions.map((node) => node.url)).toEqual([
      'artifact-pull.md',
    ]);
  });

  it('rewrites unpublished repository Markdown targets to GitHub', () => {
    const { definitions, links } = transformedNodes(
      '[Contributor instructions][readme]\n\n[readme]: ../../website/README.md\n',
    );

    expect(links.map((node) => node.url)).toEqual([
      `${REPO_URL}/blob/main/website/README.md`,
    ]);
    expect(definitions.map((node) => node.url)).toEqual([
      '../../website/README.md',
    ]);
  });

  it('leaves image-only and unused definitions untouched', () => {
    const { definitions, links } = transformedNodes(
      '![Diagram][image]\n\n[image]: missing.png\n\n[unused]: missing.md\n',
    );

    expect(links).toEqual([]);
    expect(definitions.map((node) => node.url)).toEqual([
      'missing.png',
      'missing.md',
    ]);
  });

  it('rewrites a link without changing a definition shared with an image', () => {
    const directory = mkdtempSync(join(repoRoot(), 'docs/guides/.remark-links-'));
    const href = `${basename(directory)}/diagram.png`;

    try {
      writeFileSync(
        join(directory, 'diagram.png'),
        Buffer.from(
          'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=',
          'base64',
        ),
      );
      const { definitions, links } = transformedNodes(
        `[Full size][shared]\n\n![Diagram][shared]\n\n[shared]: ${href}\n`,
      );

      expect(links.map((node) => node.url)).toEqual([
        `${REPO_URL}/blob/main/docs/guides/${href}`,
      ]);
      expect(definitions.map((node) => node.url)).toEqual([
        href,
      ]);
    } finally {
      rmSync(directory, { recursive: true });
    }
  });

  it('uses the first definition for every reference and preserves children and titles', () => {
    const { definitions, links } = transformedNodes(
      '[Next *page*][target]\n\n[Again][TARGET]\n\n[target]: artifact-pull.md "First target"\n\n[TARGET]: ../../../outside.md "Second target"\n',
    );

    expect(links).toMatchObject([
      {
        type: 'link',
        url: sitePath('guides/artifact-pull'),
        title: 'First target',
        children: [
          { type: 'text', value: 'Next ' },
          {
            type: 'emphasis',
            children: [{ type: 'text', value: 'page' }],
          },
        ],
      },
      {
        type: 'link',
        url: sitePath('guides/artifact-pull'),
        title: 'First target',
        children: [{ type: 'text', value: 'Again' }],
      },
    ]);
    expect(definitions.map((node) => node.url)).toEqual([
      'artifact-pull.md',
      '../../../outside.md',
    ]);
  });

  it('reports invalid reference targets with the original source page', () => {
    expect(() => transformedNodes(
      '[Outside][target]\n\n[target]: ../../../outside.md\n',
    )).toThrow(
      `${source}: link "../../../outside.md": target is outside the repository`,
    );
  });
});
