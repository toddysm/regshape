/** Build deployment-aware routes and locate repository content independently of cwd. */

import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { BASE, docsVersion } from '../site.config.mjs';

/**
 * Normalize and encode route segments without allowing traversal or URL suffixes.
 * @param {string} value Route component.
 * @param {string} name Component name used in errors.
 * @returns {string[]} Encoded nonempty segments.
 * @throws {TypeError} For traversal, backslashes, controls, queries, or fragments.
 */
function segments(value, name) {
  if (/[\\?#\u0000-\u001f\u007f]/u.test(value)) {
    throw new TypeError(`${name} must contain only route segments`);
  }

  const parts = value.split('/').filter(Boolean);
  if (parts.some((part) => part === '.' || part === '..')) {
    throw new TypeError(`${name} must not contain path traversal`);
  }

  return parts.map((part) => encodeURIComponent(part));
}

/**
 * Build a base-prefixed route with the selected version and a trailing slash.
 * @param {string} pagePath Logical page route; an empty string means home.
 * @param {Pick<import('../site.config.mjs').DocsVersion, 'path'>} [version]
 * Version metadata; defaults to the version built by this site.
 * @returns {string} Absolute site pathname, not an origin-qualified URL.
 * @throws {TypeError | URIError} For unsafe segments or invalid Unicode.
 */
export function sitePath(pagePath, version = docsVersion) {
  return `/${[
    ...segments(BASE, 'base'),
    ...segments(version.path, 'version path'),
    ...segments(pagePath, 'page path'),
  ].join('/')}/`;
}

/**
 * Locate the repository containing this module without depending on process.cwd().
 * @returns {string} Absolute repository directory.
 */
export function repoRoot() {
  return resolve(fileURLToPath(new URL('../../../', import.meta.url)));
}
