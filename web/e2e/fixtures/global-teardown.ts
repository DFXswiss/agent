// After the Playwright suite: write the browser coverage, then run the gates of a whole run (`gates.ts`): the volume
// gate, the calm-page guard and the merged coverage gate (07-testing.md sections 3 and 8; ADR-086 §4, ADR-796). A run
// that is one shard of CI (`WEB_E2E_SHARD`, `e2e/shards/plan.ts`) holds only a part of the suite: it keeps its browser
// coverage and volume files for the job `merge`, which runs the same gates over every shard's data.
import { CoverageReport } from 'monocart-coverage-reports';
import { SHARD_VARIABLE } from '../shards/plan.ts';
import { e2eCoverage } from './coverage-options.ts';
import { WEB_DIR } from './env.ts';
import { runGates } from './gates.ts';

/** Writes the run's browser coverage (`write`), then runs the gates unless the run is the shard `shard`. */
export async function finishRun(
  shard: string | undefined,
  write: () => Promise<unknown> = () => new CoverageReport(e2eCoverage).generate(),
  gates: (webDir: string) => Promise<void> = runGates,
): Promise<void> {
  await write();
  if (shard) {
    console.log(`shard ${shard}: coverage and volume files kept; the gates run in the job merge over every shard`);
    return;
  }
  await gates(WEB_DIR);
}

export default async function globalTeardown() {
  process.chdir(WEB_DIR);
  await finishRun(process.env[SHARD_VARIABLE]);
}
