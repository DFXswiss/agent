// After the Playwright suite: write the browser coverage, then run the gates of a whole run (`gates.ts`): the volume
// gate, the calm-page guard and the merged coverage gate (07-testing.md sections 3 and 8; ADR-086 §4, ADR-796). A run
// marked as a part of the suite (`WEB_E2E_SHARD`, `e2e/shards/plan.ts`), as each heavy run of the browser suite is
// (`tests/platform/heavy-suites.json`), keeps its browser coverage and volume files and runs none of these gates.
import { CoverageReport, type CoverageReportOptions } from 'monocart-coverage-reports';
import { SHARD_VARIABLE } from '../shards/plan.ts';
import { e2eCoverage } from './coverage-options.ts';
import { WEB_DIR } from './env.ts';
import { runGates } from './gates.ts';

/** Writes the raw browser coverage of the run from the coverage cache of its pages (`fixtures/test.ts`). */
export async function writeBrowserCoverage(options: CoverageReportOptions = e2eCoverage): Promise<void> {
  await new CoverageReport(options).generate();
}

/** Writes the run's browser coverage (`write`), then runs the gates unless the run is the shard `shard`. */
export async function finishRun(
  shard: string | undefined,
  write: () => Promise<void> = writeBrowserCoverage,
  gates: (webDir: string) => Promise<void> = runGates,
): Promise<void> {
  await write();
  if (shard) {
    console.log(`shard ${shard}: coverage and volume files kept; the gates need a run of the whole suite`);
    return;
  }
  await gates(WEB_DIR);
}

/** Playwright's global teardown (its argument, the configuration, is not needed). */
export default async function globalTeardown(
  _config?: unknown,
  env: NodeJS.ProcessEnv = process.env,
  finish: (shard: string | undefined) => Promise<void> = finishRun,
): Promise<void> {
  process.chdir(WEB_DIR);
  await finish(env[SHARD_VARIABLE]);
}
