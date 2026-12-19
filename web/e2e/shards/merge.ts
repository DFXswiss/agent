// The job `merge` of the Playwright shards (`plan.ts`): `node e2e/shards/merge.ts <dir>` in web/, where `<dir>` holds
// one directory per shard (`<dir>/<shard>/`, the `shard-out/` of `run.ts`) and the raw Vitest coverage is in place
// (`node_modules/.coverage/vitest/raw`). It fails unless
// 1. every shard of the plan left its output and its JSON report;
// 2. the shards together ran every test of the whole suite (`playwright test --list` of the full configuration)
//    exactly once (`inventoryGaps`);
// 3. the volume files of every shard merge (`mergeVolume`): a volume shard without a valid seed file fails, and so does
//    a `seed-*.json` that is no seed;
// 4. every shard but the time to interactive and the volume shards (`WITHOUT_COVERAGE`) left browser coverage the
//    merged gate can read (`coverageState`: every file readable, at least one coverage file with coverage data);
// 5. the gates of a whole run pass over the merged data - the volume gate, the calm-page guard and the merged coverage
//    gate over Vitest's data and the browser data of every shard: the same function (`fixtures/gates.ts`) the global
//    teardown runs after a run of the whole suite;
// 6. no test of any shard failed (checked last, so a red shard still shows what the gates say).
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { WEB_DIR } from '../fixtures/env.ts';
import { runGates } from '../fixtures/gates.ts';
import { runDir } from '../volume/completeness.ts';
import {
  COVERAGE_OUT,
  coverageProblems,
  coverageState,
  inventoryGaps,
  mergeVolume,
  missingShards,
  REPORT_FILE,
  type Report,
  shardFailures,
  SHARDS,
  testsOf,
} from './plan.ts';

function fail(problems: readonly string[], what: string): void {
  if (!problems.length) return;
  console.log(`${what}:\n  ${problems.join('\n  ')}`);
  throw new Error(`${what}: ${problems.length} problems`);
}

/** The whole suite as Playwright lists it (every project, no shard), with the Playwright binary `playwright`. */
export function wholeSuite(
  webDir: string = WEB_DIR,
  playwright: string = join(webDir, 'node_modules', '.bin', 'playwright'),
): Report {
  const file = join(mkdtempSync(join(tmpdir(), 'e2e-list-')), REPORT_FILE);
  const list = spawnSync(playwright, ['test', '--list', '--reporter=json'], {
    cwd: webDir,
    stdio: ['ignore', 'ignore', 'inherit'],
    env: { ...process.env, PLAYWRIGHT_JSON_OUTPUT_FILE: file },
  });
  if (list.status !== 0 || !existsSync(file)) throw new Error('playwright test --list of the whole suite failed');
  return JSON.parse(readFileSync(file, 'utf8')) as Report;
}

/** What `mergeShards` works with: the web directory, the list of the whole suite and the gates of a whole run. */
export interface MergeInputs {
  readonly webDir?: string;
  readonly list?: () => Report;
  readonly gates?: (webDir: string, browserRaw: readonly string[]) => Promise<void>;
}

/** Checks the shard outputs below `root` and runs the gates over their merged data; throws on the first failure. */
export async function mergeShards(root: string, inputs: MergeInputs = {}): Promise<void> {
  const webDir = inputs.webDir ?? WEB_DIR;
  const list = inputs.list ?? (() => wholeSuite(webDir));
  const gates = inputs.gates ?? runGates;
  const present = readdirSync(root).filter((name) => statSync(join(root, name)).isDirectory());
  const known = SHARDS.map((shard) => shard.name);
  fail(
    [
      ...missingShards(present).map((name) => `shard ${name}: no output`),
      ...present.filter((name) => !known.includes(name)).map((name) => `${name}: no shard of the plan`),
      ...known
        .filter((name) => present.includes(name) && !existsSync(join(root, name, REPORT_FILE)))
        .map((name) => `shard ${name}: no ${REPORT_FILE}`),
    ],
    'shard outputs',
  );
  const dirs = Object.fromEntries(known.map((name) => [name, join(root, name)]));
  const reports = Object.fromEntries(
    known.map((name) => [name, JSON.parse(readFileSync(join(dirs[name]!, REPORT_FILE), 'utf8')) as Report]),
  );
  const expected = testsOf(list());
  fail(inventoryGaps(expected, reports), 'test inventory');
  console.log(
    `test inventory: all ${expected.length} tests of the whole suite ran, each in exactly one of ${known.length} shards`,
  );
  fail(mergeVolume(dirs, runDir(webDir)), 'volume files');
  // a directory alone proves no coverage: monocart passes over one without coverage data, so the gate gets only valid
  // outputs
  const coverage = new Map(known.map((name) => [name, coverageState(join(dirs[name]!, COVERAGE_OUT))]));
  fail(
    coverageProblems(known, (name) => coverage.get(name)!),
    'browser coverage',
  );
  await gates(
    webDir,
    known.filter((name) => coverage.get(name)!.kind === 'valid').map((name) => join(dirs[name]!, COVERAGE_OUT)),
  );
  fail(shardFailures(reports), 'failed tests');
  console.log('merge: inventory, volume gate, calm pages, merged coverage and every test passed');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const root = resolve(process.argv[2] ?? '');
  process.chdir(WEB_DIR);
  await mergeShards(root);
}
