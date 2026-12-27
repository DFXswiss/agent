// WM-11 (ADR-906 section 6): the parts of the web client's query language beside the shared vectors - the bounds of
// the parser, the completion of the query field, the saved filters (`filter.profile`: the owner rule, private and
// shared listing, the name rule, save, rename, share and delete), the search of the page (names from the store, the
// hub's parameter, the rows the evaluator reads) and the hub part in the list key and the counters.
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { listPage, type TaskRow } from '../../../src/core/store/slices/tasks';
import { setPage } from '../../../src/core/store/slices/pages';
import { pagesKey } from '../../../src/core/tasks/paged-list';
import { markReadToStart } from '../../../src/core/tasks/org-events';
import { sendErrorCode } from '../../../src/core/tasks/send';
import { countsTarget, loadCounts } from '../../../src/core/tasks/counts';
import {
  filterKey,
  filterParams,
  hubDecides,
  hubQueryOf,
  OPEN,
  OPEN_QUERY,
  parseFilter,
  withQuery,
} from '../../../src/core/tasks/filters';
import { overview, clientFiltered } from '../../../src/core/tasks/overview';
import { listTarget } from '../../../src/core/tasks/list';
import { complete, OPTIONS_MAX, quoted } from '../../../src/core/query/complete';
import { UTC_ZONE, zoneOf } from '../../../src/core/query/days';
import {
  changeFilter,
  deleteFilter,
  FILTER_KIND,
  filterName,
  findFilter,
  loadFilters,
  parseFilterBody,
  saveFilter,
  selectFilters,
} from '../../../src/core/query/filters';
import {
  MAX_ARGS,
  MAX_CLAUSES,
  MAX_DEPTH,
  MAX_ORDER,
  MAX_VALUES,
  parse,
  QueryError,
} from '../../../src/core/query/parse';
import {
  fieldName,
  knownAnswer,
  LOCKED,
  Names,
  resolve,
  sealedValue,
  sortRows,
  type Item,
  type Reader,
} from '../../../src/core/query/plan';
import {
  hubQuery,
  isProblem,
  itemOf,
  parsedQuery,
  planned,
  queryNames,
  queryReader,
  TREE_MAX,
  writtenKeys,
} from '../../../src/core/query/search';
import { type TaskWorld, taskRow, taskWorld } from '../tasks/world';
import { setConfig } from '../../../src/core/store/slices/config';
import { WORK_MANAGEMENT } from '../../../src/core/work/features';
import { browserZone, markRefused, readWithZone, servedZone } from '../../../src/core/work/zone';
import { CONFIG } from '../account/hub';

const F1 = '0190f000-0000-7000-8000-0000000000f1';
const F2 = '0190f000-0000-7000-8000-0000000000f2';
const F3 = '0190f000-0000-7000-8000-0000000000f3';
const F4 = '0190f000-0000-7000-8000-0000000000f4';
const OTHER = '0190f000-0000-7000-8000-0000000000aa';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const FIELD = '0190f000-0000-7000-8000-0000000000e1';
const OPTION = '0190f000-0000-7000-8000-0000000000e2';
const LABEL = '0190f000-0000-7000-8000-0000000000d1';
const PERSON = '0190f000-0000-7000-8000-0000000000b1';

async function rejects(run: () => Promise<unknown>): Promise<string> {
  try {
    await run();
  } catch (error) {
    return sendErrorCode(error);
  }
  throw new Error('expected a rejection');
}

function entry(t: TaskWorld, seq: number, ref: string, author: string, body: unknown, kind = FILTER_KIND): EventEntry {
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status: 'verified',
    code: null,
    header: { id: `e${seq}`, author, kind, ref },
    body,
  };
}

/** The bodies of the sealed events the client wrote, in order. */
async function written(t: TaskWorld): Promise<Record<string, unknown>[]> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  const out: Record<string, unknown>[] = [];
  for (const call of t.client.of('POST /v1/events')) {
    const event = (call.body as { events: { event: unknown }[] }).events[0]!.event;
    out.push(JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(t.me.identity.public().sig)))));
  }
  return out;
}

const refusalCode = (text: string): string => {
  try {
    parse(text);
  } catch (error) {
    return (error as QueryError).code;
  }
  return '';
};

