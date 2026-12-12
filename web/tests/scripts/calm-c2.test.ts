// The landing pages the calm-page guard lets exceed C2 (ADR-796 section 8 point 6, `e2e/volume/calm.ts`): each names a
// route the web client registers and its decision, and for it the guard skips C2 only, at both sizes.
import { describe, expect, it } from 'vitest';
import { C2_ACCEPTED, CALM, problemsOf } from '../../e2e/volume/calm.ts';
import { discovered } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

const raw = (height: number, fullList = false) => ({
  fullList,
  height,
  rows: 0,
  list: null,
  long: ['list shows 12 rows'],
  boxes: [],
  milliseconds: [],
  states: [],
  uuids: [],
});

describe('calm guard: C2 accepted', () => {
  it('names registered routes, each with its decision', () => {
    const routes = new Set(discovered(WEB_DIR));
    for (const [id, reason] of Object.entries(C2_ACCEPTED)) {
      expect(routes.has(id), id).toBe(true);
      expect(reason).toMatch(/^ADR-\d+ /);
    }
  });

  it.each(['desktop', 'phone'] as const)('skips C2 only for an accepted route at %s', (size) => {
    const tall = raw(CALM[size].max + 1);
    expect(problemsOf(size, tall, null, 'route:/subscriptions')).toEqual(['C3 list list shows 12 rows > 10']);
    expect(problemsOf(size, tall, null, 'route:/subscriptions/usage')[0]).toMatch(/^C2 height /);
    expect(problemsOf(size, tall, null)[0]).toMatch(/^C2 height /);
    expect(problemsOf(size, raw(CALM[size].max), null)).toEqual(['C3 list list shows 12 rows > 10']);
  });
});
