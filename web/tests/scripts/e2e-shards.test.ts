// The shards of the Playwright suite (`e2e/shards/plan.ts`): each shard has its own name, and the
// checks over their outputs find a missing shard, a test that no shard or two shards ran, a failed
// test and a volume shard without its seed file; and the gates of a whole run.
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { E2E_RAW, e2eCoverage, mergedCoverage, VITEST_RAW } from '../../e2e/fixtures/coverage-options.ts';
import { mergedGate } from '../../e2e/fixtures/coverage.ts';
import { WEB_DIR as FIXTURE_WEB_DIR } from '../../e2e/fixtures/env.ts';
import { runGates } from '../../e2e/fixtures/gates.ts';
import globalTeardown, { finishRun, writeBrowserCoverage } from '../../e2e/fixtures/global-teardown.ts';
import {
  type CoverageState,
  coverageProblems,
  coverageState,
  inventoryGaps,
  mergeVolume,
  missingShards,
  type Report,
  seedsData,
  shardFailures,
  shardOf,
  SHARDS,
  testsOf,
  validSeed,
  WITHOUT_COVERAGE,
} from '../../e2e/shards/plan.ts';
import { readCalm } from '../../e2e/volume/calm-allow.ts';
import { readMeasured, runDir, unseedable } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

function scratch(): string {
  const base = join(WEB_DIR, 'node_modules', '.tmp');
  mkdirSync(base, { recursive: true });
  return mkdtempSync(join(base, 'shards-'));
}

/** A report of one file with a describe block: `tests` are [project, title, results, status]. */
function report(tests: [string, string, number, string?][]): Report {
  const spec = (title: string, project: string, results: number, status?: string) => ({
    title,
    file: 'a.spec.ts',
    line: title.length,
    column: 3,
    tests: [
      {
        projectName: project,
        ...(status !== undefined && { status }),
        results: Array.from({ length: results }, () => ({})),
      },
    ],
  });
  return {
    suites: [
      {
        title: 'a.spec.ts',
        specs: [],
        suites: [
          {
            title: 'group',
            specs: tests.map(([project, title, results, status]) => spec(title, project, results, status)),
          },
        ],
      },
    ],
  };
}

