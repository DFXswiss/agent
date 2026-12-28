// U-WEB-ui-tasks (dashboard, ADR-108 section 3): the task overview as the dashboard of every organization of
// the user – rows of both organizations with "organization · workgroup", the organization filter, the counters per
// status and urgency summed over the organizations (a click filters, a second click clears), the order, the counters
// loaded again after a changed row or a reconnect, a failed counter request, and the tiles of the start page that lead
// here, each to exactly the tasks of its one organization that it counts (ADR-3861). The Playwright spec runs the same
// screen against the hub.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useParams } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { openEvent } from '../../src/core/crypto/event';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { createI18n } from '../../src/core/i18n';
import { epochKey, ORG } from '../../src/core/log/state';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { ensureOrg, setLog } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { COUNTING_RETRY_MS } from '../../src/core/tasks/counts';
import { I18nProvider } from '../../src/ui/i18n';
import { HomeCards } from '../../src/ui/screens/home/HomeCards';
import { OrgCard } from '../../src/ui/screens/home/OrgCard';
import { useDirectory, useOrgView } from '../../src/ui/screens/tasks/hooks';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { idOf, World } from '../core/log/world';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;

function event(org: string, scope: string, seq: number, header: Record<string, unknown>, body: unknown): EventEntry {
  return {
    org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', ...header },
    body,
  };
}

// in this world the captured tasks (todo) have no agent and the agent task (inProgress) works
const counts = (todo: number, progress: number, urgent: number) => ({
  by_status: { todo, inProgress: progress, completed: 0 },
  by_urgency: { low: 0, normal: todo + progress - urgent, high: 0, urgent },
  by_overview: { working: progress, waiting: 0, no_agent: todo },
  // the situations (HOT-53): a captured task never started is "No agent started"
  by_situation: {
    answer: 0,
    person: 0,
    merge: 0,
    decision: 0,
    stuck: 0,
    paused: 0,
    pull: 0,
    result: 0,
    todo,
    working: progress,
  },
  total: todo + progress,
});
const SITUATION_OF: Readonly<Record<string, string>> = { todo: 'todo', inProgress: 'working' };

/**
 * Ada in two organizations: "Acme" (the route's, a captured urgent task and an agent task) and "Beta" (one task;
 * `named: false` leaves out its profiles).
 */
