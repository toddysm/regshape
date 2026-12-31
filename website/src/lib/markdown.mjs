/** Parse Markdown for GitHub-compatible anchors, descriptions, and link validation. */

import GithubSlugger from 'github-slugger';
import { toString } from 'mdast-util-to-string';
import { parseFragment } from 'parse5';
import remarkGfm from 'remark-gfm';
import remarkParse from 'remark-parse';
import { unified } from 'unified';
import { EXIT, visit } from 'unist-util-visit';

const parser = unified().use(remarkParse).use(remarkGfm);

/**
 * A parsed link or image target, retaining the author's URL.
 * @typedef {{kind: 'link' | 'image', href: string}} MarkdownTarget
 */

/**
 * Parse Markdown without rendering or applying site-specific transformations.
 * @param {string} markdown Source Markdown.
 * @returns {import('mdast').Root} Syntax tree; parser errors propagate.
 */
function parseMarkdown(markdown) {
  return parser.parse(markdown);
}

/**
 * Collect explicit HTML ids from parsed elements, excluding comments and text.
 * @param {import('parse5').DefaultTreeAdapterMap['node']} node Parsed HTML node.
 * @param {Set<string>} ids Destination set.
 * @returns {void}
 */
function collectHtmlIds(node, ids) {
  if ('attrs' in node) {
    for (const attribute of node.attrs) {
      if (attribute.name === 'id' && attribute.value) ids.add(attribute.value);
    }
  }

  if ('childNodes' in node) {
    for (const child of node.childNodes) collectHtmlIds(child, ids);
  }
}

/**
 * Compute real heading slugs and explicit HTML ids, ignoring fenced code.
 * @param {string} markdown Source Markdown.
 * @returns {Set<string>} Case-sensitive anchors, including duplicate-heading suffixes.
 */
export function headingIds(markdown) {
  const ids = new Set();
  const slugger = new GithubSlugger();
  const tree = parseMarkdown(markdown);

  visit(tree, 'heading', (node) => {
    ids.add(slugger.slug(toString(node, { includeHtml: false })));
  });
  visit(tree, 'html', (node) => {
    collectHtmlIds(parseFragment(node.value), ids);
  });

  return ids;
}

/**
 * Describe the first paragraph as normalized plain text.
 * @param {string} markdown Source Markdown.
 * @returns {string} At most 160 characters, truncated at a word boundary when
 * possible; empty when there is no paragraph.
 */
export function description(markdown) {
  let text = '';
  visit(parseMarkdown(markdown), 'paragraph', (node) => {
    text = toString(node, { includeHtml: false }).replace(/\s+/gu, ' ').trim();
    return EXIT;
  });

  if (text.length <= 160) return text;

  const prefix = text.slice(0, 157);
  const boundary = text[157] === ' ' ? prefix.length : prefix.lastIndexOf(' ');
  return `${(boundary > 0 ? prefix.slice(0, boundary) : prefix).trimEnd()}...`;
}

/**
 * Extract actual links and images, including defined references, in source order.
 * @param {string} markdown Source Markdown.
 * @returns {MarkdownTarget[]} Targets outside code and raw HTML.
 */
export function linkTargets(markdown) {
  const tree = parseMarkdown(markdown);
  /** @type {Map<string, string>} */
  const definitions = new Map();
  /** @type {MarkdownTarget[]} */
  const targets = [];

  visit(tree, 'definition', (node) => {
    const key = node.identifier.toUpperCase();
    if (!definitions.has(key)) definitions.set(key, node.url);
  });

  visit(tree, ['link', 'image', 'linkReference', 'imageReference'], (node) => {
    if (node.type === 'link' || node.type === 'image') {
      targets.push({ kind: node.type, href: node.url });
    } else if (node.type === 'linkReference' || node.type === 'imageReference') {
      const href = definitions.get(node.identifier.toUpperCase());
      if (href !== undefined) {
        targets.push({
          kind: node.type === 'linkReference' ? 'link' : 'image',
          href,
        });
      }
    }
  });

  return targets;
}