describe('the bounds of the parser', () => {
  it('refuses more clauses, values, arguments, order fields and brackets than the bounds allow', () => {
    const clauses = (count: number) => Array.from({ length: count }, () => 'a = 1').join(' AND ');
    expect(parse(clauses(MAX_CLAUSES)).where).not.toBeNull();
    expect(refusalCode(clauses(MAX_CLAUSES + 1))).toBe('too_many');
    const list = (count: number) => `a IN (${Array.from({ length: count }, () => '1').join(', ')})`;
    expect(refusalCode(list(MAX_VALUES))).toBe('');
    expect(refusalCode(list(MAX_VALUES + 1))).toBe('too_many');
    const call = (count: number) => `a = f(${Array.from({ length: count }, () => '1').join(', ')})`;
    expect(refusalCode(call(MAX_ARGS))).toBe('');
    expect(refusalCode(call(MAX_ARGS + 1))).toBe('too_many');
    const order = (count: number) => `ORDER BY ${Array.from({ length: count }, (_, i) => `f${i}`).join(', ')}`;
    expect(refusalCode(order(MAX_ORDER))).toBe('');
    expect(refusalCode(order(MAX_ORDER + 1))).toBe('too_many');
    const nested = (count: number) => `${'('.repeat(count)}a = 1${')'.repeat(count)}`;
    expect(refusalCode(nested(MAX_DEPTH))).toBe('');
    expect(refusalCode(nested(MAX_DEPTH + 1))).toBe('too_deep');
    // a tree deeper than the hub's bound without brackets: NOT over NOT is no text, so depth comes from brackets alone
    expect(refusalCode(`${'NOT ('.repeat(MAX_DEPTH)}a = 1${')'.repeat(MAX_DEPTH)}`)).toBe('too_deep');
  });

  it('names a field by its name or an alias, in any case and trimmed', () => {
    expect([fieldName(' Project '), fieldName('URGENCY'), fieldName('nosuch')]).toEqual(['topic', 'priority', null]);
  });

  it('answers what a lock leaves open of AND and OR', () => {
    const reader: Reader = { user: PERSON, now: 0, zone: UTC_ZONE };
    const locked: Item = { row: { status: 'todo' }, sealed: { locked: true } };
    const label = { field: 'label', op: '=', value: LABEL };
    const todo = { field: 'status', op: '=', value: 'todo' };
    const done = { field: 'status', op: '=', value: 'completed' };
    expect(knownAnswer({ and: [label, done] }, locked, reader)).toBe(false);
    expect(knownAnswer({ and: [label, todo] }, locked, reader)).toBeNull();
    expect(knownAnswer({ and: [todo, todo] }, locked, reader)).toBe(true);
    expect(knownAnswer({ or: [label, todo] }, locked, reader)).toBe(true);
    expect(knownAnswer({ or: [label, done] }, locked, reader)).toBeNull();
    expect(knownAnswer({ or: [done, done] }, locked, reader)).toBe(false);
  });

  it('reads the edges of sealed values, options and codes the vectors do not reach', () => {
    const reader: Reader = { user: PERSON, now: 0, zone: UTC_ZONE };
    // NOT over a locked clause is unknown as well
    const locked: Item = { row: {}, sealed: { locked: true } };
    expect(knownAnswer({ not: { field: 'label', op: '=', value: LABEL } }, locked, reader)).toBeNull();
    // `locked` is read as JSON's truth: an empty list or object locks nothing, a full one does
    const score = { cf: F1, type: 'integer' };
    expect(sealedValue(score, { locked: [], values: { [F1]: 5 } })).toBe(5);
    expect(sealedValue(score, { locked: {}, values: { [F1]: 5 } })).toBe(5);
    expect(sealedValue(score, { locked: [1], values: { [F1]: 5 } })).toBe(LOCKED);
    expect(sealedValue(score, { locked: { a: 1 }, values: { [F1]: 5 } })).toBe(LOCKED);
    // values that are no object hold no value
    expect(sealedValue(score, { values: 5 })).toBeNull();
    // a single choice without options names nothing; two options of one label are ambiguous
    const fields = (options?: { id: string; label: string }[]) =>
      new Names({}, { [TOPIC]: [{ id: F1, name: 'Phase', type: 'single', ...(options && { options }) }] });
    const refusal = (names: Names) => {
      try {
        resolve(parse('cf[Phase] = Fix'), names);
      } catch (error) {
        return (error as Error).message;
      }
      return '';
    };
    expect(refusal(fields())).toBe('value_unknown');
    expect(
      refusal(
        fields([
          { id: F2, label: 'Fix' },
          { id: F3, label: 'fix' },
        ]),
      ),
    ).toBe('value_ambiguous');
    // a code this client does not know is ordered after every known one
    const rows = [
      { row: { task_id: F1, urgency: 'critical' }, sealed: {} },
      { row: { task_id: F2, urgency: 'low' }, sealed: {} },
    ];
    expect(sortRows(rows, [{ field: 'priority', dir: 'desc' }]).map((item) => item.row.task_id)).toEqual([F2, F1]);
  });

  it('takes the author itself as the owner of a filter without a verified log', async () => {
    const t = await taskWorld();
    const scope = '0190f000-0000-7000-8000-0000000000ff';
    putEvents(t.store, scope, [{ ...entry(t, 1, F1, t.me.id, BODY), org: scope, scopeId: scope }]);
    markReadToStart(t.store, scope, FILTER_KIND);
    expect(selectFilters(scope, t.me.id)(t.store.getState()).map((item) => item.author)).toEqual([t.me.id]);
  });

  it('knows no zone the browser does not know', () => {
    expect(zoneOf('Mars/Olympus')).toBeNull();
    expect(zoneOf('UTC')).toBe(UTC_ZONE);
    // a zone read twice: the second time from the formats already made
    expect([zoneOf('Europe/Zurich')?.name, zoneOf('Europe/Zurich')?.name]).toEqual(['Europe/Zurich', 'Europe/Zurich']);
  });
});

