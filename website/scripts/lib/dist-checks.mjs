/** Validate the production page inventory, internal URLs, assets, and anchors. */

import { readFileSync, readdirSync, realpathSync, statSync } from 'node:fs';
import { isAbsolute, join, relative, resolve, sep } from 'node:path';
import { parse } from 'node-html-parser';
import { listPages, sections } from '../../src/navigation.mjs';
import { BASE, SITE_ORIGIN } from '../../src/site.config.mjs';
import { sitePath } from '../../src/lib/paths.mjs';

const prefix = `${BASE.replace(/\/+$/u, '')}/`;
const origin = new URL(SITE_ORIGIN).origin;

/** An existing output file, or an explicit validation problem. @typedef {{file: string} | {problem: string}} TargetResult */

/**
 * Derive expected output filenames from the current publication configuration.
 * @returns {string[]} Directory-index pages and 404.html under the configured version.
 * @throws {TypeError | URIError} If a configured route is unsafe.
 */
export function expectedHtmlPages() {
  const routes = [
    '',
    'get-started',
    'project',
    ...sections.filter((section) => section.indexed).map((section) => section.path),
    ...listPages().map((page) => page.path),
  ];
  return [
    ...routes.map((route) => `${sitePath(route).slice(prefix.length)}index.html`),
    `${sitePath('').slice(prefix.length)}404.html`,
  ].sort();
}

/**
 * Check containment without accepting sibling directories with a shared prefix.
 * @param {string} root Absolute directory.
 * @param {string} target Absolute candidate.
 * @returns {boolean} Whether the target is within the root.
 */
function inside(root, target) {
  const path = relative(root, target);
  return path !== '..' && !path.startsWith(`..${sep}`) && !isAbsolute(path);
}

/**
 * Enumerate HTML output without traversing symbolic-link directories.
 * @param {string} directory Output directory.
 * @param {string} [path] Relative subdirectory.
 * @returns {string[]} Sorted, forward-slash-separated HTML filenames.
 * @throws {Error} If a directory cannot be read.
 */
function listHtml(directory, path = '') {
  const files = [];
  for (const entry of readdirSync(join(directory, path), { withFileTypes: true })) {
    const child = path ? `${path}/${entry.name}` : entry.name;
    if (entry.isDirectory()) files.push(...listHtml(directory, child));
    else if (
      (entry.isFile() || entry.isSymbolicLink()) &&
      entry.name.toLowerCase().endsWith('.html')
    ) {
      files.push(child);
    }
  }
  return files.sort();
}

/**
 * Resolve a decoded output path, including directory indexes and containment.
 * @param {string} directory Canonical output directory.
 * @param {string} path Output-relative path.
 * @returns {TargetResult} Existing regular file or a specific failure.
 * @throws {Error} Unexpected filesystem failures propagate.
 */
function outputFile(directory, path) {
  let file = resolve(directory, path);
  if (!inside(directory, file)) {
    return { problem: 'target escapes the build directory' };
  }

  try {
    let stats = statSync(file);
    if (stats.isDirectory()) {
      file = join(file, 'index.html');
      stats = statSync(file);
    } else if (path.endsWith('/')) {
      return { problem: 'trailing-slash URL does not name a directory' };
    }

    if (!stats.isFile()) return { problem: 'target is not a regular output file' };
    const canonical = realpathSync(file);
    if (!inside(directory, canonical)) {
      return { problem: 'target symlink escapes the build directory' };
    }
    return { file: canonical };
  } catch (error) {
    if (
      typeof error === 'object' &&
      error !== null &&
      'code' in error &&
      (error.code === 'ENOENT' || error.code === 'ENOTDIR')
    ) {
      return { problem: 'target has no output file' };
    }
    throw error;
  }
}

/**
 * Identify the theme's only permitted deployment-base exception.
 * @param {import('node-html-parser').HTMLElement} element URL-bearing element.
 * @param {string} attribute Attribute being checked.
 * @param {string} href Trimmed URL.
 * @returns {boolean} Whether this is a header anchor pointing exactly to "/".
 */
