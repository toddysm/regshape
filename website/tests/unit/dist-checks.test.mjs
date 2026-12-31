/** Exercise output-inventory, deployment-base, asset, and fragment failures. */

import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { checkDist, expectedHtmlPages } from '../../scripts/lib/dist-checks.mjs';

let workspace = '';
let directory = '';

/**
 * Write an output fixture, creating its parent directories.
 * @param {string} path Output-relative filename.
 * @param {string} content File contents.
 * @returns {void}
 * @throws {Error} Filesystem failures propagate.
 */
function write(path, content) {
  const file = join(directory, path);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, content);
}

beforeEach(() => {
  workspace = mkdtempSync(join(tmpdir(), 'regshape-dist-'));
  directory = join(workspace, 'dist');
  mkdirSync(directory);
});

afterEach(() => {
  if (workspace) rmSync(workspace, { recursive: true, force: true });
  workspace = '';
  directory = '';
});

describe('checkDist', () => {
  it('accepts the complete configured page inventory', () => {
    for (const page of expectedHtmlPages()) write(page, '<html><body></body></html>');
    expect(checkDist(directory)).toEqual([]);
  });

  it('reports both missing and unexpected HTML pages', () => {
    write('index.html', '<h1>Home</h1>');
    write('private/index.html', '<h1>Unpublished</h1>');
    const problems = checkDist(directory, ['index.html', 'guides/a/index.html']);
    expect(problems).toEqual([
      'guides/a/index.html: expected HTML page is missing',
      'private/index.html: unexpected HTML page',
    ]);
  });

  it('accepts relative URLs, queries, encoded ids, assets, and the shared header home', () => {
    write('index.html', `
      <header><a href="/">Shared home</a></header>
      <h1 id="home">Home</h1>
      <a href="#home">Here</a>
      <a href="guides/a/?view=full#caf%C3%A9">Guide</a>
      <a href="https://toddysm.github.io/regshape/guides/a/#two%20words">Absolute</a>
      <a href="//toddysm.github.io/regshape/guides/a/">Protocol relative</a>
      <a href="https://example.com/missing#ignored">External</a>
      <a href="mailto:example@example.com">Email</a>
      <link rel="stylesheet" href="/regshape/site.css">
      <img src="/regshape/logo.png" alt="Logo">
      <img src="data:image/png;base64,AA==" alt="Inline">
    `);
    write('guides/a/index.html', `
      <h1 id="caf&#233;">Guide</h1>
      <h2 id="two words">Section</h2>
      <a href="../../#home">Home</a>
    `);
    write('site.css', 'body { margin: 0; }');
    write('logo.png', 'fixture');
    expect(checkDist(directory, ['index.html', 'guides/a/index.html'])).toEqual([]);
  });

  it.each([
    ['href', '/guides/a/'],
    ['src', '/logo.png'],
    ['href', '/'],
    ['href', 'https://toddysm.github.io/other/'],
    ['href', '/regshape'],
    ['href', '/regshape/../secret.html'],
  ])('rejects an outside-base %s URL %s with page and link context', (attribute, href) => {
    write('index.html', `<main><a ${attribute}="${href}">Target</a></main>`);
    const problems = checkDist(directory, ['index.html']);
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain('index.html:');
    expect(problems[0]).toContain(JSON.stringify(href));
    expect(problems[0]).toContain('outside /regshape/');
  });

  it('does not exempt header images or other header routes', () => {
    write('index.html', '<header><img src="/"><a href="/other/">Other</a></header>');
    const problems = checkDist(directory, ['index.html']);
    expect(problems).toHaveLength(2);
    expect(problems.every((problem) => problem.includes('outside /regshape/'))).toBe(true);
  });

  it.each([
    ['href', '/regshape/missing/', 'target has no output file'],
    ['src', '/regshape/missing.png', 'target has no output file'],
    ['href', '#absent', 'target has no matching id "absent"'],
    ['href', '/regshape/guides/a/#absent', 'target has no matching id "absent"'],
    ['href', '/regshape/%ZZ/', 'invalid percent-encoded path'],
    ['href', '#%ZZ', 'invalid percent-encoded fragment'],
    ['href', '/regshape/%2e%2e%2fsecret.html', 'target escapes the build directory'],
    ['href', '/regshape/%5csecret.html', 'path contains a backslash'],
  ])('reports %s=%s precisely', (attribute, href, reason) => {
    write('index.html', `<h1 id="home">Home</h1><a ${attribute}="${href}">Target</a>`);
    write('guides/a/index.html', '<h1 id="guide">Guide</h1>');
    const problems = checkDist(directory, ['index.html', 'guides/a/index.html']);
    expect(problems).toHaveLength(1);
    expect(problems[0]).toContain(`index.html: ${attribute} ${JSON.stringify(href)}`);
    expect(problems[0]).toContain(reason);
  });

  it('requires a directory index and rejects trailing slashes on assets', () => {
    mkdirSync(join(directory, 'empty'));
    write('index.html', `
      <a href="/regshape/empty/">Empty</a>
      <img src="/regshape/logo.png/" alt="Logo">
    `);
    write('logo.png', 'fixture');
    const problems = checkDist(directory, ['index.html']);
    expect(problems).toHaveLength(2);
    expect(problems[0]).toContain('target has no output file');
    expect(problems[1]).toContain('trailing-slash URL does not name a directory');
  });

  it('rejects a referenced asset symlink outside the output directory', () => {
    const outside = join(workspace, 'outside.png');
    writeFileSync(outside, 'outside');
    symlinkSync(outside, join(directory, 'logo.png'));
    write('index.html', '<img src="/regshape/logo.png" alt="Logo">');
    expect(checkDist(directory, ['index.html'])).toEqual([
      'index.html: src "/regshape/logo.png": target symlink escapes the build directory',
    ]);
  });

  it('parses attributes rather than treating script text or comments as links', () => {
    write('index.html', `
      <!-- <a href="/missing/">Not an element</a> -->
      <script>const example = '<a href="/missing/">';</script>
      <h1 id="quoted&quot;id">Heading</h1>
      <a href="#quoted%22id">Heading link</a>
    `);
    expect(checkDist(directory, ['index.html'])).toEqual([]);
  });
});
