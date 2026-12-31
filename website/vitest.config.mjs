/** Run only Node-based shared-logic tests; Playwright owns browser tests. */

import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    environment: 'node',
    include: ['tests/unit/**/*.test.mjs'],
    clearMocks: true,
  },
});