function sharedHomeLink(element, attribute, href) {
  if (element.tagName !== 'A' || attribute !== 'href' || href !== '/') return false;
  let parent = element.parentNode;
  while (parent) {
    if (parent.tagName === 'HEADER') return true;
    parent = parent.parentNode;
  }
  return false;
}

/**
 * Check every built HTML page and collect source-aware validation failures.
 * @param {string} directory Production output directory.
 * @param {string[]} [expected] Expected output filenames; defaults to navigation.
 * @returns {string[]} Inventory and URL problems; an empty array means success.
 * @throws {Error} Unreadable output and unexpected parser/filesystem errors propagate.
 */
export function checkDist(directory, expected = expectedHtmlPages()) {
  const root = realpathSync(directory);
  const actual = listHtml(root);
  const actualSet = new Set(actual);
  const expectedSet = new Set(expected);
  /** @type {string[]} */
  const problems = [];
  /** @type {Map<string, import('node-html-parser').HTMLElement>} */
  const documents = new Map();

  /**
   * Parse and cache a previously validated file.
   * @param {string} file Canonical output filename.
   * @returns {import('node-html-parser').HTMLElement} Parsed document.
   * @throws {Error} Read and parser failures propagate.
   */
  function documentFor(file) {
    let document = documents.get(file);
    if (!document) {
      document = parse(readFileSync(file, 'utf8'));
      documents.set(file, document);
    }
    return document;
  }

  for (const page of expectedSet) {
    if (!actualSet.has(page)) problems.push(`${page}: expected HTML page is missing`);
  }
  for (const page of actual) {
    if (!expectedSet.has(page)) problems.push(`${page}: unexpected HTML page`);
  }

  for (const page of actual) {
    const pageFile = outputFile(root, page);
    if ('problem' in pageFile) {
      problems.push(`${page}: invalid output page: ${pageFile.problem}`);
      continue;
    }

    const route = page === 'index.html' || page.endsWith('/index.html')
      ? page.slice(0, -'index.html'.length)
      : page;
    const pageUrl = new URL(`${prefix}${route}`, SITE_ORIGIN);

    for (const element of documentFor(pageFile.file).querySelectorAll('[href], [src]')) {
      for (const attribute of ['href', 'src']) {
        const value = element.getAttribute(attribute);
        if (value === undefined || value === null) continue;
        const href = value.trim();
        if (sharedHomeLink(element, attribute, href)) continue;
        const context = `${page}: ${attribute} ${JSON.stringify(value)}`;

        /** @type {URL} */
        let url;
        try {
          url = new URL(href, pageUrl);
        } catch (error) {
          if (!(error instanceof TypeError)) throw error;
          problems.push(`${context}: invalid URL`);
          continue;
        }
        if (url.origin !== origin) continue;

        /** @type {string} */
        let pathname;
        try {
          pathname = decodeURIComponent(url.pathname);
        } catch (error) {
          if (!(error instanceof URIError)) throw error;
          problems.push(`${context}: invalid percent-encoded path`);
          continue;
        }

        if (/[\\\u0000-\u001f\u007f]/u.test(pathname)) {
          problems.push(`${context}: path contains a backslash or control character`);
          continue;
        }
        if (!pathname.startsWith(prefix)) {
          problems.push(`${context}: internal URL is outside ${prefix}`);
          continue;
        }

        const target = outputFile(root, pathname.slice(prefix.length));
        if ('problem' in target) {
          problems.push(`${context}: ${target.problem}`);
          continue;
        }
        if (url.hash.length <= 1) continue;

        /** @type {string} */
        let id;
        try {
          id = decodeURIComponent(url.hash.slice(1));
        } catch (error) {
          if (!(error instanceof URIError)) throw error;
          problems.push(`${context}: invalid percent-encoded fragment`);
          continue;
        }

        const found = documentFor(target.file)
          .querySelectorAll('[id]')
          .some((node) => node.getAttribute('id') === id);
        if (!found) {
          problems.push(`${context}: target has no matching id ${JSON.stringify(id)}`);
        }
      }
    }
  }

  return problems;
}
