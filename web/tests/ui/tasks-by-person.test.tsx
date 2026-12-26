// U-WEB-ui-tasks (the dashboard by responsible person, 06-web.md section 5.1a): the start page's one-click link, the
// grouping "Responsible person" with the hub's open and active figures in every header (also for a person none of
// whose rows is loaded, and the loaded share), the person before the opener, a captured task under its opener, a row
// whose opener is not read yet under "Loading …" and never a group "without a person", "Only open tasks" as the hub's
// query of list, counters and figures, the failed and incomplete figures, the table, the saved view that does not
// keep it, and nothing of it while the hub has work management off - in jsdom against the core test world.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { openEvent } from '../../src/core/crypto/event';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { COUNTING_RETRY_MS } from '../../src/core/tasks/counts';
import { OPEN_QUERY } from '../../src/core/tasks/filters';
import { WORK_MANAGEMENT } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { Overview } from '../../src/ui/screens/home/Overview';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { useOpenerPulls, usePeopleCounts } from '../../src/ui/screens/tasks/usePeopleCounts';
import { HubError } from '../../src/core/net/signedFetch';
import { setPage } from '../../src/core/store/slices/pages';
import { groupKeys, UNKNOWN } from '../../src/core/tasks/grouping';
import { titleList } from '../../src/core/tasks/list';
import { pagesKey } from '../../src/core/tasks/paged-list';
import { arranged, UnresolvedOpeners } from '../../src/ui/screens/tasks/Grouping';
import { PERSON } from '../../src/core/tasks/people';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { CONFIG } from '../core/account/hub';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const A = '0190f000-0000-7000-8000-00000000000a';
const C = '0190f000-0000-7000-8000-00000000000c';
const D = '0190f000-0000-7000-8000-00000000000d';
const E = '0190f000-0000-7000-8000-00000000000e';
const OTHER = '0190f000-0000-7000-8000-0000000000ee';
const THIRD = '0190f000-0000-7000-8000-0000000000ef';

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
    header: { id: `${scope}-${seq}`, ts: '2026-12-12T09:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

async function opened(t: TaskWorld, sealed: unknown): Promise<Record<string, unknown>> {
  const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
  return JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
}

interface Options {
  /** The hub has work management on (default). */
  readonly on?: boolean;
  /** `people` of the counters' answer (default: the figures below). */
  readonly people?: unknown;
  /** F: a completed task Ada opened. */
  readonly completed?: boolean;
  /** G (#7): a task whose `task.meta` names an author the verified log does not know. */
  readonly stranger?: boolean;
}

const F = '0190f000-0000-7000-8000-00000000000f';
const G = '0190f000-0000-7000-8000-000000000010';
const STRANGER = '0190f000-0000-7000-8000-0000000000aa';

const PEOPLE = {
  items: [
    { person_id: '', open: 5, active: 2 },
    { person_id: THIRD, open: 3, active: 0 },
    { person_id: OTHER, open: 1, active: 0 },
  ],
  complete: true,
};

/**
 * Ada's org: A assigned to Ada, C captured by Ada without a person or an agent, D opened by Ada but assigned to
 * another person, E whose opener is not read yet; the hub counts open tasks for Ada, for the other person and for a
 * third person none of whose rows is loaded.
 */
async function world(options: Options = {}) {
  const t = await taskWorld();
  setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: options.on ?? true } });
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
  }));
  const row = (task: string, overrides: Record<string, unknown> = {}) =>
    taskRow(t, { task_id: task, status: 'todo', main_session_id: null, state: 'idle', ...overrides }) as TaskRow;
  const rows = [
    row(A, { assignee_id: t.me.id }),
    row(C),
    row(D, { assignee_id: OTHER }),
    row(E),
    ...(options.completed ? [row(F, { status: 'completed', state: 'closed' })] : []),
    ...(options.stranger ? [row(G, { number: 7 })] : []),
  ];
  if (options.completed) putEvents(t.store, t.wg, [event(t, t.wg, { kind: 'task.meta', task: F }, { title: 'Done' })]);
  if (options.stranger) {
    putEvents(t.store, t.wg, [event(t, t.wg, { kind: 'task.meta', task: G, author: STRANGER }, { title: 'Orphan' })]);
  }
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'org.profile' }, { name: 'Acme' }),
    event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
  ]);
  putEvents(t.store, t.wg, [
    event(t, t.wg, { kind: 'task.meta', task: A }, { title: 'Rotate keys' }),
    event(t, t.wg, { kind: 'task.meta', task: C }, { title: 'Captured idea' }),
    event(t, t.wg, { kind: 'task.meta', task: D }, { title: 'Handed over' }),
  ]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows, next_before: null }));
  const people = options.people === undefined ? PEOPLE : options.people;
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => countsAnswer(t, target, people));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  // older title pages are left: the opener of E is not read yet (not "never")
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: 1 }));
  t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 900 }] }));
  return t;
}

