// The static check of the calm-page guard's allow-list (ADR-796, `e2e/volume/calm-allow.ts`): every entry names a
// route the web client registers (discovered as the volume gate does), a work package of
// `docs/platform/calm-pages-work-packages.md` (or the pull request that adds the guard) and a reason; and the verdict
// over a run's records - what fails a test, which allow-listed routes pass now, the table of the global teardown. Also
// that only the calm building blocks (`src/ui/calm/`) write the marker of a full-list sub-page (C4), by which the guard
// knows a page that may be long.
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join, sep } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  CALM_ALLOW,
  type CalmFigures,
  type CalmKind,
  type CalmRecord,
  calmFailures,
  calmFile,
  calmTable,
  findingsOf,
  readCalm,
  stalePasses,
  WORK_PACKAGES,
} from '../../e2e/volume/calm-allow.ts';
import { discovered } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

const PACKAGES = join(WEB_DIR, '..', 'docs', 'platform', 'calm-pages-work-packages.md');

const figures = (height: number, findings: string[] = [], rows = 0, overflow: string[] = []): CalmFigures => ({
  height,
  rows,
  list: rows ? 'tasks.list' : null,
  overflow,
  findings,
});

const record = (
  id: string,
  project: string,
  desktop: CalmFigures,
  phone: CalmFigures,
  kind: CalmKind = 'landing',
): CalmRecord => ({
  project,
  id,
  kind,
  desktop,
  phone,
  allowed: CALM_ALLOW[id]?.wp ?? null,
});

describe('calm-page allow-list', () => {
  it('names only routes the web client registers', () => {
    const routes = discovered(WEB_DIR).filter((id) => id.startsWith('route:'));
    expect(Object.keys(CALM_ALLOW).filter((id) => !routes.includes(id))).toEqual([]);
  });

  it('names a work package and a reason for every entry', () => {
    const known: readonly string[] = WORK_PACKAGES;
    for (const [id, entry] of Object.entries(CALM_ALLOW)) {
      expect(known, id).toContain(entry.wp);
      expect(entry.reason.trim().length, id).toBeGreaterThan(10);
    }
  });

  // the document comes with the pull request that adds the guard: checked from the moment it exists
  it.runIf(existsSync(PACKAGES))('names only work packages the work-package document describes', () => {
    const text = readFileSync(PACKAGES, 'utf8');
    const named = [...new Set(Object.values(CALM_ALLOW).map((entry) => entry.wp))];
    expect(named.filter((wp) => !new RegExp(`\\b${wp}\\b`).test(text))).toEqual([]);
  });
});

