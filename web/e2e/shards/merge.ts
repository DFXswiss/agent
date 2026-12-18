// The job `merge` of the Playwright shards (`plan.ts`): `node e2e/shards/merge.ts <dir>` in web/, where `<dir>` holds
// one directory per shard (`<dir>/<shard>/`, the `shard-out/` of `run.ts`) and the raw Vitest coverage is in place
// (`node_modules/.coverage/vitest/raw`). It fails unless
// 1. every shard of the plan left its output and its JSON report;
// 2. the shards together ran every test of the whole suite (`playwright test --list` of the full configuration)
//    exactly once (`inventoryGaps`);
// 3. the volume gate and the calm-page guard pass over the merged volume files of every shard (`mergeVolume`), and a
//    volume shard without its seed file fails;
// 4. every shard but the time to interactive (`WITHOUT_COVERAGE`) left browser coverage, and the merged coverage gate
//    passes over Vitest's data and the browser data of every shard - the same gates
//    (`fixtures/gates.ts`) the global teardown runs after a run of the whole suite.
import { spawnSync } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { WEB_DIR } from '../fixtures/env.ts';
import { runGates } from '../fixtures/gates.ts';
import { runDir } from '../volume/completeness.ts';
import {
  COVERAGE_OUT,
  inventoryGaps,
  mergeVolume,
  missingCoverage,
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

/** The whole suite as Playwright lists it (every project, no shard). */
function wholeSuite(): Report {
  const file = join(mkdtempSync(join(tmpdir(), 'e2e-list-')), REPORT_FILE);
  const list = spawnSync(join(WEB_DIR, 'node_modules', '.bin', 'playwright'), ['test', '--list', '--reporter=json'], {
    cwd: WEB_DIR,
    stdio: ['ignore', 'ignore', 'inherit'],
    env: { ...process.env, PLAYWRIGHT_JSON_OUTPUT_FILE: file },
  });
  if (list.status !== 0 || !existsSync(file)) throw new Error('playwright test --list of the whole suite failed');
  return JSON.parse(readFileSync(file, 'utf8')) as Report;
}

const root = resolve(process.argv[2] ?? '');
process.chdir(WEB_DIR);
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
const expected = testsOf(wholeSuite());
fail(inventoryGaps(expected, reports), 'test inventory');
console.log(
  `test inventory: all ${expected.length} tests of the whole suite ran, each in exactly one of ${known.length} shards`,
);
fail(mergeVolume(dirs, runDir(WEB_DIR)), 'volume files');
// only a shard whose tests open no instrumented page (the time to interactive, `WITHOUT_COVERAGE`) may leave no
// browser coverage; any other shard without it fails before the merged gate
const hasCoverage = (name: string) => existsSync(join(dirs[name]!, COVERAGE_OUT));
fail(missingCoverage(known, hasCoverage), 'browser coverage');
await runGates(
  WEB_DIR,
  known.filter(hasCoverage).map((name) => join(dirs[name]!, COVERAGE_OUT)),
);
// last, so a red shard still shows what the gates say about the merged data
fail(shardFailures(reports), 'failed tests');
console.log('merge: inventory, volume gate, calm pages, merged coverage and every test passed');
