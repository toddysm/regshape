/** Resolve repository links and validate published Markdown and page-linked files. */

import { readFileSync, realpathSync, statSync } from 'node:fs';
import { dirname, isAbsolute, relative, resolve, sep } from 'node:path';
import { listPages } from '../navigation.mjs';
import { REPO_URL } from '../site.config.mjs';
import { homeHeadingIds } from './home.mjs';
import { headingIds, linkTargets } from './markdown.mjs';
import { repoRoot, sitePath } from './paths.mjs';
import { repositoryFiles, repositoryFileUrl } from './repository-files.mjs';

/**
 * Context required to locate an authored relative URL.
 * @typedef {{source: string, href: string, root: string}} LocalOptions
 */

/**
 * Link-resolution inputs, with defaults for the repository and publication list.
 * @typedef {object} LinkOptions
 * @property {string} source Repository-relative Markdown filename.
 * @property {string} href Authored link.
 * @property {string} [root] Repository root.
 * @property {import('../navigation.mjs').Page[]} [pages] Published page allowlist.
 */

/**
 * A validated repository target with untouched query and fragment suffixes.
 * @typedef {object} LocalTarget
 * @property {string} target Absolute filesystem target.
 * @property {string} repoPath Repository-relative target using forward slashes.
 * @property {string} query Original query, including its question mark.
 * @property {string} hash Original fragment, including its hash.
 * @property {import('node:fs').Stats} stats Target metadata.
 */

/** A validation failure that identifies its source, authored link, and reason. */
export class LinkError extends Error {
  /**
   * Create a contextual validation error without performing filesystem operations.
   * @param {string} source Source Markdown filename.
   * @param {string} href Authored link or source marker.
   * @param {string} reason Explanation of the failure.
   * @param {ErrorOptions} [options] Underlying error, when applicable.
   */
  constructor(source, href, reason, options) {
    super(`${source}: link ${JSON.stringify(href)}: ${reason}`, options);
    this.name = 'LinkError';
    this.source = source;
    this.href = href;
    this.reason = reason;
  }
}

/**
 * Identify origin-qualified, protocol-relative, and other scheme URLs.
 * @param {string} href Authored URL.
 * @returns {boolean} Whether repository resolution should leave it untouched.
 */
function isExternal(href) {
  return /^[a-z][a-z\d+.-]*:/iu.test(href) || href.startsWith('//');
}

/**
 * Check lexical or canonical containment without confusing sibling prefixes.
 * @param {string} root Absolute root.
 * @param {string} target Absolute target.
 * @returns {boolean} Whether target is root or its descendant.
 */
function isInside(root, target) {
  const path = relative(root, target);
  return path !== '..' && !path.startsWith(`..${sep}`) && !isAbsolute(path);
}

/**
 * Decode a pathname or Markdown fragment with contextual errors.
 * @param {string} value Encoded component.
 * @param {string} source Source page.
 * @param {string} href Authored URL.
 * @param {string} component Component name for diagnostics.
 * @returns {string} Decoded component.
 * @throws {LinkError} For malformed percent encoding.
 */
function decode(value, source, href, component) {
  try {
    return decodeURIComponent(value);
  } catch (error) {
    if (!(error instanceof URIError)) throw error;
    throw new LinkError(source, href, `invalid percent-encoded ${component}`, {
      cause: error,
    });
  }
}

/**
 * Locate a relative target and reject missing files, traversal, and escaping symlinks.
 * @param {LocalOptions} options Source, link, and repository root.
 * @returns {LocalTarget} Existing regular file or directory inside the repository.
 * @throws {LinkError} For invalid paths, containment violations, or filesystem errors.
 */
