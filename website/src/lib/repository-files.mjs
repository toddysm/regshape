/** Define page-linked repository files and build their URLs without filesystem access. */

import { REPO_URL } from '../site.config.mjs';

/** Repository-relative filenames shared by page links and build-start validation. */
export const repositoryFiles = Object.freeze({
  contributing: 'CONTRIBUTING.md',
  security: 'SECURITY.md',
  license: 'LICENSE',
  projectState: 'docs/project-state.md',
});

/**
 * Build a GitHub blob URL without inspecting the repository filesystem.
 * @param {string} path Repository-relative filename.
 * @returns {string} GitHub blob URL on the main branch.
 * @throws {URIError} If a filename segment contains invalid Unicode.
 */
export function repositoryFileUrl(path) {
  const encodedPath = path
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/');
  return `${REPO_URL}/blob/main/${encodedPath}`;
}
