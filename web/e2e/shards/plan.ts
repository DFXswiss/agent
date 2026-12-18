// The shards of the Playwright suite in CI (07-testing.md, `platform-web-e2e.yml`): each shard is a job on a runner of
// its own with its own PostgreSQL and its own hubs (the lanes of `fixtures/env.ts` that its projects need), so no lane
// shares the runner's four cores with a lane of another shard. The job `merge` then proves that the shards together
// ran the whole suite, every test exactly once (`inventoryGaps`), and runs the gates of the global teardown over the
// merged data of all shards: the merged coverage gate and the volume gate (`merge.ts`). Nothing here imports
// Playwright, so Vitest checks it (`tests/scripts/e2e-shards.test.ts`).
//
// A shard names Playwright projects and, for a lane too long for one runner, a part of them (`--shard i/n`): Playwright
// deals the tests of the named projects out to the parts, and each part brings its own hub of the lane (and, for a
// volume lane, its own data set). The limits stay those of `playwright.config.ts` on a four-core runner: test and
// expect timeouts, workers per lane, retries and the volume budgets are not touched.
import { appendFileSync, copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { join } from 'node:path';

/** One job of the matrix: its name (the matrix value) and the arguments of `playwright test`. */
export interface Shard {
  readonly name: string;
  readonly args: readonly string[];
}

const projects = (...names: string[]): string[] => names.map((name) => `--project=${name}`);

/** The projects of the time to interactive (`TIME_TO_INTERACTIVE` of playwright.config.ts). */
const PERFORMANCE = ['performance', 'performance-mobile', 'performance-mobile-iphone'];

/**
 * The shards, in the order of the workflow's matrix. The volume lanes and the desktop device lane run one test at a time
 * (one worker each) and took the longest; they are split in parts. The time to interactive runs alone, on a quiet
 * runner (`--no-deps`: its dependency on the rest of the suite is replaced by the job `merge`, which fails when any
 * shard failed).
 */
export const SHARDS: readonly Shard[] = [
  ...[1, 2, 3].map((part) => ({ name: `volume-${part}`, args: [...projects('volume'), `--shard=${part}/3`] })),
  ...[1, 2, 3].map((part) => ({
    name: `volume-mobile-${part}`,
    args: [...projects('volume-mobile'), `--shard=${part}/3`],
  })),
  ...[1, 2].map((part) => ({
    name: `devices-${part}`,
    args: [...projects('devices', 'attention-volume'), `--shard=${part}/2`],
  })),
  { name: 'mobile-devices', args: projects('mobile-devices') },
  { name: 'mobile-iphone-devices', args: projects('mobile-iphone-devices') },
  ...[1, 2].map((part) => ({
    name: `main-${part}`,
    args: [...projects('desktop', 'mobile', 'mobile-iphone'), `--shard=${part}/2`],
  })),
  { name: 'performance', args: [...projects(...PERFORMANCE), '--no-deps'] },
];

/**
 * The projects whose specs open no page through the coverage fixture (`fixtures/test.ts`): `performance.spec.ts`
 * imports `@playwright/test` directly, and the volume specs open their pages through `volume/fixtures.ts`, which
 * collects no browser coverage on purpose (the precise V8 counters would distort the measured views). As before the
 * shards, a run of the whole suite gets no browser coverage from them either.
 */
const WITHOUT_COVERAGE_PROJECTS: readonly string[] = [...PERFORMANCE, 'volume', 'volume-mobile'];

/** The projects a shard runs (its `--project=` arguments). */
export const projectsOf = (shard: Shard): string[] =>
  shard.args.filter((arg) => arg.startsWith('--project=')).map((arg) => arg.slice('--project='.length));

/**
 * The shards that run only such projects, so they leave no browser coverage: the time to interactive and the volume
 * shards. Every other shard must leave it, or the job `merge` fails (a lost coverage upload would otherwise only show
 * as a gap if no other shard covers the same code).
 */
export const WITHOUT_COVERAGE: readonly string[] = SHARDS.filter((shard) =>
  projectsOf(shard).every((project) => WITHOUT_COVERAGE_PROJECTS.includes(project)),
).map((shard) => shard.name);

/** The shards of `names` that should have left browser coverage but did not (`has`: whether a shard left it). */
export function missingCoverage(names: readonly string[], has: (name: string) => boolean): string[] {
  return names
    .filter((name) => !WITHOUT_COVERAGE.includes(name) && !has(name))
    .map((name) => `shard ${name}: no browser coverage`);
}

/** The shard of a matrix value; an unknown name throws (a matrix entry without a plan would test nothing). */
export function shardOf(name: string): Shard {
  const shard = SHARDS.find((entry) => entry.name === name);
  if (!shard) throw new Error(`unknown shard ${name}; known: ${SHARDS.map((entry) => entry.name).join(', ')}`);
  return shard;
}

/** The environment variable that marks a run as one shard: its global teardown keeps the data for `merge`. */
export const SHARD_VARIABLE = 'WEB_E2E_SHARD';

/** What a shard leaves for `merge`, below `web/` (no hidden directory, so the artifact upload takes everything). */
export const SHARD_OUT = 'shard-out';
export const REPORT_FILE = 'report.json';
export const COVERAGE_OUT = 'coverage-raw';
export const VOLUME_OUT = 'volume';

/** A test of a Playwright JSON report (`--list` or a run): its project, place and title, and whether it ran. */
export interface ListedTest {
  readonly key: string;
  readonly ran: boolean;
  /** Playwright's verdict `unexpected`: the test failed (the suite has no retries, so there is no `flaky`). */
  readonly failed: boolean;
}

interface ReportTest {
  readonly projectName: string;
  readonly status?: string;
  readonly results?: readonly unknown[];
}

interface ReportSpec {
  readonly title: string;
  readonly file: string;
  readonly line: number;
  readonly column: number;
  readonly tests: readonly ReportTest[];
}

interface ReportSuite {
  readonly title: string;
  readonly specs?: readonly ReportSpec[];
  readonly suites?: readonly ReportSuite[];
}

/** A Playwright JSON report (`--reporter=json`), as far as the inventory reads it. */
export interface Report {
  readonly suites?: readonly ReportSuite[];
  readonly errors?: readonly unknown[];
}

/**
 * Every test of a report: `<project> › <file>:<line>:<column> › <describe titles and test title>`; a test ran when
 * it has at least one result (a skipped test has one, a test the run never reached has none).
 */
export function testsOf(report: Report): ListedTest[] {
  const found: ListedTest[] = [];
  const walk = (suite: ReportSuite, titles: readonly string[]) => {
    for (const spec of suite.specs ?? []) {
      for (const test of spec.tests) {
        const title = [...titles, spec.title].join(' › ');
        found.push({
          key: `${test.projectName} › ${spec.file}:${spec.line}:${spec.column} › ${title}`,
          ran: (test.results ?? []).length > 0,
          failed: test.status === 'unexpected' || test.status === 'flaky',
        });
      }
    }
    for (const child of suite.suites ?? []) walk(child, [...titles, child.title]);
  };
  // a file's suite carries the file name as its title, which the key already holds
  for (const file of report.suites ?? []) walk(file, []);
  return found;
}

/**
 * The inventory check of `merge`: every test of the whole suite (`expected`, `playwright test --list`) must have run in
 * exactly one shard. Returns one line per problem: a test no shard ran, a test that ran in more than one shard or more
 * than once in one, a test of a shard that the whole suite does not list, and a shard without any test.
 */
export function inventoryGaps(expected: readonly ListedTest[], shards: Readonly<Record<string, Report>>): string[] {
  const problems: string[] = [];
  const seen = new Map<string, string[]>();
  for (const [name, report] of Object.entries(shards)) {
    const tests = testsOf(report);
    if (!tests.length) problems.push(`shard ${name}: no test`);
    for (const test of tests) {
      if (!test.ran) problems.push(`shard ${name}: did not run ${test.key}`);
      else seen.set(test.key, [...(seen.get(test.key) ?? []), name]);
    }
  }
  const listed = new Set(expected.map((test) => test.key));
  if (listed.size !== expected.length) problems.push('the list of the whole suite names a test twice');
  for (const key of listed) {
    const where = seen.get(key) ?? [];
    if (!where.length) problems.push(`no shard ran ${key}`);
    else if (where.length > 1) problems.push(`ran ${where.length} times (${where.join(', ')}): ${key}`);
  }
  for (const key of seen.keys()) if (!listed.has(key)) problems.push(`not in the whole suite: ${key}`);
  return problems.sort();
}

/** The failed tests and the run errors (a failed global setup or teardown) of every shard's report. */
export function shardFailures(shards: Readonly<Record<string, Report>>): string[] {
  return Object.entries(shards).flatMap(([name, report]) => [
    ...testsOf(report)
      .filter((test) => test.failed)
      .map((test) => `shard ${name}: failed ${test.key}`),
    ...(report.errors ?? []).map(() => `shard ${name}: an error outside the tests (see the shard's log)`),
  ]);
}

/** The shards of `SHARDS` without an output directory in `present` (the names of the downloaded shard outputs). */
export function missingShards(present: readonly string[]): string[] {
  return SHARDS.map((shard) => shard.name).filter((name) => !present.includes(name));
}

/** The projects of the volume gate (`VOLUME_PROJECTS` of `volume/completeness.ts`). */
const VOLUME_PROJECT_ARGS = ['--project=volume', '--project=volume-mobile'];

/** Whether a shard runs a volume project, so it must leave the seed file of its data set. */
export const seedsData = (shard: Shard): boolean => shard.args.some((arg) => VOLUME_PROJECT_ARGS.includes(arg));

/**
 * Merges the volume files of the shards (`<shard dir>/volume`, a copy of each shard's `test-results/.volume`) into
 * `target`, the run directory the gates read: the lines of every `*.jsonl` (measurements, calm records) one after
 * the other, and every seed file under a name of its own per shard (`seed-<project>-<shard>.json`), so the volume
 * gate sees every data set. Returns one line per volume shard without a seed file: without it the gate would not know
 * that its data set was seeded, and its missing measurements would pass unseen.
 */
export function mergeVolume(shardDirs: Readonly<Record<string, string>>, target: string): string[] {
  rmSync(target, { recursive: true, force: true });
  mkdirSync(target, { recursive: true });
  const problems: string[] = [];
  for (const [name, dir] of Object.entries(shardDirs)) {
    const volume = join(dir, VOLUME_OUT);
    const files = existsSync(volume) ? readdirSync(volume).sort() : [];
    for (const file of files) {
      const seed = /^seed-(.+)\.json$/.exec(file);
      if (seed) copyFileSync(join(volume, file), join(target, `seed-${seed[1]}-${name}.json`));
      else if (file.endsWith('.jsonl')) {
        const text = readFileSync(join(volume, file), 'utf8');
        appendFileSync(join(target, file), text.endsWith('\n') || !text ? text : `${text}\n`);
      }
    }
    const shard = SHARDS.find((entry) => entry.name === name);
    if (shard && seedsData(shard) && !files.some((file) => file.startsWith('seed-')))
      problems.push(`shard ${name}: no seed file of its volume data set`);
  }
  return problems;
}