describe('the plan', () => {
  it('names each shard once', () => {
    const names = SHARDS.map((shard) => shard.name);
    expect(new Set(names).size).toBe(names.length);
  });

  it('runs every lane project and the time to interactive without its dependencies', () => {
    const named = new Set(SHARDS.flatMap((shard) => shard.args.filter((arg) => arg.startsWith('--project='))));
    expect([...named].sort()).toEqual(
      [
        'attention-volume',
        'desktop',
        'devices',
        'mobile',
        'mobile-devices',
        'mobile-iphone',
        'mobile-iphone-devices',
        'performance',
        'performance-mobile',
        'performance-mobile-iphone',
        'volume',
        'volume-mobile',
      ].map((project) => `--project=${project}`),
    );
    expect(shardOf('performance').args).toContain('--no-deps');
    // every part of a split project: 1/n ... n/n, each once
    const parts = new Map<string, string[]>();
    for (const shard of SHARDS) {
      const part = shard.args.find((arg) => arg.startsWith('--shard='));
      if (part) {
        const key = shard.args.filter((arg) => arg !== part).join(' ');
        parts.set(key, [...(parts.get(key) ?? []), part.slice('--shard='.length)]);
      }
    }
    for (const found of parts.values()) {
      const count = found.length;
      expect(found).toEqual(Array.from({ length: count }, (_, index) => `${index + 1}/${count}`));
    }
  });

  it('refuses an unknown shard and finds the missing ones', () => {
    expect(() => shardOf('nope')).toThrow(/unknown shard nope; known: volume-1/);
    expect(missingShards(SHARDS.map((shard) => shard.name))).toEqual([]);
    expect(missingShards(SHARDS.slice(1).map((shard) => shard.name))).toEqual([SHARDS[0]!.name]);
    expect(seedsData(shardOf('volume-mobile-2'))).toBe(true);
    expect(seedsData(shardOf('main-1'))).toBe(false);
  });

  it('requires browser coverage from every shard but the time to interactive and the volume shards', () => {
    const names = SHARDS.map((shard) => shard.name);
    // the shards that run only projects without the coverage fixture (develop e7a9476e: the job `merge` asked the six
    // volume shards for coverage they never collect, job 155476466212)
    expect([...WITHOUT_COVERAGE].sort()).toEqual(
      [
        'performance',
        'volume-1',
        'volume-2',
        'volume-3',
        'volume-mobile-1',
        'volume-mobile-2',
        'volume-mobile-3',
      ].sort(),
    );
    const valid: CoverageState = { kind: 'valid' };
    const absent: CoverageState = { kind: 'absent' };
    const left = (name: string): CoverageState => (WITHOUT_COVERAGE.includes(name) ? absent : valid);
    expect(coverageProblems(names, left)).toEqual([]);
    expect(coverageProblems(names, (name) => (name === 'main-2' ? absent : left(name)))).toEqual([
      'shard main-2: no browser coverage',
    ]);
    // a shard with one project of the coverage fixture still must leave it (attention-volume is a device lane)
    expect(coverageProblems(names, (name) => (name === 'devices-1' ? absent : left(name)))).toEqual([
      'shard devices-1: no browser coverage',
    ]);
    // a required shard's output the gate cannot read is a problem; an exempt shard's output is never required
    const invalid: CoverageState = { kind: 'invalid', reason: 'no coverage file' };
    expect(
      coverageProblems(names, (name) => (name === 'main-1' || name === 'volume-1' ? invalid : left(name))),
    ).toEqual(['shard main-1: unreadable browser coverage (no coverage file)']);
    // performance.spec.ts opens its pages with Playwright's own `test`, without the coverage fixture
    const spec = readFileSync(join(WEB_DIR, 'e2e', 'performance.spec.ts'), 'utf8');
    expect(spec).toMatch(/import \{[^}]*\btest\b[^}]*\} from '@playwright\/test'/);
    expect(spec).toContain('This spec does not use the coverage fixture');
    // every volume spec opens its pages through volume/fixtures.ts, which extends Playwright's own `test` and starts no
    // page coverage
    const volume = join(WEB_DIR, 'e2e', 'volume');
    const fixtures = readFileSync(join(volume, 'fixtures.ts'), 'utf8');
    expect(fixtures).toMatch(/import \{[^}]*\btest as base\b[^}]*\} from '@playwright\/test'/);
    expect(fixtures).toContain('No browser coverage here');
    expect(fixtures).not.toContain('startJSCoverage');
    for (const file of readdirSync(volume).filter((name) => name.endsWith('.spec.ts'))) {
      const code = readFileSync(join(volume, file), 'utf8');
      expect(code, file).toMatch(/import \{[^}]*\btest\b[^}]*\} from '\.\/fixtures\.ts'/);
      expect(code, file).not.toContain('fixtures/test.ts');
    }
  });
});

