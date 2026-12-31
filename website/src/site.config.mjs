/** Canonical deployment, repository, and documentation-version metadata. */

/**
 * Metadata for the single documentation version built by this site.
 * @typedef {object} DocsVersion
 * @property {string} label Human-readable documentation version.
 * @property {boolean} released Whether this documentation version is released.
 * @property {string} latestRelease Latest published package version.
 * @property {string} path Optional version segment in site routes.
 */

export const SITE_ORIGIN = 'https://toddysm.github.io';
export const BASE = '/regshape';
export const REPO_URL = 'https://github.com/toddysm/regshape';

/** @type {Readonly<DocsVersion>} */
export const docsVersion = Object.freeze({
  label: '0.2',
  released: false,
  latestRelease: '0.1.1',
  path: '',
});
