// The landing pages the calm-page guard lets show more than 10 rows (C3, `e2e/volume/calm.ts`): each names a route the
// web client registers and its decision, and for it the guard skips C3 only, at both sizes.
import { describe, expect, it } from 'vitest';
import { C3_ACCEPTED, CALM, problemsOf } from '../../e2e/volume/calm.ts';
import { discovered } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

const raw = (height: number) => ({
  fullList: false,
  height,
  rows: 0,
  list: null,
  long: ['list shows 50 rows'],
  boxes: [],
  milliseconds: [],
  states: [],
  uuids: [],
});

describe('calm guard: C3 accepted', () => {
  it('names registered routes, each with its decision', () => {
    const routes = new Set(discovered(WEB_DIR));
    expect(Object.keys(C3_ACCEPTED)).toEqual(['route:/o/:org/open-pulls']);
    for (const [id, reason] of Object.entries(C3_ACCEPTED)) {
      expect(routes.has(id), id).toBe(true);
      expect(reason).toMatch(/^ADR-\d+ /);
    }
  });

  it.each(['desktop', 'phone'] as const)('skips C3 only for an accepted route at %s', (size) => {
    expect(problemsOf(size, raw(CALM[size].max), null, 'route:/o/:org/open-pulls')).toEqual([]);
    // the page is in C2_ACCEPTED as well (ADR-1516 section 4): 50 rows may be higher
    expect(problemsOf(size, raw(CALM[size].max + 1), null, 'route:/o/:org/open-pulls')).toEqual([]);
    expect(problemsOf(size, raw(CALM[size].max), null, 'route:/o/:org/repos')).toEqual([
      'C3 list list shows 50 rows > 10',
    ]);
    expect(problemsOf(size, raw(CALM[size].max + 1), null, 'route:/o/:org/repos')[0]).toMatch(/^C2 height /);
    expect(problemsOf(size, { ...raw(CALM[size].max), uuids: ['x'] }, null, 'route:/o/:org/open-pulls')).toEqual([
      'C9 UUID x',
    ]);
  });
});