async function world({ named = true, betaWg = 'Ops' }: { named?: boolean; betaWg?: string } = {}) {
  const t = await taskWorld();
  // a second organization with its own IDs (`World.create` names every org alike)
  const beta = new World(await idOf('beta org'), await idOf('beta wg'));
  beta.add(t.me);
  await beta.batch(t.me, [
    { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: beta.defaultWg, private: false },
  ]);
  ensureOrg(t.store, beta.org);
  setLog(t.store, beta.org, beta.log!);
  t.store.update('me', (me) => ({
    ...me,
    profile: {
      orgs: [
        { org_id: t.org, role: 'admin', private: true, default_wg: t.wg },
        { org_id: beta.org, role: 'admin', private: false, default_wg: beta.defaultWg },
        { org_id: 'broken' },
      ],
    },
  }));
  putEvents(t.store, t.org, [
    event(t.org, t.org, 1, { kind: 'org.profile', author: t.me.id }, { name: 'Acme' }),
    event(t.org, t.org, 2, { kind: 'wg.profile', wg: t.wg, author: t.me.id }, { name: 'Default' }),
  ]);
  putEvents(t.store, beta.org, [
    ...(named ? [event(beta.org, beta.org, 1, { kind: 'org.profile', author: t.me.id }, { name: 'Beta' })] : []),
    event(beta.org, beta.org, 2, { kind: 'wg.profile', wg: beta.defaultWg, author: t.me.id }, { name: betaWg }),
  ]);
  const titles = (org: string, wg: string, items: [string, string][]) =>
    putEvents(
      t.store,
      wg,
      items.map(([task, title], index) =>
        event(org, wg, index + 1, { kind: 'task.meta', task, author: t.me.id }, { title }),
      ),
    );
  titles(t.org, t.wg, [
    ['a1', 'Fix payments'],
    ['a2', 'Weekly report'],
  ]);
  titles(beta.org, beta.defaultWg, [['b1', 'Write docs']]);
  const rows: Record<string, TaskRow[]> = {
    [t.wg]: [
      taskRow(t, { task_id: 'a2', last_activity_at: at(5), status: 'inProgress', urgency: 'normal' }) as TaskRow,
      taskRow(t, {
        task_id: 'a1',
        last_activity_at: at(1),
        state: 'idle',
        status: 'todo',
        urgency: 'urgent',
      }) as TaskRow,
    ],
    [beta.defaultWg]: [
      taskRow(t, {
        task_id: 'b1',
        org_id: beta.org,
        wg_id: beta.defaultWg,
        last_activity_at: at(3),
        state: 'idle',
        status: 'todo',
      }) as TaskRow,
    ],
  };
  for (const [wg, list] of Object.entries(rows)) {
    t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => {
      const params = new URLSearchParams(target.split('?')[1]);
      const status = params.get('status');
      const situation = params.get('situation');
      const found = list.filter(
        (row) =>
          (status === null || row.status === status) && (situation === null || SITUATION_OF[row.status!] === situation),
      );
      const ranked =
        params.get('order') === 'urgency'
          ? [...found].sort((a, b) => Number(b.urgency === 'urgent') - Number(a.urgency === 'urgent'))
          : found;
      // a list ordered by a consumption figure carries the six figures per row (ADR-477 section 4)
      const figures = { tokens: 1, value: 0, core_time: null, memory_peak: null, runtime: 0, equivalent: 0 };
      const tasks = params.get('order') === 'tokens' ? ranked.map((row) => ({ ...row, consumption: figures })) : ranked;
      return { tasks, next_before: null };
    });
  }
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) =>
    target.includes('status=todo') ? counts(1, 0, 1) : counts(1, 1, 1),
  );
  t.client.on(`GET /v1/orgs/${beta.org}/tasks/counts`, () => counts(1, 0, 0));
  // over both organizations the hub counts (HOME-TOTALS)
  t.client.on('GET /v1/me/tasks/counts', (_body, target) =>
    target.includes('status=todo') ? counts(2, 0, 1) : counts(2, 1, 1),
  );
  for (const scope of [t.org, t.wg, beta.org, beta.defaultWg]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
  }
  return { t, beta, rows };
}

/** The tiles of the start page that count tasks (ADR-3861), of the organization of the address. */
function Tiles() {
  const { org } = useParams() as { readonly org: string };
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null || userId === null) return null;
  return (
    <>
      <OrgCard org={org} state={state} userId={userId} directory={directory} />
      <HomeCards org={org} state={state} userId={userId} />
    </>
  );
}

function mount(t: TaskWorld, path = `/o/${t.org}/tasks/all?filters=1`) {
  // the full list, with "More filters" (the organization, the workgroup, the counters) opened by the address
  const router = createMemoryRouter(
    [
      { path: '/o/:org', element: <Tiles /> },
      { path: '/o/:org/tasks', element: <OverviewScreen /> },
      { path: '/o/:org/tasks/all', element: <OverviewScreen /> },
    ],
    { initialEntries: [path] },
  );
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

const titles = () => screen.queryAllByTestId('tasks.row.title').map((node) => node.textContent);
/** The chips of the active filters behind "More filters": key and text. */
const chips = () => screen.queryAllByTestId('tasks.filter.active').map((node) => [node.dataset.key, node.textContent]);
const count = (id: string) => screen.getByTestId(`dashboard.count.${id}`).getAttribute('data-count');
const countCalls = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/tasks/counts'));

/** Sets what `document.visibilityState` answers and tells the page (`visibilitychange`). */
function showPage(state: 'visible' | 'hidden'): void {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state });
  document.dispatchEvent(new Event('visibilitychange'));
}

