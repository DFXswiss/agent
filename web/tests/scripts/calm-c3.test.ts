// C3 of the calm-page guard (`e2e/volume/calm.ts`) holds for every landing page without exception: the owner decided
// on 2026-12-18 (release #1560) that no page may show more than 10 rows of a list, and on 2026-12-26 that the one page
// of the pull requests has ten entries per list as well (ADR-1516 sections 4 and 12). That page holds every view of the
// pull requests, so it may be higher than C2 allows; its former overview kept C2. A full-list sub-page (C4) stays the
// only page that may list more.
import { describe, expect, it } from 'vitest';
import * as calm from '../../e2e/volume/calm.ts';
import { askedProblems, C2_ACCEPTED, CALM, moreProblems, problemsOf } from '../../e2e/volume/calm.ts';
import { DIALOG_LISTS, EVERY_VIEW, openDialogLists, type OpenPlace } from '../../e2e/volume/more-controls.ts';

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
    // the one page may be high, its lists have ten entries all the same (ADR-1516 section 12)
    const high = problemsOf(size, raw(CALM[size].max + 1), null, 'route:/o/:org/pulls');
    expect(high).toEqual(['C3 list list shows 50 rows > 10']);
    // its sub-page of the whole table is a full list (C4): long and with every row
    expect(problemsOf(size, raw(CALM[size].max + 1, true), null, 'route:/o/:org/pulls/repos')).toEqual([]);
  });
});

describe('calm guard: "more" controls and lists in dialogs', () => {
  const button = (text: string, where = 'rows') => ({ text, where });

  it('finds them on a landing page, on a list page and in a view that no route opens', () => {
    const found = { dialogLong: ['picks shows 12 rows'], buttons: [button('Load more'), button('Save')] };
    const problems = ['C3 list in a dialog picks shows 12 rows > 10', '"more" control "Load more" (rows)'];
    expect(moreProblems(found, new Set())).toEqual(problems);
    for (const fullList of [true, false]) {
      const page = { ...raw(0, fullList), long: [], ...found };
      expect(problemsOf('desktop', page, null)[0]).toBe(problems[0]);
    }
  });

  it('names a control once and lets only the texts through that are still open', () => {
    const buttons = [button('50 more entries – show'), button('50 more entries – show'), button('Save')];
    expect(moreProblems({ dialogLong: [], buttons }, new Set())).toHaveLength(1);
    expect(moreProblems({ dialogLong: [], buttons }, new Set(['# more entries – show']))).toEqual([]);
  });

  it('finds what stands below a list that brings rows by itself, on every page', () => {
    const found = { dialogLong: [], buttons: [], pushes: ['rows above "Members" (members.title)'] };
    const problem = 'a list brings rows by itself with something below it: rows above "Members" (members.title)';
    expect(moreProblems(found)).toEqual([problem]);
    expect(problemsOf('phone', { ...raw(0, true), ...found }, null)).toEqual([problem]);
    expect(moreProblems({ dialogLong: [], buttons: [] })).toEqual([]);
  });

  it('lets a long list in a dialog through only while its file is an open place', () => {
    const [[id, file]] = Object.entries(DIALOG_LISTS) as [[string, string]];
    const place = { file, kind: 'list', what: 'WindowedList', count: 1 } as const;
    const found = { dialogLong: [`${id} shows 40 rows`, 'picks shows 12 rows'], buttons: [] };
    const other = 'C3 list in a dialog picks shows 12 rows > 10';
    expect(moreProblems(found, new Set(), openDialogLists([place]))).toEqual([other]);
    for (const places of [[], [{ ...place, kind: 'text' as const }]])
      expect(moreProblems(found, new Set(), openDialogLists(places))).toHaveLength(2);
  });
});

describe('calm guard: what a landing page asks for', () => {
  const page = { ...raw(0), long: [], asked: { '/v1/test/*/rows': 50, '/v1/scopes/*/events': 1000 } };
  const problem = 'C3 asks /v1/test/*/rows for 50 entries > 10';

  it('finds an endpoint asked for more than ten entries, but no signed log and nothing of a full list', () => {
    expect(problemsOf('desktop', page, null, 'route:/test')).toEqual([problem]);
    expect(problemsOf('desktop', { ...page, fullList: true }, null, 'route:/test')).toEqual([]);
    expect(askedProblems({}, 'route:/test')).toEqual([]);
  });

  it('lets a view through only up to the number of its open place', () => {
    const place = (file: string, count: number): OpenPlace => ({ file, kind: 'asked', what: '/v1/test/*/rows', count });
    for (const file of ['route:/test', EVERY_VIEW])
      expect(askedProblems(page, 'route:/test', [place(file, 50)])).toEqual([]);
    expect(askedProblems(page, 'route:/test', [place('route:/test', 49)])).toEqual([problem]);
    expect(askedProblems(page, 'route:/test', [place('route:/other', 50)])).toEqual([problem]);
  });
});
