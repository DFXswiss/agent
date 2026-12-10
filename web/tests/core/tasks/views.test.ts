// ADR-455 section 6 (saved views, `body_view_profile` of contracts/events/objects.json): the body reader (unknown or
// malformed parts take their default, a custom field's filter becomes a `field:<id>` column filter, the default order
// reads as none), the written filters (only the set and well-formed ones), the owner rule (the person of the author of
// a ref's first event; an agent of that person writes for it), private and shared listing, the pull, the name check,
// save and delete.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { CERT_VERSION_REPLACING, signCert } from '../../../src/core/crypto/agent';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { type EventEntry, MAX_EVENTS, putEvents } from '../../../src/core/store/slices/events';
import { setLog } from '../../../src/core/store/slices/orgs';
import { setPage } from '../../../src/core/store/slices/pages';
import { pagesKey } from '../../../src/core/tasks/paged-list';
import { eventsTarget, NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadFieldDefs } from '../../../src/core/tasks/fields';
import { COLLAPSED_MAX } from '../../../src/core/tasks/grouping';
import { loadLabels } from '../../../src/core/tasks/labels';
import { markReadToStart, readToStart } from '../../../src/core/tasks/org-events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import type { ColumnFilter } from '../../../src/core/tasks/table';
import {
  changeView,
  COLUMN_TITLE_MAX,
  columnTitle,
  columnTitles,
  DEFAULT_SORT,
  deleteView,
  filtersBody,
  loadView,
  loadViews,
  NO_VIEW_FILTERS,
  parseFilters,
  parseView,
  patchView,
  saveView,
  SEARCH_MAX,
  selectViews,
  VIEW_KIND,
  VIEW_NAME_MAX,
  type ViewBody,
  type ViewFilters,
  viewName,
} from '../../../src/core/tasks/views';
import { actor } from '../log/world';
import { type TaskWorld, taskWorld } from './world';

const V1 = '0190f000-0000-7000-8000-0000000000f1';
const V2 = '0190f000-0000-7000-8000-0000000000f2';
const V3 = '0190f000-0000-7000-8000-0000000000f3';
const V4 = '0190f000-0000-7000-8000-0000000000f4';
const V5 = '0190f000-0000-7000-8000-0000000000f5';
const OTHER_USER = '0190f000-0000-7000-8000-0000000000aa';

/** The code of the refusal of `run` (thrown at once or as a rejected promise). */
async function rejects(run: () => Promise<unknown>): Promise<string> {
  try {
    await run();
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

function entry(t: TaskWorld, seq: number, ref: string, author: string, body: unknown): EventEntry {
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `e${seq}`, author, kind: VIEW_KIND, ref },
    body,
  };
}

