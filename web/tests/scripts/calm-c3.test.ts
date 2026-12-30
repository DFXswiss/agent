// C3 of the calm-page guard (`e2e/volume/calm.ts`) holds for every landing page without exception: the owner decided
// on 2026-12-18 (release #1560) that no page may show more than 10 rows of a list, and on 2026-12-26 that the one page
// of the pull requests has ten entries per list as well (ADR-1516 sections 4 and 12). That page is an overview of figures
// now and may be higher than C2 allows on the desktop only (section 15). A full-list sub-page (C4) stays the only page
// that may list more.
import { describe, expect, it } from 'vitest';
import * as calm from '../../e2e/volume/calm.ts';
import { askedProblems, C2_ACCEPTED, CALM, moreProblems, problemsOf } from '../../e2e/volume/calm.ts';

const raw = (height: number, fullList = false) => ({
  fullList,
  height,
  rows: 0,
  list: null,
  long: ['list shows 50 rows'],
  dialogLong: [] as string[],
  buttons: [] as { text: string; where: string }[],
  boxes: [],
  milliseconds: [],
  states: [],
  uuids: [],
});

describe('calm guard: C3 without exception', () => {
  it('names no landing page that may show more than 10 rows, and the one page of the pull requests as high', () => {
    expect(Object.keys(calm)).not.toContain('C3_ACCEPTED');
    expect(Object.keys(C2_ACCEPTED)).toContain('route:/o/:org/pulls');
    expect(Object.keys(C2_ACCEPTED)).not.toContain('route:/o/:org/repos');
  });

  it.each(['desktop', 'phone'] as const)('checks C3 and C2 of the pages of the pull requests at %s', (size) => {
    for (const id of ['route:/o/:org/pulls', 'route:/o/:org/repos']) {
      expect(problemsOf(size, raw(CALM[size].max), null, id)).toEqual(['C3 list list shows 50 rows > 10']);
    }
    expect(problemsOf(size, raw(CALM[size].max + 1), null, 'route:/o/:org/repos')[0]).toMatch(/^C2 height /);
    // the overview may be higher on the desktop only, and C3 holds for it all the same (ADR-1516 section 15)
    const high = problemsOf(size, raw(CALM[size].max + 1), null, 'route:/o/:org/pulls');
    expect(high).toHaveLength(size === 'desktop' ? 1 : 2);
    expect(high.at(-1)).toBe('C3 list list shows 50 rows > 10');
    // its sub-page of the whole table is a full list (C4): long and with every row
    expect(problemsOf(size, raw(CALM[size].max + 1, true), null, 'route:/o/:org/pulls/repos')).toEqual([]);
  });
});

describe('calm guard: "more" controls and lists in dialogs', () => {
  const button = (text: string, where = 'rows') => ({ text, where });

  it('finds them on a landing page, on a list page and in a view that no route opens', () => {
    const found = { dialogLong: ['picks shows 12 rows'], buttons: [button('Load more'), button('Save')] };
    const problems = ['C3 list in a dialog picks shows 12 rows > 10', '"more" control "Load more" (rows)'];
    expect(moreProblems(found)).toEqual(problems);
    for (const fullList of [true, false]) {
      const page = { ...raw(0, fullList), long: [], ...found };
      expect(problemsOf('desktop', page, null)[0]).toBe(problems[0]);
    }
  });

  it('names a control once', () => {
    const buttons = [button('50 more entries – show'), button('50 more entries – show'), button('Save')];
    expect(moreProblems({ dialogLong: [], buttons })).toHaveLength(1);
  });

  it('finds what stands below a list that brings rows by itself, on every page', () => {
    const found = { dialogLong: [], buttons: [], pushes: ['rows above "Members" (members.title)'] };
    const problem = 'a list brings rows by itself with something below it: rows above "Members" (members.title)';
    expect(moreProblems(found)).toEqual([problem]);
    expect(problemsOf('phone', { ...raw(0, true), ...found }, null)).toEqual([problem]);
    expect(moreProblems({ dialogLong: [], buttons: [] })).toEqual([]);
  });
});

describe('calm guard: what a landing page asks for', () => {
  const page = { ...raw(0), long: [], asked: { '/v1/test/*/rows': 50, '/v1/scopes/*/events': 1000 } };
  const problem = 'C3 asks /v1/test/*/rows for 50 entries > 10';

  it('finds an endpoint asked for more than ten entries, but no signed log and nothing of a full list', () => {
    expect(problemsOf('desktop', page, null, 'route:/test')).toEqual([problem]);
    expect(problemsOf('desktop', { ...page, fullList: true }, null, 'route:/test')).toEqual([]);
    expect(askedProblems({})).toEqual([]);
  });
});
