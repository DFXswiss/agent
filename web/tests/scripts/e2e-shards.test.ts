// The CI shards of the Playwright suite (`e2e/shards/plan.ts`, `platform-web-e2e.yml`): the matrix names every shard
// of the plan, and the job `merge` finds a missing shard, a test that no shard or two shards ran, a failed test and a
// volume shard without its seed file.
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  inventoryGaps,
  mergeVolume,
  missingCoverage,
  missingShards,
  type Report,
  seedsData,
  shardFailures,
  shardOf,
  SHARDS,
  testsOf,
} from '../../e2e/shards/plan.ts';
import { readCalm } from '../../e2e/volume/calm-allow.ts';
import { readMeasured, unseedable } from '../../e2e/volume/completeness.ts';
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
  it('names each shard once, and the workflow matrix runs exactly these shards', () => {
    const names = SHARDS.map((shard) => shard.name);
    expect(new Set(names).size).toBe(names.length);
    const workflow = readFileSync(join(WEB_DIR, '..', '.github', 'workflows', 'platform-web-e2e.yml'), 'utf8');
    const matrix = /\n {8}shard:\n((?: {10}- [\w-]+\n)+)/.exec(workflow);
    expect(
      matrix?.[1]
        ?.trim()
        .split('\n')
        .map((line) => line.replace(/^\s*- /, '')),
    ).toEqual(names);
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

  it('requires browser coverage from every shard but the time to interactive', () => {
    const names = SHARDS.map((shard) => shard.name);
    expect(missingCoverage(names, (name) => name !== 'performance')).toEqual([]);
    expect(missingCoverage(names, (name) => name !== 'main-2' && name !== 'performance')).toEqual([
      'shard main-2: no browser coverage',
    ]);
    // performance.spec.ts opens its pages without the coverage fixture
    const spec = readFileSync(join(WEB_DIR, 'e2e', 'performance.spec.ts'), 'utf8');
    expect(spec).not.toMatch(/from '\.\/fixtures\/test(\.ts)?'/);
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

  it('joins the measurements and calm records and keeps every seed under a name of its own', () => {
    const root = scratch();
    const target = join(root, 'web', 'test-results', '.volume');
    mkdirSync(target, { recursive: true });
    writeFileSync(join(target, 'stale.jsonl'), 'old\n');
    const dirs = {
      'volume-1': shard(root, 'volume-1', {
        'seed-volume.json': '{}',
        'measured.jsonl': `${line('volume', 'route:/a')}`,
        'calm.jsonl': '',
        'lane-volume.error': 'x',
      }),
      'volume-mobile-1': shard(root, 'volume-mobile-1', {
        'seed-volume-mobile.json': JSON.stringify({ unseedable: { 'route:/z': 'refused' } }),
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
    const dirs = { 'volume-2': shard(root, 'volume-2', { 'measured.jsonl': '' }), 'volume-mobile-3': join(root, 'x') };
    expect(mergeVolume(dirs, join(root, 'out'))).toEqual([
      'shard volume-2: no seed file of its volume data set',
      'shard volume-mobile-3: no seed file of its volume data set',
    ]);
  });
});
