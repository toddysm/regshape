/** Verify parsed headings, plain-text descriptions, and real Markdown targets. */

import { describe, expect, it } from 'vitest';
import { description, headingIds, linkTargets } from '../../src/lib/markdown.mjs';

describe('headingIds', () => {
  it('includes actual headings and duplicate suffixes but not fenced examples', () => {
    const markdown = [
      '# Welcome',
      '',
      '## Install *now*',
      '',
      '## Repeat',
      '',
      '## Repeat',
      '',
      '```markdown',
      '# Fake heading',
      '## Repeat',
      '```',
      '',
      '~~~markdown',
      '# Another fake heading',
      '~~~',
      '',
      'Setext heading',
      '--------------',
    ].join('\n');

    expect([...headingIds(markdown)]).toEqual([
      'welcome',
      'install-now',
      'repeat',
      'repeat-1',
      'setext-heading',
    ]);
  });

  it('collects explicit HTML ids without mistaking comments or code for anchors', () => {
    const markdown = [
      '<a id="custom-anchor"></a>',
      '',
      "<a id='single-quoted'></a>",
      '',
      '<a ID=unquoted></a>',
      '',
      '<a id="custom&amp;anchor"></a>',
      '',
      '<a data-id="not-an-id" title="id=\'not-an-attribute\'"></a>',
      '',
      '<!-- <a id="comment-anchor"></a> -->',
      '',
      '`<a id="inline-code-anchor"></a>`',
      '',
      '```html',
      '<a id="fenced-anchor"></a>',
      '```',
    ].join('\n');

    expect(headingIds(markdown)).toEqual(
      new Set(['custom-anchor', 'single-quoted', 'unquoted', 'custom&anchor']),
    );
  });

  it('preserves Unicode and ignores inline HTML markup in heading text', () => {
    expect(headingIds('# <em>Déjà</em> vu!')).toEqual(new Set(['déjà-vu']));
  });
});

describe('description', () => {
  it('uses the first paragraph, stripping formatting but preserving flags', () => {
    const markdown = [
      '<!-- doc-type: guide -->',
      '',
      '# Install',
      '',
      '```sh',
      'regshape --help',
      '```',
      '',
      'Use **RegShape** with `--help` to inspect [commands](../commands.md).',
      '',
      'This later paragraph is not the description.',
    ].join('\n');

    expect(description(markdown)).toBe(
      'Use RegShape with --help to inspect commands.',
    );
  });

  it('normalizes paragraph whitespace and inline markup', () => {
    expect(description('A <em>small</em> paragraph\nwith   extra spaces.')).toBe(
      'A small paragraph with extra spaces.',
    );
  });

  it('truncates long paragraphs at a word boundary', () => {
    const input = (
      'A concise paragraph explains registry access and artifact downloads without hiding important flags. '
    ).repeat(4);
    const normalized = input.trim();
    const result = description(input);

    expect(result.length).toBeLessThanOrEqual(160);
    expect(result.endsWith('...')).toBe(true);
    const retained = result.slice(0, -3);
    expect(normalized.startsWith(retained)).toBe(true);
    expect(normalized[retained.length]).toBe(' ');
  });

  it('returns empty text when there is no paragraph', () => {
    expect(description('# Heading\n\n<!-- comment -->\n\n```\nexample\n```')).toBe('');
  });
});

describe('linkTargets', () => {
  it('extracts links and images in order, including reference definitions', () => {
    const markdown = [
      '[Guide](../guide.md#install)',
      '',
      '![Logo](../logo.png)',
      '',
      '[Reference][ref]',
      '',
      '![Referenced image][logo]',
      '',
      '[ref]: ../reference.md',
      '[logo]: ../reference.png',
      '',
      '```markdown',
      '[Not a link](missing.md)',
      '![Not an image](missing.png)',
      '```',
      '',
      '`[Also not a link](missing.md)`',
    ].join('\n');

    expect(linkTargets(markdown)).toEqual([
      { kind: 'link', href: '../guide.md#install' },
      { kind: 'image', href: '../logo.png' },
      { kind: 'link', href: '../reference.md' },
      { kind: 'image', href: '../reference.png' },
    ]);
  });

  it('finds both a linked image and its enclosing link', () => {
    expect(linkTargets('[![Logo](logo.svg)](guide.md)')).toEqual([
      { kind: 'link', href: 'guide.md' },
      { kind: 'image', href: 'logo.svg' },
    ]);
  });
});
