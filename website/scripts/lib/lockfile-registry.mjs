/** Enforce public npm downloads and the integrity-pinned shared-theme exception. */

export const NPM_REGISTRY = 'https://registry.npmjs.org/';
export const THEME_URL = 'https://github.com/toddysm/toddysm.github.io/releases/download/site-theme-v0.1.0/toddysm-site-theme-0.1.0.tgz';
export const THEME_INTEGRITY = 'sha512-AFNvzGx/P4ilp3fbWruaOtzIEX0atXXBvlWo+r/sdCmleKQhQznh6bzC9TlFY2CsbXqaf2f1FpMHJu8lT6vsZQ==';

const MIRROR_PATH = /^https:\/\/[^/?#@]+\/.*?\/npm\/registry\/((?:@[^/]+\/)?[^/@]+\/-\/[^/]+\.tgz)$/;

/**
 * Narrow JSON values to non-array records.
 * @param {unknown} value Candidate value.
 * @returns {value is Record<string, unknown>} Whether property inspection is safe.
 */
function isRecord(value) {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Read validated package records without silently accepting malformed lockfiles.
 * @param {unknown} lock Parsed npm lockfile.
 * @returns {Array<[string, Record<string, unknown>]>} Package paths and records.
 * @throws {TypeError} If the packages map or an entry is malformed.
 */
function packageEntries(lock) {
  if (!isRecord(lock) || !isRecord(lock.packages)) {
    throw new TypeError('package-lock.json must contain a packages object');
  }
  /** @type {Array<[string, Record<string, unknown>]>} */
  const entries = [];
  for (const [path, entry] of Object.entries(lock.packages)) {
    if (!isRecord(entry)) {
      throw new TypeError(`${path || '<root>'}: lockfile package entry must be an object`);
    }
    entries.push([path, entry]);
  }
  return entries;
}

/**
 * Recognize root or nested installations of the shared theme.
 * @param {string} path Lockfile package path.
 * @returns {boolean} Whether the package is @toddysm/site-theme.
 */
function isThemePackage(path) {
  return path === 'node_modules/@toddysm/site-theme' ||
    path.endsWith('/node_modules/@toddysm/site-theme');
}

/**
 * List disallowed downloads and incorrect theme pins without modifying the lock.
 * @param {unknown} lock Parsed npm lockfile with a packages map.
 * @returns {string[]} Package-specific problems; empty when compliant.
 * @throws {TypeError} If lockfile package metadata is malformed.
 */
export function checkLockfile(lock) {
  /** @type {string[]} */
  const problems = [];
  for (const [path, entry] of packageEntries(lock)) {
    const resolved = entry.resolved;
    if (isThemePackage(path)) {
      if (resolved !== THEME_URL) {
        problems.push(`${path}: theme must resolve to ${THEME_URL}; found ${JSON.stringify(resolved)}`);
      }
      if (entry.integrity !== THEME_INTEGRITY) {
        problems.push(`${path}: theme integrity must be ${THEME_INTEGRITY}`);
      }
      continue;
    }

    if (resolved === undefined) continue;
    if (typeof resolved !== 'string') {
      problems.push(`${path || '<root>'}: resolved must be a string`);
      continue;
    }
    if (
      entry.link === true &&
      !/^[a-z][a-z\d+.-]*:/iu.test(resolved) &&
      !resolved.startsWith('//')
    ) {
      continue;
    }
    if (!resolved.startsWith(NPM_REGISTRY)) {
      problems.push(`${path || '<root>'}: disallowed download ${resolved}`);
    }
  }
  return problems;
}

/**
 * Rewrite recognized npm-mirror tarballs in place without changing integrity.
 * @param {unknown} lock Parsed npm lockfile with a packages map.
 * @returns {number} Number of rewritten package records.
 * @throws {TypeError} If lockfile package metadata is malformed.
 */
export function fixLockfile(lock) {
  let changed = 0;
  for (const [path, entry] of packageEntries(lock)) {
    const resolved = entry.resolved;
    if (
      isThemePackage(path) ||
      typeof resolved !== 'string' ||
      resolved.startsWith(NPM_REGISTRY)
    ) {
      continue;
    }
    const match = MIRROR_PATH.exec(resolved);
    if (match) {
      entry.resolved = `${NPM_REGISTRY}${match[1]}`;
      changed++;
    }
  }
  return changed;
}