/** The counters' answer of the world, with `people` (the user's in place of the empty person ID) for `people=1`. */
function countsAnswer(t: TaskWorld, target: string, people: unknown = PEOPLE): Record<string, unknown> {
  return {
    by_status: { todo: 9, inProgress: 0, completed: 0 },
    by_urgency: { low: 0, normal: 9, high: 0, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 9 },
    by_situation: {
      answer: 0,
      person: 0,
      merge: 0,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 9,
      working: 0,
    },
    total: 9,
    ...(target.includes('people=1') && people !== null && { people: withMe(people, t.me.id) }),
  };
}

/** The figures with the empty person ID of the first entry replaced by the user's. */
function withMe(people: unknown, me: string): unknown {
  if (typeof people !== 'object' || people === null || !Array.isArray((people as typeof PEOPLE).items)) return people;
  const found = people as typeof PEOPLE;
  return { ...found, items: found.items.map((item) => (item.person_id === '' ? { ...item, person_id: me } : item)) };
}

/** The full list with "More filters" ("Only open tasks") opened by the address; `search` as `?group=person`. */
function mount(t: TaskWorld, search = '') {
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all${search === '' ? '?filters=1' : `${search}&filters=1`}`],
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

/** "Only my tasks" of the filter card (checked: only the reader's own tasks). */
/** "Only my tasks" of the filter card. */
const mineBox = () => document.querySelector<HTMLInputElement>('[data-testid="tasks.filter.mine"]')!;

const headers = () => screen.getAllByTestId('tasks.group.header').map((item) => item.textContent);
const header = (group: string) =>
  screen.getAllByTestId('tasks.group.header').find((item) => item.getAttribute('data-group') === group)!;
const titlesOf = (group: string) =>
  within(screen.getAllByTestId('tasks.group.section').find((item) => item.getAttribute('data-group') === group)!)
    .queryAllByTestId('tasks.row.title')
    .map((item) => item.textContent);
const targets = (t: TaskWorld, route: string) => t.client.of(route).map((call) => call.target);

/** Sets what `document.visibilityState` answers and tells the page (`visibilitychange`). */
function showPage(state: 'visible' | 'hidden'): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('the dashboard by responsible person', () => {
  it('opens from the link grouped by person with only the open tasks and the hub figures in every header', async () => {
    const t = await world();
    mount(t, '?group=person');
    await waitFor(() =>
      expect(headers()).toEqual([
        '▾Ada: 5 open, 2 active now2 of them shown',
        '▾Name not known yet: 3 open, 0 active now0 of them shown',
        '▾Name not known yet: 1 open, 0 active now',
        '▾Loading … (1)',
      ]),
    );
    expect(screen.getByTestId('tasks.group.by')).toHaveValue('person');
    expect(screen.getByTestId('tasks.filter.open')).toBeChecked();
    // the person wins over the opener; a captured task without an agent counts for its opener
    expect(titlesOf(t.me.id).sort()).toEqual(['Captured idea', 'Rotate keys']);
    expect(titlesOf(OTHER)).toEqual(['Handed over']);
    expect(titlesOf(THIRD)).toEqual([]);
    // the opener of E is not read yet: it waits under "Loading …", never in a group without a person
    expect(header('unknown')).toBeInTheDocument();
    expect(screen.queryByText(/No person/)).toBeNull();
    expect(header(t.me.id)).toHaveAttribute('data-open', '5');
    expect(header(t.me.id)).toHaveAttribute('data-active', '2');
    // list, counters and figures take "Only open tasks" as the hub's query; the figures are the counters' people
    const list = targets(t, `GET /v1/workgroups/${t.wg}/tasks`);
    expect(list.every((target) => new URLSearchParams(target.split('?')[1]).get('query') === OPEN_QUERY)).toBe(true);
    const counts = targets(t, `GET /v1/orgs/${t.org}/tasks/counts`);
    expect(counts.some((target) => target.includes('people=1'))).toBe(true);
    expect(counts.every((target) => new URLSearchParams(target.split('?')[1]).get('query') === OPEN_QUERY)).toBe(true);
    // the opener of E arrives: it joins its person
    putEvents(t.store, t.wg, [event(t, t.wg, { kind: 'task.meta', task: E }, { title: 'Late opener' })]);
    await waitFor(() => expect(titlesOf(t.me.id).sort()).toEqual(['Captured idea', 'Late opener', 'Rotate keys']));
    expect(screen.queryAllByTestId('tasks.group.header').find((item) => item.dataset.group === 'unknown')).toBe(
      undefined,
    );
  });

  it('keeps "Only open tasks" in the address: set by the link until it is switched off, set by hand else', async () => {
    const t = await world();
    const router = mount(t, '?group=person');
    const open = () => screen.getByTestId('tasks.filter.open');
    const query = () => router.state.location.search;
    await waitFor(() => expect(open()).toBeChecked());
    expect(query()).toBe('?group=person&filters=1');
    // switched off by its box: the address says so, and a reload keeps it off
    fireEvent.click(open());
    expect(open()).not.toBeChecked();
    expect(query()).toBe('?group=person&filters=1&open=0');
    cleanup();
    const again = mount(t, '?group=person&open=0');
    await waitFor(() => expect(screen.getAllByTestId('tasks.group.header').length).toBeGreaterThan(0));
    expect(open()).not.toBeChecked();
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
    // switched on again: the link's default, so the address names it no more; "Reset" switches it off
    fireEvent.click(open());
    expect(open()).toBeChecked();
    expect(again.state.location.search).toBe('?group=person&filters=1');
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    expect(open()).not.toBeChecked();
    expect(again.state.location.search).toBe('?group=person&filters=1&open=0');
    cleanup();
    // without the link the filter is off by default and `open=1` sets it
    const plain = mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(4));
    fireEvent.click(open());
    expect(plain.state.location.search).toBe('?filters=1&open=1');
    fireEvent.click(open());
    expect(plain.state.location.search).toBe('?filters=1');
  });

  it('chooses the grouping and the open filter by hand, and clears the filter with the reset', async () => {
    const t = await world();
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(4));
    expect(screen.queryByTestId('tasks.groups')).toBeNull();
    expect(screen.getByTestId('tasks.filter.open')).not.toBeChecked();
    expect(targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).some((target) => target.includes('people=1'))).toBe(false);
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'person' } });
    await waitFor(() => expect(header(t.me.id)).toHaveTextContent('Ada: 5 open, 2 active now'));
    fireEvent.click(screen.getByTestId('tasks.filter.open'));
    await waitFor(() =>
      expect(
        targets(t, `GET /v1/workgroups/${t.wg}/tasks`).some(
          (target) => new URLSearchParams(target.split('?')[1]).get('query') === OPEN_QUERY,
        ),
      ).toBe(true),
    );
    // "Only open tasks" stands behind "More filters and counts", no chip: the card's one "Reset" clears it
    expect(screen.queryByTestId('tasks.filter.actives')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(screen.getByTestId('tasks.filter.open')).not.toBeChecked());
    expect(screen.queryByTestId('tasks.filter.reset')).toBeNull();
    // the table groups the same way, with the same figures
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.group').length).toBeGreaterThan(0));
    expect(header(THIRD)).toHaveTextContent('Name not known yet: 3 open, 0 active now');
    // the board does not group, and reads no figures per person - also not after a reconnect
    fireEvent.click(screen.getByTestId('tasks.mode.board'));
    await waitFor(() => expect(screen.queryByTestId('tasks.group.by')).toBeNull());
    const peopleCalls = () =>
      targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).filter((target) => target.includes('people=1')).length;
    const before = peopleCalls();
    const counters = targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).length;
    await act(async () => {
      t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 }));
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    // the counters were read again after the reconnect, the figures per person were not
    expect(targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).length).toBeGreaterThan(counters);
    expect(peopleCalls()).toBe(before);
    expect(screen.queryByTestId('tasks.group.person.failed')).toBeNull();
  });

  it('names only the open rows of a group as shown, also with completed rows and "Only open tasks" off', async () => {
    // Ada's figures: 2 open; her group holds her 2 open rows and her completed one
    const t = await world({
      completed: true,
      people: { items: [{ person_id: '', open: 2, active: 0 }], complete: true },
    });
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(5));
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'person' } });
    await waitFor(() => expect(header(t.me.id)).toHaveTextContent('Ada: 2 open, 0 active now'));
    expect(screen.getByTestId('tasks.filter.open')).not.toBeChecked();
    expect(titlesOf(t.me.id).sort()).toEqual(['Captured idea', 'Done', 'Rotate keys']);
    // every open task of Ada is shown: no hint, although the group holds three rows
    expect(within(header(t.me.id)).queryByTestId('tasks.group.header.shown')).toBeNull();
  });

  it('names the open rows shown when fewer than the figure, completed rows left out', async () => {
    const t = await world({ completed: true });
    mount(t);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(5));
    fireEvent.change(screen.getByTestId('tasks.group.by'), { target: { value: 'person' } });
    // 5 open by the hub, 3 rows loaded of which 2 are open
    await waitFor(() => expect(header(t.me.id)).toHaveTextContent('Ada: 5 open, 2 active now2 of them shown'));
    // the table names it alike
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.group').length).toBeGreaterThan(0));
    expect(within(header(t.me.id)).getByTestId('tasks.group.header.shown')).toHaveTextContent('2 of them shown');
  });

  it("forms no group without rows while the search narrows them, and says the figures are the hub's", async () => {
    const t = await world();
    mount(t, '?group=person');
    await waitFor(() => expect(header(THIRD)).toBeInTheDocument());
    expect(screen.queryByTestId('tasks.group.person.narrowed')).toBeNull();
    // "My tasks" is the hub's filter: it asks the hub for the list and the figures per person again (`mine=1`), and
    // is no narrowing of the browser
    fireEvent.click(mineBox());
    await waitFor(() =>
      expect(t.client.calls.some((call) => call.target.includes('people=1') && call.target.includes('mine=1'))).toBe(
        true,
      ),
    );
    expect(screen.queryByTestId('tasks.group.person.narrowed')).toBeNull();
    fireEvent.click(mineBox());
    await waitFor(() => expect(header(THIRD)).toBeInTheDocument());
    // the search narrows the rows: the third person has no row that passes, so no group; the figures stay the hub's
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'rotate' } });
    await waitFor(() =>
      expect(screen.queryAllByTestId('tasks.group.header').map((item) => item.dataset.group)).not.toContain(THIRD),
    );
    expect(header(t.me.id)).toHaveTextContent('Ada: 5 open, 2 active now');
    expect(screen.getByTestId('tasks.group.person.narrowed')).toHaveTextContent(
      "The figures per person count the open tasks under the hub's filters; the search, labels and the table's filters narrow only the rows below them.",
    );
    // without a browser filter the person is a group again
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: '' } });
    await waitFor(() => expect(header(THIRD)).toBeInTheDocument());
    expect(screen.queryByTestId('tasks.group.person.narrowed')).toBeNull();
  });

  it('names a task whose opener can never be known and puts it into no group', async () => {
    const t = await world({ stranger: true });
    mount(t, '?group=person');
    await waitFor(() =>
      expect(screen.getByTestId('tasks.group.person.unresolved')).toHaveTextContent(
        'Nobody can be named as the opener of these tasks, so they stand in no group (a defect, please report it): #7',
      ),
    );
    // not in "Loading …" (that is E alone, whose opener is not read yet), and in no other group
    expect(header('unknown')).toHaveTextContent('Loading … (1)');
    expect(screen.queryAllByTestId('tasks.row.title').map((item) => item.textContent)).not.toContain('Orphan');
    // the table names it alike
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    await waitFor(() => expect(screen.getAllByTestId('table.group').length).toBeGreaterThan(0));
    expect(screen.getByTestId('tasks.group.person.unresolved')).toHaveTextContent('#7');
  });

  it('says when the figures fail or name not every person, and forms no group of a broken answer', async () => {
    const failed = await world({ people: { items: [{ person_id: null, open: 1, active: 0 }], complete: true } });
    mount(failed, '?group=person');
    await waitFor(() => expect(screen.getByTestId('tasks.group.person.failed')).toBeInTheDocument());
    // without figures the groups are the loaded rows' own: no figure, no group without a person
    await waitFor(() => expect(headers()).toEqual(['▾Ada (2)', '▾Name not known yet (1)', '▾Loading … (1)']));
  });

  it('says when the figures name only the people with the most open tasks', async () => {
    const t = await world({ people: { ...PEOPLE, complete: false } });
    mount(t, '?group=person');
    await waitFor(() =>
      expect(screen.getByTestId('tasks.group.person.incomplete')).toHaveTextContent(
        'The figures name the 3 people with the most open tasks.',
      ),
    );
  });

  it('keeps no grouping by person in a saved view', async () => {
    const t = await world();
    mount(t, '?group=person');
    await waitFor(() => expect(header(t.me.id)).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'People' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const body = await opened(t, sealed);
    expect(body.group_by).toBeUndefined();
  });

  it('offers nothing of it while the hub has work management off', async () => {
    const t = await world({ on: false });
    mount(t, '?group=person');
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(4));
    expect(screen.queryByTestId('tasks.groups')).toBeNull();
    expect(screen.queryByTestId('tasks.filter.open')).toBeNull();
    expect(within(screen.getByTestId('tasks.group.by')).queryByText('Responsible person')).toBeNull();
    expect(targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).some((target) => target.includes('people=1'))).toBe(false);
    expect(targets(t, `GET /v1/workgroups/${t.wg}/tasks`).some((target) => target.includes('query='))).toBe(false);
  });
});

describe('the building blocks of the grouping by person', () => {
  it('names a task without a number by its ID, and arranges without a browser filter by default', async () => {
    const t = await taskWorld();
    render(
      <I18nProvider value={createI18n('en')}>
        <UnresolvedOpeners
          rows={[taskRow(t, { task_id: G }) as TaskRow, taskRow(t, { task_id: F, number: 9 }) as TaskRow]}
        />
      </I18nProvider>,
    );
    expect(screen.getByTestId('tasks.group.person.unresolved')).toHaveTextContent(`: ${G}, #9`);
    const people = { order: [OTHER], counts: new Map([[OTHER, { open: 1, active: 0 }]]), complete: true };
    const group = { by: PERSON, collapsed: [], name: () => '', onToggle: () => undefined, people };
    expect(arranged([], group).map((found) => found.key)).toEqual([OTHER]);
    expect(arranged([], { ...group, narrowed: true })).toEqual([]);
  });
});