const NAMES = new Names(
  {
    people: { [PERSON]: 'Ada Lovelace' },
    topics: { [TOPIC]: 'Security' },
    labels: { [LABEL]: 'backend' },
  },
  {
    [TOPIC]: [
      { id: FIELD, name: 'Phase', type: 'single', options: [{ id: OPTION, label: 'Fix it' }] },
      { id: F1, name: 'Active', type: 'bool' },
      { id: F2, name: 'Ref', type: 'text' },
    ],
  },
);

describe('the completion of the query field', () => {
  const options = (text: string, caret = text.length) => complete(text, caret, NAMES).options;

  it('offers fields, NOT, a bracket and ORDER BY at the start, and fields after AND or BY', () => {
    // at most OPTIONS_MAX at once: the fields first, the rest found by typing
    expect(options('')).toHaveLength(OPTIONS_MAX);
    expect(options('')).toContain('status');
    expect(options('N')).toEqual(['number', 'NOT']);
    expect(options('ORD')).toEqual(['ORDER BY']);
    expect(options('cf')).toEqual(['cf[Phase]', 'cf[Active]', 'cf[Ref]']);
    expect(options('(')).toContain('status');
    expect(options('( N')).toEqual(['number', 'NOT']);
    expect(options('sta')).toEqual(['start', 'status', 'state', 'status_changed']);
    expect(options('status = todo AND pri')).toEqual(['priority']);
    expect(options('status = todo AND pri')).not.toContain('ORDER BY');
    expect(options('ORDER BY pr')).toEqual(['priority']);
    expect(options('ORDER BY priority, cr')).toEqual(['created']);
    expect(complete('status = todo AND pri', 21, NAMES)).toEqual({ start: 18, end: 21, options: ['priority'] });
  });

  it('offers the operators a field takes', () => {
    expect(options('status ')).toEqual(['=', '!=', 'IN', 'NOT IN', 'IS EMPTY', 'IS NOT EMPTY']);
    expect(options('created ')).toEqual(['=', '!=', '<', '<=', '>', '>=', 'IS EMPTY', 'IS NOT EMPTY']);
    expect(options('cf[Phase] ')).toEqual(['=', '!=', 'IN', 'NOT IN', 'IS EMPTY', 'IS NOT EMPTY']);
    expect(options('cf["Phase"] I')).toEqual(['IN', 'IS EMPTY', 'IS NOT EMPTY']);
  });

  it('offers the values of the field: codes, names, functions of its kind and lists after IN', () => {
    expect(options('status = ')).toEqual(['todo', 'inProgress', 'completed']);
    expect(options('status = in')).toEqual(['inProgress']);
    expect(options('assignee = ')).toEqual(['currentUser()', '"Ada Lovelace"']);
    expect(options('assignee IN (Ada, ')).toEqual(['currentUser()', '"Ada Lovelace"']);
    expect(options('topic = ')).toEqual(['Security']);
    expect(options('sprint IN ')).toEqual(['(', 'openSprints()', 'futureSprints()', 'closedSprints()']);
    expect(options('task IN ')).toEqual(['(', 'linkedTasks()', 'watchedBy()', 'childrenOf()']);
    expect(options('task = ')).toEqual([]);
    expect(options('created > ')).toEqual(expect.arrayContaining(['now()', 'startOfDay()', 'endOfWeek()']));
    expect(options('due < ')).toContain('startOfDay()');
    expect(options('label = ')).toEqual(['backend']);
    expect(options('cf[Phase] = ')).toEqual(['"Fix it"']);
    expect(options('cf[Active] = ')).toEqual(['yes', 'no']);
    expect(options('cf[Ref] = ')).toEqual([]);
    expect(options('cf[Nope] = ')).toEqual([]);
    expect(options('number = ')).toEqual([]);
    expect(options('title ~ ')).toEqual([]);
    expect(options('nosuch = ')).toEqual([]);
    expect(options('x = 1 AND (status = ')).toEqual(['todo', 'inProgress', 'completed']);
    // a list after IN with a function in it, an operator without a field, a comma outside any list
    expect(options('assignee IN (f(x), ')).toEqual(['currentUser()', '"Ada Lovelace"']);
    expect(options('( = ')).toEqual([]);
    // a field of IDs without a table of names, and a table the organization has no names in
    expect(options('sprint = ')).toEqual([]);
    expect(options('workflow_status = ')).toEqual([]);
    expect(options('a = 1, ')).toEqual(['AND', 'OR', 'ORDER BY']);
  });

  it('offers the values of the field inside the list of an IN, and after a bare IN only a bracket or a list function', () => {
    const STATUSES = ['todo', 'inProgress', 'completed'];
    // the bracket that opens the list is a place of a value, never of a clause
    expect(options('status IN (')).toEqual(STATUSES);
    expect(options('status NOT IN (')).toEqual(STATUSES);
    expect(options('status IN (todo, ')).toEqual(STATUSES);
    expect(options('status IN (i')).toEqual(['inProgress']);
    expect(options('topic IN (')).toEqual(['Security']);
    expect(options('assignee IN (')).toEqual(['currentUser()', '"Ada Lovelace"']);
    expect(options('label IN (')).toEqual(['backend']);
    expect(options('label NOT IN (backend, ')).toEqual(['backend']);
    expect(options('cf[Phase] IN (')).toEqual(['"Fix it"']);
    // after a bare IN: the bracket, and the list functions of the field's kind where it has some
    for (const text of ['status IN ', 'status NOT IN ', 'assignee IN ', 'label IN ']) {
      expect(options(text)).toEqual(['(']);
    }
    // a field of IDs takes the list functions that give IDs, as the resolver does (`function_form` checks the kind)
    expect(options('topic IN ')).toEqual(['(', 'openSprints()', 'futureSprints()', 'closedSprints()']);
    // what the completion offers is what the parser takes: no value right after IN, nothing after an IN of no field
    expect(options('status IN t')).toEqual([]);
    expect(options('( IN ')).toEqual([]);
    // a bracket that opens a group, not a list, still stands before a clause
    expect(options('status = todo AND (')).toContain('status');
    expect(options('NOT (')).toContain('status');
  });

  it('offers AND, OR and ORDER BY after a clause and ASC, DESC after an order field', () => {
    expect(options('status = todo ')).toEqual(['AND', 'OR', 'ORDER BY']);
    expect(options('assignee IN (a) ')).toEqual(['AND', 'OR', 'ORDER BY']);
    expect(options('ORDER BY priority ')).toEqual(['ASC', 'DESC', ',']);
    expect(options('"open text" ')).toEqual(['AND', 'OR', 'ORDER BY']);
  });

  it('quotes a value that is no bare word', () => {
    expect([quoted('Security'), quoted('Fix it'), quoted('5x'), quoted('a"b\\c')]).toEqual([
      'Security',
      '"Fix it"',
      '"5x"',
      '"a\\"b\\\\c"',
    ]);
  });
});

