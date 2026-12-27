// U-WEB-ui-tasks (ADR-455 section 5): the table view of the dashboard in jsdom against the core test world – the
// cells of every built-in column and of every custom field type with their names, the column chooser (show, hide,
// move, narrower, wider), the drag handle, the order (client and hub), the filters per column (hub, text, options,
// range, yes/no), inline edit of every editable kind of cell with its refusals, "Load more", "Load all", the empty
// list and a failed list.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../src/core/crypto/event';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { exactTime } from '../../src/core/calm/time';
import { createI18n, localTimeZone } from '../../src/core/i18n';
import { epochKey, WG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import type { FieldDef } from '../../src/core/tasks/fields';
import type { Label } from '../../src/core/tasks/labels';
import type { Order } from '../../src/core/tasks/filters';
import { DEFAULT_CONFIG, fieldColumn, hubOrder, type TableConfig } from '../../src/core/tasks/table';
import { I18nProvider } from '../../src/ui/i18n';
import type { GroupProps } from '../../src/ui/screens/tasks/Grouping';
import { retitle, TABLE_ROWS, TableView } from '../../src/ui/screens/tasks/TableView';
import { hubKey, NO_FILTERS, type TicketFilterValues } from '../../src/ui/screens/tasks/TicketFilters';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const L1 = '0190f000-0000-7000-8000-0000000000e1';
const L2 = '0190f000-0000-7000-8000-0000000000e2';
const F = {
  id: '0190f000-0000-7000-8000-0000000000f1',
  severity: '0190f000-0000-7000-8000-0000000000f2',
  active: '0190f000-0000-7000-8000-0000000000f3',
  phase: '0190f000-0000-7000-8000-0000000000f4',
  tags: '0190f000-0000-7000-8000-0000000000f5',
  due: '0190f000-0000-7000-8000-0000000000f6',
};

const FIELDS: FieldDef[] = [
  { id: F.id, name: 'ID', type: 'text', unique: true },
  { id: F.severity, name: 'Dringlichkeit', type: 'integer', min: 1, max: 10 },
  { id: F.active, name: 'Aktiv', type: 'bool' },
  {
    id: F.phase,
    name: 'Phase',
    type: 'single',
    options: [
      { id: '0190f000-0000-7000-8000-0000000001a1', label: 'Analysis' },
      { id: '0190f000-0000-7000-8000-0000000001a2', label: 'Old', archived: true },
    ],
  },
  {
    id: F.tags,
    name: 'Tags',
    type: 'multi',
    options: [
      { id: '0190f000-0000-7000-8000-0000000001b1', label: 'Red' },
      { id: '0190f000-0000-7000-8000-0000000001b2', label: 'Blue' },
    ],
  },
  { id: F.due, name: 'Due', type: 'date' },
];

const LABELS: Label[] = [
  { id: L1, name: 'Backend', color: 'blue', archived: false },
  { id: L2, name: 'Legacy', color: null, archived: true },
];

let seq = 100;
function event(t: TaskWorld, scope: string, header: Record<string, unknown>, body: unknown): EventEntry {
  seq += 1;
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;

/** Ada's org: two tasks of the topic with every kind of value. */
async function world(options: { readonly more?: boolean; readonly bare?: boolean } = {}) {
  const t = await taskWorld();
  const rowA = taskRow(t, {
    task_id: A,
    number: 1,
    status: 'todo',
    urgency: 'high',
    assignee_id: t.me.id,
    topic_id: TOPIC,
    main_session_id: null,
    state: 'idle',
    created_at: at(1),
    last_activity_at: at(5),
  }) as TaskRow;
  const rowB = taskRow(t, {
    task_id: B,
    number: 2,
    status: 'inProgress',
    urgency: 'low',
    assignee_id: null,
    topic_id: null,
    main_session_id: null,
    state: 'idle',
    created_at: at(2),
    last_activity_at: at(4),
  }) as TaskRow;
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    ...(options.bare === true ? [] : [event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' })]),
    event(t, t.org, { kind: 'topic.profile', ref: TOPIC }, { name: 'Security' }),
    // the topic's definitions (its unique "ID" decides "not unique", independent of the shown columns)
    event(t, t.org, { kind: 'topic.fields', ref: TOPIC }, { fields: FIELDS }),
  ]);
  // a bare world: task B has neither a task.meta nor a task.fields read yet
  putEvents(t.store, t.wg, [
    event(
      t,
      t.wg,
      { kind: 'task.meta', task: A },
      { title: 'Rotate keys', github_org: 'acme', github_repo: 'acme/vault' },
    ),
    ...(options.bare === true ? [] : [event(t, t.wg, { kind: 'task.meta', task: B }, { title: 'Audit logs' })]),
    event(
      t,
      t.wg,
      { kind: 'task.fields', task: A },
      {
        values: {
          [F.id]: 'SEC-001',
          [F.severity]: 12,
          [F.active]: true,
          [F.phase]: '0190f000-0000-7000-8000-0000000001a2',
          [F.tags]: ['0190f000-0000-7000-8000-0000000001b1', '0190f000-0000-7000-8000-0000000001b2'],
          [F.due]: '2026-12-01',
        },
        labels: [L1, L2, '0190f000-0000-7000-8000-0000000000e9'],
      },
    ),
    ...(options.bare === true
      ? []
      : [
          event(
            t,
            t.wg,
            { kind: 'task.fields', task: B },
            { values: { [F.id]: 'SEC-002', [F.severity]: 3, [F.active]: false }, labels: [] },
          ),
        ]),
  ]);
  let page = 0;
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
    if (options.more === true && !target.includes('before=')) {
      page += 1;
      return { tasks: [rowA], next_before: 'c1' };
    }
    return { tasks: options.more === true ? [rowB] : [rowA, rowB], next_before: null };
  });
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  return { t, rowA, rowB, pages: () => page };
}

/** The opened body of the `index`th sealed event the table wrote (the workgroup's key). */
async function writtenBody(t: TaskWorld, index: number): Promise<unknown> {
  const sealed = (t.client.of('POST /v1/events')[index]!.body as { events: { event: unknown }[] }).events[0]!.event;
  const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, t.world.state.epoch(WG, t.wg)))!;
  return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
}

const URGENCY_RANK: Readonly<Record<string, number>> = { low: 0, normal: 1, high: 2, urgent: 3 };

/** `rows` in the hub's order of a list target (`order=`): most urgent, newest or latest activity first. */
function hubOrdered(rows: readonly TaskRow[], target: string): TaskRow[] {
  const order = new URLSearchParams(target.split('?')[1]).get('order');
  const key = (row: TaskRow): string | number =>
    order === 'urgency'
      ? URGENCY_RANK[row.urgency ?? 'normal']!
      : order === 'created'
        ? row.created_at
        : row.last_activity_at;
  return [...rows].sort((a, b) => {
    const [x, y] = [key(a), key(b)];
    return x === y ? 0 : x < y ? 1 : -1;
  });
}

const ALL: TableConfig = {
  columns: [
    'number',
    'title',
    'status',
    'urgency',
    'assignee',
    'topic',
    'github_org',
    'github_repo',
    'labels',
    'workgroup',
    'created',
    'activity',
    ...FIELDS.map((field) => fieldColumn(field.id)),
  ],
  sort: null,
  widths: {},
  filters: [],
  titles: {},
  notUnique: false,
};

interface Seen {
  config: TableConfig;
  tickets: TicketFilterValues;
  labels: readonly string[];
  search: string;
  chosen: readonly string[];
}

function mount(
  t: TaskWorld,
  options: {
    readonly config?: TableConfig;
    readonly fields?: readonly FieldDef[];
    readonly labelFilter?: readonly string[];
    readonly listKey?: string | null;
    readonly labels?: ReadonlyMap<string, readonly Label[]>;
    readonly group?: GroupProps;
    readonly tickets?: TicketFilterValues;
    /** The list key follows the sort as the dashboard sets it (`hubOrder` into the key). */
    readonly hubSorted?: boolean;
    readonly wgs?: readonly string[];
  } = {},
): Seen {
  const seen: Seen = {
    config: options.config ?? ALL,
    tickets: options.tickets ?? NO_FILTERS,
    labels: options.labelFilter ?? [],
    search: '',
    chosen: [],
  };
  function Harness() {
    const [config, setConfig] = useState<TableConfig>(seen.config);
    const [tickets, setTickets] = useState<TicketFilterValues>(seen.tickets);
    const [labels, setLabels] = useState<readonly string[]>(seen.labels);
    const [search, setSearch] = useState(seen.search);
    const [chosen, setChosen] = useState<readonly string[]>(seen.chosen);
    seen.config = config;
    seen.tickets = tickets;
    seen.labels = labels;
    seen.search = search;
    seen.chosen = chosen;
    const offered = options.wgs ?? [t.wg];
    return (
      <TableView
        org={t.org}
        orgs={[t.org]}
        wgs={chosen.length > 0 ? chosen : offered}
        listKey={
          options.hubSorted === true
            ? hubKey(null, tickets, (hubOrder(config.sort) as Order | null) ?? 'activity')
            : (options.listKey ?? null)
        }
        search={search}
        onSearch={setSearch}
        workgroupFilter={chosen}
        onWorkgroupFilter={setChosen}
        workgroupOptions={offered.map((id) => ({ id, label: id === t.wg ? 'Default' : id }))}
        githubOrg={tickets.githubOrg}
        githubRepo={tickets.githubRepo}
        labelFilter={labels}
        onLabelFilter={setLabels}
        config={config}
        onConfig={setConfig}
        tickets={tickets}
        onTickets={setTickets}
        fields={options.fields ?? FIELDS}
        labels={options.labels ?? new Map([[t.org, LABELS]])}
        group={options.group ?? null}
        empty={<p data-testid="nothing" />}
      />
    );
  }
  const router = createMemoryRouter(
    [
      { path: '/', element: <Harness /> },
      { path: '*', element: <p data-testid="elsewhere" /> },
    ],
    { initialEntries: ['/'] },
  );
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return seen;
}