describe('a title event the hub names after every title page was read', () => {
  it('is read on its own when the row appears and after a reconnect, and the row waits under "Loading …"', async () => {
    const t = await taskWorld();
    setPage(t.store, pagesKey(titleList(t.org, t.wg)), { status: 'ready', before: null });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    const late = taskRow(t, { task_id: G, title_event_id: 'late-meta' }) as TaskRow;
    const rows = [late];
    const app = appStandIn({ store: t.store, tasks: t.context });
    const wrapper = ({ children }: { readonly children: ReactNode }) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        {children}
      </AppEnvProvider>
    );
    const asked = () =>
      t.client
        .of(`GET /v1/scopes/${t.wg}/events`)
        .map((call) => new URLSearchParams(call.target.split('?')[1]).get('task'));
    const off = renderHook(() => useOpenerPulls(rows, false), { wrapper });
    expect(asked()).toEqual([]);
    off.unmount();
    const on = renderHook(() => useOpenerPulls(rows, true), { wrapper });
    await waitFor(() => expect(asked()).toEqual([G]));
    expect(groupKeys(t.store.getState(), late, PERSON)).toEqual([UNKNOWN]);
    // a reconnect of the live channel reads it again (a dropped channel may have lost the event)
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(asked()).toEqual([G, G]));
    on.unmount();
  });

  it('reads an awaited task once, not again for a new array of the same rows, and a newly awaited one', async () => {
    const t = await taskWorld();
    setPage(t.store, pagesKey(titleList(t.org, t.wg)), { status: 'ready', before: null });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    const late = taskRow(t, { task_id: G, title_event_id: 'late-meta' }) as TaskRow;
    const later = taskRow(t, { task_id: F, title_event_id: 'later-meta' }) as TaskRow;
    const app = appStandIn({ store: t.store, tasks: t.context });
    const wrapper = ({ children }: { readonly children: ReactNode }) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        {children}
      </AppEnvProvider>
    );
    const asked = (task: string) =>
      t.client
        .of(`GET /v1/scopes/${t.wg}/events`)
        .filter((call) => new URLSearchParams(call.target.split('?')[1]).get('task') === task).length;
    const hook = renderHook(({ rows }: { readonly rows: readonly TaskRow[] }) => useOpenerPulls(rows, true), {
      wrapper,
      initialProps: { rows: [late] },
    });
    await waitFor(() => expect(asked(G)).toBe(1));
    // the list renders again (the clock, an attention record): new arrays of the same task - no further pull, though
    // the task stays awaited (its pull brought nothing)
    for (const rows of [[late], [{ ...late }], [{ ...late, last_activity_at: '2026-12-12T10:00:00.000Z' }]]) {
      await act(async () => {
        hook.rerender({ rows });
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
    }
    expect(asked(G)).toBe(1);
    // a newly awaited task is read
    hook.rerender({ rows: [late, later] });
    await waitFor(() => expect(asked(F)).toBe(1));
    hook.unmount();
  });
});