const QUERY = 'status = todo';
const BODY = { name: 'Open work', shared: false, query: QUERY };

describe('the saved filters', () => {
  it('reads a body that fits the contract whole', () => {
    expect(parseFilterBody(BODY)).toEqual({ ...BODY, deleted: false });
    expect(parseFilterBody({ ...BODY, deleted: true })).toEqual({ ...BODY, deleted: true });
    for (const bad of [
      null,
      'x',
      { ...BODY, extra: 1 },
      { ...BODY, name: '' },
      { ...BODY, name: 'a\nb' },
      { ...BODY, name: 'x'.repeat(101) },
      { ...BODY, name: '\ud800' },
      { ...BODY, name: 5 },
      { ...BODY, shared: 'yes' },
      { ...BODY, query: 5 },
      { ...BODY, query: 'x'.repeat(4001) },
      { ...BODY, query: 'a = "\udc00"' },
      { ...BODY, deleted: 'no' },
    ]) {
      expect(parseFilterBody(bad)).toBeNull();
    }
    expect(parseFilterBody({ ...BODY, name: '😀'.repeat(100) })).not.toBeNull();
    expect([filterName('  Mine '), filterName(''), filterName('a\rb'), filterName('x'.repeat(101))]).toEqual([
      'Mine',
      null,
      null,
      null,
    ]);
  });

  it('lists own filters and shared ones of others by name; the owner of the first event decides', async () => {
    const t = await taskWorld({ member: true });
    const me = t.me.id;
    expect(selectFilters(t.org, me)(t.store.getState())).toEqual([]);
    putEvents(t.store, t.org, [
      entry(t, 1, F1, me, { ...BODY, name: 'zeta' }),
      entry(t, 2, F2, OTHER, { ...BODY, name: 'Alpha', shared: true }),
      entry(t, 3, F3, OTHER, { ...BODY, name: 'Hidden' }),
      // another member's event on an own ref is ignored; a body out of the contract is no version
      entry(t, 4, F1, OTHER, { ...BODY, name: 'Taken over' }),
      entry(t, 5, F1, me, { ...BODY, name: 'x', extra: 1 }),
      entry(t, 6, F4, me, { ...BODY, name: 'Gone' }),
      entry(t, 7, F4, me, { ...BODY, name: 'Gone', deleted: true }),
    ]);
    // listed only once the filters were read to the start
    expect(selectFilters(t.org, me)(t.store.getState())).toEqual([]);
    markReadToStart(t.store, t.org, FILTER_KIND);
    const first = selectFilters(t.org, me)(t.store.getState());
    expect(first.map((item) => [item.id, item.name, item.author])).toEqual([
      [F2, 'Alpha', OTHER],
      [F1, 'zeta', me],
    ]);
    // the same array while unchanged
    expect(selectFilters(t.org, me)(t.store.getState())).toBe(first);
    expect(selectFilters(t.org, null)(t.store.getState())).toEqual([]);
    expect(selectFilters('nope', me)(t.store.getState())).toEqual([]);
    // the same names sort by ID
    putEvents(t.store, t.org, [entry(t, 8, F3, OTHER, { ...BODY, name: 'zeta', shared: true })]);
    expect(selectFilters(t.org, me)(t.store.getState()).map((item) => item.id)).toEqual([F2, F1, F3]);
  });

  it('finds a filter by its ID or its name; the own one of a name wins', async () => {
    const own = { id: F1, author: 'me', ...BODY, name: 'Mine' };
    const shared = { id: F2, author: 'x', ...BODY, name: 'Mine', shared: true };
    const other = { id: F3, author: 'y', ...BODY, name: 'Twin', shared: true };
    const twin = { id: F4, author: 'z', ...BODY, name: 'twin', shared: true };
    const list = [own, shared, other, twin];
    expect(findFilter(list, 'me', F3)).toBe(other);
    expect(findFilter(list, 'me', ' mine ')).toBe(own);
    expect(findFilter(list, 'x', 'mine')).toBe(shared);
    expect(findFilter([other], 'me', 'TWIN')).toBe(other);
    expect(await rejects(async () => findFilter(list, 'me', 'nope'))).toBe('filter_unknown');
    expect(await rejects(async () => findFilter(list, 'me', 'twin'))).toBe('filter_ambiguous');
  });

  it('saves, renames, shares and deletes an own filter; refuses a taken or bad name and another member', async () => {
    const t = await taskWorld({ member: true });
    const me = t.me.id;
    let seq = 50;
    t.client.on('POST /v1/events', () => {
      seq += 1;
      return { results: [{ id: 'x', scope_id: t.org, scope_seq: seq }] };
    });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    putEvents(t.store, t.org, [
      entry(t, 1, F1, me, { ...BODY, name: 'Zeta' }),
      entry(t, 2, F2, OTHER, { ...BODY, name: 'Shared', shared: true }),
    ]);
    // the names are not read to the start (a concurrent read took the list over): nothing is checked on part of them
    const list = pagesKey({ org: t.org, scope: t.org, query: { kinds: [FILTER_KIND] } });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      setPage(t.store, list, { before: 123 });
      return { events: [], next_before: 100 };
    });
    setPage(t.store, list, { before: 5 });
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, name: 'New' }, NAMES))).toBe('names_unchecked');
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    expect(await loadFilters(t.context, t.org)).toBeGreaterThanOrEqual(0);
    markReadToStart(t.store, t.org, FILTER_KIND);
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, name: ' zeta ' }, NAMES))).toBe(
      'filter_name_taken',
    );
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, name: ' ' }, NAMES))).toBe(
      'filter_name_invalid',
    );
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, query: 'x'.repeat(4001) }, NAMES))).toBe(
      'query_invalid',
    );
    // only a text the organization's names resolve now is saved (the agent tool's `task filter save`): not one the
    // parser refuses, one with a name the organization does not have, or one whose names are not given
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, query: 'title ~' }, NAMES))).toBe(
      'query_invalid',
    );
    expect(await rejects(() => saveFilter(t.context, t.org, { ...BODY, query: 'assignee = Nobody' }, NAMES))).toBe(
      'query_invalid',
    );
    expect(await rejects(() => changeFilter(t.context, t.org, F1, { query: 'title ~' }, NAMES))).toBe('query_invalid');
    expect(await rejects(() => changeFilter(t.context, t.org, F1, { query: QUERY }))).toBe('query_invalid');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
    // the name of another member's shared filter is free
    const id = await saveFilter(t.context, t.org, { name: ' Shared ', shared: true, query: QUERY }, NAMES);
    expect(typeof id).toBe('string');
    // a filter the user does not see, and another member's shared one, are not changed
    expect(await rejects(() => changeFilter(t.context, t.org, F3, { shared: true }))).toBe('not_found');
    expect(await rejects(() => changeFilter(t.context, t.org, F2, { shared: false }))).toBe('forbidden');
    await changeFilter(t.context, t.org, F1, { name: 'Brand new' });
    await changeFilter(t.context, t.org, F1, { name: 'ZETA' });
    await changeFilter(t.context, t.org, F1, { shared: true });
    await changeFilter(t.context, t.org, F1, { query: 'priority = high' }, NAMES);
    await deleteFilter(t.context, t.org, F1);
    expect(await written(t)).toEqual([
      { name: 'Shared', shared: true, query: QUERY },
      { name: 'Brand new', shared: false, query: QUERY },
      { name: 'ZETA', shared: false, query: QUERY },
      { name: 'Zeta', shared: true, query: QUERY },
      { name: 'Zeta', shared: false, query: 'priority = high' },
      { name: 'Zeta', shared: false, query: QUERY, deleted: true },
    ]);
  });
});

