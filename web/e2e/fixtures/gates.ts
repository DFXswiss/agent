// The gates of a whole run of the Playwright suite (07-testing.md sections 3 and 8): the volume gate (every id a volume
// spec covers measured in both volume projects, when the data set was seeded; ADR-086 §4, KOR-35), the calm-page guard
// (an allow-listed route that passes now fails the run, ADR-796) and the merged coverage gate (Vitest + Playwright,
// 100 % lines and branches over src/). The global teardown runs them after a run of the whole suite; the job `merge`
// of the CI shards (`e2e/shards/merge.ts`) runs the same function over the merged data of every shard.
import { calmTable, readCalm, stalePasses } from '../volume/calm-allow.ts';
import { runtimeGaps, unseedable } from '../volume/completeness.ts';
import { UNSEEDABLE } from '../volume/gaps.ts';
import { E2E_RAW, mergedCoverage, REQUIRED_PCT, VITEST_RAW } from './coverage-options.ts';
import { mergedGate } from './coverage.ts';

/**
 * Prints the findings and throws on the first failed gate. `webDir` holds the run's volume files
 * (`test-results/.volume`); `browserRaw` names the raw browser coverage (this run's, or one directory per shard);
 * `gate` is the merged coverage gate.
 */
export async function runGates(
  webDir: string,
  browserRaw: readonly string[] = [E2E_RAW],
  gate: typeof mergedGate = mergedGate,
): Promise<void> {
  const unmeasured = runtimeGaps(webDir, UNSEEDABLE);
  for (const [id, reason] of Object.entries(unseedable(webDir)))
    console.log(`volume gate: known gap ${id} – the data set cannot contain it: ${reason}`);
  if (unmeasured.length) console.log(`volume gate: covered but not measured:\n  ${unmeasured.join('\n  ')}`);
  const calm = readCalm(webDir);
  const stale = stalePasses(calm);
  if (calm.length) console.log(`calm pages (ADR-796):\n  ${calmTable(calm).join('\n  ')}`);
  if (stale.length) console.log(`calm pages: allow-listed but passing:\n  ${stale.join('\n  ')}`);
  const { lines, branches, missing, passed } = await gate({
    ...mergedCoverage,
    inputDir: [VITEST_RAW, ...browserRaw],
  });
  console.log(
    `merged web coverage: lines ${lines} %, branches ${branches} % (src/ui branches from Vitest alone; required ${REQUIRED_PCT} %)`,
  );
  if (missing.length) console.log(`sources without any coverage data: ${missing.join(', ')}`);
  if (unmeasured.length) throw new Error(`volume gate: ${unmeasured.length} covered ids not measured in both projects`);
  if (stale.length) throw new Error(`calm pages: ${stale.length} allow-listed routes pass now – remove them`);
  if (!passed) throw new Error(`merged web coverage below ${REQUIRED_PCT} %`);
}