function localTarget({ source, href, root }) {
  const hashIndex = href.indexOf('#');
  const hash = hashIndex === -1 ? '' : href.slice(hashIndex);
  const beforeHash = hashIndex === -1 ? href : href.slice(0, hashIndex);
  const queryIndex = beforeHash.indexOf('?');
  const query = queryIndex === -1 ? '' : beforeHash.slice(queryIndex);
  const encodedPath = queryIndex === -1 ? beforeHash : beforeHash.slice(0, queryIndex);
  const pathname = decode(encodedPath, source, href, 'path');

  if (/[\\\u0000-\u001f\u007f]/u.test(pathname)) {
    throw new LinkError(source, href, 'path contains a backslash or control character');
  }

  const absoluteRoot = resolve(root);
  const sourceFile = resolve(absoluteRoot, source);
  if (!isInside(absoluteRoot, sourceFile)) {
    throw new LinkError(source, href, 'source is outside the repository');
  }

  const target = pathname ? resolve(dirname(sourceFile), pathname) : sourceFile;
  if (!isInside(absoluteRoot, target)) {
    throw new LinkError(source, href, 'target is outside the repository');
  }

  /** @type {import('node:fs').Stats} */
  let stats;
  try {
    const canonicalRoot = realpathSync(absoluteRoot);
    const canonicalTarget = realpathSync(target);
    if (!isInside(canonicalRoot, canonicalTarget)) {
      throw new LinkError(source, href, 'target symlink points outside the repository');
    }
    stats = statSync(target);
  } catch (error) {
    if (error instanceof LinkError) throw error;
    if (
      typeof error === 'object' &&
      error !== null &&
      'code' in error &&
      (error.code === 'ENOENT' || error.code === 'ENOTDIR')
    ) {
      throw new LinkError(source, href, 'target does not exist', { cause: error });
    }
    throw new LinkError(
      source,
      href,
      `cannot inspect target: ${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  }

  if (!stats.isFile() && !stats.isDirectory()) {
    throw new LinkError(source, href, 'target is not a regular file or directory');
  }

  return {
    target,
    repoPath: relative(absoluteRoot, target).split(sep).join('/'),
    query,
    hash,
    stats,
  };
}

/**
 * Read a validated Markdown target with source-aware diagnostics.
 * @param {string} target Absolute Markdown filename.
 * @param {string} source Linking page.
 * @param {string} href Authored link.
 * @returns {string} UTF-8 Markdown.
 * @throws {LinkError} If the target cannot be read.
 */
function readMarkdown(target, source, href) {
  try {
    return readFileSync(target, 'utf8');
  } catch (error) {
    throw new LinkError(
      source,
      href,
      `cannot read target: ${error instanceof Error ? error.message : String(error)}`,
      { cause: error },
    );
  }
}

/**
 * Resolve an authored link to a published route or GitHub repository URL.
 * @param {LinkOptions} options Source and link, plus optional root and allowlist.
 * @returns {string} Site pathname or untouched/external URL, retaining URL suffixes.
 * @throws {LinkError} For missing targets, unsafe paths, or missing page anchors.
 */
export function resolveLink({
  source,
  href,
  root = repoRoot(),
  pages = listPages(),
}) {
  if (isExternal(href)) return href;

  const target = localTarget({ source, href, root });
  const page = pages.find((candidate) => candidate.source === target.repoPath);
  const isHome = target.repoPath === 'docs/index.md';

  if ((page || isHome) && !target.stats.isFile()) {
    throw new LinkError(source, href, 'published Markdown target is not a file');
  }

  if (
    target.stats.isFile() &&
    /\.(?:md|markdown)$/iu.test(target.repoPath) &&
    target.hash.length > 1
  ) {
    const id = decode(target.hash.slice(1), source, href, 'fragment');
    /** @type {Set<string>} */
    const ids = isHome
      ? new Set(Object.values(homeHeadingIds))
      : headingIds(readMarkdown(target.target, source, href));
    if (!ids.has(id)) {
      throw new LinkError(
        source,
        href,
        `${isHome ? 'home page' : 'Markdown target'} has no heading or explicit id ${JSON.stringify(id)}`,
      );
    }
  }

  const suffix = target.query + target.hash;
  if (isHome) return sitePath('') + suffix;
  if (page) return sitePath(page.path) + suffix;
  if (target.stats.isFile()) return repositoryFileUrl(target.repoPath) + suffix;

  const encodedPath = target.repoPath
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/');
  return `${REPO_URL}/tree/main${encodedPath ? `/${encodedPath}` : ''}${suffix}`;
}

/**
 * Validate page-linked repository files and re-read published Markdown independently of caching.
 * @param {string} root Repository root.
 * @returns {string[]} All repository-file, source, link, and relative-image validation problems.
 * @throws {Error} Unexpected parser/programming errors are not suppressed.
 */
export function checkPages(root) {
  const pages = listPages();
  /** @type {string[]} */
  const problems = [];

  for (const path of Object.values(repositoryFiles)) {
    try {
      const target = localTarget({ source: path, href: '', root });
      if (!target.stats.isFile()) {
        throw new LinkError(path, '<repository file>', 'target is not a file');
      }
    } catch (error) {
      if (!(error instanceof LinkError)) throw error;
      problems.push(`Repository file ${JSON.stringify(path)}: ${error.reason}`);
    }
  }

  for (const page of pages) {
    /** @type {string} */
    let markdown;
    try {
      const target = localTarget({ source: page.source, href: '', root });
      if (!target.stats.isFile()) {
        throw new LinkError(page.source, '<source>', 'source is not a file');
      }
      markdown = readMarkdown(target.target, page.source, '<source>');
    } catch (error) {
      if (!(error instanceof LinkError)) throw error;
      problems.push(error.message);
      continue;
    }

    for (const link of linkTargets(markdown)) {
      try {
        if (link.kind === 'link') {
          resolveLink({ source: page.source, href: link.href, root, pages });
        } else if (!isExternal(link.href)) {
          const target = localTarget({ source: page.source, href: link.href, root });
          if (!target.stats.isFile()) {
            throw new LinkError(page.source, link.href, 'image target is not a file');
          }
        }
      } catch (error) {
        if (!(error instanceof LinkError)) throw error;
        problems.push(error.message);
      }
    }
  }

  return problems;
}