describe('the search of the page', () => {
  it('builds the names of the organization from the tables and the custom fields of the store', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.org, [
      entry(
        t,
        1,
        TOPIC,
        t.me.id,
        {
          fields: [
            { id: FIELD, name: 'Phase', type: 'single', options: [{ id: OPTION, label: 'Fix' }] },
            { id: F1, name: 'Score', type: 'integer' },
          ],
        },
        'topic.fields',
      ),
    ]);
    markReadToStart(t.store, t.org, 'topic.fields');
    const empty = new Map<string, string>();
    const names = queryNames(t.store.getState(), t.org, {
      workgroups: new Map([[t.wg, 'Research']]),
      topics: new Map([[TOPIC, 'Security']]),
      people: new Map([[PERSON, 'Ada']]),
      labels: new Map([[LABEL, 'backend']]),
      statuses: empty,
      resolutions: empty,
      types: empty,
      tasks: new Map([[F2, 'SEC-12']]),
    });
    expect(names.tables.workgroups).toEqual({ [t.wg]: 'Research' });
    expect(names.tables.tasks).toEqual({ [F2]: 'SEC-12' });
    expect(names.fields[TOPIC]).toEqual([
      { id: FIELD, name: 'Phase', type: 'single', options: [{ id: OPTION, label: 'Fix' }] },
      { id: F1, name: 'Score', type: 'integer' },
    ]);
    const tree = parse('key = SEC-12 AND cf[Phase] = Fix AND topic = security AND title ~ x ORDER BY priority');
    expect(writtenKeys(tree)).toEqual(['SEC-12']);
    expect(writtenKeys({ key: 5, other: [{ key: 'A-1' }, { key: 'A-1' }] })).toEqual(['A-1']);
    const found = planned(tree, names);
    expect(isProblem(found)).toBe(false);
    expect(found).toEqual({
      hub: JSON.stringify({
        where: {
          and: [
            { field: 'task', op: '=', value: F2 },
            { field: 'topic', op: '=', value: TOPIC },
          ],
        },
      }),
      client: {
        and: [
          { field: { cf: FIELD, type: 'single' }, op: '=', value: OPTION },
          { field: 'title', op: '~', value: 'x' },
        ],
      },
      order: [{ field: 'priority', dir: 'asc' }],
    });
    // a query the hub orders alone: the page orders the loaded rows by it, and sends the hub its condition
    expect(planned(parse('status = todo ORDER BY priority DESC'), names)).toEqual({
      hub: JSON.stringify({ where: { field: 'status', op: '=', value: 'todo' } }),
      client: null,
      order: [{ field: 'priority', dir: 'desc' }],
    });
    expect(planned(parse(''), names)).toEqual({ hub: null, client: null, order: [] });
    expect(planned(parse('nosuch = 1'), names)).toEqual({ code: 'field_unknown', field: 'nosuch' });
    expect(parsedQuery('a = ')).toEqual({ code: 'end', position: 4 });
    expect(isProblem(parsedQuery('a = 1'))).toBe(false);
    // the hub part beyond the hub's bound of its parameter
    // (a short topic name is an ID of 36 characters in the tree: a short text, a large tree)
    const many = `topic IN (${Array.from({ length: 100 }, () => 'security').join(', ')})`;
    const wide = Array.from({ length: 3 }, () => many).join(' AND ');
    expect(planned(parse(wide), names)).toEqual({ code: 'query_too_large', position: 0 });
    expect(hubQuery({})).toBeNull();
    expect(hubQuery({ where: null })).toBeNull();
    expect(() => hubQuery({ where: { field: 'task', op: 'in', values: Array(TREE_MAX).fill(F2) } })).toThrow();
  });

  it('evaluates the browser part for the UTC day once the hub refused the zone and answered for that day', async () => {
    const reader = queryReader(PERSON, 5, () => 'Asia/Kolkata');
    expect(reader.zone.name).toBe('Asia/Kolkata');
    // the list is read again without the zone: the same reader takes the UTC day from then on
    const t = await taskWorld();
    setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: true } } as never);
    const read = async (tz: string | null) => {
      if (tz === 'Asia/Kolkata') throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
      return tz;
    };
    // the browser reports Asia/Kolkata (its own `Intl` answer), which this hub does not list
    const reported = vi
      .spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions')
      .mockReturnValue({ timeZone: 'Asia/Kolkata' } as Intl.ResolvedDateTimeFormatOptions);
    try {
      expect(await readWithZone(t.store.getState(), read)).toBeNull();
    } finally {
      reported.mockRestore();
    }
    expect([servedZone('Asia/Kolkata'), reader.zone.name]).toEqual(['UTC', 'UTC']);
    // another zone is untouched
    expect(servedZone('Europe/Zurich')).toBe('Europe/Zurich');
    markRefused('Europe/Lisbon');
    expect(queryReader(PERSON, 5, () => 'Europe/Lisbon').zone.name).toBe('UTC');
  });

  it('names the reader of the browser part in the zone the page sends, UTC for one the browser does not know', () => {
    expect(queryReader(PERSON, 5, () => 'Europe/Zurich').zone.name).toBe('Europe/Zurich');
    expect(queryReader(PERSON, 5, () => 'Mars/Olympus').zone.name).toBe('UTC');
    expect(queryReader(PERSON, 5, () => 'Europe/Nowhere').zone.name).toBe('UTC');
    expect(queryReader(PERSON, 5)).toMatchObject({ user: PERSON, now: 5 });
  });

  it('reads a row with what the browser opened, locked where it cannot open', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: F1, title_event_id: null }) as TaskRow;
    expect(itemOf(t.store.getState(), row).sealed).toEqual({
      title: null,
      description: null,
      repository: null,
      github_org: null,
      labels: [],
      values: {},
      locked: false,
      meta_locked: [],
    });
    putEvents(t.store, t.wg, [
      {
        ...entry(t, 1, F1, t.me.id, {
          title: 'Rotate',
          description: 'Keys',
          github_org: 'acme',
          github_repo: 'acme/w',
        }),
        scopeId: t.wg,
        header: { id: 'e1', author: t.me.id, kind: 'task.meta', task: F1 },
      },
      {
        ...entry(t, 2, F1, t.me.id, { values: { [FIELD]: OPTION }, labels: [LABEL] }),
        scopeId: t.wg,
        header: { id: 'e2', author: t.me.id, kind: 'task.fields', task: F1 },
      },
    ]);
    expect(itemOf(t.store.getState(), row).sealed).toEqual({
      title: 'Rotate',
      description: 'Keys',
      repository: 'acme/w',
      github_org: 'acme',
      labels: [LABEL],
      values: { [FIELD]: OPTION },
      locked: false,
      meta_locked: [],
    });
    // an event that does not verify is no event of the task
    const bare = (seq: number, status: string, header: Record<string, unknown> | null): EventEntry =>
      ({
        org: t.org,
        scopeId: t.wg,
        scopeSeq: seq,
        receivedAt: null,
        event: { header: { id: `e${seq}` } },
        status,
        code: status === 'verified' ? null : 'x',
        header,
        body: null,
      }) as unknown as EventEntry;
    putEvents(t.store, t.wg, [bare(3, 'unverifiable', null)]);
    expect(itemOf(t.store.getState(), row).sealed.meta_locked).toEqual([]);
    // a newer event this browser holds no key for locks every field of the ticket
    putEvents(t.store, t.wg, [bare(4, 'locked', { id: 'e4', author: t.me.id, kind: 'task.meta', task: F1 })]);
    expect(itemOf(t.store.getState(), row).sealed).toMatchObject({
      title: null,
      description: null,
      meta_locked: ['title', 'description', 'repository', 'github_org'],
    });
    // a newer readable one that carries the title alone: the title is a value again, the others stay locked
    putEvents(t.store, t.wg, [
      {
        ...entry(t, 5, F1, t.me.id, { title: 'Rotated' }),
        scopeId: t.wg,
        header: { id: 'e5', author: t.me.id, kind: 'task.meta', task: F1 },
      },
    ]);
    expect(itemOf(t.store.getState(), row).sealed).toMatchObject({
      title: 'Rotated',
      meta_locked: ['description', 'repository', 'github_org'],
    });
    // a scope the store holds nothing of: no value
    expect(itemOf(t.store.getState(), { ...row, wg_id: 'elsewhere' } as TaskRow).sealed.title).toBeNull();
  });
});

