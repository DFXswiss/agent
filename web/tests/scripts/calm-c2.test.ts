// The landing pages the calm-page guard lets exceed C2 (ADR-796 section 8 point 6, `e2e/volume/calm.ts`): each names a
// view the volume suite measures - a route the web client registers, or such a route under the feature switch a spec
// measures it with - and its decision, and for it the guard skips C2 only, at the sizes the entry accepts.
import { describe, expect, it } from 'vitest';
import { C2_ACCEPTED, CALM, problemsOf } from '../../e2e/volume/calm.ts';
import { covered, discovered } from '../../e2e/volume/completeness.ts';
import { WEB_DIR } from '../helpers';

const raw = (height: number, fullList = false) => ({
  fullList,
  height,
  rows: 0,
  list: null,
  long: ['list shows 12 rows'],
  dialogLong: [],
  buttons: [],
  boxes: [],
  milliseconds: [],
  states: [],
  uuids: [],
});

describe('calm guard: C2 accepted', () => {
  it('names views of registered routes that a volume spec measures, each with its decision', () => {
    const routes = new Set(discovered(WEB_DIR));
    // every id a volume spec names (`COVERS`)
    const measured = covered(WEB_DIR);
    for (const [id, acceptance] of Object.entries(C2_ACCEPTED)) {
      // a registered route, or one under the feature switch its spec names: `route:<path> (<switch>)`
      const route = /^(route:\S+)(?: \(([a-z_]+)\))?$/.exec(id);
      expect(route, id).not.toBeNull();
      expect(routes.has(route![1]!), id).toBe(true);
      expect(measured.has(id), id).toBe(true);
      // a decision for both sizes, or for the one size it names
      const reason = typeof acceptance === 'string' ? acceptance : acceptance.reason;
      expect(reason).toMatch(/^ADR-\d+ /);
      if (typeof acceptance !== 'string') expect(Object.keys(CALM)).toContain(acceptance.only);
    }
  });

  it('skips C2 for the fleet and the cost overview on the desktop only, and keeps the phone limit (ADR-3757 point 9)', () => {
    for (const id of ['route:/platform/fleet', 'route:/o/:org/costs']) {
      expect(problemsOf('desktop', raw(CALM.desktop.max + 1), null, id)).toEqual(['C3 list list shows 12 rows > 10']);
      expect(problemsOf('phone', raw(CALM.phone.max + 1), null, id)[0]).toMatch(/^C2 height 2533 px > 2532 /);
      expect(problemsOf('phone', raw(CALM.phone.max), null, id)).toEqual(['C3 list list shows 12 rows > 10']);
    }
  });

  it.each(['desktop', 'phone'] as const)('skips C2 only for an accepted view at %s', (size) => {
    const tall = raw(CALM[size].max + 1);
    expect(problemsOf(size, tall, null, 'route:/subscriptions')).toEqual(['C3 list list shows 12 rows > 10']);
    expect(problemsOf(size, tall, null, 'route:/subscriptions/usage')[0]).toMatch(/^C2 height /);
    expect(problemsOf(size, tall, null)[0]).toMatch(/^C2 height /);
    expect(problemsOf(size, raw(CALM[size].max), null)).toEqual(['C3 list list shows 12 rows > 10']);
  });

  it.each(['desktop', 'phone'] as const)(
    'skips C2 for the start page in both its forms, not for the pages below it, at %s',
    (size) => {
      const tall = raw(CALM[size].max + 1);
      // ADR-1291 section 6 accepts the start page of net free with the device charts (`NetFreeScreen`), which the
      // volume suite measures as `route:/o/:org (start_net_free)`; ADR-1189 section 11 accepts Home (`route:/o/:org`),
      // which shows the same two charts of the subscriptions
      for (const id of ['route:/o/:org (start_net_free)', 'route:/o/:org'])
        expect(problemsOf(size, tall, null, id)).toEqual(['C3 list list shows 12 rows > 10']);
      expect(problemsOf(size, tall, null, 'route:/o/:org/people')[0]).toMatch(/^C2 height /);
    },
  );
});