const rows = () => screen.getAllByTestId('table.row');
const cell = (task: string, column: string) =>
  screen
    .getAllByTestId('table.row')
    .find((row) => row.dataset.task === task)!
    .querySelector(`[data-column="${column}"]`) as HTMLElement;
const value = (task: string, column: string) => within(cell(task, column)).getByTestId('table.value').textContent;
const header = (name: string) =>
  screen.getAllByTestId('table.header').find((item) => item.textContent?.startsWith(name))!;

describe('the table view', () => {
  it('shows every column with its names and values, and the hints of a value', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    // the task state's column of the page right after the title (the prototype's "Status"), the ticket's own status
    // under its name
    expect(screen.getAllByTestId('table.header').map((item) => item.textContent)).toEqual([
      '#',
      'Title',
      'Status',
      'Ticket status',
      'Urgency',
      'Person',
      'Topic',
      'GitHub organisation',
      'Repository',
      'Labels',
      'Workgroup',
      'Created',
      'Last activity',
      'ID',
      'Dringlichkeit',
      'Aktiv',
      'Phase',
      'Tags',
      'Due',
    ]);
    // no filter of its own in the header: the filter card's "Status" filters it; never offered by "Columns"
    expect(screen.queryByTestId('table.filter.work_state')).toBeNull();
    expect(screen.getByTestId('table.frame')).toHaveClass('rounded-lg', 'border', 'border-gray-200', 'bg-white');
    expect(value(A, 'number')).toBe('1');
    expect(value(A, 'title')).toBe('Rotate keys');
    expect(value(A, 'status')).toBe('To do');
    expect(value(A, 'urgency')).toBe('High');
    expect(value(A, 'assignee')).toBe('Ada');
    expect(value(A, 'topic')).toBe('Security');
    expect(value(A, 'github_org')).toBe('acme');
    expect(value(A, 'github_repo')).toBe('acme/vault');
    expect(value(A, 'labels')).toBe('Backend, Legacy, Label');
    expect(value(A, 'workgroup')).toBe('Default');
    // a time for people: a relative label without a clock time, the exact local time of 12:01 UTC on request
    const created = within(cell(A, 'created'));
    expect(created.getByTestId('table.value')).toHaveAttribute('data-variant', 'relative');
    expect(cell(A, 'created').querySelector('time')).toHaveAttribute('datetime', at(1));
    expect(cell(A, 'created').querySelector('time')!.textContent).not.toMatch(/\d:\d\d/);
    expect(created.getByTestId('table.value.exact')).toBeEmptyDOMElement();
    fireEvent.click(created.getByTestId('table.value.toggle'));
    expect(created.getByTestId('table.value.exact').textContent).toBe(
      exactTime(Date.parse(at(1)), { locale: 'en', timeZone: localTimeZone() }),
    );
    expect(created.getByTestId('table.value.exact').textContent).not.toMatch(/:\d\d:\d\d/);
    expect(within(cell(A, 'activity')).getByTestId('table.value')).toHaveAttribute('data-variant', 'relative');
    expect(cell(A, 'activity').querySelector('time')!.textContent).not.toMatch(/\d:\d\d/);
    expect(value(A, fieldColumn(F.active))).toBe('Yes');
    expect(value(B, fieldColumn(F.active))).toBe('No');
    expect(value(A, fieldColumn(F.phase))).toBe('Old');
    expect(value(A, fieldColumn(F.tags))).toBe('Red, Blue');
    expect(value(A, fieldColumn(F.due))).toBe('2026-12-01');
    // empty values
    expect(value(B, 'assignee')).toBe('–');
    expect(value(B, 'topic')).toBe('–');
    expect(value(B, 'labels')).toBe('–');
    expect(value(B, 'github_repo')).toBe('–');
    // hints of held values: 12 outside 1-10, an archived option
    expect(within(cell(A, fieldColumn(F.severity))).getByTestId('table.hint')).toHaveAttribute('data-hint', 'misfit');
    expect(within(cell(A, fieldColumn(F.phase))).getByTestId('table.hint')).toHaveAttribute(
      'data-hint',
      'archived-option',
    );
    // the title and the number link the task page
    fireEvent.click(within(cell(A, 'title')).getByTestId('table.value'));
    await waitFor(() => expect(screen.getByTestId('elsewhere')).toBeInTheDocument());
  });

  it('chooses, moves and sizes the columns', async () => {
    const { t } = await world();
    const seen = mount(t, {
      config: DEFAULT_CONFIG,
      fields: [...FIELDS, { id: 'x', name: 'Gone', type: 'text', archived: true }],
    });
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = (name: string) =>
      screen.getAllByTestId('table.columns.item').find((entry) => entry.textContent?.startsWith(name))!;
    // an archived field is offered no more
    expect(screen.getAllByTestId('table.columns.item').some((entry) => entry.textContent?.includes('Gone'))).toBe(
      false,
    );
    fireEvent.click(within(item('ID')).getByTestId('table.columns.toggle'));
    expect(seen.config.columns.at(-1)).toBe(fieldColumn(F.id));
    fireEvent.click(within(item('ID')).getByTestId('table.columns.left'));
    expect(seen.config.columns.at(-2)).toBe(fieldColumn(F.id));
    fireEvent.click(within(item('ID')).getByTestId('table.columns.right'));
    expect(seen.config.columns.at(-1)).toBe(fieldColumn(F.id));
    fireEvent.click(within(item('ID')).getByTestId('table.columns.wider'));
    expect(seen.config.widths[fieldColumn(F.id)]).toBe(200);
    fireEvent.click(within(item('ID')).getByTestId('table.columns.narrower'));
    fireEvent.click(within(item('ID')).getByTestId('table.columns.narrower'));
    expect(seen.config.widths[fieldColumn(F.id)]).toBe(120);
    fireEvent.click(within(item('#')).getByTestId('table.columns.toggle'));
    expect(seen.config.columns).not.toContain('number');
    // the drag handle on a column's edge
    const handle = within(header('Title')).getByTestId('table.resize');
    fireEvent.pointerMove(handle, { clientX: 500 });
    fireEvent.pointerDown(handle, { clientX: 100, pointerId: 1 });
    fireEvent.pointerMove(handle, { clientX: 150 });
    fireEvent.pointerUp(handle);
    fireEvent.pointerMove(handle, { clientX: 400 });
    expect(seen.config.widths.title).toBe(210);
    // a browser captures the pointer on the handle (jsdom has no pointer capture)
    const captured: unknown[] = [];
    Object.assign(handle, { setPointerCapture: (id: unknown) => captured.push(id) });
    fireEvent.pointerDown(handle, { clientX: 200, pointerId: 7 });
    fireEvent.pointerMove(handle, { clientX: 180 });
    fireEvent.pointerUp(handle);
    expect(captured).toHaveLength(1);
    expect(seen.config.widths.title).toBe(190);
    // a drag the browser cancels (a touch taken over for scrolling) or whose capture is lost ends as well
    fireEvent.pointerDown(handle, { clientX: 300, pointerId: 8 });
    fireEvent.pointerCancel(handle);
    fireEvent.pointerMove(handle, { clientX: 400 });
    expect(seen.config.widths.title).toBe(190);
    fireEvent.pointerDown(handle, { clientX: 300, pointerId: 9 });
    fireEvent.lostPointerCapture(handle);
    fireEvent.pointerMove(handle, { clientX: 400 });
    expect(seen.config.widths.title).toBe(190);
    fireEvent.click(screen.getByTestId('table.columns'));
    expect(screen.queryByTestId('table.columns.list')).toBeNull();
  });

  it('sorts in the browser and leaves a hub order to the hub', async () => {
    const { t, rowA, rowB } = await world();
    // the hub answers in the order of the list key (`order=`); by the latest activity B comes first here
    const later = { ...rowB, last_activity_at: at(9) };
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => ({
      tasks: hubOrdered([rowA, later], target),
      next_before: null,
    }));
    const seen = mount(t, { hubSorted: true });
    const order = () => rows().map((row) => row.dataset.task);
    await waitFor(() => expect(order()).toEqual([B, A]));
    const sortBy = (name: string) => fireEvent.click(within(header(name)).getByTestId('table.sort'));
    sortBy('Dringlichkeit');
    expect(seen.config.sort).toEqual({ column: fieldColumn(F.severity), direction: 'asc' });
    expect(header('Dringlichkeit')).toHaveAttribute('aria-sort', 'ascending');
    expect(order()).toEqual([B, A]);
    sortBy('Dringlichkeit');
    expect(order()).toEqual([A, B]);
    expect(header('Dringlichkeit')).toHaveAttribute('aria-sort', 'descending');
    sortBy('Dringlichkeit');
    expect(seen.config.sort).toBeNull();
    await waitFor(() => expect(order()).toEqual([B, A]));
    // empty values last both ways: B has no due date
    sortBy('Due');
    await waitFor(() => expect(order()).toEqual([A, B]));
    sortBy('Due');
    await waitFor(() => expect(order()).toEqual([A, B]));
    expect(screen.queryByTestId('table.load-all')).toBeNull();
  });

  it('sorts by each of the 18 columns, ascending and descending in opposite orders', async () => {
    const { t, rowA, rowB } = await world();
    const WG2 = '0190f000-0000-7000-8000-0000000000d2';
    const TOPIC2 = '0190f000-0000-7000-8000-0000000000c2';
    const BOB = '0190f000-0000-7000-8000-0000000000bb';
    // B holds a value in every column, different from A's, in a second workgroup; its activity is the later one
    const otherB = {
      ...rowB,
      wg_id: WG2,
      assignee_id: BOB,
      topic_id: TOPIC2,
      last_activity_at: at(9),
    } as TaskRow;
    putEvents(t.store, t.org, [
      event(t, t.org, { kind: 'member.profile', ref: BOB }, { display_name: 'Bob' }),
      event(t, t.org, { kind: 'wg.profile', wg: WG2 }, { name: 'Archive' }),
      event(t, t.org, { kind: 'topic.profile', ref: TOPIC2 }, { name: 'Billing' }),
    ]);
    putEvents(t.store, WG2, [
      event(
        t,
        WG2,
        { kind: 'task.meta', task: B },
        { title: 'Audit logs', github_org: 'zeta', github_repo: 'zeta/api' },
      ),
      event(
        t,
        WG2,
        { kind: 'task.fields', task: B },
        {
          values: {
            [F.id]: 'SEC-002',
            [F.severity]: 3,
            [F.active]: false,
            [F.phase]: '0190f000-0000-7000-8000-0000000001a1',
            [F.tags]: ['0190f000-0000-7000-8000-0000000001b2'],
            [F.due]: '2026-11-01',
          },
          labels: [L2],
        },
      ),
    ]);
    const lists = { [t.wg]: [rowA], [WG2]: [otherB] };
    for (const wg of [t.wg, WG2]) {
      t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => ({
        tasks: hubOrdered(lists[wg]!, target),
        next_before: null,
      }));
      t.client.on(`GET /v1/scopes/${wg}/events`, () => ({ events: [], next_before: null }));
    }
    mount(t, { hubSorted: true, wgs: [t.wg, WG2] });
    const order = () => rows().map((row) => row.dataset.task);
    await waitFor(() => expect(order()).toEqual([B, A]));
    const sortBy = (name: string) => fireEvent.click(within(header(name)).getByTestId('table.sort'));
    // ascending; descending is the opposite order (creation, urgency and the latest activity descending are the hub's
    // orders, answered by the hub); a third click ends the sort (the latest activity first)
    const ascending: readonly (readonly [string, readonly string[]])[] = [
      ['#', [A, B]],
      ['Title', [B, A]],
      ['Ticket status', [A, B]],
      ['Urgency', [B, A]],
      ['Person', [A, B]],
      ['Topic', [B, A]],
      ['GitHub organisation', [A, B]],
      ['Repository', [A, B]],
      ['Labels', [A, B]],
      ['Workgroup', [B, A]],
      ['Created', [A, B]],
      ['Last activity', [A, B]],
      ['ID', [A, B]],
      ['Dringlichkeit', [B, A]],
      ['Aktiv', [B, A]],
      ['Phase', [B, A]],
      ['Tags', [B, A]],
      ['Due', [B, A]],
    ];
    expect(ascending).toHaveLength(ALL.columns.length);
    for (const [name, up] of ascending) {
      sortBy(name);
      await waitFor(() => expect([name, order()]).toEqual([name, up]));
      sortBy(name);
      await waitFor(() => expect([name, order()]).toEqual([name, [...up].reverse()]));
      sortBy(name);
      await waitFor(() => expect([name, order()]).toEqual([name, [B, A]]));
    }
    // the hub was asked for its orders
    const targets = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).map((call) => call.target);
    expect(targets.some((target) => target.includes('order=urgency'))).toBe(true);
    expect(targets.some((target) => target.includes('order=created'))).toBe(true);
  });

  it('renames column headers and filters by number, workgroup, creation and last activity', async () => {
    const { t } = await world();
    const seen = mount(t, { config: { ...ALL, columns: ['number', 'title', 'workgroup', 'created', 'activity'] } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    const names = () => screen.getAllByTestId('table.header').map((item) => item.textContent);
    // the Columns menu renames a header; an empty name gives the column its own name back
    fireEvent.click(screen.getByTestId('table.columns'));
    const rename = (column: string) =>
      within(screen.getAllByTestId('table.columns.item').find((item) => item.dataset.column === column)!).getByTestId(
        'table.columns.title',
      );
    expect(rename('title')).toHaveAttribute('placeholder', 'Title');
    expect(rename('title')).toHaveAccessibleName('Name of the column Title');
    fireEvent.change(rename('title'), { target: { value: 'Name' } });
    expect(seen.config.titles).toEqual({ title: 'Name' });
    expect(names()).toEqual(['#', 'Name', 'Status', 'Workgroup', 'Created', 'Last activity']);
    fireEvent.change(rename('title'), { target: { value: '  ' } });
    expect(seen.config.titles).toEqual({});
    expect(names()[1]).toBe('Title');
    fireEvent.click(screen.getByTestId('table.columns'));
    // the number by a range
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    await waitFor(() => expect(rows().map((item) => item.dataset.task)).toEqual([B]));
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    // a bound of no form (a task number is 1 or more) or a reversed range is marked at the input and narrows nothing –
    // never an emptied or silently widened result
    expect(screen.queryByTestId('table.filter.number.invalid')).toBeNull();
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '0' } });
    expect(screen.getByTestId('table.filter.number.invalid')).toHaveAttribute('data-problem', 'min');
    expect(screen.getByTestId('table.filter.number.min')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('table.filter.number.max')).not.toHaveAttribute('aria-invalid');
    expect(rows()).toHaveLength(2);
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '1' } });
    expect(screen.getByTestId('table.filter.number.invalid')).toHaveTextContent(
      'The lower bound is above the upper one',
    );
    expect(screen.getByTestId('table.filter.number.max')).toHaveAttribute('aria-invalid', 'true');
    expect(rows()).toHaveLength(2);
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '' } });
    expect(screen.queryByTestId('table.filter.number.invalid')).toBeNull();
    await waitFor(() => expect(rows()).toHaveLength(2));
    // the workgroup by its name: the dashboard's chosen workgroups, no browser filter of its own
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    const option = screen.getByTestId('table.filter.workgroup.option');
    expect(option.parentElement).toHaveTextContent('Default');
    fireEvent.click(option);
    expect(seen.chosen).toEqual([t.wg]);
    expect(seen.config.filters).toEqual([]);
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(option);
    expect(seen.chosen).toEqual([]);
    // creation and last activity by day
    fireEvent.change(screen.getByTestId('table.filter.created.min'), { target: { value: '2026-11-22' } });
    await waitFor(() => expect(screen.queryAllByTestId('table.row')).toHaveLength(0));
    fireEvent.change(screen.getByTestId('table.filter.created.min'), { target: { value: '2026-11-21' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.getByTestId('table.filter.activity.max')).toHaveAttribute('type', 'date');
    expect(screen.getByTestId('table.filter.number.max')).toHaveAttribute('type', 'number');
    expect(retitle({ title: 'Name', status: 'Status' }, 'status', 'State')).toEqual({ title: 'Name', status: 'State' });
  });

  it('marks a unique value two tasks hold as "not unique" and filters for it (ADR-455 section 2)', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const duplicates = () => screen.queryAllByTestId('table.hint').filter((node) => node.dataset.hint === 'duplicate');
    expect(duplicates()).toHaveLength(0);
    // only the unique text column offers the filter
    const only = screen.getAllByTestId('table.filter.duplicates');
    expect(only).toHaveLength(1);
    fireEvent.click(only[0]!);
    expect(only[0]).toBeChecked();
    expect(screen.queryAllByTestId('table.row')).toHaveLength(0);
    // two writers at the same moment: B now holds A's key too (trimmed, any case)
    act(() =>
      putEvents(t.store, t.wg, [
        event(t, t.wg, { kind: 'task.fields', task: B }, { values: { [F.id]: ' sec-001' }, labels: [] }),
      ]),
    );
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(duplicates()).toHaveLength(2);
    expect(duplicates()[0]).toHaveTextContent('not unique');
    fireEvent.click(screen.getByTestId('table.filter.duplicates'));
    expect(screen.getByTestId('table.filter.duplicates')).not.toBeChecked();
    expect(rows()).toHaveLength(2);
  });

  it('scans the topic for "not unique" only while "Only not unique" is on or a unique field is edited', async () => {
    const { t, rowA } = await world();
    const C = '0190f000-0000-7000-8000-00000000000c';
    const rowC = taskRow(t, {
      task_id: C,
      number: 3,
      topic_id: TOPIC,
      main_session_id: null,
      state: 'idle',
    }) as TaskRow;
    // the shown list holds A and B; the topic's own list (read by the scan) holds A and C, and C holds A's key
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => ({
      tasks: target.includes(`topic=${TOPIC}`) ? [rowA, rowC] : [rowA, { ...rowA, task_id: B, topic_id: null }],
      next_before: null,
    }));
    putEvents(t.store, t.wg, [
      event(t, t.wg, { kind: 'task.fields', task: C }, { values: { [F.id]: 'Sec-001 ' }, labels: [] }),
    ]);
    // the organization's events cannot be pulled now: the definitions the store holds decide (a failed pull is quiet)
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, { tickets: { ...NO_FILTERS, topic: TOPIC }, listKey: null });
    await waitFor(() => expect(rows()).toHaveLength(2));
    const id = fieldColumn(F.id);
    const topicReads = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes(`topic=${TOPIC}`));
    // neither on: nothing is scanned, only the loaded rows are compared (A and B hold different keys)
    await act(async () => undefined);
    expect(topicReads()).toEqual([]);
    expect(within(cell(A, id)).queryByTestId('table.hint')).toBeNull();
    // a unique field being edited: the topic-wide scan runs and counts as the agent tool (C, not loaded, holds A's key)
    fireEvent.click(within(cell(B, id)).getByTestId('table.edit.open'));
    await waitFor(() => expect(topicReads().length).toBeGreaterThan(0));
    await waitFor(() =>
      expect(within(cell(A, id)).getByTestId('table.hint')).toHaveAttribute('data-hint', 'duplicate'),
    );
    // the edit ends: the loaded rows only again
    fireEvent.click(within(cell(B, id)).getByTestId('table.edit.cancel'));
    await waitFor(() => expect(within(cell(A, id)).queryByTestId('table.hint')).toBeNull());
    expect(within(cell(B, id)).queryByTestId('table.hint')).toBeNull();
    // "Only not unique": the topic-wide set as the agent tool counts it
    fireEvent.click(screen.getByTestId('table.filter.duplicates'));
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    expect(within(cell(A, id)).getByTestId('table.hint')).toHaveAttribute('data-hint', 'duplicate');
    // every task of the topic was read: nothing is unknown
    expect(screen.queryByTestId('table.not-unique-unknown')).toBeNull();
  });

  it('says that "not unique" is unknown when not every task of the topic could be read', async () => {
    const { t, rowA } = await world();
    // the shown list answers; the topic's own list (read by the scan) fails
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (target.includes(`topic=${TOPIC}`)) throw new HubError('unavailable', 503);
      return { tasks: [rowA, { ...rowA, task_id: B, topic_id: null }], next_before: null };
    });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, { tickets: { ...NO_FILTERS, topic: TOPIC }, listKey: null });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryByTestId('table.not-unique-unknown')).toBeNull();
    fireEvent.click(screen.getByTestId('table.filter.duplicates'));
    expect(await screen.findByTestId('table.not-unique-unknown')).toHaveTextContent(
      'Not every task of the topic could be read',
    );
    // "Only not unique" off: no scan, nothing unknown to tell
    fireEvent.click(screen.getByTestId('table.filter.duplicates'));
    await waitFor(() => expect(screen.queryByTestId('table.not-unique-unknown')).toBeNull());
  });

  it('keeps the rows of a sort by a column that is not shown', async () => {
    const { t } = await world();
    mount(t, { config: { ...DEFAULT_CONFIG, sort: { column: 'labels', direction: 'asc' } } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(rows().map((row) => row.dataset.task)).toEqual([A, B]);
  });

  it('filters by the hub columns and in the browser', async () => {
    const { t } = await world();
    const seen = mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const filter = (column: string) => screen.getByTestId(`table.filter.${column}`);
    fireEvent.change(filter('status'), { target: { value: 'todo' } });
    expect(seen.tickets.status).toBe('todo');
    fireEvent.change(filter('urgency'), { target: { value: 'high' } });
    fireEvent.change(filter('assignee'), { target: { value: 'none' } });
    fireEvent.change(filter('topic'), { target: { value: TOPIC } });
    expect(seen.tickets).toMatchObject({ urgency: 'high', assignee: 'none', topic: TOPIC });
    // text filters
    fireEvent.change(filter('title'), { target: { value: 'rotate' } });
    await waitFor(() => expect(rows()).toHaveLength(1));
    fireEvent.change(filter('title'), { target: { value: '' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.change(filter(fieldColumn(F.id)), { target: { value: '002' } });
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([B]));
    fireEvent.change(filter(fieldColumn(F.id)), { target: { value: '' } });
    // a range
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.severity)}.min`), { target: { value: '5' } });
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    // a reversed range is marked at the input and narrows nothing (`checkRange`): never an emptied result
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.severity)}.max`), { target: { value: '4' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.getByTestId(`table.filter.${fieldColumn(F.severity)}.max`)).toHaveAttribute('aria-invalid', 'true');
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.severity)}.min`), { target: { value: '' } });
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.severity)}.max`), { target: { value: '' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    // yes / no / empty
    fireEvent.change(filter(fieldColumn(F.active)), { target: { value: 'yes' } });
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    expect(filter(fieldColumn(F.active))).toHaveValue('yes');
    fireEvent.change(filter(fieldColumn(F.active)), { target: { value: 'empty' } });
    await waitFor(() => expect(screen.queryAllByTestId('table.row')).toHaveLength(0));
    fireEvent.change(filter(fieldColumn(F.active)), { target: { value: '' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(seen.config.filters).toEqual([]);
    // options: labels and a choice field
    fireEvent.click(filter('labels'));
    const option = (column: string, id: string) =>
      screen.getAllByTestId(`table.filter.${column}.option`).find((item) => item.dataset.option === id)!;
    // the label filter is the label picker of the task page (with its search)
    const labelOption = (id: string) =>
      screen.getAllByTestId('table.filter.labels.picker.option').find((item) => item.dataset.label === id)!;
    fireEvent.click(labelOption(L1));
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    expect(filter('labels')).toHaveTextContent('1 chosen');
    expect(seen.labels).toEqual([L1]);
    fireEvent.click(labelOption(L1));
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(filter('labels'));
    fireEvent.click(filter(fieldColumn(F.tags)));
    fireEvent.click(option(fieldColumn(F.tags), '0190f000-0000-7000-8000-0000000001b2'));
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    expect(filter(fieldColumn(F.tags))).toHaveTextContent('1 chosen');
    fireEvent.click(option(fieldColumn(F.tags), '0190f000-0000-7000-8000-0000000001b2'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(filter(fieldColumn(F.tags))).toHaveTextContent('All');
    fireEvent.click(filter(fieldColumn(F.tags)));
    // a single choice field: its options by label, the archived one included (a task may hold it)
    fireEvent.click(filter(fieldColumn(F.phase)));
    expect(
      screen
        .getAllByTestId(`table.filter.${fieldColumn(F.phase)}.option`)
        .map((item) => item.parentElement!.textContent),
    ).toEqual(['Analysis', 'Old']);
    fireEvent.click(option(fieldColumn(F.phase), '0190f000-0000-7000-8000-0000000001a2'));
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    expect(seen.config.filters).toEqual([
      { column: fieldColumn(F.phase), kind: 'options', values: ['0190f000-0000-7000-8000-0000000001a2'] },
    ]);
    // any of the chosen options; one no task holds matches none
    fireEvent.click(option(fieldColumn(F.phase), '0190f000-0000-7000-8000-0000000001a1'));
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
    fireEvent.click(option(fieldColumn(F.phase), '0190f000-0000-7000-8000-0000000001a2'));
    await waitFor(() => expect(screen.queryAllByTestId('table.row')).toHaveLength(0));
    fireEvent.click(option(fieldColumn(F.phase), '0190f000-0000-7000-8000-0000000001a1'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(filter(fieldColumn(F.phase)));
    // the workgroup: one or more of the offered workgroups, the dashboard's chosen ones
    fireEvent.click(filter('workgroup'));
    fireEvent.click(option('workgroup', t.wg));
    expect(seen.chosen).toEqual([t.wg]);
    expect(seen.config.filters.some((item) => item.column === 'workgroup')).toBe(false);
    expect(filter('workgroup')).toHaveTextContent('1 chosen');
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(option('workgroup', t.wg));
    expect(filter('workgroup')).toHaveTextContent('All');
    // the number and creation columns filter by a range: a number range and a range of days
    expect(screen.getByTestId('table.filter.number.min')).toHaveAttribute('type', 'number');
    expect(screen.getByTestId('table.filter.created.max')).toHaveAttribute('type', 'date');
  });

  it('names every filter button of the header by its visible text first, then its column (WCAG 2.5.3)', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const buttons = () =>
      screen
        .getAllByTestId(/^table\.filter\.[^.]+$/)
        .filter((node): node is HTMLButtonElement => node.tagName === 'BUTTON');
    const columns = buttons().map((node) => node.dataset.testid);
    // the labels, the choice fields and the workgroup filter by a popup button
    expect(columns).toEqual(
      expect.arrayContaining(['table.filter.labels', 'table.filter.workgroup', `table.filter.${fieldColumn(F.tags)}`]),
    );
    for (const button of buttons()) {
      const name = button.getAttribute('aria-label')!;
      expect(name.startsWith(button.textContent!), `${name} / ${button.textContent}`).toBe(true);
      expect(name).toMatch(/: filter \S/);
    }
    expect(screen.getByTestId('table.filter.labels')).toHaveAccessibleName('All: filter Labels');
    // with a choice: still the visible text first
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    fireEvent.click(screen.getByTestId('table.filter.workgroup.option'));
    expect(screen.getByTestId('table.filter.workgroup')).toHaveTextContent('1 chosen');
    expect(screen.getByTestId('table.filter.workgroup')).toHaveAccessibleName('1 chosen: filter Workgroup');
  });

  it('keeps a typed leading blank in a text filter and stores only a set filter', async () => {
    const { t } = await world();
    const seen = mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const input = () => screen.getByTestId(`table.filter.${fieldColumn(F.id)}`);
    // a blank alone sets no filter, but stays in the input: the next letter follows it
    fireEvent.change(input(), { target: { value: ' ' } });
    expect(input()).toHaveValue(' ');
    expect(seen.config.filters).toEqual([]);
    fireEvent.change(input(), { target: { value: ' 002' } });
    expect(input()).toHaveValue(' 002');
    expect(seen.config.filters).toEqual([{ column: fieldColumn(F.id), kind: 'text', text: ' 002' }]);
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([B]));
    // emptied: no filter, every row back
    fireEvent.change(input(), { target: { value: '' } });
    expect(seen.config.filters).toEqual([]);
    await waitFor(() => expect(rows()).toHaveLength(2));
  });

  it('shows "All" for a stored filter of another kind and "All" of yes/no removes only that filter', async () => {
    const { t } = await world();
    const title = { column: 'title', kind: 'text' as const, text: 'o' };
    // filters of a kind the column does not take (a malformed or older view) narrow nothing in its control
    const seen = mount(t, {
      config: {
        ...ALL,
        filters: [
          title,
          { column: fieldColumn(F.phase), kind: 'text', text: 'x' },
          { column: fieldColumn(F.active), kind: 'text', text: 'x' },
        ],
      },
    });
    await waitFor(() => expect(screen.getAllByTestId('table.header').length).toBeGreaterThan(0));
    expect(screen.getByTestId(`table.filter.${fieldColumn(F.phase)}`)).toHaveTextContent('All');
    expect(screen.getByTestId(`table.filter.${fieldColumn(F.active)}`)).toHaveValue('');
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.active)}`), { target: { value: 'no' } });
    expect(seen.config.filters).toContainEqual({ column: fieldColumn(F.active), kind: 'bool', value: 'no' });
    // "All" drops the yes/no filter and keeps every other one
    fireEvent.change(screen.getByTestId(`table.filter.${fieldColumn(F.active)}`), { target: { value: '' } });
    expect(seen.config.filters).toEqual([title, { column: fieldColumn(F.phase), kind: 'text', text: 'x' }]);
  });

  it('applies the dashboard filters outside the table', async () => {
    const { t } = await world();
    mount(t, { labelFilter: [L1] });
    await waitFor(() => expect(rows().map((row) => row.dataset.task)).toEqual([A]));
  });
});

describe('inline edit', () => {
  it('edits the hub fields of a row', async () => {
    const { t, rowA, rowB } = await world();
    const put: unknown[] = [];
    t.client.on(`PUT /v1/tasks/${A}/fields`, (body) => {
      put.push(body);
      return { task: rowA };
    });
    t.client.on(`PUT /v1/tasks/${B}/fields`, (body) => {
      put.push(body);
      return { task: rowB };
    });
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const edit = async (task: string, column: string, next: string) => {
      fireEvent.click(within(cell(task, column)).getByTestId('table.edit.open'));
      fireEvent.change(within(cell(task, column)).getByTestId('table.edit.input'), { target: { value: next } });
      fireEvent.click(within(cell(task, column)).getByTestId('table.edit.save'));
      await waitFor(() => expect(within(cell(task, column)).queryByTestId('table.edit')).toBeNull());
    };
    // the person editor offers nobody and the people of the row's organization (Ada here), no one else
    fireEvent.click(within(cell(A, 'assignee')).getByTestId('table.edit.open'));
    expect(
      within(within(cell(A, 'assignee')).getByTestId('table.edit.input'))
        .getAllByRole('option')
        .map((node) => (node as HTMLOptionElement).value),
    ).toEqual(['', t.me.id]);
    fireEvent.click(within(cell(A, 'assignee')).getByTestId('table.edit.cancel'));
    await edit(A, 'status', 'completed');
    await edit(A, 'urgency', 'urgent');
    await edit(A, 'assignee', '');
    await edit(A, 'topic', '');
    await edit(B, 'assignee', t.me.id);
    await edit(B, 'topic', TOPIC);
    expect(put).toEqual([
      { status: 'completed' },
      { urgency: 'urgent' },
      { assignee_id: null },
      { topic_id: null },
      { assignee_id: t.me.id },
      { topic_id: TOPIC },
    ]);
    // cancel, and a refused change
    fireEvent.click(within(cell(A, 'status')).getByTestId('table.edit.open'));
    fireEvent.click(within(cell(A, 'status')).getByTestId('table.edit.cancel'));
    expect(within(cell(A, 'status')).queryByTestId('table.edit')).toBeNull();
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(within(cell(A, 'status')).getByTestId('table.edit.open'));
    fireEvent.click(within(cell(A, 'status')).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(A, 'status')).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'forbidden'),
    );
  });

  it('edits the title and the repository as a new task.meta', async () => {
    const { t, rowA } = await world();
    t.client
      .on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 900 }] }))
      .on(`GET /v1/tasks/${A}`, () => ({ task: rowA, sessions: [] }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(within(cell(A, 'title')).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(A, 'title')).getByTestId('table.edit.input'), {
      target: { value: 'Rotate all keys' },
    });
    fireEvent.click(within(cell(A, 'title')).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(A, 'title')).queryByTestId('table.edit')).toBeNull());
    fireEvent.click(within(cell(B, 'github_repo')).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(B, 'github_repo')).getByTestId('table.edit.input'), {
      target: { value: 'acme/logs' },
    });
    fireEvent.click(within(cell(B, 'github_repo')).getByTestId('table.edit.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(2));
    // each new task.meta is the full set: the edited field changed, every other one of the task kept
    const [titled, repo] = await Promise.all([0, 1].map((index) => writtenBody(t, index)));
    expect(titled).toEqual({
      title: 'Rotate all keys',
      description: '',
      github_org: 'acme',
      github_repo: 'acme/vault',
    });
    expect(repo).toEqual({ title: 'Audit logs', description: '', github_org: '', github_repo: 'acme/logs' });
    // a repository whose owner is not the organisation is refused
    fireEvent.click(within(cell(A, 'github_repo')).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(A, 'github_repo')).getByTestId('table.edit.input'), { target: { value: 'other/x' } });
    fireEvent.click(within(cell(A, 'github_repo')).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(A, 'github_repo')).getByTestId('table.edit.error')).toHaveAttribute(
        'data-code',
        'request_invalid',
      ),
    );
    expect(within(cell(A, 'github_repo')).getByTestId('table.edit.error')).toHaveTextContent('does not fit');
    fireEvent.click(within(cell(A, 'github_repo')).getByTestId('table.edit.cancel'));
    // the newest task.meta of B is sealed with a key this browser does not hold: nothing is written over it
    act(() =>
      putEvents(t.store, t.wg, [{ ...event(t, t.wg, { kind: 'task.meta', task: B }, null), status: 'locked' }]),
    );
    fireEvent.click(within(cell(B, 'title')).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(B, 'title')).getByTestId('table.edit.input'), { target: { value: 'Audit' } });
    fireEvent.click(within(cell(B, 'title')).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(B, 'title')).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'meta_locked'),
    );
    expect(within(cell(B, 'title')).getByTestId('table.edit.error')).toHaveTextContent(
      'sealed with a key this browser does not hold',
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
  });

  it('edits labels and custom values as a new task.fields, a unique text checked first', async () => {
    const { t, rowA, rowB } = await world();
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 901 }] }));
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rowA, rowB], next_before: null }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    // labels
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.open'));
    fireEvent.click(within(cell(B, 'labels')).getAllByTestId('table.edit.labels.option')[0]!);
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(B, 'labels')).queryByTestId('table.edit')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // a number outside its range is refused, one inside written
    const severity = fieldColumn(F.severity);
    fireEvent.click(within(cell(B, severity)).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(B, severity)).getByTestId('table.edit.input'), { target: { value: '11' } });
    fireEvent.click(within(cell(B, severity)).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(B, severity)).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'request_invalid'),
    );
    fireEvent.change(within(cell(B, severity)).getByTestId('table.edit.input'), { target: { value: '9' } });
    fireEvent.click(within(cell(B, severity)).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(B, severity)).queryByTestId('table.edit')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(2);
    // a unique text no other task of the topic holds
    const id = fieldColumn(F.id);
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(A, id)).getByTestId('table.edit.input'), { target: { value: ' sec-010' } });
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(A, id)).queryByTestId('table.edit')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
    // the check read the topic's task list first
    const topicReads = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes(`topic=${TOPIC}`));
    expect(topicReads().length).toBeGreaterThan(0);
    // a second free value is written as well, from the topic list already read
    const reads = topicReads().length;
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(A, id)).getByTestId('table.edit.input'), { target: { value: 'SEC-003' } });
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(A, id)).queryByTestId('table.edit')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(4);
    expect(topicReads()).toHaveLength(reads);
    // a failed write says why
    t.client.on('POST /v1/events', () => {
      throw new HubError('unavailable', 503);
    });
    const active = fieldColumn(F.active);
    fireEvent.click(within(cell(B, active)).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(B, active)).getByTestId('table.edit.input'), { target: { value: 'true' } });
    fireEvent.click(within(cell(B, active)).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(B, active)).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'unavailable'),
    );
  });

  it("writes an edit over the task's own newest set read from the hub, not over the shown one", async () => {
    const { t } = await world();
    const targets: string[] = [];
    t.client
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        targets.push(target);
        // the hub holds a newer set of B than the bounded pull brought (the test reader only records what it reads)
        if (target.includes(`task=${B}`)) {
          putEvents(t.store, t.wg, [
            event(
              t,
              t.wg,
              { kind: 'task.fields', task: B },
              // someone else set the label L2 meanwhile
              { values: { [F.severity]: 7, [F.id]: 'SEC-007' }, labels: [L2] },
            ),
          ]);
        }
        return { events: [], next_before: null };
      })
      .on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 950 }] }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(value(B, fieldColumn(F.severity))).toBe('3');
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.open'));
    fireEvent.click(within(cell(B, 'labels')).getAllByTestId('table.edit.labels.option')[0]!);
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.save'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    expect(targets.some((target) => target.includes(`task=${B}`) && target.includes('kinds=task.fields'))).toBe(true);
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, t.world.state.epoch(WG, t.wg)))!;
    const body = JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
    // the hub's newer values are kept (7, SEC-007), not the shown ones (3, SEC-002, false); only the user's added
    // label L1 is applied, the label L2 set meanwhile stays
    expect(body).toEqual({ values: { [F.severity]: 7, [F.id]: 'SEC-007' }, labels: [L2, L1] });
  });

  it('refuses a unique text another task of the topic holds', async () => {
    const { t, rowA, rowB } = await world();
    const inTopic = { ...rowB, topic_id: TOPIC };
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rowA, inTopic], next_before: null }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const id = fieldColumn(F.id);
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.open'));
    fireEvent.change(within(cell(A, id)).getByTestId('table.edit.input'), { target: { value: ' sec-002' } });
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.save'));
    await waitFor(() =>
      expect(within(cell(A, id)).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'duplicate'),
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('refuses to move a task into a topic where another task holds its unique text, and moves it otherwise', async () => {
    const { t, rowB } = await world();
    // B (no topic) holds the key A holds in the topic
    putEvents(t.store, t.wg, [
      event(t, t.wg, { kind: 'task.fields', task: B }, { values: { [F.id]: ' sec-001' }, labels: [] }),
    ]);
    const put: unknown[] = [];
    t.client.on(`PUT /v1/tasks/${B}/fields`, (body) => {
      put.push(body);
      return { task: { ...rowB, topic_id: TOPIC } };
    });
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const move = () => {
      fireEvent.click(within(cell(B, 'topic')).getByTestId('table.edit.open'));
      fireEvent.change(within(cell(B, 'topic')).getByTestId('table.edit.input'), { target: { value: TOPIC } });
      fireEvent.click(within(cell(B, 'topic')).getByTestId('table.edit.save'));
    };
    move();
    await waitFor(() =>
      expect(within(cell(B, 'topic')).getByTestId('table.edit.error')).toHaveAttribute('data-code', 'duplicate'),
    );
    expect(put).toEqual([]);
    fireEvent.click(within(cell(B, 'topic')).getByTestId('table.edit.cancel'));
    // another key: it moves
    putEvents(t.store, t.wg, [
      event(t, t.wg, { kind: 'task.fields', task: B }, { values: { [F.id]: 'SEC-009' }, labels: [] }),
    ]);
    move();
    await waitFor(() => expect(put).toEqual([{ topic_id: TOPIC }]));
  });

  it('shows the labels and values of a row it cannot open as locked, never as loading for good', async () => {
    const { t } = await world();
    putEvents(t.store, t.wg, [
      { ...event(t, t.wg, { kind: 'task.fields', task: B }, null), status: 'locked', code: 'key_missing' },
    ]);
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    for (const column of ['labels', fieldColumn(F.active)]) {
      const shown = within(cell(B, column)).getByTestId('table.value');
      expect([shown.textContent, shown.dataset.pending]).toEqual(['locked', 'locked']);
      expect(shown).toHaveAttribute(
        'title',
        'The values of this task are locked: this browser holds no key for its newest values, or they do not fit the format this browser knows.',
      );
      expect(within(cell(B, column)).queryByTestId('table.edit.open')).toBeNull();
    }
    // the hub fields of the row stay editable; A's values are shown as they are
    expect(within(cell(B, 'status')).getByTestId('table.edit.open')).toBeInTheDocument();
    expect(value(A, 'labels')).toContain('Backend');
  });

  it('offers the labels of a filter ten at a time, narrowed by a search', async () => {
    const { t } = await world();
    const many: Label[] = Array.from({ length: 25 }, (_, index) => ({
      id: `0190f000-0000-7000-8000-0000000004${String(index).padStart(2, '0')}`,
      name: `Label ${String(index).padStart(2, '0')}`,
      color: null,
      archived: false,
    }));
    const seen = mount(t, { labels: new Map([[t.org, many]]) });
    await waitFor(() => expect(rows()).toHaveLength(2));
    fireEvent.click(screen.getByTestId('table.filter.labels'));
    expect(screen.getAllByTestId('table.filter.labels.picker.option')).toHaveLength(10);
    expect(screen.getByTestId('table.filter.labels.picker.picker.more')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('table.filter.labels.picker.picker.search'), { target: { value: 'label 24' } });
    const [only] = screen.getAllByTestId('table.filter.labels.picker.option');
    expect(screen.getAllByTestId('table.filter.labels.picker.option')).toHaveLength(1);
    fireEvent.click(only!);
    expect(seen.labels).toEqual([many[24]!.id]);
  });

  it('offers the options of a choice field filter ten at a time, narrowed by a search', async () => {
    const { t } = await world();
    const options = Array.from({ length: 25 }, (_, index) => ({
      id: `0190f000-0000-7000-8000-0000000007${String(index).padStart(2, '0')}`,
      label: `Tag ${String(index).padStart(2, '0')}`,
    }));
    mount(t, { fields: FIELDS.map((def) => (def.id === F.tags ? { ...def, options } : def)) });
    await waitFor(() => expect(rows()).toHaveLength(2));
    const column = fieldColumn(F.tags);
    fireEvent.click(screen.getByTestId(`table.filter.${column}`));
    expect(screen.getAllByTestId(`table.filter.${column}.option`)).toHaveLength(10);
    fireEvent.change(screen.getByTestId(`table.filter.${column}.picker.search`), { target: { value: 'tag 24' } });
    expect(
      screen.getAllByTestId(`table.filter.${column}.option`).map((node) => node.getAttribute('data-option')),
    ).toEqual([options[24]!.id]);
    expect(screen.queryByTestId(`table.filter.${column}.picker.chosen`)).toBeNull();
    fireEvent.click(screen.getByTestId(`table.filter.${column}.option`));
    // the chosen option stays named while the search hides it, and stays chosen
    fireEvent.change(screen.getByTestId(`table.filter.${column}.picker.search`), { target: { value: 'no such tag' } });
    expect(screen.queryAllByTestId(`table.filter.${column}.option`)).toHaveLength(0);
    expect(screen.getByTestId(`table.filter.${column}.picker.chosen`)).toHaveTextContent('Chosen (1): Tag 24');
    fireEvent.change(screen.getByTestId(`table.filter.${column}.picker.search`), { target: { value: 'tag 24' } });
    expect(screen.getByTestId(`table.filter.${column}.option`)).toBeChecked();
  });

  it('edits a task without any task.fields once its workgroup was read to the start, and an empty field', async () => {
    const { t, rowB } = await world({ bare: true });
    // the workgroup's task.fields pages: held back until the test lets them answer (the start: no set of B at all)
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client
      .on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 902 }] }))
      .on(`GET /v1/tasks/${B}`, () => ({ task: rowB, sessions: [] }))
      .on(`GET /v1/scopes/${t.wg}/events`, async (_body, target) => {
        if (target.includes('kinds=task.fields') && !target.includes('task=')) await held;
        return { events: [], next_before: null };
      });
    mount(t, { labels: new Map() });
    await waitFor(() => expect(rows()).toHaveLength(2));
    // an unnamed workgroup, no labels of the organization known
    expect(value(B, 'workgroup')).toBe('Workgroup');
    expect(value(A, 'labels')).toBe('Label, Label, Label');
    const save = async (column: string, set: () => void) => {
      fireEvent.click(within(cell(B, column)).getByTestId('table.edit.open'));
      set();
      fireEvent.click(within(cell(B, column)).getByTestId('table.edit.save'));
      await waitFor(() => expect(within(cell(B, column)).queryByTestId('table.edit')).toBeNull());
    };
    await save('title', () =>
      fireEvent.change(within(cell(B, 'title')).getByTestId('table.edit.input'), { target: { value: 'Named' } }),
    );
    // labels and custom values not read yet: loading, never "empty", and not offered for an edit
    expect(value(B, 'labels')).toBe('Loading …');
    expect(value(B, fieldColumn(F.active))).toBe('Loading …');
    expect(within(cell(B, 'labels')).queryByTestId('table.edit.open')).toBeNull();
    // the workgroup's task.fields read to the start hold none of B: B has no values (known, empty), never "Loading"
    // forever; they can be edited, and the edit reads the task's own set first
    await act(async () => release());
    await waitFor(() => expect(value(B, 'labels')).toBe('–'));
    expect(value(B, fieldColumn(F.active))).toBe('–');
    await save('labels', () => undefined);
    const phase = fieldColumn(F.phase);
    await save(phase, () =>
      fireEvent.change(within(cell(B, phase)).getByTestId('table.edit.input'), {
        target: { value: '0190f000-0000-7000-8000-0000000001a1' },
      }),
    );
    expect(t.client.of('POST /v1/events')).toHaveLength(3);
  });

  it('renders a window of 200 of 250 loaded rows at a time, never more, each row with its own key', async () => {
    const { t } = await world();
    // the ~220-row list of the owner and more: 250 tasks in one page, every one with its key "SEC-NNN"
    const many = Array.from(
      { length: 250 },
      (_, index) =>
        taskRow(t, {
          task_id: `0190f000-0000-7000-8000-${(0x100 + index).toString(16).padStart(12, '0')}`,
          number: index + 1,
          status: index % 5 === 0 ? 'completed' : 'todo',
          main_session_id: null,
          state: 'idle',
          last_activity_at: at(59 - Math.floor(index / 5)),
        }) as TaskRow,
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: many, next_before: null }));
    act(() =>
      putEvents(
        t.store,
        t.wg,
        many.map((item, index) =>
          event(
            t,
            t.wg,
            { kind: 'task.fields', task: item.task_id },
            { values: { [F.id]: `SEC-${index}` }, labels: [] },
          ),
        ),
      ),
    );
    mount(t, { config: { ...ALL, columns: ['number', 'status', fieldColumn(F.id)] } });
    await waitFor(() => expect(rows()).toHaveLength(TABLE_ROWS));
    expect(screen.getByTestId('table.count')).toHaveTextContent('Tasks loaded: 250');
    expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 1–200 of 250');
    expect(screen.queryByTestId('table.previous')).toBeNull();
    expect(screen.getByTestId('table.next')).toHaveTextContent('Next 50');
    const first = rows().map((item) => item.dataset.task!);
    // the next window: the 50 rows after them – the 200 before are no longer rendered
    fireEvent.click(screen.getByTestId('table.next'));
    await waitFor(() => expect(rows()).toHaveLength(50));
    expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 201–250 of 250');
    expect(screen.queryByTestId('table.next')).toBeNull();
    expect(screen.getByTestId('table.previous')).toHaveTextContent('Previous 200');
    const second = rows().map((item) => item.dataset.task!);
    // every row once over both windows, the last one with its own key
    expect(new Set([...first, ...second]).size).toBe(250);
    expect(value(many[249]!.task_id, fieldColumn(F.id))).toBe('SEC-249');
    fireEvent.click(screen.getByTestId('table.previous'));
    await waitFor(() => expect(rows()).toHaveLength(TABLE_ROWS));
    expect(rows().map((item) => item.dataset.task)).toEqual(first);
  });

  it('groups 250 rows: the counts of all of them, a window of 200 rendered at a time, none of a collapsed group', async () => {
    const { t } = await world();
    const many = Array.from(
      { length: 250 },
      (_, index) =>
        taskRow(t, {
          task_id: `0190f000-0000-7000-8000-${(0x400 + index).toString(16).padStart(12, '0')}`,
          number: index + 1,
          status: index < 220 ? 'todo' : 'completed',
          main_session_id: null,
          state: 'idle',
        }) as TaskRow,
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: many, next_before: null }));
    const group: GroupProps = { by: 'status', collapsed: [], name: (key) => key, onToggle: () => undefined };
    mount(t, { config: { ...ALL, columns: ['number', 'status'] }, group });
    await waitFor(() => expect(rows()).toHaveLength(TABLE_ROWS));
    const headers = () => screen.getAllByTestId('tasks.group.header').map((item) => item.textContent);
    expect(headers()).toEqual(['▾todo (220)', '▾completed (30)']);
    // the next window: the last 20 of "todo" and the 30 of "completed"; the headers and counts stay
    fireEvent.click(screen.getByTestId('table.next'));
    await waitFor(() => expect(rows()).toHaveLength(50));
    expect(headers()).toEqual(['▾todo (220)', '▾completed (30)']);
    expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 201–250 of 250');
    cleanup();
    // "completed" collapsed: still counted, none of its 30 rows rendered in any window
    const completed = new Set(many.slice(220).map((item) => item.task_id));
    mount(t, {
      config: { ...ALL, columns: ['number', 'status'] },
      group: { ...group, collapsed: ['completed'] },
    });
    await waitFor(() => expect(rows()).toHaveLength(TABLE_ROWS));
    expect(headers()).toEqual(['▾todo (220)', '▸completed (30)']);
    fireEvent.click(screen.getByTestId('table.next'));
    await waitFor(() => expect(rows()).toHaveLength(20));
    expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 201–220 of 220');
    expect(rows().some((item) => completed.has(item.dataset.task!))).toBe(false);
    expect(screen.queryByTestId('table.next')).toBeNull();
  });

  it('keeps the window inside the rows when they become fewer', async () => {
    const { t } = await world();
    const many = Array.from(
      { length: 450 },
      (_, index) =>
        taskRow(t, {
          task_id: `0190f000-0000-7000-8000-${(0x800 + index).toString(16).padStart(12, '0')}`,
          number: index + 1,
          main_session_id: null,
          state: 'idle',
        }) as TaskRow,
    );
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: many, next_before: null }));
    mount(t, { config: { ...ALL, columns: ['number', 'status'] } });
    await waitFor(() => expect(rows()).toHaveLength(TABLE_ROWS));
    fireEvent.click(screen.getByTestId('table.next'));
    fireEvent.click(screen.getByTestId('table.next'));
    await waitFor(() => expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 401–450 of 450'));
    // a filter leaves 230 rows: the window moves back to the last whole window of them
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '230' } });
    await waitFor(() => expect(screen.getByTestId('table.window')).toHaveTextContent('Rows 201–230 of 230'));
    expect(rows()).toHaveLength(30);
  });

  it('renders none of the rows of a collapsed group while counting them', async () => {
    const { t } = await world();
    mount(t, {
      config: { ...ALL, columns: ['number', 'status'] },
      group: { by: 'status', collapsed: ['todo'], name: (key) => key, onToggle: () => undefined },
    });
    await waitFor(() => expect(screen.getAllByTestId('tasks.group.header')).toHaveLength(2));
    expect(rows().map((item) => item.dataset.task)).toEqual([B]);
    expect(screen.getAllByTestId('tasks.group.header').map((item) => item.textContent)).toEqual([
      '▸todo (1)',
      '▾inProgress (1)',
    ]);
  });

  it('loads the rows again after a reconnect and shows no column without a choice', async () => {
    const { t } = await world();
    mount(t, { config: { ...ALL, columns: [] } });
    await waitFor(() => expect(screen.getByTestId('table.count')).toHaveTextContent('Tasks loaded: 2'));
    expect(screen.queryAllByTestId('table.header')).toHaveLength(0);
    const before = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).length;
    await act(async () =>
      t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })),
    );
    await waitFor(() => expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).length).toBeGreaterThan(before));
  });

  it('offers no edit to a reader', async () => {
    const { t } = await world();
    t.store.update('me', (me) => ({ ...me, userId: '0190f000-0000-7000-8000-0000000000ff' }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryAllByTestId('table.edit.open')).toHaveLength(0);
  });

  it('offers no edit while the user or the organization log is not known', async () => {
    const { t } = await world();
    t.store.update('me', (me) => ({ ...me, userId: null }));
    mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryAllByTestId('table.edit.open')).toHaveLength(0);
    cleanup();
    const user = (await world()).t;
    user.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [user.org]: { ...orgs.byId[user.org]!, log: null } },
    }));
    mount(user);
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(screen.queryAllByTestId('table.edit.open')).toHaveLength(0);
  });

  it('clears a unique text without a check, and closes an editor whose column or row leaves', async () => {
    const { t, rowA, rowB } = await world();
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.wg, scope_seq: 903 }] }));
    const seen = mount(t);
    await waitFor(() => expect(rows()).toHaveLength(2));
    const topicReads = () =>
      t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).filter((call) => call.target.includes(`topic=${TOPIC}`));
    const id = fieldColumn(F.id);
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.open'));
    const reads = topicReads().length;
    // the topic's tasks cannot be read now: an empty value needs no check, so it is written all the same
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (target.includes(`topic=${TOPIC}`)) throw new HubError('unavailable', 503);
      return { tasks: [rowA, rowB], next_before: null };
    });
    fireEvent.change(within(cell(A, id)).getByTestId('table.edit.input'), { target: { value: '' } });
    fireEvent.click(within(cell(A, id)).getByTestId('table.edit.save'));
    await waitFor(() => expect(within(cell(A, id)).queryByTestId('table.edit')).toBeNull());
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    // no `unique_unchecked`: the key is gone, every other value and label of A kept
    expect(await writtenBody(t, 0)).toEqual({
      values: {
        [F.severity]: 12,
        [F.active]: true,
        [F.phase]: '0190f000-0000-7000-8000-0000000001a2',
        [F.tags]: ['0190f000-0000-7000-8000-0000000001b1', '0190f000-0000-7000-8000-0000000001b2'],
        [F.due]: '2026-12-01',
      },
      labels: [L1, L2, '0190f000-0000-7000-8000-0000000000e9'],
    });
    // an empty value holds no key: nothing was looked for beyond the scan of the editor
    expect(topicReads().length).toBeLessThanOrEqual(reads + 1);
    // an editor whose column is hidden is closed, and stays closed when the column comes back
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.open'));
    expect(within(cell(B, 'labels')).getByTestId('table.edit')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = () => screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === 'labels')!;
    fireEvent.click(within(item()).getByTestId('table.columns.toggle'));
    expect(seen.config.columns).not.toContain('labels');
    fireEvent.click(within(item()).getByTestId('table.columns.toggle'));
    await waitFor(() => expect(within(cell(B, 'labels')).queryByTestId('table.edit')).toBeNull());
    // an editor whose row a filter leaves is closed as well
    fireEvent.click(within(cell(B, 'labels')).getByTestId('table.edit.open'));
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '1' } });
    await waitFor(() => expect(rows()).toHaveLength(1));
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '' } });
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(within(cell(B, 'labels')).queryByTestId('table.edit')).toBeNull();
  });
});

describe('paging', () => {
  it('loads the next page with "Load more" and offers no more after the last one', async () => {
    const { t } = await world({ more: true });
    mount(t);
    await waitFor(() => expect(screen.getByTestId('table.more')).toBeInTheDocument());
    expect(screen.getByTestId('table.count')).toHaveTextContent('Tasks loaded: 1');
    // no browser order: "Load all" is not offered
    expect(screen.queryByTestId('table.load-all')).toBeNull();
    fireEvent.click(screen.getByTestId('table.more'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    // the next page was asked for where the first one ended
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target).toContain('before=c1');
    expect(screen.getByTestId('table.count')).toHaveTextContent('Tasks loaded: 2');
    expect(screen.queryByTestId('table.more')).toBeNull();
  });

  it('loads every page to sort in the browser', async () => {
    const { t } = await world({ more: true });
    mount(t, { config: { ...ALL, sort: { column: 'title', direction: 'asc' } } });
    await waitFor(() => expect(screen.getByTestId('table.load-all')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('table.load-all'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(rows().map((row) => row.dataset.task)).toEqual([B, A]);
  });

  it('stops "Load all" when the table leaves the page', async () => {
    const { t, rowA, rowB } = await world();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      if (!target.includes('before=')) return { tasks: [rowA], next_before: 'c1' };
      if (target.includes('before=c1')) return new Promise((resolve) => (answer = resolve));
      return { tasks: [], next_before: null };
    });
    mount(t, { config: { ...ALL, sort: { column: 'title', direction: 'asc' } } });
    await waitFor(() => expect(screen.getByTestId('table.load-all')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('table.load-all'));
    const lists = () => t.client.of(`GET /v1/workgroups/${t.wg}/tasks`);
    await waitFor(() => expect(lists().at(-1)!.target).toContain('before=c1'));
    cleanup();
    await act(async () => answer({ tasks: [rowB], next_before: 'c2' }));
    await new Promise((resolve) => setTimeout(resolve, 20));
    // the page asked for before the table left is the last one: no further page is loaded
    expect(lists().some((call) => call.target.includes('before=c2'))).toBe(false);
  });

  it('loads every page to count the groups while grouped, also in a hub order', async () => {
    const { t } = await world({ more: true });
    mount(t, { group: { by: 'status', collapsed: [], name: (key) => key, onToggle: () => undefined } });
    await waitFor(() => expect(screen.getByTestId('table.load-all')).toHaveTextContent('Load all to count the groups'));
    fireEvent.click(screen.getByTestId('table.load-all'));
    await waitFor(() => expect(rows()).toHaveLength(2));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target).toContain('before=c1');
  });

  it('says when a list failed and loads it again', async () => {
    const { t, rowA } = await world();
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { tasks: [rowA], next_before: null };
    });
    mount(t);
    await waitFor(() => expect(screen.getByTestId('table.error')).toBeInTheDocument());
    fail = false;
    fireEvent.click(within(screen.getByTestId('table.error')).getByRole('button'));
    await waitFor(() => expect(rows()).toHaveLength(1));
  });

  it('shows the empty list and its loading state', async () => {
    const { t } = await world();
    let answer: (value: unknown) => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => new Promise((resolve) => (answer = resolve)));
    mount(t);
    expect(await screen.findByTestId('table.loading')).toBeInTheDocument();
    await act(async () => answer({ tasks: [], next_before: null }));
    await waitFor(() => expect(screen.getByTestId('table.empty')).toBeInTheDocument());
  });
});