describe('the test inventory', () => {
  const whole = testsOf(
    report([
      ['desktop', 'one', 0],
      ['desktop', 'two', 0],
      ['mobile', 'one', 0],
    ]),
  );

  it('keys a test by project, place and title path, and knows whether it ran or failed', () => {
    expect(
      testsOf(
        report([
          ['desktop', 'one', 1, 'unexpected'],
          ['mobile', 'two', 0],
        ]),
      ),
    ).toEqual([
      { key: 'desktop › a.spec.ts:3:3 › group › one', ran: true, failed: true },
      { key: 'mobile › a.spec.ts:3:3 › group › two', ran: false, failed: false },
    ]);
    expect(testsOf({})).toEqual([]);
  });

  it('passes when every test ran in exactly one shard', () => {
    const shards = {
      a: report([
        ['desktop', 'one', 1],
        ['desktop', 'two', 1, 'skipped'],
      ]),
      b: report([['mobile', 'one', 1]]),
    };
    expect(inventoryGaps(whole, shards)).toEqual([]);
    expect(shardFailures(shards)).toEqual([]);
  });

  it('fails for a test no shard ran, ran twice, never reached, unknown, and for an empty shard', () => {
    const shards = {
      a: report([
        ['desktop', 'one', 1],
        ['desktop', 'two', 0],
        ['mobile', 'one', 1],
      ]),
      b: report([
        ['mobile', 'one', 1],
        ['webkit', 'one', 1],
      ]),
      c: { suites: [] },
    };
    expect(inventoryGaps(whole, shards)).toEqual([
      'no shard ran desktop › a.spec.ts:3:3 › group › two',
      'not in the whole suite: webkit › a.spec.ts:3:3 › group › one',
      'ran 2 times (a, b): mobile › a.spec.ts:3:3 › group › one',
      'shard a: did not run desktop › a.spec.ts:3:3 › group › two',
      'shard c: no test',
    ]);
    expect(inventoryGaps([...whole, whole[0]!], { a: report([['desktop', 'one', 1]]) })).toContain(
      'the list of the whole suite names a test twice',
    );
  });

  it('counts a test without results as not run, also below a suite without specs of its own', () => {
    // a shard stopped before a test (job timeout, a crashed worker): the report lists the test without `results`, and
    // a file whose tests all sit in describe blocks has a file suite without `specs`
    const stopped: Report = {
      suites: [
        {
          title: 'a.spec.ts',
          suites: [
            {
              title: 'group',
              specs: [
                {
                  title: 'one',
                  file: 'a.spec.ts',
                  line: 3,
                  column: 3,
                  tests: [{ projectName: 'desktop', results: [{}] }],
                },
                { title: 'two', file: 'a.spec.ts', line: 3, column: 3, tests: [{ projectName: 'desktop' }] },
              ],
            },
          ],
        },
      ],
    };
    // not by its name alone: `vitest list` takes `testsOf(stopped)` for a test called "stopped"
    expect(testsOf({ ...stopped })).toEqual([
      { key: 'desktop › a.spec.ts:3:3 › group › one', ran: true, failed: false },
      { key: 'desktop › a.spec.ts:3:3 › group › two', ran: false, failed: false },
    ]);
    // the inventory then names the test the shard never reached instead of counting it as run
    expect(inventoryGaps(whole, { a: stopped, b: report([['mobile', 'one', 1]]) })).toEqual([
      'no shard ran desktop › a.spec.ts:3:3 › group › two',
      'shard a: did not run desktop › a.spec.ts:3:3 › group › two',
    ]);
  });

  it('names failed tests and errors outside the tests', () => {
    const shards = {
      a: report([
        ['desktop', 'one', 1, 'unexpected'],
        ['desktop', 'two', 1, 'flaky'],
      ]),
      b: { ...report([['mobile', 'one', 1, 'expected']]), errors: [{ message: 'teardown' }] },
    };
    expect(shardFailures(shards)).toEqual([
      'shard a: failed desktop › a.spec.ts:3:3 › group › one',
      'shard a: failed desktop › a.spec.ts:3:3 › group › two',
      "shard b: an error outside the tests (see the shard's log)",
    ]);
  });
});