const BODY: ViewBody = {
  name: 'My open tickets',
  shared: false,
  mode: 'table',
  filters: { ...NO_VIEW_FILTERS, status: 'todo', labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'], mine: true },
  columns: ['number', 'title', 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d'],
  sort: { column: 'created', direction: 'asc' },
  widths: { title: 300 },
  titles: {},
  groupBy: null,
  collapsed: [],
};

/** BODY as written: only its set filters, no grouping. */
const WRITTEN = {
  name: BODY.name,
  shared: BODY.shared,
  mode: BODY.mode,
  filters: { labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'], status: 'todo', mine: true },
  columns: BODY.columns,
  sort: BODY.sort,
  widths: BODY.widths,
};

const text = (id: string, value: string): ColumnFilter => ({ column: `field:${id}`, kind: 'text', text: value });
const options = (id: string, ...values: string[]): ColumnFilter => ({ column: `field:${id}`, kind: 'options', values });
const bool = (id: string, value: 'yes' | 'no' | 'empty'): ColumnFilter => ({
  column: `field:${id}`,
  kind: 'bool',
  value,
});
const range = (id: string, min: string, max: string): ColumnFilter => ({
  column: `field:${id}`,
  kind: 'range',
  min,
  max,
});

describe('reading the filters', () => {
  it('reads the contract filters; unknown or malformed parts take their default', () => {
    expect(parseFilters('x')).toBe(NO_VIEW_FILTERS);
    expect(parseFilters({})).toEqual(NO_VIEW_FILTERS);
    expect(
      parseFilters({ orgs: 'x', labels: [1], fields: 'x', mine: 'yes', status: 5, search: 7, overview: null }),
    ).toEqual(NO_VIEW_FILTERS);
    expect(
      parseFilters({
        orgs: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945', 2],
        // an ID that is no UUIDv7 narrows nothing (every ID of the contract is one)
        workgroups: ['w1', V5],
        state: 'open',
        overview: 'no_agent',
        status: 'todo',
        urgency: 'high',
        assignee: OTHER_USER,
        topic: 'none',
        github_org: 'acme',
        github_repo: 'acme/web',
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
        mine: true,
        search: 'invoice',
        title: 'keys',
        not_unique: true,
      }),
    ).toEqual({
      orgs: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
      workgroups: [V5],
      state: 'open',
      overview: 'no_agent',
      status: 'todo',
      urgency: 'high',
      assignee: OTHER_USER,
      topic: 'none',
      github_org: 'acme',
      github_repo: 'acme/web',
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
      fields: [],
      ranges: [],
      mine: true,
      search: 'invoice',
      title: 'keys',
      notUnique: true,
    });
    expect(parseFilters({ title: 5, not_unique: 'yes' })).toEqual(NO_VIEW_FILTERS);
    // a person or a topic is an ID (a UUIDv7) or `none`
    expect(parseFilters({ assignee: 'ada', topic: 'all' })).toEqual(NO_VIEW_FILTERS);
  });

  it('reads the ranges of the number, creation and last activity; malformed bounds are left out', () => {
    expect(
      parseFilters({
        number: { min: 3, max: 9 },
        created: { from: '2026-01-01', to: 'later' },
        activity: { to: '2026-02-01' },
      }).ranges,
    ).toEqual([
      { column: 'number', kind: 'range', min: '3', max: '9' },
      { column: 'created', kind: 'range', min: '2026-01-01', max: '' },
      { column: 'activity', kind: 'range', min: '', max: '2026-02-01' },
    ]);
    expect(
      parseFilters({ number: { min: 1.5, max: 0, from: 2 }, created: 'x', activity: { from: 5, to: '2026-02-30' } })
        .ranges,
    ).toEqual([]);
  });

  it('reads each custom field filter as a column filter and drops one with nothing usable', () => {
    const fields = parseFilters({
      fields: {
        '3f524cdc-07a1-71d7-8c62-20bdb049fe8d': { text: 'Ref' },
        'e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa': { options: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945', 2] },
        '625e0f64-9de2-7780-80fc-3bcf4c118ef7': { bool: 'yes' },
        '608cdb52-4384-7f5e-8e06-edc2830d6b13': { bool: 'no' },
        'b6e12885-27a6-7032-8c0f-29c9da2c5992': { bool: 'empty' },
        '3efda6ee-78c3-71ba-8b69-95b1122ec13f': { min: 1, max: 5 },
        '9327ca99-aaea-72b8-8f02-5e61e53b64fc': { min: -3 },
        '0c079a15-3e26-7951-8fcd-a0fa1284a68b': { from: '2026-01-01', to: '2026-02-01' },
        '07de662a-1e93-700c-82b8-b66853909081': { to: '2026-03-01' },
        // nothing usable: bounds of no form, an unknown answer, no rule, an empty rule, a key that is no field ID
        '0190f000-0000-7000-8000-000000000f10': { min: 1.5, max: null },
        '0190f000-0000-7000-8000-000000000f11': { bool: 'maybe' },
        '0190f000-0000-7000-8000-000000000f12': 'x',
        '0190f000-0000-7000-8000-000000000f13': {},
        f14: { min: 1 },
      },
    }).fields;
    expect(fields).toEqual([
      text('3f524cdc-07a1-71d7-8c62-20bdb049fe8d', 'Ref'),
      options('e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa', '2352da72-80f1-7dec-8c3a-cf1ba84eb945'),
      bool('625e0f64-9de2-7780-80fc-3bcf4c118ef7', 'yes'),
      bool('608cdb52-4384-7f5e-8e06-edc2830d6b13', 'no'),
      bool('b6e12885-27a6-7032-8c0f-29c9da2c5992', 'empty'),
      range('3efda6ee-78c3-71ba-8b69-95b1122ec13f', '1', '5'),
      range('9327ca99-aaea-72b8-8f02-5e61e53b64fc', '-3', ''),
      range('0c079a15-3e26-7951-8fcd-a0fa1284a68b', '2026-01-01', '2026-02-01'),
      range('07de662a-1e93-700c-82b8-b66853909081', '', '2026-03-01'),
    ]);
  });
});

describe('writing the filters', () => {
  it('writes only the set and well-formed filters', () => {
    expect(filtersBody(NO_VIEW_FILTERS)).toEqual({});
    const all: ViewFilters = {
      orgs: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
      workgroups: ['w1'],
      state: 'open',
      overview: 'waiting',
      status: 'todo',
      urgency: 'high',
      assignee: OTHER_USER,
      topic: 'none',
      github_org: 'acme',
      github_repo: 'acme/web',
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      fields: [text('3f524cdc-07a1-71d7-8c62-20bdb049fe8d', ' Ref ')],
      ranges: [
        { column: 'number', kind: 'range', min: ' 2 ', max: '' },
        { column: 'created', kind: 'range', min: '2026-01-01', max: '2026-01-31' },
        { column: 'activity', kind: 'range', min: '', max: '2026-02-01' },
      ],
      mine: true,
      search: ' invoice ',
      title: ' keys ',
      notUnique: true,
    };
    expect(filtersBody(all)).toEqual({
      number: { min: 2 },
      created: { from: '2026-01-01', to: '2026-01-31' },
      activity: { to: '2026-02-01' },
      orgs: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
      workgroups: ['w1'],
      state: 'open',
      overview: 'waiting',
      status: 'todo',
      urgency: 'high',
      assignee: OTHER_USER,
      topic: 'none',
      github_org: 'acme',
      github_repo: 'acme/web',
      labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      fields: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: { text: 'Ref' } },
      mine: true,
      search: 'invoice',
      not_unique: true,
    });
    // `title` is never written (an earlier view's is only read): not even a well-formed one
    expect('title' in filtersBody({ ...all, search: '', title: 'keys' })).toBe(false);
    // a malformed organisation, repository or search stays out of the body; saving a view refuses it before
    // (`request_invalid`, 'saves exactly the fields of the view …'), so nothing is ever saved emptied
    const bad = filtersBody({
      ...all,
      github_org: '-acme',
      github_repo: 'no-slash',
      search: 'two\nlines',
      title: 'two\nlines',
    });
    expect(['github_org', 'github_repo', 'search', 'title'].filter((name) => name in bad)).toEqual([]);
    expect('not_unique' in filtersBody({ ...all, notUnique: false })).toBe(false);
    expect('search' in filtersBody({ ...all, search: 'x'.repeat(SEARCH_MAX + 1) })).toBe(false);
    expect(filtersBody({ ...all, search: 'x'.repeat(SEARCH_MAX) }).search).toHaveLength(SEARCH_MAX);
    expect('search' in filtersBody({ ...all, search: '   ' })).toBe(false);
    // the bound counts code points: SEARCH_MAX characters beyond U+FFFF are kept, one more is left out
    const smile = '\u{1F600}';
    expect(filtersBody({ ...all, search: smile.repeat(SEARCH_MAX) }).search).toBe(smile.repeat(SEARCH_MAX));
    expect('search' in filtersBody({ ...all, search: smile.repeat(SEARCH_MAX + 1) })).toBe(false);
    // a range without a well-formed bound, a range of another column or another kind of filter stays out
    const ranges = (...filters: ColumnFilter[]) => filtersBody({ ...NO_VIEW_FILTERS, ranges: filters });
    expect(ranges({ column: 'number', kind: 'range', min: '', max: '7' })).toEqual({ number: { max: 7 } });
    expect(
      ranges(
        { column: 'number', kind: 'range', min: '1.5', max: 'x' },
        // a task number is 1 or more (the contract's view_task_number)
        { column: 'number', kind: 'range', min: '0', max: '-2' },
        { column: 'created', kind: 'range', min: 'soon', max: '' },
        { column: 'title', kind: 'range', min: '1', max: '2' },
        { column: 'activity', kind: 'text', text: '2026' },
      ),
    ).toEqual({});
  });

  it('writes each custom field filter that narrows anything', () => {
    const fields = (...filters: ColumnFilter[]) => filtersBody({ ...NO_VIEW_FILTERS, fields: filters }).fields;
    expect(
      fields(
        text('a', ' Ref '),
        options('b', '2352da72-80f1-7dec-8c3a-cf1ba84eb945'),
        bool('c', 'empty'),
        range('d', ' 1 ', '+5'),
        range('e', '', '-2'),
        range('f', '2026-01-01', '2026-02-01'),
        range('g', 'soon', '2026-02-01'),
        range('h', '2026-01-01', ''),
      ),
    ).toEqual({
      a: { text: 'Ref' },
      b: { options: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'] },
      c: { bool: 'empty' },
      d: { min: 1, max: 5 },
      e: { max: -2 },
      f: { from: '2026-01-01', to: '2026-02-01' },
      // a bound of no form is a problem of the whole range (`checkRange`; saving refuses it, `range_invalid`)
      h: { from: '2026-01-01' },
    });
    // nothing to write: empty or malformed filters, and filters of columns that are no custom field (a malformed text
    // or range never gets here on save: `saveView` refuses it, `request_invalid` / `range_invalid`)
    expect(
      fields(text('a', '  '), text('b', 'two\nlines'), options('c'), range('d', ' ', ''), range('e', 'soon', 'later'), {
        column: 'title',
        kind: 'text',
        text: 'invoice',
      }),
    ).toBeUndefined();
  });
});

describe('the view body', () => {
  it('reads a view, and none without a name or when deleted', () => {
    expect(parseView(BODY)).toEqual(BODY);
    expect(parseView(WRITTEN)).toEqual(BODY);
    expect(parseView({ ...WRITTEN, mode: 'board' })?.mode).toBe('board');
    expect(parseView('x')).toBeNull();
    expect(parseView({ ...BODY, name: 5 })).toBeNull();
    expect(parseView({ ...BODY, deleted: true })).toBeNull();
    expect(parseView({ name: 'Bare' })).toEqual({
      name: 'Bare',
      shared: false,
      mode: 'list',
      filters: NO_VIEW_FILTERS,
      columns: [],
      sort: null,
      widths: {},
      titles: {},
      groupBy: null,
      collapsed: [],
    });
    const messy = parseView({
      ...BODY,
      shared: true,
      mode: 'kanban',
      columns: ['title', 'nope', 7, 'field:', 'assignee'],
      widths: { title: 200, nope: 100, number: 1.5, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d': 90 },
      deleted: false,
    })!;
    expect(messy).toMatchObject({
      shared: true,
      mode: 'list',
      columns: ['title', 'assignee'],
      widths: { title: 200, 'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d': 90 },
    });
    const sorts = [
      ['x', null],
      [{ column: 5, direction: 'asc' }, null],
      [{ column: 'nope', direction: 'asc' }, null],
      [{ column: 'title', direction: 'up' }, null],
      [
        { column: 'title', direction: 'desc' },
        { column: 'title', direction: 'desc' },
      ],
      // the default order reads as none
      [DEFAULT_SORT, null],
      [
        { column: 'activity', direction: 'asc' },
        { column: 'activity', direction: 'asc' },
      ],
    ] as const;
    for (const [sort, expected] of sorts) expect(parseView({ ...BODY, sort })!.sort).toEqual(expected);
  });

  it('reads and writes the display names of the columns: known columns, 1-60 characters on one line', () => {
    expect(
      parseView({
        ...WRITTEN,
        titles: {
          title: ' Name ',
          assignee: 'Zuständig',
          nope: 'X',
          status: '',
          number: 'a\nb',
          'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d': 5,
        },
      })!.titles,
    ).toEqual({ title: 'Name', assignee: 'Zuständig' });
    expect(parseView({ ...WRITTEN, titles: 'x' })!.titles).toEqual({});
    expect(columnTitle('x'.repeat(COLUMN_TITLE_MAX))).toHaveLength(COLUMN_TITLE_MAX);
    expect(columnTitle('x'.repeat(COLUMN_TITLE_MAX + 1))).toBeNull();
    // code points: COLUMN_TITLE_MAX characters beyond U+FFFF are a title, one more is not
    expect(columnTitle('\u{1F600}'.repeat(COLUMN_TITLE_MAX))).toBe('\u{1F600}'.repeat(COLUMN_TITLE_MAX));
    expect(columnTitle('\u{1F600}'.repeat(COLUMN_TITLE_MAX + 1))).toBeNull();
    expect(columnTitles({ github_repo: 'Repo' })).toEqual({ github_repo: 'Repo' });
  });

  it('reads the grouping and its collapsed groups (ADR-455 section 5a); none without a grouping of the contract', () => {
    expect(parseView({ ...WRITTEN, group_by: 'topic', collapsed: [V1, 5, 't1', 'none', V1] })).toMatchObject({
      groupBy: 'topic',
      collapsed: [V1, 'none'],
    });
    expect(parseView({ ...WRITTEN, group_by: `field:${V2}`, collapsed: 'x' })).toMatchObject({
      groupBy: `field:${V2}`,
      collapsed: [],
    });
    for (const group_by of ['kanban', 'field:', 'field:f1', 7]) {
      expect(parseView({ ...WRITTEN, group_by, collapsed: [V1] })).toMatchObject({ groupBy: null, collapsed: [] });
    }
  });

  it('checks view names', () => {
    expect(viewName('  Mine ')).toBe('Mine');
    expect(viewName('')).toBeNull();
    expect(viewName('x'.repeat(VIEW_NAME_MAX))).toBe('x'.repeat(VIEW_NAME_MAX));
    expect(viewName('x'.repeat(VIEW_NAME_MAX + 1))).toBeNull();
    expect(viewName('a\nb')).toBeNull();
  });
});

describe('selectViews', () => {
  it('lists own views and shared ones of others by name; the owner of the first event decides', async () => {
    const t = await taskWorld();
    const me = t.me.id;
    expect(selectViews(t.org, me)(t.store.getState())).toEqual([]);
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [
      entry(t, 1, V1, me, { ...BODY, name: 'Zeta' }),
      // another member's event on my view is ignored
      entry(t, 2, V1, OTHER_USER, { ...BODY, name: 'Taken over', shared: true }),
      entry(t, 3, V2, OTHER_USER, { ...BODY, name: 'Shared', shared: true }),
      entry(t, 4, V3, OTHER_USER, { ...BODY, name: 'Private of another' }),
      entry(t, 5, V4, me, { ...BODY, name: 'Gone' }),
      entry(t, 6, V4, me, { ...BODY, name: 'Gone', deleted: true }),
      entry(t, 7, V5, me, { ...BODY, name: 'Shared' }),
    ]);
    const views = selectViews(t.org, me)(t.store.getState());
    expect(views.map((view) => [view.id, view.name, view.author])).toEqual([
      [V2, 'Shared', OTHER_USER],
      [V5, 'Shared', me],
      [V1, 'Zeta', me],
    ]);
    expect(views[2]!.shared).toBe(false);
    // the same array while unchanged, per user
    expect(selectViews(t.org, me)(t.store.getState())).toBe(views);
    expect(selectViews(t.org, OTHER_USER)(t.store.getState()).map((view) => view.id)).toEqual([V3, V2]);
    expect(selectViews(t.org, null)(t.store.getState())).toEqual([]);
    expect(selectViews('another org', me)(t.store.getState())).toEqual([]);
  });

  it('lists a view only while its first event is known: a foreign event alone never makes its author the owner', async () => {
    const t = await taskWorld();
    const me = t.me.id;
    // only a foreign event of V1 reached the store (live, or before the pull), the start was not reached
    putEvents(t.store, t.org, [entry(t, 90, V1, OTHER_USER, { ...BODY, name: 'Taken', shared: true })]);
    expect(selectViews(t.org, me)(t.store.getState())).toEqual([]);
    expect(selectViews(t.org, OTHER_USER)(t.store.getState())).toEqual([]);
    // the view read to the start by its ref: its first event (mine) decides
    putEvents(t.store, t.org, [entry(t, 1, V1, me, { ...BODY, name: 'Mine' })]);
    markReadToStart(t.store, t.org, 'view.profile', V1);
    expect(selectViews(t.org, me)(t.store.getState()).map((view) => [view.name, view.author])).toEqual([['Mine', me]]);
    // another view of the org is still not listed until the views of the org were read to the start
    putEvents(t.store, t.org, [entry(t, 91, V2, OTHER_USER, { ...BODY, name: 'Shared', shared: true })]);
    expect(selectViews(t.org, me)(t.store.getState()).map((view) => view.id)).toEqual([V1]);
    // a change of another paged list keeps the same array
    const views = selectViews(t.org, me)(t.store.getState());
    markReadToStart(t.store, t.org, 'label.profile');
    expect(selectViews(t.org, me)(t.store.getState())).toBe(views);
    markReadToStart(t.store, t.org, 'view.profile');
    expect(selectViews(t.org, me)(t.store.getState()).map((view) => view.name)).toEqual(['Mine', 'Shared']);
  });

  it('counts an agent of the owner as the owner, and takes the author itself without a verified log', async () => {
    const t = await taskWorld();
    const me = t.me.id;
    const bot = await actor('bot');
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [
      entry(t, 1, V1, me, { ...BODY, name: 'Mine' }),
      entry(t, 2, V1, bot.id, { ...BODY, name: 'Renamed by my agent' }),
      entry(t, 3, V2, bot.id, { ...BODY, name: 'Made by my agent' }),
    ]);
    const names = () => selectViews(t.org, me)(t.store.getState()).map((view) => [view.id, view.name, view.author]);
    // the agent is not in the verified log yet: it is a principal of its own
    const before = selectViews(t.org, me)(t.store.getState());
    expect(names()).toEqual([[V1, 'Mine', me]]);
    const pub = bot.identity.public();
    const certified = { agent: bot.id, pub, user: me, gen: 1 };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    t.world.add(bot);
    await t.world.batch(t.me, [{ type: 'agent_add', subject: bot.id, user: me, pub, gen: 1, cert }]);
    setLog(t.store, t.org, t.world.log!);
    // a new log state is read again: the agent writes for its user
    expect(selectViews(t.org, me)(t.store.getState())).not.toBe(before);
    expect(names()).toEqual([
      [V2, 'Made by my agent', me],
      [V1, 'Renamed by my agent', me],
    ]);
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    expect(names()).toEqual([[V1, 'Mine', me]]);
    expect(selectViews(t.org, bot.id)(t.store.getState()).map((view) => view.id)).toEqual([V2]);
  });

  it('sorts views of the same name by ID either way round', async () => {
    const t = await taskWorld();
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [
      entry(t, 1, V3, t.me.id, { ...BODY, name: 'Same' }),
      entry(t, 2, V1, t.me.id, { ...BODY, name: 'Same' }),
      entry(t, 3, V2, t.me.id, { ...BODY, name: 'Same' }),
    ]);
    expect(selectViews(t.org, t.me.id)(t.store.getState()).map((view) => view.id)).toEqual([V1, V2, V3]);
  });
});

describe('loading, saving and deleting', () => {
  it('pulls the views of the org once', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await loadViews(t.context, t.org);
    await loadViews(t.context, t.org);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.target).toContain('kinds=view.profile');
  });

  it('counts the views as read to the start only while the store holds them all, and reads them again after an eviction', async () => {
    const t = await taskWorld();
    const many = (from: number) =>
      Array.from({ length: MAX_EVENTS + 1 }, (_, index) =>
        entry(t, from + index, V2, OTHER_USER, { ...BODY, name: 'Filler' }),
      );
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [entry(t, 1, V1, t.me.id, { ...BODY, name: 'Mine' })]);
    await loadViews(t.context, t.org);
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(true);
    expect(selectViews(t.org, t.me.id)(t.store.getState()).map((view) => view.name)).toEqual(['Mine']);
    // a further load reads nothing while everything is held
    await loadViews(t.context, t.org);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(1);
    // more view events than the store keeps: the oldest (V1's first) is evicted, the boundary rises
    putEvents(t.store, t.org, many(2));
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(false);
    expect(selectViews(t.org, t.me.id)(t.store.getState())).toEqual([]);
    // the next load reads again instead of marking the views as read
    await loadViews(t.context, t.org);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`)).toHaveLength(2);
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(true);

    // an eviction while the read runs: the read stops and the views are not read to the start
    const u = await taskWorld();
    let page = 0;
    u.client.on(`GET /v1/scopes/${u.org}/events`, () => {
      page += 1;
      // the second page's events (and more) enter the store meanwhile, beyond its bound
      if (page === 2)
        putEvents(
          u.store,
          u.org,
          many(9000).map((item) => ({ ...item, org: u.org, scopeId: u.org })),
        );
      return page === 1 ? { events: [], next_before: 9000 } : { events: [], next_before: page < 4 ? 100 - page : null };
    });
    await loadViews(u.context, u.org);
    expect(page).toBe(2);
    expect(readToStart(u.store.getState(), u.org, 'view.profile')).toBe(false);
  });

  it('reads the views, labels and field definitions to the start, beyond any bounded pull', async () => {
    // the first event of a view (its owner's) lies seven pages back, a foreign event of it on the newest page: the
    // pull reads every page, so the owner is never decided on a foreign event that passes for the first
    for (const [load, kind] of [
      [loadViews, 'view.profile'],
      [loadLabels, 'label.profile'],
      [loadFieldDefs, 'topic.fields'],
    ] as const) {
      const t = await taskWorld();
      let page = 0;
      t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
        page += 1;
        const seq = 100 - page;
        return {
          events: [{ scope_seq: seq, received_at: null, event: { header: { id: `e${seq}`, ref: V1 } } }],
          next_before: page < 7 ? seq : null,
        };
      });
      expect(await load(t.context, t.org)).toBe(7);
      const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
      expect(calls).toHaveLength(7);
      expect(calls.every((call) => call.target.includes(`kinds=${kind}`))).toBe(true);
      // no page bound: the kind counts as read to the start
      expect(readToStart(t.store.getState(), t.org, kind)).toBe(true);
    }
    // with every event of the view known, its first author owns it; a foreign later event is not its owner's
    const t = await taskWorld();
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [entry(t, 1, V1, t.me.id, { ...BODY, name: 'Mine' })]);
    putEvents(t.store, t.org, [entry(t, 90, V1, OTHER_USER, { ...BODY, name: 'Taken', shared: true })]);
    expect(selectViews(t.org, t.me.id)(t.store.getState()).map((view) => [view.name, view.author])).toEqual([
      ['Mine', t.me.id],
    ]);
  });

  it('saves field filters at their bounds: 20 filters, 50 options and 200 characters', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 2 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    const ids = (count: number, from = 0) =>
      Array.from(
        { length: count },
        (_, index) => `0190f000-0000-7000-8000-${(from + index).toString(16).padStart(12, '0')}`,
      );
    const fields = [options(V1, ...ids(50, 0x100)), ...ids(19).map((id) => text(id, 'x'.repeat(200)))];
    await saveView(t.context, t.org, { ...BODY, filters: { ...BODY.filters, fields } });
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // the sealed body holds every filter whole: 20 entries, the 50 options, the 200 characters
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const event = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const body = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig)))) as {
      filters: { fields: Record<string, unknown> };
    };
    expect(body.filters.fields).toEqual({
      [V1]: { options: ids(50, 0x100) },
      ...Object.fromEntries(ids(19).map((id) => [id, { text: 'x'.repeat(200) }])),
    });
    expect(Object.keys(body.filters.fields)).toHaveLength(20);
  });

  it('refuses to save or rename a view under the name of another own listed view, in any case', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 50 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [
      entry(t, 1, V1, t.me.id, { ...WRITTEN, name: 'Zeta' }),
      entry(t, 2, V2, t.me.id, { ...WRITTEN, name: 'Other' }),
      entry(t, 3, V3, OTHER_USER, { ...WRITTEN, name: 'Shared', shared: true }),
    ]);
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: ' zeta ' }))).toBe('view_name_taken');
    expect(await rejects(() => patchView(t.context, t.org, V2, { name: 'ZETA' }))).toBe('view_name_taken');
    expect(await rejects(() => changeView(t.context, t.org, V2, (view) => ({ ...view, name: 'Zeta' })))).toBe(
      'view_name_taken',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // the name of another person's shared view is free, and a view keeps (or recases) its own name
    await saveView(t.context, t.org, { ...BODY, name: 'shared' });
    await patchView(t.context, t.org, V1, { name: 'ZETA' });
    await patchView(t.context, t.org, V2, { shared: true });
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
  });

  it('reads the views before a name check, and refuses a name while they are not read to the start', async () => {
    const t = await taskWorld({ member: true });
    const me = t.me.id;
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 70 }] }));
    const list = pagesKey({ org: t.org, scope: t.org, query: { kinds: ['view.profile'] } });
    let stops = false;
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      if (target.includes('ref=')) return { events: [], next_before: null };
      // a concurrent read takes the list over (or an eviction raises its boundary): this read stops early
      if (stops) {
        setPage(t.store, list, { before: 123 });
        return { events: [], next_before: 100 };
      }
      putEvents(t.store, t.org, [entry(t, 1, V1, me, { ...WRITTEN, name: 'Zeta' })]);
      return { events: [], next_before: null };
    });
    // nothing read yet: the save reads the views of the org first and finds the own view of that name
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: 'zeta' }))).toBe('view_name_taken');
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(true);
    // the list no longer counts as read to the start, and the next read stops early: no name is checked on part of it
    stops = true;
    setPage(t.store, list, { before: 5 });
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: 'Other' }))).toBe('names_unchecked');
    expect(await rejects(() => patchView(t.context, t.org, V1, { name: 'Other' }))).toBe('names_unchecked');
    expect(await rejects(() => changeView(t.context, t.org, V1, (view) => ({ ...view, name: 'Other' })))).toBe(
      'names_unchecked',
    );
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(false);
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // a change that keeps the name, a new case of the own name and sharing alone check no name
    await changeView(t.context, t.org, V1, (view) => ({ ...view, mode: 'table' }));
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    await patchView(t.context, t.org, V1, { name: 'ZETA' });
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    await patchView(t.context, t.org, V1, { shared: true });
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
  });

  it('reads every version of one view by its ref (loadView)', async () => {
    const t = await taskWorld();
    const ID = '0190f000-0000-7000-8000-0000000000d1';
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await loadView(t.context, t.org, ID);
    expect(t.client.of(`GET /v1/scopes/${t.org}/events`).map((call) => call.target)).toEqual([
      eventsTarget(t.org, { kinds: ['view.profile'], ref: ID }, { before: NEWEST }, PAGE_MAX),
    ]);
    // the view counts as read to the start; the views of the org do not
    expect(readToStart(t.store.getState(), t.org, 'view.profile', ID)).toBe(true);
    expect(readToStart(t.store.getState(), t.org, 'view.profile')).toBe(false);
  });

  it('saves exactly the fields of the view with the contract filters and an order, and deletes it', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 2 }] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const sent = async (index: number) => {
      const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!
        .event as { header: { ref: string } };
      const body: unknown = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
      return { ref: event.header.ref, body };
    };
    const id = await saveView(t.context, t.org, { ...BODY, name: '  Mine ', extra: 1 } as ViewBody);
    expect(await sent(0)).toEqual({ ref: id, body: { ...WRITTEN, name: 'Mine' } });
    // a view without an order of its own writes the default order
    const other = await saveView(t.context, t.org, { ...BODY, sort: null });
    expect(other).not.toBe(id);
    expect(await sent(1)).toEqual({ ref: other, body: { ...WRITTEN, sort: DEFAULT_SORT } });
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: ' ' }))).toBe('request_invalid');
    // a body beyond the bounds of `body_view_profile` is never sealed, as the agent tool refuses it (`body_problem`)
    const ids = (count: number) =>
      Array.from({ length: count }, (_, index) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`);
    const filters = BODY.filters;
    for (const view of [
      { ...BODY, filters: { ...filters, labels: ids(21) } },
      { ...BODY, filters: { ...filters, fields: [options(V1, ...ids(51))] } },
      { ...BODY, filters: { ...filters, fields: [text(V1, 'x'.repeat(201))] } },
      { ...BODY, filters: { ...filters, fields: ids(21).map((id) => text(id, 'x')) } },
      { ...BODY, columns: ids(101).map((id) => `field:${id}`) },
      // a malformed text filter is refused, never dropped on save
      { ...BODY, filters: { ...filters, fields: [text(V1, 'two\nlines')] } },
      { ...BODY, filters: { ...filters, search: 'x'.repeat(201) } },
      { ...BODY, filters: { ...filters, github_org: 'not an org' } },
      { ...BODY, filters: { ...filters, github_repo: 'no-slash' } },
    ]) {
      expect(await rejects(() => saveView(t.context, t.org, view as ViewBody))).toBe('request_invalid');
    }
    // a range with a problem (`checkRange`: beyond a safe integer, no form, reversed) is refused as the agent tool
    // refuses it (`range_invalid`) – never saved emptied or widened
    for (const view of [
      { ...BODY, filters: { ...filters, fields: [range(V1, '9007199254740993', '')] } },
      { ...BODY, filters: { ...filters, fields: [range(V1, '5', '1')] } },
      { ...BODY, filters: { ...filters, ranges: [{ column: 'number', kind: 'range', min: '0', max: '' }] } },
      {
        ...BODY,
        filters: { ...filters, ranges: [{ column: 'created', kind: 'range', min: '2026-02-01', max: '2026-01-01' }] },
      },
    ]) {
      expect(await rejects(() => saveView(t.context, t.org, view as ViewBody))).toBe('range_invalid');
    }
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    // the grouping with its collapsed groups (contract keys, each once, at most COLLAPSED_MAX = 200): the screen never
    // collapses more (`toggleCollapsed` refuses), so only a body beyond the contract is cut here
    const many = Array.from(
      { length: COLLAPSED_MAX + 5 },
      (_, index) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`,
    );
    const body = async (view: ViewBody, index: number) => {
      await saveView(t.context, t.org, view);
      return (await sent(index)).body;
    };
    expect(await body({ ...BODY, groupBy: 'topic', collapsed: ['none', 'none', 'gone', ...many] }, 2)).toEqual({
      ...WRITTEN,
      group_by: 'topic',
      collapsed: ['none', ...many].slice(0, COLLAPSED_MAX),
    });
    expect(((await sent(2)).body as { collapsed: string[] }).collapsed).toHaveLength(200);
    // no collapsed groups: none written; only keys of the contract count
    expect(await body({ ...BODY, groupBy: 'status', collapsed: ['gone'] }, 3)).toEqual({
      ...WRITTEN,
      group_by: 'status',
    });
    // collapsed groups without a grouping, or a grouping the contract does not know, are not written
    expect(await body({ ...BODY, collapsed: ['todo'] }, 4)).toEqual(WRITTEN);
    expect(await body({ ...BODY, groupBy: 'field:f1', collapsed: ['todo'] }, 5)).toEqual(WRITTEN);
    // the display names of the columns, only well-formed ones
    expect(await body({ ...BODY, titles: { title: ' Name ', assignee: '', nope: 'X' } }, 6)).toEqual({
      ...WRITTEN,
      titles: { title: 'Name' },
    });
  });

  it("changes and deletes the own view over its newest version read from the hub, never the store's older one", async () => {
    const t = await taskWorld({ member: true });
    const me = t.me.id;
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 40 }] }));
    const key = t.world.held.get(me)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const sent = async (index: number) => {
      const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!
        .event as { header: { ref: string } };
      const body: unknown = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
      return { ref: event.header.ref, body };
    };
    // the store holds the first version; the hub's newest one is shared and named "Newest"
    putEvents(t.store, t.org, [entry(t, 1, V1, me, BODY), entry(t, 2, V2, OTHER_USER, { ...BODY, shared: true })]);
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      targets.push(target);
      putEvents(t.store, t.org, [entry(t, 30, V1, me, { ...WRITTEN, name: 'Newest', shared: true })]);
      return { events: [{ scope_seq: 30, received_at: null, event: { header: { ref: V1 } } }], next_before: null };
    });
    await changeView(t.context, t.org, V1, (view) => ({ ...view, name: ' Renamed ' }));
    expect(targets[0]).toContain('kinds=view.profile');
    expect(await sent(0)).toEqual({ ref: V1, body: { ...WRITTEN, name: 'Renamed', shared: true } });
    await deleteView(t.context, t.org, { ...BODY, id: V1, author: me });
    expect(await sent(1)).toEqual({ ref: V1, body: { ...WRITTEN, name: 'Newest', shared: true, deleted: true } });
    // a view the user does not see, one of another member, a name that is none: refused, nothing sent
    expect(await rejects(() => changeView(t.context, t.org, V3, (view) => view))).toBe('not_found');
    expect(await rejects(() => changeView(t.context, t.org, V2, (view) => view))).toBe('forbidden');
    expect(await rejects(() => changeView(t.context, t.org, V1, (view) => ({ ...view, name: '' })))).toBe(
      'request_invalid',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('reads every event of the view to the start before deciding its owner, and locks a body beyond the contract', async () => {
    const t = await taskWorld({ member: true });
    const me = t.me.id;
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 60 }] }));
    const key = t.world.held.get(me)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const sent = async (index: number) => {
      const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
      return JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
    };
    // the views of the org are read to the start (the name check needs no further read)
    markReadToStart(t.store, t.org, 'view.profile');
    // the store holds only a newer event of another member; the first event of the view (mine) is on an older page
    putEvents(t.store, t.org, [entry(t, 9, V1, OTHER_USER, { ...WRITTEN, name: 'Taken' })]);
    const targets: string[] = [];
    t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
      targets.push(target);
      if (targets.length === 1) return { events: [], next_before: 5 };
      putEvents(t.store, t.org, [entry(t, 2, V1, me, { ...WRITTEN, name: 'Mine' })]);
      return { events: [], next_before: null };
    });
    await patchView(t.context, t.org, V1, { name: ' Renamed ' });
    // every page of the view's own events (`ref=`), to the start
    expect(targets).toEqual([
      eventsTarget(t.org, { kinds: ['view.profile'], ref: V1 }, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.org, { kinds: ['view.profile'], ref: V1 }, { before: 5 }, PAGE_MAX),
    ]);
    // the stored body with only the name changed; the other member's event counts for nothing
    expect(await sent(0)).toEqual({ ...WRITTEN, name: 'Renamed' });
    await patchView(t.context, t.org, V1, { shared: true });
    expect(await sent(1)).toEqual({ ...WRITTEN, name: 'Mine', shared: true });
    // a whole new version: an order that is no column becomes the default order
    await changeView(t.context, t.org, V1, (view) => ({ ...view, sort: { column: 'tokens', direction: 'desc' } }));
    expect(await sent(2)).toEqual({ ...WRITTEN, name: 'Mine', sort: DEFAULT_SORT });
    await deleteView(t.context, t.org, { ...BODY, id: V1, author: me });
    expect(await sent(3)).toEqual({ ...WRITTEN, name: 'Mine', deleted: true });
    expect(await rejects(() => patchView(t.context, t.org, V1, { name: '' }))).toBe('request_invalid');
    // an earlier view's title filter is written again as its search when it has none, and dropped beside one
    const titled = (filters: Record<string, unknown>) => ({ ...WRITTEN, name: 'Mine', filters });
    putEvents(t.store, t.org, [entry(t, 3, V1, me, titled({ ...WRITTEN.filters, title: 'keys' }))]);
    await patchView(t.context, t.org, V1, { shared: true });
    expect(await sent(4)).toEqual({ ...titled({ ...WRITTEN.filters, search: 'keys' }), shared: true });
    putEvents(t.store, t.org, [entry(t, 4, V1, me, titled({ ...WRITTEN.filters, title: 'keys', search: 'sec' }))]);
    await deleteView(t.context, t.org, { ...BODY, id: V1, author: me });
    expect(await sent(5)).toEqual({ ...titled({ ...WRITTEN.filters, search: 'sec' }), deleted: true });
    // a newest body beyond the contract (a key of a newer client, a flag of another type): locked, as the agent tool
    // locks it – nothing of it is dropped or sealed again unchecked
    for (const [seq, stored] of [
      [5, { ...WRITTEN, name: 'Mine', future: { kept: true } }],
      [6, { ...WRITTEN, name: 'Mine', shared: 'yes' }],
    ] as const) {
      putEvents(t.store, t.org, [entry(t, seq, V1, me, stored)]);
      expect(await rejects(() => patchView(t.context, t.org, V1, { name: 'Again' }))).toBe('view_locked');
      expect(await rejects(() => deleteView(t.context, t.org, { ...BODY, id: V1, author: me }))).toBe('view_locked');
    }
    expect(t.client.of('POST /v1/events')).toHaveLength(6);
  });

  it('names the owner by the first event of a view also when this browser cannot open it', async () => {
    const t = await taskWorld({ member: true });
    // Bob's first event is locked here; Ada's verified one after it does not make the view hers (the agent tool's rule)
    markReadToStart(t.store, t.org, 'view.profile');
    putEvents(t.store, t.org, [
      { ...entry(t, 1, V1, OTHER_USER, null), status: 'locked', code: 'key_missing' },
      entry(t, 2, V1, t.me.id, { ...WRITTEN, name: 'Taken', shared: true }),
      entry(t, 3, V1, OTHER_USER, { ...WRITTEN, name: "Bob's", shared: true }),
    ]);
    const views = selectViews(t.org, t.me.id)(t.store.getState());
    expect(views.map((view) => [view.name, view.author])).toEqual([["Bob's", OTHER_USER]]);
    // a view whose owner wrote only what this browser cannot open: none of its readable versions is the owner's
    const u = await taskWorld({ member: true });
    markReadToStart(u.store, u.org, 'view.profile');
    putEvents(u.store, u.org, [
      { ...entry(u, 1, V1, OTHER_USER, null), status: 'locked', code: 'key_missing' },
      entry(u, 2, V1, u.me.id, { ...WRITTEN, name: 'Taken', shared: true }),
    ]);
    expect(selectViews(u.org, u.me.id)(u.store.getState())).toEqual([]);
  });

  it('refuses a change while the newest version is unknown: the read failed, or it is locked', async () => {
    const t = await taskWorld({ member: true });
    putEvents(t.store, t.org, [entry(t, 1, V1, t.me.id, BODY)]);
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(() => changeView(t.context, t.org, V1, (view) => view))).toBe('unavailable');
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [
      {
        ...entry(t, 2, V1, t.me.id, null),
        status: 'locked',
        code: 'key_missing',
        body: null,
      },
    ]);
    expect(await rejects(() => changeView(t.context, t.org, V1, (view) => view))).toBe('view_locked');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });
});

describe('view names beyond U+FFFF', () => {
  it('counts code points: 100 astral characters are a name, 101 are not', () => {
    const smile = '\u{1F600}';
    expect(VIEW_NAME_MAX).toBe(100);
    expect(viewName(smile.repeat(100))).toBe(smile.repeat(100));
    expect(viewName(smile.repeat(101))).toBeNull();
  });
});