describe('the hub part in the list key and the counters', () => {
  const tree = JSON.stringify({ where: { field: 'priority', op: '=', value: 'high' } });

  it('joins "only open tasks" and the query into one tree, a top-level AND beside it', () => {
    expect(hubQueryOf({})).toBeNull();
    expect(hubQueryOf({ open: OPEN })).toBe(OPEN_QUERY);
    expect(hubQueryOf({ query: tree })).toBe(tree);
    const open = JSON.parse(OPEN_QUERY).where;
    const priority = { field: 'priority', op: '=', value: 'high' };
    expect(JSON.parse(hubQueryOf({ open: OPEN, query: tree })!)).toEqual({ where: { and: [open, priority] } });
    const both = JSON.stringify({ where: { and: [priority, priority] } });
    expect(JSON.parse(hubQueryOf({ open: OPEN, query: both })!)).toEqual({
      where: { and: [open, priority, priority] },
    });
    // a query part that is no tree of a condition is left out
    expect(hubQueryOf({ query: 'x' })).toBeNull();
    expect(hubQueryOf({ query: '{}' })).toBeNull();
    expect(hubQueryOf({ query: 'null' })).toBeNull();
    expect(hubQueryOf({ open: OPEN, query: '[' })).toBe(OPEN_QUERY);
  });

  it('keeps the query in the key; only the hub decides which rows such a list holds', () => {
    expect(withQuery('idle', null)).toBe('idle');
    const key = withQuery('idle', tree);
    expect(parseFilter(key)).toEqual({ state: 'idle', query: tree });
    expect(hubDecides(key)).toBe(true);
    expect(filterKey({ query: tree })).toBe(new URLSearchParams({ query: tree }).toString());
    const params = new URLSearchParams();
    filterParams(key, params);
    expect([params.get('state'), params.get('query')]).toEqual(['idle', tree]);
    expect(listTarget('wg', key, null)).toContain(`query=${encodeURIComponent(tree)}`);
  });

  it("names the reader's zone to the counters of a query, and asks again without it when the hub does not list it", async () => {
    const t = await taskWorld();
    const key = withQuery(null, tree);
    expect(countsTarget([t.org], key, [], [], 'Europe/Zurich')).toContain('tz=Europe%2FZurich');
    const counts = {
      by_status: { todo: 1, inProgress: 0, completed: 0 },
      by_urgency: { low: 0, normal: 0, high: 1, urgent: 0 },
      by_situation: {
        answer: 0,
        person: 0,
        merge: 0,
        decision: 0,
        stuck: 0,
        paused: 0,
        pull: 0,
        result: 0,
        todo: 0,
        working: 0,
      },
      total: 1,
    };
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => {
      if (target.includes('tz=')) throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
      return counts;
    });
    expect((await loadCounts(t.context, [t.org], key)).total).toBe(1);
    // the refused zone is remembered: the browser part of the query takes the UTC day as well
    expect(servedZone(browserZone())).toBe('UTC');
    const asked = t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).map((call) => call.target.includes('tz='));
    expect(asked).toEqual([true, false]);
    // another refusal is passed on; a key without a query names no zone
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await rejects(() => loadCounts(t.context, [t.org], key))).toBe('unavailable');
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => counts);
    await loadCounts(t.context, [t.org], 'idle');
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`).at(-1)!.target).not.toContain('tz=');
  });

  it('evaluates the browser part over the merged rows, orders them, and counts the rows a lock passed over', async () => {
    const t = await taskWorld();
    const reader: Reader = { user: PERSON, now: 0, zone: UTC_ZONE };
    const rows = [
      taskRow(t, { task_id: F1, number: 1, urgency: 'low' }),
      taskRow(t, { task_id: F2, number: 2, urgency: 'high' }),
    ] as TaskRow[];
    listPage(t.store, { wg: t.wg, state: null, rows, nextBefore: null, first: true });
    const base = { org: t.org, wgs: [t.wg], state: null, search: '' };
    const plain = overview(t.store.getState(), base);
    expect(plain.locked).toBeUndefined();
    const ordered = overview(t.store.getState(), {
      ...base,
      query: { where: null, order: [{ field: 'priority', dir: 'desc' }], reader },
    });
    expect(ordered.rows.map((row) => row.task_id)).toEqual([F2, F1]);
    const filtered = overview(t.store.getState(), {
      ...base,
      query: { where: { field: 'number', op: '=', value: 1 }, order: [], reader },
    });
    expect([filtered.rows.map((row) => row.task_id), filtered.locked]).toEqual([[F1], 0]);
    const titled = overview(t.store.getState(), {
      ...base,
      query: { where: { field: 'label', op: '=', value: LABEL }, order: [], reader },
    });
    expect(titled.rows).toEqual([]);
    // a list with a further page binds "Load more" with a query as without one
    listPage(t.store, { wg: t.wg, state: null, rows, nextBefore: 'p2', first: true });
    expect(overview(t.store.getState(), { ...base, query: { where: null, order: [], reader } }).binding).toBe(t.wg);
    expect(clientFiltered({ search: '', query: { where: null, order: [], reader } })).toBe(false);
    expect(
      clientFiltered({ search: '', query: { where: { field: 'number', op: '=', value: 1 }, order: [], reader } }),
    ).toBe(true);
  });
});