/** Every source file below `dir` (relative to it). */
function sources(dir: string, below = ''): string[] {
  return readdirSync(join(dir, below), { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? sources(dir, join(below, entry.name))
      : /\.(ts|tsx|css|html)$/.test(entry.name)
        ? [join(below, entry.name)]
        : [],
  );
}

describe('full-list sub-pages (C4)', () => {
  // the guard skips the height and row bounds on a page whose root carries `data-calm-page` (`e2e/volume/calm.ts`):
  // only the building block `FullListPage` of `src/ui/calm/` may write that marker, so no screen can mark itself
  it('lets only the calm building blocks write the marker of a full-list page', () => {
    const src = join(WEB_DIR, 'src');
    const marked = sources(src).filter((path) =>
      /data-calm-page|dataset\.calmPage|['"]calmPage['"]/.test(readFileSync(join(src, path), 'utf8')),
    );
    expect(marked.filter((path) => !path.split(sep).join('/').startsWith('ui/calm/'))).toEqual([]);
  });

  it('finds the sources it checks (not an empty set)', () => {
    const found = sources(join(WEB_DIR, 'src')).map((path) => path.split(sep).join('/'));
    expect(found).toContain('ui/screens/home/routes.tsx');
    expect(found.length).toBeGreaterThan(100);
  });
});

describe('calm-page verdict', () => {
  // a route that is still on the allow-list (the task pages of WP-1 left it with their conversion)
  const listed = 'route:/o/:org/t/:task';
  const strict = 'route:/calm';
  const allow = { [listed]: { wp: 'WP-2', reason: 'not converted yet' } } as const;

  it('fails a route that is not allow-listed with every finding of both sizes', () => {
    const failing = record(strict, 'volume', figures(2000, ['C2 height 2000 px > 1385']), figures(900, ['C9 UUID x']));
    expect(findingsOf(failing)).toEqual(['desktop: C2 height 2000 px > 1385', 'phone: C9 UUID x']);
    expect(calmFailures(failing, allow)).toEqual(findingsOf(failing));
    expect(calmFailures(record(strict, 'volume', figures(900), figures(900)), allow)).toEqual([]);
  });

  it('records the findings of an allow-listed route without failing it', () => {
    const failing = record(listed, 'volume', figures(2000, ['C2 height 2000 px > 1385']), figures(900));
    expect(calmFailures(failing, allow)).toEqual([]);
    expect(calmFailures({ ...failing, id: Object.keys(CALM_ALLOW)[0]! })).toEqual([]);
  });

  it('reports an allow-listed route that passes in every record of the run', () => {
    const clean = record(listed, 'volume', figures(900), figures(1200));
    const phoneOnly = record(listed, 'volume-mobile', figures(900), figures(3000, ['C2 height 3000 px > 2532']));
    expect(stalePasses([clean], allow)).toEqual([`${listed}: passes now – remove it from calm-allow.ts`]);
    expect(stalePasses([clean, phoneOnly], allow)).toEqual([]);
    expect(stalePasses([], allow)).toEqual([]); // not checked in this run: no verdict
    expect(stalePasses([record(strict, 'volume', figures(900), figures(900))], allow)).toEqual([]);
    expect(stalePasses([])).toEqual([]);
  });

  it('prints one line per view and project with its tallest record', () => {
    const lines = calmTable([
      record(strict, 'volume', figures(900), figures(1200)),
      record(listed, 'volume-mobile', figures(1500, ['C2 a'], 48, ['tasks']), figures(4000, ['C2 b'], 12)),
      record(listed, 'volume-mobile', figures(1400, ['C2 a']), figures(3000)),
      record(listed, 'volume', figures(1400, ['C2 a']), figures(3000)),
      record(strict, 'volume-mobile', figures(9000, ['C8 raw state'], 300), figures(20000, [], 300), 'full-list'),
    ]);
    expect(lines.map((line) => line.split(/\s{2,}/))).toEqual([
      ['view', 'project', 'kind', 'desktop px', 'phone px', 'rows', 'sideways', 'findings', 'state'],
      ['route:/calm', 'volume', 'landing', '900', '1200', '0', '0', '0', 'calm'],
      ['route:/calm', 'volume-mobile', 'full-list', '9000', '20000', '300', '0', '1', 'FAILS'],
      ['route:/o/:org/t/:task', 'volume', 'landing', '1400', '3000', '0', '0', '1', 'WP-2'],
      ['route:/o/:org/t/:task', 'volume-mobile', 'landing', '1500', '4000', '48', '1', '2', 'WP-2'],
    ]);
    // the columns line up
    expect(new Set(lines.map((line) => line.indexOf(line.split(/\s{2,}/)[2]!))).size).toBe(1);
    expect(calmTable([])).toHaveLength(1);
  });

  it('reads the records of a run', () => {
    const base = join(WEB_DIR, 'node_modules', '.tmp');
    mkdirSync(base, { recursive: true });
    const dir = mkdtempSync(join(base, 'calm-'));
    expect(readCalm(dir)).toEqual([]);
    const kept = record(strict, 'volume', figures(900), figures(1200));
    mkdirSync(join(dir, 'test-results', '.volume'), { recursive: true });
    writeFileSync(calmFile(dir), `${JSON.stringify(kept)}\n\n`);
    expect(calmFile(dir)).toBe(join(dir, 'test-results', '.volume', 'calm.jsonl'));
    expect(readCalm(dir)).toEqual([kept]);
  });
});