describe('the figures of chosen workgroups and of several organizations', () => {
  it('asks the counters of the same scope as the dashboard counters, and nothing while one address cannot carry it', async () => {
    const t = await world();
    const asked: string[] = [];
    t.client.on(
      'GET /v1/me/tasks/counts',
      (_body, target) => (asked.push(target), { people: withMe(PEOPLE, t.me.id) }),
    );
    const app = appStandIn({ store: t.store, tasks: t.context });
    const wrapper = ({ children }: { readonly children: ReactNode }) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        {children}
      </AppEnvProvider>
    );
    const chosen = renderHook(() => usePeopleCounts(true, ['a', 'b'], null, ['w1', 'w2'], ['w1', 'w2'], []), {
      wrapper,
    });
    await waitFor(() => expect(chosen.result.current.people?.order).toEqual([t.me.id, THIRD, OTHER]));
    const left = renderHook(() => usePeopleCounts(true, ['a', 'b'], null, [], ['w1'], ['c']), { wrapper });
    await waitFor(() => expect(left.result.current.people?.complete).toBe(true));
    expect(asked).toHaveLength(2);
    chosen.unmount();
    // a reconnect reads the figures again (nothing stays stale)
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(asked).toHaveLength(3));
    expect(asked[2]).toBe('/v1/me/tasks/counts?exclude_org=c&people=1');
    left.unmount();
    asked.length = 2;
    expect(asked).toEqual(['/v1/me/tasks/counts?wg=w1&wg=w2&people=1', '/v1/me/tasks/counts?exclude_org=c&people=1']);
    // more workgroups than one address carries: pending, no request
    const many = Array.from({ length: 101 }, (_, index) => `w${index}`);
    const pending = renderHook(() => usePeopleCounts(true, ['a'], null, many, many, []), { wrapper });
    expect(pending.result.current).toEqual({ people: null, failed: false });
    expect(asked).toHaveLength(2);
  });

  it('drops a read that answers after the hook left, figures and a failure alike', async () => {
    const t = await world();
    let answered = 0;
    t.client.on('GET /v1/me/tasks/counts', () => {
      answered += 1;
      if (answered === 2) throw new HubError('unavailable', 503);
      return { people: withMe(PEOPLE, t.me.id) };
    });
    const app = appStandIn({ store: t.store, tasks: t.context });
    const wrapper = ({ children }: { readonly children: ReactNode }) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        {children}
      </AppEnvProvider>
    );
    for (const reads of [1, 2]) {
      // the hook leaves before its read answers: neither the figures nor the failure reach what it showed
      const hook = renderHook(() => usePeopleCounts(true, ['a', 'b'], null, ['w1'], ['w1'], []), { wrapper });
      hook.unmount();
      await waitFor(() => expect(answered).toBe(reads));
      await act(async () => undefined);
      expect(hook.result.current).toEqual({ people: null, failed: false });
    }
  });
});

