/** Run production-output validation from any working directory. */

import { fileURLToPath } from 'node:url';
import { checkDist } from './lib/dist-checks.mjs';

/**
 * Validate the site's dist directory and report all discovered problems.
 * @returns {void} Sets a failing exit code when validation fails.
 * @throws {Error} Unreadable output and unexpected validation errors propagate.
 */
function main() {
  const directory = fileURLToPath(new URL('../dist/', import.meta.url));
  const problems = checkDist(directory);
  if (problems.length) {
    console.error(`Built site has ${problems.length} problem(s):`);
    for (const problem of problems) console.error(`- ${problem}`);
    process.exitCode = 1;
    return;
  }
  console.log('Built pages, internal links, assets, and fragments passed validation.');
}

try {
  main();
} catch (error) {
  console.error(`Built-output check failed: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
}