describe('the merged volume files', () => {
  function shard(root: string, name: string, files: Record<string, string>): string {
    const dir = join(root, name);
    mkdirSync(join(dir, 'volume'), { recursive: true });
    for (const [file, text] of Object.entries(files)) writeFileSync(join(dir, 'volume', file), text);
    return dir;
  }
  const line = (project: string, id: string) => JSON.stringify({ project, id });
  /** A seed file as `volume/data.ts` writes it: the data set with its counts (and `override`). */
  const seedText = (extra: Record<string, unknown> = {}) =>
    JSON.stringify({ org: 'o', counts: { tasks: 3000, sessions: 12 }, override: {}, ...extra });

  it('joins the measurements and calm records and keeps every seed under a name of its own', () => {
    const root = scratch();
    const target = join(root, 'web', 'test-results', '.volume');
    mkdirSync(target, { recursive: true });
    writeFileSync(join(target, 'stale.jsonl'), 'old\n');
    const dirs = {
      'volume-1': shard(root, 'volume-1', {
        'seed-volume.json': seedText(),
        'measured.jsonl': `${line('volume', 'route:/a')}`,
        'calm.jsonl': '',
        'lane-volume.error': 'x',
      }),
      'volume-mobile-1': shard(root, 'volume-mobile-1', {
        'seed-volume-mobile.json': seedText({ unseedable: { 'route:/z': 'refused' } }),
        'measured.jsonl': `${line('volume-mobile', 'route:/a')}\n`,
        'calm.jsonl': `${JSON.stringify({ project: 'volume-mobile', id: 'route:/', desktop: {}, phone: {} })}\n`,
      }),
      'main-1': join(root, 'main-1'),
    };
    expect(mergeVolume(dirs, target)).toEqual([]);
    expect(readdirSync(target).sort()).toEqual([
      'calm.jsonl',
      'measured.jsonl',
      'seed-volume-mobile-volume-mobile-1.json',
      'seed-volume-volume-1.json',
    ]);
    const web = join(root, 'web');
    expect(readMeasured(web)).toEqual([
      { project: 'volume', id: 'route:/a' },
      { project: 'volume-mobile', id: 'route:/a' },
    ]);
    expect(readCalm(web).map((record) => record.id)).toEqual(['route:/']);
    // the gate sees the seeds of every shard
    expect(unseedable(web)).toEqual({ 'route:/z': 'refused' });
  });

  it('fails for a volume shard without its seed file', () => {
    const root = scratch();
    // a directory outside the plan seeds nothing, so it needs no seed file
    const dirs = {
      'volume-2': shard(root, 'volume-2', { 'measured.jsonl': '' }),
      'volume-mobile-3': join(root, 'x'),
      stray: join(root, 'y'),
    };
    expect(mergeVolume(dirs, join(root, 'out'))).toEqual([
      'shard volume-2: no seed file of its volume data set',
      'shard volume-mobile-3: no seed file of its volume data set',
    ]);
  });

  it('proves a seed only by a seed file the gate reads, the files it copies (no fail-open on any seed-* file)', () => {
    const root = scratch();
    const target = join(root, 'out');
    const dirs = {
      // only a file whose name starts with seed-: no seed reaches the gate, so none is proven
      'volume-1': shard(root, 'volume-1', { 'seed-note.txt': 'seeded', 'measured.jsonl': '' }),
      // a seed file that is no JSON
      'volume-2': shard(root, 'volume-2', { 'seed-volume.json': '{"counts": {' }),
      // JSON, but not a seed of the expected form: no counts, counts that are no numbers, no object
      'volume-3': shard(root, 'volume-3', { 'seed-volume.json': '{}' }),
      'volume-mobile-1': shard(root, 'volume-mobile-1', {
        'seed-volume-mobile.json': JSON.stringify({ counts: { tasks: '3000' } }),
      }),
      'volume-mobile-2': shard(root, 'volume-mobile-2', { 'seed-volume-mobile.json': '[]' }),
      // a valid seed beside a broken one still proves the data set, and the broken one is named
      'volume-mobile-3': shard(root, 'volume-mobile-3', {
        'seed-volume-mobile.json': seedText(),
        'seed-volume-mobile-extra.json': 'null',
      }),
    };
    expect(mergeVolume(dirs, target)).toEqual([
      'shard volume-1: no seed file of its volume data set',
      'shard volume-2: seed-volume.json is no seed of a volume data set',
      'shard volume-2: no seed file of its volume data set',
      'shard volume-3: seed-volume.json is no seed of a volume data set',
      'shard volume-3: no seed file of its volume data set',
      'shard volume-mobile-1: seed-volume-mobile.json is no seed of a volume data set',
      'shard volume-mobile-1: no seed file of its volume data set',
      'shard volume-mobile-2: seed-volume-mobile.json is no seed of a volume data set',
      'shard volume-mobile-2: no seed file of its volume data set',
      'shard volume-mobile-3: seed-volume-mobile-extra.json is no seed of a volume data set',
    ]);
    // exactly the valid seed was copied for the gate
    expect(readdirSync(target).filter((file) => file.startsWith('seed-'))).toEqual([
      'seed-volume-mobile-volume-mobile-3.json',
    ]);
    expect(validSeed(seedText())).toBe(true);
    expect(validSeed(JSON.stringify({ counts: {} }))).toBe(true);
    expect(validSeed('not json')).toBe(false);
  });
});

