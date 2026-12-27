// Vitest (07-testing.md sections 1 and 3): `tests/core` and `tests/build` run in Node, `tests/ui` in jsdom.
// Coverage is collected by @vitest/coverage-v8 through vitest-monocart-coverage: Vitest's own thresholds enforce
// 100 % for src/core and src/ui with unit tests alone, and the raw V8 data of all of src/ is kept for the merged gate
// of `npm run test:e2e`.
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';
import { vitestCoverage } from './e2e/fixtures/coverage-options.ts';

const FULL = { lines: 100, branches: 100, functions: 100, statements: 100 };

// Every run in UTC, the time zone of the CI runners: a time the page formats in the local zone (a `title` with the
// exact time, a date near midnight) then reads the same on a developer's machine as in CI, and a reference written
// locally cannot hold the local zone's hour (the markup references of `tests/ui/task-page`). The workers inherit it.
process.env.TZ = 'UTC';

// Where CI wants the JSON report of the run (platform-web.yml), besides Vitest's own two reporters there; the second
// run of `npm run test:coverage` clears the variable, or it would write over the report of the first.
const RESULTS = process.env.VITEST_RESULTS;

export default defineConfig({
  plugins: [react()],
  // The production JSX transform, as in the build: the browser's coverage ranges of JSX branches then line up with
  // Vitest's (the development runtime adds arguments, so its ranges end elsewhere; decision WEB-03).
  oxc: { jsx: { development: false } },
  test: {
    restoreMocks: true,
    // One worker per core (Vitest's default leaves one core to its main process): the main process only hands out files
    // and gathers results while the files run (about 5 % of a core, measured 2026-12-18), so the default left a quarter
    // of a 4-core CI runner idle; with every core the suite took 128 s instead of 135 s on a 4-core work VM.
    maxWorkers: '100%',
    ...(RESULTS ? { reporters: ['default', 'github-actions', 'json'], outputFile: { json: RESULTS } } : {}),
    projects: [
      {
        extends: true,
        test: { name: 'node', environment: 'node', include: ['tests/{core,build,scripts}/**/*.test.ts'] },
      },
      {
        extends: true,
        test: {
          name: 'ui',
          environment: 'jsdom',
          include: ['tests/ui/**/*.test.{ts,tsx}'],
          setupFiles: ['tests/ui/setup.ts'],
        },
      },
    ],
    coverage: {
      provider: 'custom',
      customProviderModule: './e2e/fixtures/coverage-provider.ts',
      include: ['src/**/*.{ts,tsx}'],
      exclude: ['src/**/*.d.ts'],
      thresholds: { 'src/core/**': FULL, 'src/ui/**': FULL },
      // @ts-expect-error option of vitest-monocart-coverage, passed through to monocart-coverage-reports
      coverageReportOptions: {
        ...vitestCoverage,
        // a run that ended before its report (killed, interrupted) leaves its cache behind, and the next run would
        // merge those stale sources in: an older version of a changed file then counts as a file of its own in the
        // merged gate, with the coverage of that old version (KOR-35)
        cleanCache: true,
      },
    },
  },
});