describe('task dashboard', () => {
  it('lists the tasks of every organization with their place and shows the hub counters over them', async () => {
    const { t, beta } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Write docs', 'Fix payments']));
    // the workgroup's name alone in its column (the prototype's); the organization of each stands in the preview
    expect(screen.getAllByTestId('tasks.row.wg').map((node) => node.textContent)).toEqual([
      'Default',
      'Ops',
      'Default',
    ]);
    // the tasks of two organizations: the preview names the organization of the chosen one
    fireEvent.click(within(screen.getAllByTestId('tasks.row')[1]!).getByTestId('tasks.row.select'));
    const facts = within(screen.getByTestId('tasks.preview-dialog')).getByTestId('tasks.preview.facts');
    expect(within(facts).getAllByRole('term')[0]).toHaveTextContent(/^Organization$/);
    expect(within(facts).getAllByRole('definition')[0]).toHaveTextContent(/^Beta$/);
    fireEvent.click(screen.getByTestId('tasks.preview-dialog.cancel'));
    await waitFor(() => expect(count('status.todo')).toBe('2'));
    // every organization shown: one answer of the hub over every membership, without a list of organizations, and no
    // answer per organization added up here
    expect(new Set(countCalls(t).map((call) => call.target))).toEqual(new Set(['/v1/me/tasks/counts']));
    // an organization whose log this browser has not verified yet is not listed, but the hub counts it all the same
    // (owner rule 2026-12-10: the counters are the database's, never shaped by what this browser verified)
    const gamma = '0190f000-0000-7000-8000-0000000000c9';
    const before = countCalls(t).length;
    act(() =>
      t.store.update('me', (me) => ({
        ...me,
        profile: {
          orgs: [
            ...((me.profile?.orgs as unknown[]) ?? []),
            { org_id: gamma, role: 'member', private: false, default_wg: '0190f000-0000-7000-8000-0000000000ca' },
          ],
        },
      })),
    );
    await waitFor(() => expect(countCalls(t).length).toBeGreaterThan(before));
    expect(countCalls(t).every((call) => !call.target.includes('exclude_org'))).toBe(true);
    expect(titles()).toEqual(['Weekly report', 'Write docs', 'Fix payments']);
    expect(count('status.inProgress')).toBe('1');
    expect(count('status.completed')).toBe('0');
    expect(count('urgency.urgent')).toBe('1');
    // the start page's tiles of the open tasks (HOT-53), first
    expect(count('overview.working')).toBe('1');
    expect(count('overview.answer')).toBe('0');
    expect(count('overview.todo')).toBe('2');
    expect(screen.getByTestId('dashboard.count.overview.todo')).toHaveTextContent('No agent started');
    expect(screen.queryByTestId('dashboard.count.overview.no_agent')).toBeNull();
    expect(screen.getByTestId('dashboard.counts.total')).toHaveTextContent('Tasks: 3');
    const orgs = within(screen.getByTestId('tasks.filter.org')).getAllByRole('option');
    expect(orgs.map((node) => node.textContent)).toEqual(['All organizations', 'Acme', 'Beta']);
    expect(
      within(screen.getByTestId('tasks.filter.wg'))
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['All', 'Acme · Default', 'Beta · Ops']);
    // one organization: its rows, its workgroups, its counters
    fireEvent.change(screen.getByTestId('tasks.filter.org'), { target: { value: beta.org } });
    await waitFor(() => expect(titles()).toEqual(['Write docs']));
    expect(screen.getByTestId('tasks.row.wg')).toHaveTextContent('Ops');
    await waitFor(() => expect(count('status.inProgress')).toBe('0'));
    // a workgroup of another organization is left when the organization changes; the reset shows all again
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: beta.defaultWg } });
    expect(countCalls(t).some((call) => call.target === `/v1/orgs/${beta.org}/tasks/counts?wg=${beta.defaultWg}`)).toBe(
      true,
    );
    fireEvent.change(screen.getByTestId('tasks.filter.org'), { target: { value: t.org } });
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Fix payments']));
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('');
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'nothing' } });
    fireEvent.click(await screen.findByTestId('tasks.filter.reset'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('');
    expect(screen.getByTestId('tasks.filter.org')).toHaveValue('');
    // the chosen organization is no chip: its select shows it, "All organizations" removes it
    fireEvent.change(screen.getByTestId('tasks.filter.org'), { target: { value: beta.org } });
    await waitFor(() => expect(titles()).toEqual(['Write docs']));
    expect(chips()).toEqual([]);
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('tasks.filter.org'), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getByTestId('tasks.filter.org')).toHaveValue('');
  });

  it.each([
    ['home.org-card.tile.waiting', ['Fix payments']],
    ['home.org-card.tile.working', ['Weekly report']],
    ['home.org-card.tile.done', ['Paid invoice']],
    ['home.card.waiting', ['Fix payments']],
    ['home.card.mine', ['Weekly report', 'Paid invoice', 'Fix payments']],
  ])(
    'lists behind the tile %s of the start page exactly the tasks of its organization it counts',
    async (id, found) => {
      const { t, beta, rows } = await world();
      const closed = (org: string, wg: string, task_id: string) =>
        taskRow(t, {
          task_id,
          org_id: org,
          wg_id: wg,
          last_activity_at: at(2),
          state: 'closed',
          status: 'completed',
        }) as TaskRow;
      // the other organization has a waiting and a finished task of the reader as well: none of them may show
      rows[t.wg]!.push(closed(t.org, t.wg, 'a3'));
      rows[beta.defaultWg]!.push(closed(beta.org, beta.defaultWg, 'b2'));
      for (const [org, wg, task, title] of [
        [t.org, t.wg, 'a3', 'Paid invoice'],
        [beta.org, beta.defaultWg, 'b2', 'Paid rent'],
      ] as const)
        putEvents(t.store, wg, [event(org, wg, 9, { kind: 'task.meta', task, author: t.me.id }, { title })]);
      const STATES: Readonly<Record<string, string>> = {
        a1: 'waiting',
        a2: 'working',
        a3: 'done',
        b1: 'waiting',
        b2: 'done',
      };
      /** The hub's filters of the tiles over the tasks of `wgs`. */
      const asked = (target: string, wgs: readonly string[]) => {
        const params = new URLSearchParams(target.split('?')[1]);
        const state = params.has('done_today') ? 'done' : (params.get('work_state') ?? params.get('overview'));
        return wgs.flatMap((wg) => rows[wg]!).filter((row) => state === null || STATES[row.task_id] === state);
      };
      const counted = (target: string, wgs: readonly string[]) => {
        const all = wgs.flatMap((wg) => rows[wg]!);
        const of = (state: string) => all.filter((row) => STATES[row.task_id] === state).length;
        return {
          ...counts(0, 0, 0),
          by_work_state: { merge: 0, waiting: of('waiting'), working: of('working'), noagent: 0, done: of('done') },
          done_today: of('done'),
          total: asked(target, wgs).length,
        };
      };
      const both = [t.wg, beta.defaultWg];
      for (const wg of both)
        t.client.on(`GET /v1/workgroups/${wg}/tasks`, (_body, target) => ({
          tasks: asked(target, [wg]),
          next_before: null,
        }));
      t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, (_body, target) => counted(target, [t.wg]));
      t.client.on('GET /v1/me/tasks/counts', (_body, target) => counted(target, both));
      t.client.on('GET /v1/me/open-steps', () => ({ items: [], next_before: null, total: 0 }));
      const router = mount(t, `/o/${t.org}`);
      const tile = await screen.findByTestId(id);
      await waitFor(() => expect(tile).toHaveAttribute('data-count', String(found.length)));
      fireEvent.click(tile);
      await waitFor(() => expect(titles()).toEqual(found));
      // the page is narrowed to the organization, and so are its counters: the other one is neither listed nor counted
      const { pathname, search } = router.state.location;
      await act(() => router.navigate(`${pathname}${search}&filters=1`));
      expect(screen.getByTestId('tasks.filter.org')).toHaveValue(t.org);
      // the page's counters do not narrow by "Finished today": they count every task of the organization then
      const total = id === 'home.org-card.tile.done' ? 3 : found.length;
      await waitFor(() => expect(screen.getByTestId('dashboard.counts.total')).toHaveTextContent(`Tasks: ${total}`));
      expect(titles()).toEqual(found);
      expect(countCalls(t).some((call) => call.target.startsWith('/v1/me/'))).toBe(false);
      expect(t.client.of(`GET /v1/workgroups/${beta.defaultWg}/tasks`)).toEqual([]);
    },
  );

  it('shows on the tiles of the start page no number of the organization before while the next one is read', async () => {
    const { t, beta } = await world();
    const states = (waiting: number) => ({
      ...counts(waiting, 0, 0),
      by_work_state: { merge: 0, waiting, working: 0, noagent: 0, done: 0 },
      done_today: 0,
    });
    const open: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => states(5));
    t.client.on(`GET /v1/orgs/${beta.org}/tasks/counts`, () => new Promise((resolve) => open.push(resolve)));
    t.client.on('GET /v1/me/open-steps', () => ({ items: [], next_before: null, total: 0 }));
    const router = mount(t, `/o/${t.org}`);
    const tiles = ['home.org-card.tile.waiting', 'home.card.waiting', 'home.card.mine'];
    const shown = () => tiles.map((id) => screen.getByTestId(id).getAttribute('data-count'));
    await waitFor(() => expect(shown()).toEqual(['5', '5', '5']));
    await act(() => router.navigate(`/o/${beta.org}`));
    // the links are the second organization's already, so its numbers are not the first one's: a dash until it answers
    for (const id of tiles) {
      expect(screen.getByTestId(id).getAttribute('href')).toContain(`org=${beta.org}`);
      expect(screen.getByTestId(id)).toHaveTextContent('–');
    }
    await waitFor(() => expect(open).toHaveLength(3));
    act(() => open.forEach((resolve) => resolve(states(1))));
    await waitFor(() => expect(shown()).toEqual(['1', '1', '1']));
  });

  it("names the workgroup column's choices as the select above: the organization first, workgroups alike", async () => {
    const { t } = await world({ betaWg: 'Default' });
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const named = ['Acme · Default', 'Beta · Default'];
    expect(
      within(screen.getByTestId('tasks.filter.wg'))
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['All', ...named]);
    // the table with the workgroup column: its header is the one choice, with the same names
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    fireEvent.click(screen.getByTestId('table.columns'));
    const item = screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === 'workgroup')!;
    fireEvent.click(within(item).getByTestId('table.columns.toggle'));
    await waitFor(() => expect(screen.queryByTestId('tasks.filter.wg')).toBeNull());
    fireEvent.click(screen.getByTestId('table.filter.workgroup'));
    const choices = screen
      .getAllByTestId('table.filter.workgroup.option')
      .map((node) => node.closest('label')!.textContent!.trim());
    expect(choices).toEqual(named);
  });

  it('counts only the organizations a saved view chose, leaving out the other organizations (rule E-58)', async () => {
    const { t, beta } = await world();
    // a third verified organization the view does not choose
    const gamma = new World(await idOf('gamma org'), await idOf('gamma wg'));
    gamma.add(t.me);
    await gamma.batch(t.me, [
      { type: 'genesis', subject: t.me.id, pub: t.me.identity.public(), default_wg: gamma.defaultWg, private: false },
    ]);
    ensureOrg(t.store, gamma.org);
    setLog(t.store, gamma.org, gamma.log!);
    t.store.update('me', (me) => ({
      ...me,
      profile: {
        orgs: [
          ...((me.profile?.orgs as unknown[]) ?? []),
          { org_id: gamma.org, role: 'admin', private: false, default_wg: gamma.defaultWg },
        ],
      },
    }));
    t.client.on(`GET /v1/workgroups/${gamma.defaultWg}/tasks`, () => ({ tasks: [], next_before: null }));
    for (const scope of [gamma.org, gamma.defaultWg]) {
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    }
    const VIEW = '0190f000-0000-7000-8000-0000000000d8';
    putEvents(t.store, t.org, [
      event(
        t.org,
        t.org,
        9,
        { kind: 'view.profile', ref: VIEW, author: t.me.id },
        {
          name: 'Two',
          shared: false,
          mode: 'list',
          filters: { orgs: [t.org, beta.org], workgroups: [] },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === VIEW)!);
    // the hub counts the two chosen organizations: the third, which the view does not choose, is left out
    await waitFor(() =>
      expect(countCalls(t).map((call) => call.target)).toContain(`/v1/me/tasks/counts?exclude_org=${gamma.org}`),
    );
    await waitFor(() => expect(count('status.todo')).toBe('2'));
  });

  it('applies a saved view of several organizations and workgroups (ADR-455 section 6)', async () => {
    const { t, beta } = await world();
    const VIEW = '0190f000-0000-7000-8000-0000000000d9';
    putEvents(t.store, t.org, [
      event(
        t.org,
        t.org,
        9,
        { kind: 'view.profile', ref: VIEW, author: t.me.id },
        {
          name: 'Both',
          shared: false,
          mode: 'list',
          filters: { orgs: [t.org, beta.org], workgroups: [t.wg, beta.defaultWg] },
          columns: [],
          sort: { column: 'activity', direction: 'desc' },
        },
      ),
    ]);
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.click(screen.getAllByTestId('views.option').find((node) => node.getAttribute('data-view') === VIEW)!);
    // both organizations and both workgroups apply, not only the first of each
    expect(screen.getByTestId('tasks.filter.org')).toHaveValue('*several');
    expect(screen.getByTestId('tasks.filter.wg')).toHaveValue('*several');
    expect(within(screen.getByTestId('tasks.filter.wg')).getByRole('option', { name: '2 chosen' })).toBeDisabled();
    // several organizations and workgroups are named by their number in their selects, and "Reset" is offered
    expect(within(screen.getByTestId('tasks.filter.org')).getByRole('option', { name: '2 chosen' })).toBeDisabled();
    expect(chips()).toEqual([]);
    expect(screen.getByTestId('tasks.filter.reset')).toBeInTheDocument();
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Write docs', 'Fix payments']));
    // the counters of exactly the two workgroups, counted once by the hub (rule E-58), never summed here
    await waitFor(() =>
      expect(
        countCalls(t).some((call) => {
          const [path, query] = call.target.split('?');
          const wgs = new URLSearchParams(query).getAll('wg');
          return path === '/v1/me/tasks/counts' && [...wgs].sort().join() === [t.wg, beta.defaultWg].sort().join();
        }),
      ).toBe(true),
    );
    await waitFor(() => expect(count('status.todo')).toBe('2'));
    // saved again: both organizations and both workgroups are in the written view
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Copy' } });
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 50 }] }));
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    const sealed = (t.client.of('POST /v1/events')[0]!.body as { events: { event: unknown }[] }).events[0]!.event;
    const key = t.world.held.get(t.me.id)!.get(epochKey(ORG, t.org, t.world.state.epoch(ORG, t.org)))!;
    const body = JSON.parse(fromUtf8(await openEvent(key, sealed, b64uDecode(t.me.identity.public().sig))));
    expect(body.name).toBe('Copy');
    expect([...body.filters.orgs].sort()).toEqual([t.org, beta.org].sort());
    expect([...body.filters.workgroups].sort()).toEqual([t.wg, beta.defaultWg].sort());
    // one workgroup chosen again: the choice of several is gone
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: t.wg } });
    await waitFor(() => expect(titles()).toEqual(['Weekly report', 'Fix payments']));
    expect(screen.getByTestId('tasks.filter.org')).toHaveValue('*several');
    // one workgroup is named as the select names it: the organization first
    expect(chips()).toEqual([]);
    expect(screen.getByTestId('tasks.filter.wg')).toHaveDisplayValue('Acme · Default');
    fireEvent.change(screen.getByTestId('tasks.filter.org'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('tasks.filter.wg'), { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(within(screen.getByTestId('tasks.filter.wg')).queryByRole('option', { name: '2 chosen' })).toBeNull();
  });

  it('filters by a click on a counter, clears with a second click, and sorts', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    const todo = screen.getByTestId('dashboard.count.status.todo');
    expect(todo).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(todo);
    await waitFor(() => expect(titles()).toEqual(['Write docs', 'Fix payments']));
    expect(todo).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('todo');
    // the status counters ignore the status filter (the hub's facets): the other counts stay visible
    expect(countCalls(t).some((call) => call.target.endsWith('counts?status=todo'))).toBe(true);
    fireEvent.click(todo);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getByTestId('tickets.filter.status')).toHaveValue('');
    fireEvent.click(screen.getByTestId('dashboard.count.urgency.urgent'));
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('urgent');
    fireEvent.click(screen.getByTestId('dashboard.count.urgency.urgent'));
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    // "No agent started": the captured tasks that were never started (the hub's situation filter)
    fireEvent.click(screen.getByTestId('dashboard.count.overview.todo'));
    await waitFor(() => expect(titles()).toEqual(['Write docs', 'Fix payments']));
    expect(screen.getByTestId('tickets.filter.overview')).toHaveAttribute('data-value', 'todo');
    expect(countCalls(t).some((call) => call.target.endsWith('counts?situation=todo'))).toBe(true);
    // a row that changes its state loads the list by situation again (the row does not carry its situation)
    const loads = () => t.client.calls.filter((call) => call.target.includes('situation=todo&')).length;
    const before = loads();
    act(() =>
      putTasks(t.store, [
        taskRow(t, {
          task_id: 'a1',
          last_activity_at: at(9),
          state: 'working',
          status: 'inProgress',
          urgency: 'urgent',
        }) as TaskRow,
      ]),
    );
    await waitFor(() => expect(loads()).toBeGreaterThan(before));
    fireEvent.click(screen.getByTestId('dashboard.count.overview.todo'));
    await waitFor(() => expect(titles()).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'urgency' } });
    await waitFor(() => expect(titles()).toEqual(['Fix payments', 'Weekly report', 'Write docs']));
    expect(
      t.client.calls.some((call) => call.target.includes(`${t.wg}/tasks?`) && call.target.includes('order=urgency')),
    ).toBe(true);
    // by a consumption figure every row shows the figure in a column of its own; in another order no figure
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'tokens' } });
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.consumption')).toHaveLength(3));
    fireEvent.change(screen.getByTestId('tasks.overview.sort'), { target: { value: 'activity' } });
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.queryAllByTestId('tasks.row.consumption')).toHaveLength(0);
  });

  it('loads the counters again after a changed row and a reconnect, and says when they fail', async () => {
    const { t, rows } = await world();
    mount(t);
    await waitFor(() => expect(count('status.todo')).toBe('2'));
    const before = countCalls(t).length;
    act(() => putTasks(t.store, [{ ...rows[t.wg]![1]!, status: 'inProgress', last_activity_at: at(9) } as TaskRow]));
    await waitFor(() => expect(countCalls(t).length).toBeGreaterThan(before));
    t.client.on('GET /v1/me/tasks/counts', () => {
      throw new HubError('unavailable', 503);
    });
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    expect(await screen.findByTestId('dashboard.counts.error')).toHaveTextContent('The counts could not be loaded.');
    // never the counts of an earlier read as if they were current (owner rule 2026-12-10)
    expect(count('status.todo')).not.toBe('2');
  });

  it('says calmly that the tasks are being counted while the hub answers counting, never a figure (KEPT-COUNTS)', async () => {
    const { t } = await world();
    t.client.on('GET /v1/me/tasks/counts', () => ({ counting: { reason: 'building' } }));
    mount(t);
    expect(await screen.findByTestId('dashboard.counts.counting')).toHaveTextContent(
      'The tasks are being counted. The figures appear shortly.',
    );
    expect(screen.queryByTestId('dashboard.counts.error')).toBeNull();
    expect(screen.getByTestId('dashboard.count.status.todo')).toHaveTextContent('–');
  });

  it('asks again every 5 s while the hub counts, shows the figures once it has them, and stops with the screen', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['setTimeout', 'clearTimeout'] });
    try {
      const { t } = await world();
      let counting = true;
      t.client.on('GET /v1/me/tasks/counts', () => (counting ? { counting: { reason: 'marked' } } : counts(2, 1, 1)));
      const wait = (ms: number) =>
        act(async () => {
          await vi.advanceTimersByTimeAsync(ms);
        });
      mount(t);
      await screen.findByTestId('dashboard.counts.counting');
      await waitFor(() => expect(titles()).toHaveLength(3));
      // `counting` again and again: asked after each `COUNTING_RETRY_MS`, calm, never a failure or a figure
      for (let round = 0; round < 2; round += 1) {
        const before = countCalls(t).length;
        await wait(COUNTING_RETRY_MS - 100);
        expect(countCalls(t)).toHaveLength(before);
        await wait(100);
        await waitFor(() => expect(countCalls(t).length).toBeGreaterThan(before));
        expect(screen.getByTestId('dashboard.counts.counting')).toBeInTheDocument();
        expect(screen.queryByTestId('dashboard.counts.error')).toBeNull();
      }
      // the hub has the figures: shown, and no further read by the timer
      counting = false;
      await wait(COUNTING_RETRY_MS);
      await waitFor(() => expect(count('status.todo')).toBe('2'));
      expect(screen.queryByTestId('dashboard.counts.counting')).toBeNull();
      let before = countCalls(t).length;
      await wait(COUNTING_RETRY_MS * 3);
      expect(countCalls(t)).toHaveLength(before);
      // counting again (a reconnect reads them), and the screen goes: nothing more is asked
      counting = true;
      act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
      await screen.findByTestId('dashboard.counts.counting');
      before = countCalls(t).length;
      cleanup();
      await wait(COUNTING_RETRY_MS * 3);
      expect(countCalls(t)).toHaveLength(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('asks nothing while the tab is hidden and once when it is shown again, also while the hub counts', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, toFake: ['setTimeout', 'clearTimeout'] });
    try {
      const { t } = await world();
      let counting = true;
      t.client.on('GET /v1/me/tasks/counts', () => (counting ? { counting: { reason: 'building' } } : counts(2, 1, 1)));
      mount(t);
      await screen.findByTestId('dashboard.counts.counting');
      act(() => showPage('hidden'));
      const before = countCalls(t).length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(COUNTING_RETRY_MS * 4);
      });
      expect(countCalls(t)).toHaveLength(before);
      counting = false;
      act(() => showPage('visible'));
      await waitFor(() => expect(count('status.todo')).toBe('2'));
      expect(countCalls(t)).toHaveLength(before + 1);
    } finally {
      vi.useRealTimers();
      showPage('visible');
    }
  });

  it('loads the counters again when a task changes its situation only in its attention record', async () => {
    const { t } = await world();
    mount(t);
    await waitFor(() => expect(count('status.todo')).toBe('2'));
    const before = countCalls(t).length;
    // a question answered, a merge ready, a pause: no row frame, only the attention record changes
    act(() => t.store.update('attention', (attention) => ({ ...attention, changes: attention.changes + 1 })));
    await waitFor(() => expect(countCalls(t).length).toBeGreaterThan(before));
  });

  it('shows dashes until the first counters arrive, and an organization without a read name generically', async () => {
    const { t } = await world({ named: false });
    t.client.on('GET /v1/me/tasks/counts', () => new Promise(() => undefined));
    mount(t);
    await waitFor(() => expect(titles()).toHaveLength(3));
    expect(screen.getAllByTestId('tasks.row.wg')[1]).toHaveTextContent(/^Ops$/);
    expect(
      within(screen.getByTestId('tasks.filter.org'))
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['All organizations', 'Acme', 'Organization']);
    expect(screen.getByTestId('dashboard.count.status.todo')).toHaveTextContent('–');
    expect(screen.getByTestId('dashboard.counts')).toHaveAttribute('aria-busy', 'true');
  });
});
