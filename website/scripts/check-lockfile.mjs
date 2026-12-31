/** Check lockfile download origins; optionally repair recognized npm mirrors. */

import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { checkLockfile, fixLockfile } from './lib/lockfile-registry.mjs';

/**
 * Check or repair the website lockfile and report actionable failures.
 * @returns {void} Sets a failing exit code for unresolved policy violations.
 * @throws {Error} Invalid arguments, malformed JSON, and filesystem errors propagate.
 */
function main() {
  const args = process.argv.slice(2);
  if (args.length > 1 || args.some((arg) => arg !== '--fix')) {
    throw new Error('Usage: node scripts/check-lockfile.mjs [--fix]');
  }

  const file = fileURLToPath(new URL('../package-lock.json', import.meta.url));
  /** @type {unknown} */
  const lock = JSON.parse(readFileSync(file, 'utf8'));
  const fix = args.includes('--fix');

  if (fix) {
    const changed = fixLockfile(lock);
    if (changed > 0) writeFileSync(file, `${JSON.stringify(lock, null, 2)}\n`);
    console.log(`Rewrote ${changed} package URL(s) to the public npm registry.`);
  }

  const problems = checkLockfile(lock);
  if (problems.length) {
    console.error(`package-lock.json has ${problems.length} registry or theme problem(s):`);
    for (const problem of problems.slice(0, 10)) console.error(`- ${problem}`);
    if (problems.length > 10) console.error(`- ... and ${problems.length - 10} more`);

    const fixable = fix ? 0 : fixLockfile(structuredClone(lock));
    if (fixable > 0) {
      console.error(`Run \`npm run fix:lockfile\` to rewrite ${fixable} mirror URL(s).`);
    }
    if (fixable < problems.length) {
      console.error('Other downloads need a manual correction. Restore the exact theme URL and integrity; do not replace its hash with an unverified value.');
    }
    console.error('To install from the public registry, run `npm ci --registry=https://registry.npmjs.org/`.');
    process.exitCode = 1;
    return;
  }
  console.log('package-lock.json registry and theme checks passed.');
}

try {
  main();
} catch (error) {
  console.error(`Lockfile check failed: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
}