describe('the browser coverage of a shard', () => {
  /** A raw coverage directory with `files` (name -> text). */
  function raw(files: Record<string, string> | null): string {
    const dir = join(scratch(), 'coverage-raw');
    if (files === null) return dir;
    mkdirSync(dir, { recursive: true });
    for (const [name, text] of Object.entries(files)) writeFileSync(join(dir, name), text);
    return dir;
  }
  const coverage = JSON.stringify({ id: 'c1', type: 'v8', data: [{ url: 'http://x/a.js', functions: [] }] });
  const source = JSON.stringify({ id: 's1', url: 'http://x/a.js', source: '' });

  /** What monocart writes for a page whose scripts the entry filter drops (the probe page of `styles.spec.ts`). */
  const emptyPage = JSON.stringify({ id: 'c0', type: 'v8', data: [] });

  it('is valid only with coverage data the merged gate can read', () => {
    expect(coverageState(raw({ 'coverage-c1.json': coverage, 'source-s1.json': source }))).toEqual({ kind: 'valid' });
    // a page without scripts of the app beside real coverage is part of a valid output
    expect(coverageState(raw({ 'coverage-c0.json': emptyPage, 'coverage-c1.json': coverage }))).toEqual({
      kind: 'valid',
    });
    // absent
    expect(coverageState(raw(null))).toEqual({ kind: 'absent' });
    // empty: a directory without a coverage file (also with only other files), or without any coverage data
    expect(coverageState(raw({}))).toEqual({ kind: 'invalid', reason: 'no coverage file' });
    expect(coverageState(raw({ 'notes.txt': 'x', 'source-s1.json': source }))).toEqual({
      kind: 'invalid',
      reason: 'no coverage file',
    });
    expect(coverageState(raw({ 'coverage-c0.json': emptyPage }))).toEqual({
      kind: 'invalid',
      reason: 'no coverage data',
    });
    // malformed: no JSON (also an empty file, which the gate skips), no data, data of no kind, no object; also beside
    // valid coverage, and an unreadable source
    for (const [name, text] of [
      ['coverage-c2.json', '{"type": "v8", "data": ['],
      ['coverage-c2.json', ''],
      ['coverage-c2.json', JSON.stringify({ id: 'c2', type: 'v8' })],
      ['coverage-c2.json', JSON.stringify({ id: 'c2', type: 'v8', data: 'x' })],
      ['coverage-c2.json', JSON.stringify({ id: 'c2', data: [{ url: 'u' }] })],
      ['coverage-c2.json', '[]'],
      ['source-s1.json', '{'],
      ['source-s1.json', JSON.stringify({ url: 'http://x/a.js' })],
    ] as const) {
      expect(coverageState(raw({ 'coverage-c1.json': coverage, [name]: text }))).toEqual({
        kind: 'invalid',
        reason: `${name} is no coverage output the gate can read`,
      });
    }
    // istanbul data (an object of files) counts as coverage data as monocart reads it
    expect(
      coverageState(raw({ 'coverage-c3.json': JSON.stringify({ id: 'c3', type: 'istanbul', data: { a: {} } }) })),
    ).toEqual({ kind: 'valid' });
  });
});

