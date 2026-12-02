// ADR-455 section 6 (saved views): the body reader (unknown or malformed parts take their default, the default order
// reads as none), the written filters (only the set ones), the owner rule (the person of the author of a ref's first
// event; an agent of that person writes for it), private and shared listing, the pull, the name check, save and delete.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { signCert } from '../../../src/core/crypto/agent';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { setLog } from '../../../src/core/store/slices/orgs';
import { sendErrorCode } from '../../../src/core/tasks/send';
import {
  DEFAULT_SORT,
  deleteView,
  loadViews,
  NO_VIEW_FILTERS,
  parseFilters,
  parseView,
  saveView,
  selectViews,
  setFilters,
  VIEW_KIND,
  VIEW_NAME_MAX,
  type ViewBody,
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
  filters: { ...NO_VIEW_FILTERS, status: 'todo', labels: ['l1'], mine: true },
  columns: ['number', 'title', 'field:f1'],
  sort: { column: 'created', direction: 'asc' },
  widths: { title: 300 },
};

/** BODY as written: only its set filters. */
const WRITTEN = { ...BODY, filters: { status: 'todo', labels: ['l1'], mine: true, order: 'activity' } };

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
        repo: 'acme/web',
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
      repo: 'acme/web',
      labels: ['l1'],
      columns,
      mine: true,
    });
    // the agent tool writes the overview `no_agent` as `no-agent`
    expect(parseFilters({ overview: 'no-agent' }).overview).toBe('no_agent');
    expect(parseFilters({ overview: 'waiting' }).overview).toBe('waiting');
  });

  it('writes only the set filters', () => {
    expect(setFilters(NO_VIEW_FILTERS)).toEqual({ order: 'activity' });
    expect(setFilters({ ...NO_VIEW_FILTERS, order: '', repo: 'acme/web', labels: ['l1'], mine: true })).toEqual({
      repo: 'acme/web',
      labels: ['l1'],
      mine: true,
    });
  });

  it('reads a view, and none without a name or when deleted', () => {
    expect(parseView(BODY)).toEqual(BODY);
    expect(parseView(WRITTEN)).toEqual(BODY);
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
      // the default order reads as none
      [DEFAULT_SORT, null],
      [
        { column: 'last_activity', direction: 'asc' },
        { column: 'last_activity', direction: 'asc' },
      ],
    ] as const;
    for (const [sort, expected] of sorts) expect(parseView({ ...BODY, sort })!.sort).toEqual(expected);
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

  it('counts an agent of the owner as the owner, and takes the author itself without a verified log', async () => {
    const t = await taskWorld();
    const me = t.me.id;
    const bot = await actor('bot');
    putEvents(t.store, t.org, [
      entry(t, 1, V1, me, { ...BODY, name: 'Mine' }),
      entry(t, 2, V1, bot.id, { ...BODY, name: 'Renamed by my agent' }),
      entry(t, 3, V2, bot.id, { ...BODY, name: 'Made by my agent' }),
    ]);
    const names = () => selectViews(t.org, me)(t.store.getState()).map((view) => [view.id, view.name, view.author]);
    // the agent is not in the verified log yet: it is a principal of its own
    const before = selectViews(t.org, me)(t.store.getState());
    expect(names()).toEqual([[V1, 'Mine', me]]);
    const cert = await signCert(t.me.identity.sig.privateKey, {
      agent: bot.id,
      pub: bot.identity.public(),
      user: me,
      gen: 1,
    });
    t.world.add(bot);
    await t.world.batch(t.me, [
      { type: 'agent_add', subject: bot.id, user: me, pub: bot.identity.public(), gen: 1, cert },
    ]);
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

  it('saves exactly the fields of the view with the set filters and an order, and deletes it', async () => {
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
    expect(await sent(0)).toEqual({ ref: id, body: { ...WRITTEN, name: 'Mine' } });
    // a view without an order of its own writes the default order
    expect(await saveView(t.context, t.org, { ...BODY, sort: null }, V1)).toBe(V1);
    expect(await sent(1)).toEqual({ ref: V1, body: { ...WRITTEN, sort: DEFAULT_SORT } });
    await deleteView(t.context, t.org, { ...BODY, id: V1, author: t.me.id });
    expect(await sent(2)).toEqual({ ref: V1, body: { ...WRITTEN, deleted: true } });
    expect(await rejects(() => saveView(t.context, t.org, { ...BODY, name: ' ' }))).toBe('request_invalid');
  });
});
