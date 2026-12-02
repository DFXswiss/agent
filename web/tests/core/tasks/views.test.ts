// ADR-455 section 6 (saved views): the body reader (unknown or malformed parts take their default), the owner rule (the
// newest event of the author of a ref's first event wins), private and shared listing, the pull, the name check, save
// and delete.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import {
  deleteView,
  loadViews,
  NO_VIEW_FILTERS,
  parseFilters,
  parseView,
  saveView,
  selectViews,
  VIEW_KIND,
  type ViewBody,
  viewName,
} from '../../../src/core/tasks/views';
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
  filters: { ...NO_VIEW_FILTERS, status: 'todo', labels: ['l1'], mine: true },
  columns: ['number', 'title', 'field:f1'],
  sort: { column: 'created', direction: 'asc' },
  widths: { title: 300 },
};

describe('the view body', () => {
  it('reads the filters; unknown or malformed parts take their default', () => {
    expect(parseFilters('x')).toBe(NO_VIEW_FILTERS);
    expect(parseFilters({})).toEqual(NO_VIEW_FILTERS);
    expect(parseFilters({ labels: 'x', columns: 'x', mine: 'yes', org: 5 })).toEqual(NO_VIEW_FILTERS);
    const columns = [
      { column: 'title', kind: 'text', text: 'invoice' },
      { column: 'labels', kind: 'options', values: ['l1', 'l2'] },
      { column: 'field:f1', kind: 'range', min: '1', max: '' },
      { column: 'field:f2', kind: 'bool', value: 'yes' },
      { column: 'field:f3', kind: 'bool', value: 'no' },
      { column: 'field:f4', kind: 'bool', value: 'empty' },
    ];
    const malformed = [
      'x',
      { column: 5, kind: 'text', text: 'a' },
      { column: 'nope', kind: 'text', text: 'a' },
      { column: 'title', kind: 'text', text: 5 },
      { column: 'labels', kind: 'options', values: 'l1' },
      { column: 'labels', kind: 'options', values: [1] },
      { column: 'field:f1', kind: 'range', min: 1, max: '' },
      { column: 'field:f1', kind: 'range', min: '', max: 2 },
      { column: 'field:f2', kind: 'bool', value: 'maybe' },
      { column: 'title', kind: 'regex', text: 'a' },
    ];
    expect(
      parseFilters({
        org: 'o1',
        wg: 'w1',
        search: 'invoice',
        order: 'created',
        labels: ['l1', 3],
        columns: [...columns, ...malformed],
        mine: true,
      }),
    ).toEqual({
      ...NO_VIEW_FILTERS,
      org: 'o1',
      wg: 'w1',
      search: 'invoice',
      order: 'created',
      labels: ['l1'],
      columns,
      mine: true,
    });
  });

  it('reads a view, and none without a name or when deleted', () => {
    expect(parseView(BODY)).toEqual(BODY);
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
    });
    const messy = parseView({
      ...BODY,
      shared: true,
      mode: 'kanban',
      columns: ['title', 'nope', 7, 'field:'],
      widths: { title: 200, nope: 100, number: 1.5, 'field:f1': 90 },
      deleted: false,
    })!;
    expect(messy).toMatchObject({
      shared: true,
      mode: 'list',
      columns: ['title'],
      widths: { title: 200, 'field:f1': 90 },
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
    ] as const;
    for (const [sort, expected] of sorts) expect(parseView({ ...BODY, sort })!.sort).toEqual(expected);
  });

  it('checks view names', () => {
    expect(viewName('  Mine ')).toBe('Mine');
    expect(viewName('')).toBeNull();
    expect(viewName('x'.repeat(61))).toBeNull();
    expect(viewName('a\nb')).toBeNull();
  });
});

describe('selectViews', () => {
  it('lists own views and shared ones of others by name; the owner of the first event decides', async () => {
    const t = await taskWorld();
    const me = t.me.id;
    expect(selectViews(t.org, me)(t.store.getState())).toEqual([]);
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

  it('sorts views of the same name by ID either way round', async () => {
    const t = await taskWorld();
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

  it('saves exactly the fields of the view and deletes it with a newer version', async () => {
    const t = await taskWorld({ member: true });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 2 }] }));
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const sent = async (index: number) => {
      const event = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!
        .event as { header: { ref: string } };
      const body: unknown = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig))));
      return { ref: event.header.ref, body };
    };
    const id = await saveView(t.context, t.org, { ...BODY, name: '  Mine ', extra: 1 } as ViewBody);
    expect(await sent(0)).toEqual({ ref: id, body: { ...BODY, name: 'Mine' } });
    expect(await saveView(t.context, t.org, BODY, V1)).toBe(V1);
    expect((await sent(1)).ref).toBe(V1);
    await deleteView(t.context, t.org, { ...BODY, id: V1, author: t.me.id });
    expect(await sent(2)).toEqual({ ref: V1, body: { ...BODY, deleted: true } });
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: ' ' }))).toBe('request_invalid');
  });
});