describe('the gates of a whole run (gates.ts, global teardown)', () => {
  const passed = { lines: 100, branches: 100, missing: [], passed: true };
  const figures = { height: 600, rows: 0, list: null, overflow: [], findings: [] };

  /** A web directory with an empty volume suite and the given run files. */
  function web(files: Record<string, string> = {}): string {
    const dir = join(scratch(), 'web');
    mkdirSync(join(dir, 'e2e', 'volume'), { recursive: true });
    mkdirSync(runDir(dir), { recursive: true });
    for (const [file, text] of Object.entries(files)) writeFileSync(join(runDir(dir), file), text);
    return dir;
  }

  it('hands Vitest and every browser directory to the merged coverage gate and passes', async () => {
    const seen: unknown[] = [];
    const gate = async (options?: { inputDir?: unknown }) => {
      seen.push(options?.inputDir);
      return passed;
    };
    await expect(runGates(web(), ['a', 'b'], gate)).resolves.toBeUndefined();
    // without shards: the browser coverage of the run itself
    await expect(runGates(web(), undefined, gate)).resolves.toBeUndefined();
    expect(seen).toEqual([
      [VITEST_RAW, 'a', 'b'],
      [VITEST_RAW, E2E_RAW],
    ]);
  });

  it('runs the real merged coverage gate unless told otherwise', async () => {
    const dir = 'node_modules/.tmp/no-such-shard/coverage-raw';
    await expect(runGates(web(), [dir])).rejects.toThrow(`${dir} missing: no browser coverage was collected`);
  });

  it('fails for the volume gate, a stale calm page and the coverage gate', async () => {
    const shrunk = web({ 'seed-volume.json': JSON.stringify({ override: { tasks: 1 } }) });
    await expect(runGates(shrunk, [], async () => passed)).rejects.toThrow(/^volume gate: \d+ covered ids/);
    // a data set that names an id it could not seed: printed as a known gap, and a gap gaps.ts does not list fails
    const refused = web({ 'seed-volume.json': JSON.stringify({ unseedable: { 'route:/nowhere': 'refused' } }) });
    const printed: string[] = [];
    const log = console.log;
    console.log = (line: string) => printed.push(line);
    try {
      await expect(runGates(refused, [], async () => passed)).rejects.toThrow(/^volume gate: \d+ covered ids/);
    } finally {
      console.log = log;
    }
    expect(printed).toContain('volume gate: known gap route:/nowhere – the data set cannot contain it: refused');
    const record = {
      project: 'volume',
      id: 'route:/',
      kind: 'landing',
      desktop: figures,
      phone: figures,
      allowed: 'WP-7',
    };
    const calm = web({ 'calm.jsonl': `${JSON.stringify(record)}\n` });
    await expect(runGates(calm, [], async () => passed)).rejects.toThrow('calm pages: 1 allow-listed routes pass now');
    const low = { lines: 99, branches: 100, missing: ['src/x.ts'], passed: false };
    await expect(runGates(web(), [], async () => low)).rejects.toThrow('merged web coverage below 100 %');
  });

  it('refuses a browser coverage directory that does not exist', async () => {
    const dir = 'node_modules/.tmp/no-such-shard/coverage-raw';
    await expect(mergedGate({ ...mergedCoverage, inputDir: [VITEST_RAW, dir] })).rejects.toThrow(
      `${dir} missing: no browser coverage was collected`,
    );
  });

  it('writes the browser coverage, and runs the gates only outside a shard', async () => {
    const steps: string[] = [];
    const write = async () => {
      steps.push('write');
    };
    const gates = async (dir: string) => {
      steps.push(`gates ${dir}`);
    };
    await finishRun('main-1', write, gates);
    expect(steps).toEqual(['write']);
    await finishRun(undefined, write, gates);
    expect(steps).toEqual(['write', 'write', `gates ${FIXTURE_WEB_DIR}`]);
  });

  it('writes the raw browser coverage of the cache, nothing without one', async () => {
    const outputDir = join(scratch(), 'e2e');
    await expect(writeBrowserCoverage({ ...e2eCoverage, outputDir })).resolves.toBeUndefined();
    expect(existsSync(join(outputDir, 'raw'))).toBe(false);
  });

  it('is the global teardown: in the web directory, with the shard of the environment', async () => {
    const cwd = process.cwd();
    const seen: (string | undefined)[] = [];
    const finish = async (shard: string | undefined) => {
      seen.push(shard);
    };
    try {
      process.chdir(scratch());
      await globalTeardown(undefined, { WEB_E2E_SHARD: 'devices-1' }, finish);
      expect(process.cwd()).toBe(FIXTURE_WEB_DIR.replace(/\/$/, ''));
      await globalTeardown(undefined, {}, finish);
    } finally {
      process.chdir(cwd);
    }
    expect(seen).toEqual(['devices-1', undefined]);
  });
});
