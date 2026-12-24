// The `test` of the shared specs (`e2e/shared/`, 07-testing.md section 6.1): in `ci` the fixtures of the suite (`test.ts`:
// coverage, lanes, CSP listener), in a run against a running system the request guard and the log
// (`environment-guard.ts`). Only the one that runs is loaded.
import type { test as suite } from './test.ts';

export { expect, type Page } from '@playwright/test';
export { CSP_BINDING } from './csp-listener.ts';
export { topic } from './topics.ts';

export const test: typeof suite =
  process.env.E2E_RUN_ENVIRONMENT === undefined
    ? (await import('./test.ts')).test
    : // the guard offers what a shared spec uses: page, context, request, newContext and cspViolations
      ((await import('./environment-guard.ts')).test as unknown as typeof suite);