describe('the figures per person while the hub counts them (KEPT-COUNTS)', () => {
  afterEach(() => {
    vi.useRealTimers();
    showPage('visible');
  });

  /** The world whose figures per person answer `counting` while `still()` holds; every other answer as usual. */
  async function countingWorld(still: () => boolean) {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['setTimeout', 'clearTimeout'] });
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) =>
      target.includes('people=1') && still() ? { counting: { reason: 'marked' } } : countsAnswer(t, target),
    );
    return t;
  }

  const asked = (t: TaskWorld) =>
    targets(t, `GET /v1/orgs/${t.org}/tasks/counts`).filter((x) => x.includes('people=1'));
  const wait = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });

  it('says so calmly, asks again after 5 s while the hub keeps counting, then shows the figures', async () => {
    let counting = true;
    const t = await countingWorld(() => counting);
    mount(t, '?group=person');
    expect(await screen.findByTestId('tasks.group.person.counting')).toHaveTextContent(
      'The tasks per person are being counted. The figures appear shortly.',
    );
    expect(screen.queryByTestId('tasks.group.person.failed')).toBeNull();
    // the groups stay the loaded rows' own: no figure while the hub counts
    await waitFor(() => expect(headers()).toEqual(['▾Ada (2)', '▾Name not known yet (1)', '▾Loading … (1)']));
    // a second `counting`: asked again after `COUNTING_RETRY_MS`, still calm
    let before = asked(t).length;
    await wait(COUNTING_RETRY_MS - 100);
    expect(asked(t)).toHaveLength(before);
    await wait(100);
    await waitFor(() => expect(asked(t).length).toBeGreaterThan(before));
    expect(screen.getByTestId('tasks.group.person.counting')).toBeInTheDocument();
    // and again after the next 5 s
    before = asked(t).length;
    await wait(COUNTING_RETRY_MS);
    await waitFor(() => expect(asked(t).length).toBeGreaterThan(before));
    expect(screen.getByTestId('tasks.group.person.counting')).toBeInTheDocument();
    // the hub has the figures: the hub's in every header, and no further read by the timer
    counting = false;
    await wait(COUNTING_RETRY_MS);
    await waitFor(() => expect(header(t.me.id)).toHaveTextContent('Ada: 5 open, 2 active now'));
    expect(screen.queryByTestId('tasks.group.person.counting')).toBeNull();
    before = asked(t).length;
    await wait(COUNTING_RETRY_MS * 3);
    expect(asked(t)).toHaveLength(before);
  });

  it('asks nothing while the tab is hidden and once when it is shown again', async () => {
    let counting = true;
    const t = await countingWorld(() => counting);
    mount(t, '?group=person');
    await screen.findByTestId('tasks.group.person.counting');
    act(() => showPage('hidden'));
    const before = asked(t).length;
    await wait(COUNTING_RETRY_MS * 4);
    expect(asked(t)).toHaveLength(before);
    counting = false;
    act(() => showPage('visible'));
    await waitFor(() => expect(header(t.me.id)).toHaveTextContent('Ada: 5 open, 2 active now'));
    expect(asked(t)).toHaveLength(before + 1);
  });

  it('asks nothing more once the screen is gone', async () => {
    const t = await countingWorld(() => true);
    mount(t, '?group=person');
    await screen.findByTestId('tasks.group.person.counting');
    const before = asked(t).length;
    cleanup();
    await wait(COUNTING_RETRY_MS * 3);
    expect(asked(t)).toHaveLength(before);
  });
});

describe('the start page link', () => {
  async function home(on: boolean) {
    const t = await taskWorld();
    setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: on } });
    const app = appStandIn({ store: t.store, tasks: t.context });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <Overview org={t.org} show="answer" onShow={() => undefined} by="situation" onBy={() => undefined} />
          </MemoryRouter>
        </I18nProvider>
      </AppEnvProvider>,
    );
    return t;
  }

  it('opens the dashboard by responsible person with one click', async () => {
    const t = await home(true);
    const link = screen.getByTestId('home.dashboard.people');
    // the grouping by responsible person is a view of the full list
    expect(link).toHaveAttribute('href', `/o/${t.org}/tasks/all?group=person`);
    expect(link).toHaveTextContent('Open tasks by responsible person');
    expect(screen.getByTestId('home.dashboard')).toHaveAttribute('href', `/o/${t.org}/tasks`);
  });

  it('has no such link while the hub has work management off', async () => {
    await home(false);
    expect(screen.queryByTestId('home.dashboard.people')).toBeNull();
    expect(screen.getByTestId('home.dashboard')).toBeInTheDocument();
  });
});
